from time import time
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from pydantic import BaseModel, Field
from sqlalchemy import ForeignKey, ForeignKeyConstraint, Index, delete, desc, func, literal, or_, select, update
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.core.database import Base
from app.modules.tasks import Executor, Task, TaskEntry, TaskView, can_review, managed_sequences, visible_tasks
from app.modules.users.access import audit
from app.modules.users.models import DirectoryMember, User

ActivityId = Annotated[int, Path(gt=0, le=2**63 - 1)]
Cursor = Annotated[int, Query(gt=0, le=2**63 - 1)]


class TrashBatch(BaseModel):
    action: Literal["restore", "purge"]
    ids: list[Annotated[int, Field(gt=0, le=2**63 - 1)]] = Field(min_length=1)


class Activity(Base):
    __tablename__ = "activity_logs"

    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_key: Mapped[str] = mapped_column(index=True)
    actor_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    # 删除后保留操作快照，旧消息不能指向复用同一序号的新任务。
    task_sequence: Mapped[int | None] = mapped_column(
        ForeignKey("tasks.sequence", ondelete="SET NULL"), index=True
    )
    action: Mapped[str]
    title: Mapped[str]
    group: Mapped[str]
    shared_completion: Mapped[bool]
    created_at: Mapped[float] = mapped_column(default=time)


class ActivityDetail(Base):
    __tablename__ = "activity_details"

    activity_id: Mapped[int] = mapped_column(ForeignKey("activity_logs.id", ondelete="CASCADE"), primary_key=True)
    archived_as: Mapped[int | None]
    entry_id: Mapped[UUID | None] = mapped_column(ForeignKey("task_entries.id", ondelete="SET NULL"))
    changes: Mapped[str | None]


class Notification(Base):
    __tablename__ = "notifications"

    recipient_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    activity_id: Mapped[int] = mapped_column(ForeignKey("activity_logs.id"), primary_key=True)
    read_at: Mapped[float | None]


feed_indexes = (
    Index("ix_activity_actor", Activity.tenant_key, Activity.actor_id),
    Index("ix_activity_shared", Activity.tenant_key, Activity.shared_completion,
          sqlite_where=Activity.shared_completion.is_(True)),
    Index("ix_notifications_activity_id", Notification.activity_id),
    Index("ix_notifications_unread", Notification.recipient_id, sqlite_where=Notification.read_at.is_(None)),
    Index("ix_activity_details_archived_as", ActivityDetail.archived_as,
          sqlite_where=ActivityDetail.archived_as.is_not(None)),
)


class GroupNotice(Base):
    __tablename__ = "group_notices"

    activity_id: Mapped[int] = mapped_column(ForeignKey("activity_logs.id"), primary_key=True)
    request_id: Mapped[UUID | None]


def notify_group(db, actor, recipients, action, title, group, request_id=None, *, sequence=None):
    ids = {u.id for u in recipients if u.active and u.tenant_key == actor.tenant_key and u.id != actor.id}
    if not ids:
        return
    event = Activity(id=next_activity_id(), tenant_key=actor.tenant_key, actor_id=actor.id,
                     owner_id=actor.id, action=action, title=title, group=group, task_sequence=sequence,
                     shared_completion=False)
    db.add(event)
    db.flush()
    db.add(GroupNotice(activity_id=event.id, request_id=request_id))
    db.add_all(Notification(recipient_id=uid, activity_id=event.id) for uid in ids)


class ExpenseNotice(Base):
    __tablename__ = "expense_notices"

    activity_id: Mapped[int] = mapped_column(ForeignKey("activity_logs.id"), primary_key=True)
    expense_id: Mapped[UUID] = mapped_column(ForeignKey("expenses.id"))
    id: Mapped[UUID] = mapped_column(default=uuid4, unique=True)
    created_at: Mapped[float] = mapped_column(default=time)
    next_attempt: Mapped[float | None] = mapped_column(index=True)


class InboxState(Base):
    # 通知也是历史动态的可见性依据。完成和清除仅改变收件人自己的收件箱。
    __tablename__ = "inbox_states"
    __table_args__ = (ForeignKeyConstraint(
        ["recipient_id", "activity_id"], ["notifications.recipient_id", "notifications.activity_id"],
        ondelete="CASCADE",
    ),)
    recipient_id: Mapped[int] = mapped_column(primary_key=True)
    activity_id: Mapped[int] = mapped_column(primary_key=True)
    cleared: Mapped[bool]


class ActivityTrash(Base):
    __tablename__ = "activity_trash"

    # 彻底删除后只保留占用的序号，避免旧链接指向 SQLite 复用序号的新动态。
    activity_id: Mapped[int] = mapped_column(primary_key=True)
    purged: Mapped[bool]


def next_activity_id():
    latest = select(func.max(Activity.id)).scalar_subquery()
    removed = select(func.max(ActivityTrash.activity_id)).scalar_subquery()
    return func.max(func.coalesce(latest, 0), func.coalesce(removed, 0)) + 1


def remove_comment_activity(db, entry_id):
    ids = list(db.scalars(select(ActivityDetail.activity_id).where(ActivityDetail.entry_id == entry_id)))
    if not ids:
        return
    db.execute(delete(Notification).where(Notification.activity_id.in_(ids)))
    db.execute(insert(ActivityTrash).values([{"activity_id": key, "purged": True} for key in ids])
               .on_conflict_do_update(index_elements=["activity_id"], set_={"purged": True}))
    db.execute(delete(Activity).where(Activity.id.in_(ids)))


def record_task_changes(db, actor, before, after, *, action=None, entry_id=None,
                        mention_ids=None, previous=None, current=None, changed=None):
    """Record the change and its recipient in the task's own transaction."""
    from app.modules.task_notifications import queue_event

    if before == after and not action and not changed:
        return
    task = after or before
    executors = set(db.scalars(select(Executor.user_id).filter_by(task_sequence=task.sequence)))
    recipients = executors | {task.owner_id, task.assignee_id}
    urgent = set()
    if previous:
        removed = set(previous.executor_ids) - executors
        recipients.update(removed)
        urgent.update(set(previous.executor_ids) ^ executors)
        if previous.due != current.due:
            urgent.update(recipients)
        if previous.assignee_id != current.assignee_id:
            urgent.add(previous.assignee_id)
            recipients.add(previous.assignee_id)
    elif before is None:
        urgent.update(executors)
    if current:
        old = {sub.id: sub.assignee_id for sub in previous.subtasks} if previous else {}
        for sub in current.subtasks:
            if old.get(sub.id) != sub.assignee_id:
                urgent.add(sub.assignee_id)
        if before is None or before.assignee_id != after.assignee_id:
            urgent.discard(after.assignee_id)  # save_assignment 已排队
    if action in ("提交了验收", "完成了最后一个子任务，任务自动进入待验收", "补交了成果"):
        reviewers = db.scalars(select(User).join(DirectoryMember).where(
            User.tenant_key == actor.tenant_key, User.active, User.role.in_(("captain", "leader"))))
        urgent.update(person.id for person in reviewers if can_review(db, person, task))
        urgent.add(task.owner_id)
    if action in ("验收通过", "退回了成果"):
        urgent.update(recipients)
    if mention_ids:
        mentions = set(db.scalars(select(User.id).join(DirectoryMember).where(
            User.tenant_key == actor.tenant_key, User.active, User.id.in_(mention_ids))))
        if mentions != set(mention_ids):
            raise HTTPException(422, "提及的成员不可用。")
        urgent.update(mentions)
    recipients.update(urgent)
    urgent -= {actor.id, None}
    if urgent:
        heading = action or ("任务安排有变更" if previous else "你有新任务")
        queue_event(db, task.sequence, urgent, heading, entry_id)

    def record(task, action, *, completed=False, changes=None, audience=None):
        from app.modules.requests import RequestPart
        from app.modules.research import ProjectTask

        linked = completed and (db.get(ProjectTask, task.sequence) or
                                db.scalar(select(RequestPart.request_id).filter_by(task_sequence=task.sequence)))
        activity = Activity(
            id=next_activity_id(),
            tenant_key=actor.tenant_key, actor_id=actor.id, owner_id=task.owner_id,
            task_sequence=task.sequence, action=action,
            title=task.title, group=task.group,
            shared_completion=completed and not linked and task.assignee_id not in (None, task.owner_id),
        )
        db.add(activity)
        db.flush()
        if changes or entry_id:
            db.add(ActivityDetail(activity_id=activity.id, entry_id=entry_id, changes=changes))
        for recipient in (recipients if audience is None else audience) - {actor.id, None}:
            db.add(Notification(recipient_id=recipient, activity_id=activity.id))
        return activity.id

    if action:
        record(after, action, completed=after.done and not before.done, changes="、".join(changed or []))
        return
    if after is None:
        archive_id = record(before, "删除了任务")
        source = select(Activity.id, literal(archive_id)).where(Activity.task_sequence == before.sequence)
        db.execute(insert(ActivityDetail).from_select(["activity_id", "archived_as"], source)
                   .on_conflict_do_update(index_elements=["activity_id"], set_={"archived_as": archive_id}))
        return
    if before is None and after.assignee_id == after.owner_id:
        record(after, "创建了任务")
        return
    old_assignee = before.assignee_id if before else None
    changes = list(changed or [])
    transfer = None
    if previous and current:
        if previous.assignee_id != current.assignee_id:
            transfer = f"负责人：{previous.assignee_name} → {current.assignee_name}"
            changes.append(transfer)
        if "执行人" in changes or "子任务" in changes:
            ids = set(previous.executor_ids + current.executor_ids) | {previous.assignee_id, current.assignee_id}
            names = dict(db.execute(select(User.id, User.name).where(User.id.in_(ids))).all())

            def describe(view, field):
                if field == "执行人":
                    return "、".join(names[uid] for uid in view.executor_ids) or "无"
                return "、".join(f"{sub.title}（{names[sub.assignee_id]}）" for sub in view.subtasks) or "无"

            for index, field in enumerate(changes):
                if field in ("执行人", "子任务"):
                    changes[index] = f"{field}：{describe(previous, field)} → {describe(current, field)}"
    if before:
        for field, label in (("title", "名称"), ("group", "小组"), ("priority", "优先级"), ("due", "截止日期")):
            old, new = getattr(before, field), getattr(after, field)
            if old != new:
                changes.append(f"{label}：{old} → {new}")
    details = "\n".join(changes)
    if old_assignee != after.assignee_id:
        if old_assignee and old_assignee != after.owner_id:
            audience = recipients if after.assignee_id == after.owner_id else {old_assignee}
            record(before, "撤回了任务", audience=audience, changes=transfer)
        if after.assignee_id and after.assignee_id != after.owner_id:
            audience = recipients if old_assignee == after.owner_id else recipients - {old_assignee}
            record(after, "分配了任务", audience=audience, changes=details)
        return
    if before is None:
        record(after, "创建了任务")
    elif before.done != after.done:
        record(after, "完成了任务" if after.done else "重新打开了任务", completed=after.done)
    else:
        record(after, "更新了任务", changes=details)


def managed_activity(db, user):
    # 私人阶段的动态没有分配通知，转成团队任务后也不向管理者公开。
    if user.role not in ("captain", "leader"):
        return literal(False)
    assigned_event = Activity.id.in_(select(Notification.activity_id))
    if user.role == "captain":
        return assigned_event
    return assigned_event & Activity.task_sequence.in_(managed_sequences(db, user, project_access=False))


def visible_activity(db, user, *, manage=False, purge=False):
    scope = (Activity.tenant_key == user.tenant_key) & Activity.id.not_in(select(ExpenseNotice.activity_id))
    scope &= Activity.id.not_in(select(GroupNotice.activity_id))
    own = Activity.actor_id == user.id
    if purge and user.role != "captain":
        return scope & own
    managed = managed_activity(db, user)
    if manage:
        return scope & (own | managed)
    received = select(Notification.activity_id).where(
        Notification.recipient_id == user.id, Notification.activity_id == Activity.id,
    ).correlate(Activity).exists()
    in_directory = select(DirectoryMember.user_id).where(DirectoryMember.user_id == user.id).exists()
    return scope & or_(own, managed, received, Activity.shared_completion & in_directory)


def active_events(db, user):
    return visible_activity(db, user) & Activity.id.not_in(select(ActivityTrash.activity_id))


def unread_count(db, user):
    return db.scalar(select(func.count()).select_from(Notification).where(
        Notification.recipient_id == user.id, Notification.read_at.is_(None)))


# 任务删除后用负的归档编号分组。旧版已失去任务引用的记录各自独立。
thread_key = func.coalesce(Activity.task_sequence, -ActivityDetail.archived_as, -Activity.id)


def visible_threads(db, user):
    return (
        select(Activity.id, thread_key.label("thread"))
        .outerjoin(ActivityDetail, ActivityDetail.activity_id == Activity.id)
        .where(active_events(db, user))
    )


def recent_threads(db, user):
    events = visible_threads(db, user)
    if user.role != "member":
        return events.order_by(Activity.id.desc())
    # 普通成员可能只有很少几条动态。让 SQLite 按编号归并三个有序索引，
    # 同时保留每个分支的可见性检查，避免为了找到第一条记录遍历全队历史。
    received = (events.join(Notification, Notification.activity_id == Activity.id)
                .where(Notification.recipient_id == user.id)
                .with_only_columns(Notification.activity_id.label("id"), thread_key.label("thread")))
    return events.where(Activity.actor_id == user.id).union(
        received, events.where(Activity.shared_completion.is_(True)),
    ).order_by(desc("id"))


def page_threads(db, user, before, limit):
    # 按最新可见动态决定组的顺序。游标前出现过的组不能在下一页重复。
    seen = set()
    page = []
    # 深页或单个任务有大量记录时回退到 SQL 聚合，限制 Python 扫描量。
    with db.connection().execute(recent_threads(db, user)) as rows:
        for index, (event_id, thread) in enumerate(rows):
            if index == 512:
                return None
            if thread in seen:
                continue
            seen.add(thread)
            if before is None or event_id < before:
                page.append(thread)
                if len(page) > limit:
                    return page
    return page


def thread_members(keys):
    # 直接按任务索引查整组历史，不能把翻页游标用于组内计数或删除权限。
    tasks = [key for key in keys if key >= 0]
    archives = [-key for key in keys if key < 0]
    candidates = select(Activity.id).where(Activity.task_sequence.in_(tasks))
    if archives:
        candidates = candidates.union_all(
            select(ActivityDetail.activity_id).where(ActivityDetail.archived_as.in_(archives)),
            select(Activity.id).where(Activity.id.in_(archives)),
        )
        return Activity.id.in_(candidates) & thread_key.in_(keys)
    return Activity.id.in_(candidates)


def activity_threads(db, user, keys):
    manageable = (Activity.actor_id == user.id) | managed_activity(db, user)
    query = visible_threads(db, user)
    if keys is not None:
        query = query.where(thread_members(keys))
    return query.add_columns(manageable.is_(True).label("manageable")).cte("visible_events")


def history_thread(db, user, activity_id):
    thread = db.execute(visible_threads(db, user).where(Activity.id == activity_id)).one_or_none()
    return activity_threads(db, user, [thread.thread] if thread else [])


def inbox_messages(user):
    # 已撤回或已改派的消息只允许手动完成，避免通过收件箱暴露后续进度。
    done = Task.done.is_(True)
    return (
        select(Notification.activity_id.label("id"), done.label("task_done"),
               (done | InboxState.activity_id.is_not(None)).label("completed"))
        .join(Activity, Activity.id == Notification.activity_id)
        .outerjoin(InboxState)
        .outerjoin(Task, Task.sequence == Activity.task_sequence)
        .where(Notification.recipient_id == user.id, Activity.tenant_key == user.tenant_key,
               InboxState.cleared.is_not(True))
        .subquery()
    )


def feed(db, user, before, limit, *, inbox=False, trash=False, history_id=None):
    # 选页、读取整组和统计未读使用同一个快照。
    db.connection().exec_driver_sql("BEGIN")
    mine = Notification.recipient_id == user.id
    query = (
        select(Activity, User.name, User.avatar_url, Notification)
        .join(User, User.id == Activity.actor_id)
        .outerjoin(Notification, (Notification.activity_id == Activity.id) & mine)
    )
    can_remove = literal(None)
    count = literal(1)
    first_id = Activity.id
    completed = task_done = literal(False)
    request_id = expense_id = literal(None)
    if inbox:
        messages = inbox_messages(user)
        query = query.join(messages, messages.c.id == Activity.id)
        query = query.outerjoin(ExpenseNotice, ExpenseNotice.activity_id == Activity.id)
        query = query.outerjoin(GroupNotice, GroupNotice.activity_id == Activity.id)
        request_id = GroupNotice.request_id
        expense_id = ExpenseNotice.expense_id
        completed, task_done = messages.c.completed, messages.c.task_done
    elif trash:
        query = query.join(ActivityTrash, ActivityTrash.activity_id == Activity.id).where(
            visible_activity(db, user, manage=True), ActivityTrash.purged.is_(False),
        )
    elif history_id is not None:
        visible = history_thread(db, user, history_id)
        query = query.where(Activity.id.in_(select(visible.c.id)))
    else:
        visible = activity_threads(db, user, page_threads(db, user, before, limit))
        groups = select(
            func.max(visible.c.id).label("latest"), func.count().label("total"),
            func.min(visible.c.id).label("first"), func.min(visible.c.manageable).label("manageable"),
        ).group_by(visible.c.thread).subquery()
        query = query.join(groups, groups.c.latest == Activity.id)
        can_remove = groups.c.manageable
        count = groups.c.total
        first_id = groups.c.first
    query = query.add_columns(count, first_id, completed, task_done, expense_id, request_id,
                              managed_activity(db, user), can_remove)
    cursor = messages.c.id if inbox else Activity.id
    if before is not None:
        query = query.where(cursor < before)
    rows = db.execute(query.order_by(cursor.desc()).limit(limit + 1)).all()
    if history_id is not None and not rows and before is None:
        raise HTTPException(404, "该动态已移除或当前账号无权查看。")
    items = []
    for row in rows[:limit]:
        event, name, avatar_url, notice, total, first, is_completed, is_done, expense, request, managed, manageable = row
        participant = event.actor_id == user.id or notice is not None
        if manageable is None:
            manageable = event.actor_id == user.id or managed
        items.append({
            "id": str(event.id), "name": name, "avatar_url": avatar_url,
            "action": event.action, "title": event.title if participant or managed else event.group,
            "time": int(event.created_at * 1000), "unread": notice is not None and notice.read_at is None,
            "linked": not trash and event.task_sequence is not None and (participant or managed),
            "can_delete": not inbox and bool(manageable),
            "can_purge": event.actor_id == user.id or user.role == "captain",
            "count": total, "thread_id": str(first),
        })
        if inbox:
            items[-1].update(completed=is_completed, task_done=is_done)
            if request:
                items[-1]["request_id"] = str(request)
            if expense:
                items[-1]["expense_id"] = str(expense)
    if history_id is not None:
        linked = {int(item["id"]): item for item in items if item["linked"]}
        if linked:
            details = (
                select(ActivityDetail, TaskEntry.text, TaskEntry.filename)
                .join(Activity, Activity.id == ActivityDetail.activity_id)
                .outerjoin(TaskEntry, TaskEntry.id == ActivityDetail.entry_id)
                .where(ActivityDetail.activity_id.in_(linked),
                       or_(Activity.owner_id == user.id, TaskEntry.assignee_id == user.id,
                           TaskEntry.id.is_(None), managed_activity(db, user)))
            )
            for detail, note, filename in db.execute(details):
                linked[detail.activity_id].update(text=note or detail.changes, filename=filename)
    page = {"items": items, "unread": unread_count(db, user), "has_more": len(rows) > limit}
    if inbox:
        page["completed_count"] = db.scalar(select(func.count()).select_from(messages).where(messages.c.completed))
    return page


def inbox_router(session, current_user):
    router = APIRouter(prefix="/api")

    @router.get("/activity/summary")
    def summary(user: User = Depends(current_user), db: Session = Depends(session)):
        # 最新可见记录也是最新一组的首条，导航栏轮询无需聚合全部历史。
        latest = db.scalar(recent_threads(db, user).limit(1))
        return {"latest": str(latest) if latest is not None else None, "unread": unread_count(db, user)}

    @router.get("/activity")
    def activity(before: Cursor | None = None, limit: int = Query(25, ge=1, le=100),
                 user: User = Depends(current_user), db: Session = Depends(session)):
        return feed(db, user, before, limit)

    @router.get("/activity/trash")
    def trash(before: Cursor | None = None, limit: int = Query(25, ge=1, le=100),
              user: User = Depends(current_user), db: Session = Depends(session)):
        return feed(db, user, before, limit, trash=True)

    @router.get("/activity/{activity_id}/history")
    def history(activity_id: ActivityId, before: Cursor | None = None, limit: int = Query(25, ge=1, le=100),
                user: User = Depends(current_user), db: Session = Depends(session)):
        return feed(db, user, before, limit, history_id=activity_id)

    @router.delete("/activity/{activity_id}/thread", status_code=204)
    def remove_thread(activity_id: ActivityId, count: int = Query(ge=1),
                      user: User = Depends(current_user), db: Session = Depends(session)):
        visible = history_thread(db, user, activity_id)
        rows = db.execute(select(visible.c.id, visible.c.manageable)
                          .order_by(visible.c.id.desc())).all()
        if len(rows) != count or rows[0].id != activity_id:
            raise HTTPException(409, "动态已变更，请刷新后重新确认。")
        if not all(row.manageable for row in rows):
            raise HTTPException(403, "只能在详情里删除你有权管理的记录。")
        ids = [row.id for row in rows]
        db.execute(insert(ActivityTrash), [{"activity_id": key, "purged": False} for key in ids])
        if db.scalar(select(Activity.id).where(Activity.id.in_(ids), Activity.actor_id != user.id)):
            audit(db, user, "移入动态回收站", f"动态编号 {ids}")
        db.commit()

    @router.delete("/activity/{activity_id}", status_code=204)
    def remove(activity_id: ActivityId, user: User = Depends(current_user), db: Session = Depends(session)):
        source = select(Activity.id, literal(False)).where(Activity.id == activity_id, visible_activity(db, user, manage=True))
        statement = insert(ActivityTrash).from_select(["activity_id", "purged"], source).on_conflict_do_nothing()
        if not db.execute(statement).rowcount:
            raise HTTPException(404, "动态不存在或已移入回收站")
        event = db.get(Activity, activity_id)
        if user.id != event.actor_id:
            audit(db, user, "移入动态回收站", f"动态 #{activity_id}", db.get(User, event.actor_id))
        db.commit()

    def change_trash(db, user, ids, action):
        ids = set(ids)
        eligible = (
            ActivityTrash.activity_id.in_(ids) & ActivityTrash.purged.is_(False)
            & ActivityTrash.activity_id.in_(select(Activity.id).where(
                visible_activity(db, user, manage=True, purge=action == "purge")
            ))
        )
        statement = delete(ActivityTrash) if action == "restore" else update(ActivityTrash).values(purged=True)
        if db.execute(statement.where(eligible)).rowcount != len(ids):
            db.rollback()
            raise HTTPException(404, "部分动态已变更或无权操作，请刷新回收站。")
        if db.scalar(select(Activity.id).where(Activity.id.in_(ids), Activity.actor_id != user.id)):
            audit(db, user, "彻底删除动态" if action == "purge" else "恢复动态", f"动态编号 {sorted(ids)}")
        if action == "purge":
            db.execute(delete(ActivityDetail).where(ActivityDetail.activity_id.in_(ids)))
            db.execute(delete(Activity).where(
                Activity.id.in_(ids), Activity.id.not_in(select(Notification.activity_id)),
            ))
        db.commit()

    @router.post("/activity/trash/batch", status_code=204)
    def batch(body: TrashBatch, user: User = Depends(current_user), db: Session = Depends(session)):
        change_trash(db, user, body.ids, body.action)

    @router.put("/activity/{activity_id}/restore", status_code=204)
    def restore(activity_id: ActivityId, user: User = Depends(current_user), db: Session = Depends(session)):
        change_trash(db, user, [activity_id], "restore")

    @router.delete("/activity/{activity_id}/purge", status_code=204)
    def purge(activity_id: ActivityId, user: User = Depends(current_user), db: Session = Depends(session)):
        change_trash(db, user, [activity_id], "purge")

    @router.get("/inbox")
    def inbox(before: Cursor | None = None, limit: int = Query(25, ge=1, le=100),
              user: User = Depends(current_user), db: Session = Depends(session)):
        return feed(db, user, before, limit, inbox=True)

    @router.put("/inbox/{activity_id}/complete", status_code=204)
    def complete(activity_id: ActivityId, completed: bool,
                 user: User = Depends(current_user), db: Session = Depends(session)):
        messages = inbox_messages(user)
        result = db.execute(update(Notification).where(
            Notification.recipient_id == user.id, Notification.activity_id == activity_id,
            Notification.activity_id.in_(select(messages.c.id)),
        ).values(read_at=func.coalesce(Notification.read_at, time())))
        if not result.rowcount:
            raise HTTPException(404, "消息不存在或已清除")
        if completed:
            db.execute(insert(InboxState).values(
                recipient_id=user.id, activity_id=activity_id, cleared=False,
            ).on_conflict_do_nothing())
        else:
            db.execute(delete(InboxState).where(
                InboxState.recipient_id == user.id, InboxState.activity_id == activity_id,
            ))
        db.commit()

    @router.put("/inbox/clear-completed")
    def clear_completed(through: Cursor, user: User = Depends(current_user), db: Session = Depends(session)):
        messages = inbox_messages(user)
        source = select(literal(user.id), messages.c.id, literal(True)).where(
            messages.c.completed, messages.c.id <= through,
        )
        statement = insert(InboxState).from_select(["recipient_id", "activity_id", "cleared"], source)
        result = db.execute(statement.on_conflict_do_update(
            index_elements=[InboxState.recipient_id, InboxState.activity_id], set_={"cleared": True},
        ))
        db.execute(update(Notification).where(
            Notification.recipient_id == user.id, Notification.read_at.is_(None),
            Notification.activity_id.in_(select(InboxState.activity_id).where(
                InboxState.recipient_id == user.id, InboxState.cleared,
            )),
        ).values(read_at=time()))
        db.commit()
        return {"cleared": result.rowcount}

    @router.get("/activity/{activity_id}/task", response_model=TaskView, response_model_exclude_none=True)
    def task(activity_id: ActivityId, user: User = Depends(current_user), db: Session = Depends(session)):
        received = select(Notification.activity_id).where(Notification.recipient_id == user.id)
        sequence = select(Activity.task_sequence).where(
            Activity.id == activity_id, Activity.tenant_key == user.tenant_key,
            or_(Activity.id.in_(received),
                ((Activity.actor_id == user.id) | managed_activity(db, user))
                & Activity.id.not_in(select(ActivityTrash.activity_id))),
        ).scalar_subquery()
        tasks = visible_tasks(db, user, sequence)
        if not tasks:
            raise HTTPException(404, "该任务已撤回、已删除或当前账号无权查看。")
        return tasks[0]

    @router.put("/inbox/{activity_id}/read", status_code=204)
    def read(activity_id: ActivityId, user: User = Depends(current_user), db: Session = Depends(session)):
        notice = db.get(Notification, (user.id, activity_id))
        if notice is None:
            raise HTTPException(404, "消息不存在")
        if notice.read_at is None:
            notice.read_at = time()
            db.commit()

    @router.put("/inbox/read-all", status_code=204)
    def read_all(through: Cursor, user: User = Depends(current_user), db: Session = Depends(session)):
        # 只标记点击时已收到的消息，保留同时到达的新消息。
        db.execute(update(Notification).where(
            Notification.recipient_id == user.id, Notification.activity_id <= through,
            Notification.read_at.is_(None),
        ).values(read_at=time()))
        db.commit()

    return router

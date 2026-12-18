from time import time
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from sqlalchemy import ForeignKey, func, or_, select, update
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.core.database import Base
from app.modules.tasks import Assignment, TaskView, visible_tasks
from app.modules.users.models import DirectoryMember, User

ActivityId = Annotated[int, Path(gt=0, le=2**63 - 1)]
Cursor = Annotated[int, Query(gt=0, le=2**63 - 1)]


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


class Notification(Base):
    __tablename__ = "notifications"

    recipient_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    activity_id: Mapped[int] = mapped_column(ForeignKey("activity_logs.id"), primary_key=True)
    read_at: Mapped[float | None]


def record_task_changes(db, actor, before, after, *, action=None):
    """Record the change and its recipient in the task's own transaction."""
    if before == after and not action:
        return

    def record(task, action, *, completed=False):
        recipient = task.assignee_id if actor.id == task.owner_id else task.owner_id
        activity = Activity(
            tenant_key=actor.tenant_key, actor_id=actor.id, owner_id=task.owner_id,
            task_sequence=task.sequence if after else None, action=action,
            title=task.title, group=task.group,
            shared_completion=completed and task.assignee_id not in (None, task.owner_id),
        )
        db.add(activity)
        if recipient is not None and recipient != actor.id:
            db.flush()
            db.add(Notification(recipient_id=recipient, activity_id=activity.id))

    if action:
        record(after, action, completed=after.done and not before.done)
        return
    if after is None:
        record(before, "删除了任务")
        return
    previous = before.assignee_id if before else None
    if previous != after.assignee_id:
        if previous is not None:
            # 撤回和改名可同时发生，原负责人只能看到撤回前的标题。
            record(before, "撤回了任务")
        if after.assignee_id is not None:
            record(after, "分配了任务")
        return
    if before is None:
        record(after, "创建了任务")
    elif before.done != after.done:
        record(after, "完成了任务" if after.done else "重新打开了任务", completed=after.done)
    else:
        record(after, "更新了任务")


def feed(db, user, before, limit, *, inbox):
    mine = Notification.recipient_id == user.id
    query = (
        select(Activity, User.name, User.avatar_url, Notification, Assignment.assignee_id)
        .join(User, User.id == Activity.actor_id)
        .outerjoin(Notification, (Notification.activity_id == Activity.id) & mine)
        .outerjoin(Assignment, Assignment.task_sequence == Activity.task_sequence)
        .where(Activity.tenant_key == user.tenant_key)
    )
    if inbox:
        query = query.where(mine)
    else:
        in_directory = select(DirectoryMember.user_id).where(DirectoryMember.user_id == user.id).exists()
        query = query.where(or_(Activity.actor_id == user.id, mine, Activity.shared_completion & in_directory))
    if before is not None:
        query = query.where(Activity.id < before)
    rows = db.execute(query.order_by(Activity.id.desc()).limit(limit + 1)).all()
    items = []
    for event, name, avatar_url, notice, assignee_id in rows[:limit]:
        participant = event.actor_id == user.id or notice is not None
        items.append({
            "id": str(event.id), "name": name, "avatar_url": avatar_url,
            "action": event.action, "title": event.title if participant else event.group,
            "time": int(event.created_at * 1000), "unread": notice is not None and notice.read_at is None,
            "linked": participant and event.task_sequence is not None and user.id in (event.owner_id, assignee_id),
        })
    unread = db.scalar(select(func.count()).select_from(Notification).where(mine, Notification.read_at.is_(None)))
    return {"items": items, "unread": unread, "has_more": len(rows) > limit}


def inbox_router(session, current_user):
    router = APIRouter(prefix="/api")

    @router.get("/activity")
    def activity(before: Cursor | None = None, limit: int = Query(25, ge=1, le=100),
                 user: User = Depends(current_user), db: Session = Depends(session)):
        return feed(db, user, before, limit, inbox=False)

    @router.get("/inbox")
    def inbox(before: Cursor | None = None, limit: int = Query(25, ge=1, le=100),
              user: User = Depends(current_user), db: Session = Depends(session)):
        return feed(db, user, before, limit, inbox=True)

    @router.get("/activity/{activity_id}/task", response_model=TaskView, response_model_exclude_none=True)
    def task(activity_id: ActivityId, user: User = Depends(current_user), db: Session = Depends(session)):
        received = select(Notification.activity_id).where(Notification.recipient_id == user.id)
        sequence = select(Activity.task_sequence).where(
            Activity.id == activity_id, Activity.tenant_key == user.tenant_key,
            or_(Activity.actor_id == user.id, Activity.id.in_(received)),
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

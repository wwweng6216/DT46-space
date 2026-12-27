from datetime import date, datetime, timedelta, timezone
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, StrictBool
from sqlalchemy import ForeignKey, case, delete, func, or_, select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Mapped, Session, aliased, mapped_column

from app.core.database import Base
from app.modules.collaboration import OwnerId
from app.modules.tasks import Assignment, Task, TaskArchive, TaskEntry, TaskProgress, TaskFilter, is_executor, scope_condition, task_snapshot, task_views
from app.modules.users.models import User
from app.modules.task_files import TaskFile, active_file


class DailyPin(Base):
    __tablename__ = "daily_pins"
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    task_sequence: Mapped[int] = mapped_column(ForeignKey("tasks.sequence", ondelete="CASCADE"), primary_key=True)
    day: Mapped[date]


class PinChange(BaseModel):
    pinned: StrictBool


def beijing_day():
    return datetime.now(timezone(timedelta(hours=8))).date()


def follow_up_filters(db, user):
    review = TaskProgress.stage == "review"
    sent = (Task.owner_id == user.id) & (Assignment.assignee_id != user.id)
    actionable = scope_condition(db, user, "review")
    return {
        "waiting": review & (Assignment.assignee_id == user.id),
        "following": sent & ~func.coalesce(actionable, False),
    }


def involved_tasks(db, user, *columns, scope="related", archived=False):
    from app.modules.task_migration import migrated_children

    return (
        select(*columns).select_from(Task)
        .join(User, User.id == Task.owner_id)
        .outerjoin(TaskArchive, TaskArchive.task_sequence == Task.sequence)
        .where(TaskArchive.id.is_not(None) if archived else TaskArchive.id.is_(None))
        .outerjoin(Assignment, Assignment.task_sequence == Task.sequence)
        .outerjoin(TaskProgress, TaskProgress.task_sequence == Task.sequence)
        .where(User.tenant_key == user.tenant_key, Task.sequence.not_in(migrated_children()), scope_condition(db, user, scope))
    )


def current_return(user):
    # 评论不改变流程状态。只有当前负责人的最后一次流程记录是退回时才需返工。
    last_action = (
        select(TaskEntry.id).where(TaskEntry.task_sequence == Task.sequence, TaskEntry.kind != "comment")
        .order_by(TaskEntry.created_at.desc(), TaskEntry.id.desc()).limit(1).correlate(Task).scalar_subquery()
    )
    return (~Task.done & (TaskProgress.stage == "doing") & (Assignment.assignee_id == user.id)
            & (TaskEntry.id == last_action) & (TaskEntry.assignee_id == user.id) & (TaskEntry.kind == "return"))


def return_reason():
    attachment = (select(TaskFile.filename).where(active_file(), TaskFile.entry_id == TaskEntry.id)
                  .order_by(TaskFile.position).limit(1).correlate(TaskEntry).scalar_subquery())
    reason = func.coalesce(func.nullif(TaskEntry.text, ""), TaskEntry.filename, attachment, "请查看退回记录")
    return case((TaskEntry.id.is_not(None), reason)).label("return_reason")


def daily_rows(db, user, today, limit):
    pinned = DailyPin.day.is_not(None)
    returned = TaskEntry.id.is_not(None)
    rank = case((pinned, 0), (returned, 1), (Task.due < today, 2), (Task.due == today, 3),
                (TaskProgress.stage == "doing", 4), else_=5)
    priority = case((Task.priority == "高", 0), (Task.priority == "中", 1), else_=2)
    query = (
        # 在置顶排序和分页之前统计返工数，同一项即使置顶也只计一次。
        involved_tasks(db, user, Task.sequence, pinned.label("pinned"), rank.label("rank"),
                       return_reason(), func.count(TaskEntry.id).over().label("returned"))
        .outerjoin(DailyPin, (DailyPin.task_sequence == Task.sequence) & (DailyPin.user_id == user.id)
                   & (DailyPin.day == today))
        .outerjoin(TaskEntry, current_return(user))
        .where(~Task.done, or_(Assignment.assignee_id == user.id, scope_condition(db, user, "executing")),
               TaskProgress.stage.is_distinct_from("review"))
        .order_by(rank, Task.due, priority, Task.sequence)
        .limit(limit + 1)
    )
    rows = db.execute(query).all()
    if rows and rows[0].rank == 5:
        return rows[:1], True, False
    active = [row for row in rows if row.rank < 5]
    return active[:limit], False, len(active) > limit


def review_summary(db, user, *, show_items):
    if not show_items:
        return db.scalar(involved_tasks(db, user, func.count(), scope="review")), []
    # 只预览最早到期的五项，详情与附件仍按需加载。
    assignee = aliased(User)
    reviews = (
        involved_tasks(db, user, Task.owner_id, Task.id, Task.title, Task.group, Task.due,
                       assignee.name.label("assignee_name"), func.count().over().label("total"), scope="review")
        .outerjoin(assignee, assignee.id == Assignment.assignee_id)
        .order_by(Task.due, Task.sequence).limit(5)
    )
    rows = db.execute(reviews).mappings().all()
    items = [dict(owner_id=row.owner_id, id=row.id, title=row.title, group=row.group, due=row.due,
                  assignee_name=row.assignee_name) for row in rows]
    return (rows[0].total if rows else 0), items


def daily_router(session, current_user):
    router = APIRouter(prefix="/api/tasks")

    # 我的任务列表包含派出的任务。首页将这些任务单独计入跟进和验收。
    @router.get("/today")
    def today_view(limit: int = Query(default=8, ge=1, le=100), user: User = Depends(current_user),
                   db: Session = Depends(session)):
        today = beijing_day()
        db.connection().exec_driver_sql("BEGIN")
        pending = ~Task.done
        measures = {
            "todo": pending,
            "done": Task.done,
            "today": pending & (Task.due == today),
            "overdue": pending & (Task.due < today),
        }
        measures.update({key: pending & condition for key, condition in follow_up_filters(db, user).items()})
        stats = dict.fromkeys(measures, 0)
        groups = []
        totals = involved_tasks(db, user, Task.group, *(func.count().filter(test).label(key) for key, test in measures.items()))
        for values in db.execute(totals.group_by(Task.group)).mappings():
            groups.append(dict(name=values["group"], total=values["todo"] + values["done"], done=values["done"]))
            for key in stats:
                stats[key] += values[key]
        rows, recommended, more = daily_rows(db, user, today, limit)
        review, review_items = review_summary(db, user, show_items=not rows or recommended)
        items = []
        if rows:
            tasks = dict(task_views(db, user, sequences=[r.sequence for r in rows]))
            for row in rows:
                view = tasks[row.sequence]
                items.append(dict(**view.model_dump(exclude_none=True), pinned=row.pinned,
                                  return_reason=row.return_reason))
        return dict(date=today, groups=groups, items=items, recommended=recommended, more=more,
                    returned=rows[0].returned if rows else 0, review_items=review_items,
                    waiting=stats.pop("waiting"), review=review, following=stats.pop("following"),
                    stats=stats)

    @router.put("/{owner_id}/{task_id}/pin", status_code=204)
    def pin(owner_id: OwnerId, task_id: UUID, body: PinChange,
            user: User = Depends(current_user), db: Session = Depends(session)):
        task = task_snapshot(db, Task.owner_id == owner_id, Task.id == task_id)
        if not task or db.get(User, owner_id).tenant_key != user.tenant_key or (
            task.assignee_id != user.id and not is_executor(db, user, task.sequence)
        ):
            raise HTTPException(404, "任务不存在或已改派")
        progress = db.get(TaskProgress, task.sequence)
        if body.pinned and (task.done or (progress and progress.stage == "review")):
            raise HTTPException(409, "任务已提交或完成，请刷新")
        key = dict(user_id=user.id, task_sequence=task.sequence)
        if body.pinned:
            today = beijing_day()
            db.execute(insert(DailyPin).values(**key, day=today).on_conflict_do_update(
                index_elements=[DailyPin.user_id, DailyPin.task_sequence], set_={"day": today}))
        else:
            db.execute(delete(DailyPin).filter_by(**key))
        db.commit()

    @router.get("/page")
    def page(scope: TaskFilter = "related",
             status: Literal["all", "todo", "done", "archived", "today", "overdue", "review", "following", "waiting", "returned"] = "todo",
             group: list[str] = Query(default=[]), q: str = Query(default="", max_length=200),
             before: int | None = Query(default=None, gt=0, le=2**63 - 1), limit: int = Query(default=30, ge=1, le=100),
             user: User = Depends(current_user), db: Session = Depends(session)):
        today = beijing_day()
        db.connection().exec_driver_sql("BEGIN")
        if status == "review":
            scope = "review"
        archived = status == "archived"
        cursor = TaskArchive.id if archived else Task.sequence
        query = involved_tasks(db, user, Task.sequence, cursor.label("cursor"), scope=scope, archived=archived)
        if status not in ("all", "archived"):
            query = query.where(Task.done == (status == "done"))
        if status == "today":
            query = query.where(Task.due == today)
        elif status == "overdue":
            query = query.where(Task.due < today)
        elif status in ("waiting", "following"):
            query = query.where(follow_up_filters(db, user)[status])
        include_returns = status in ("returned", "todo", "today", "overdue", "all")
        if include_returns:
            query = query.join(TaskEntry, current_return(user), isouter=status != "returned").add_columns(return_reason())
        if group:
            query = query.where(Task.group.in_(group))
        if q.strip():
            query = query.where(Task.title.contains(q.strip(), autoescape=True))
        if before is not None:
            query = query.where(cursor < before)
        rows = db.execute(query.order_by(cursor.desc()).limit(limit + 1)).all()
        ids = [row.sequence for row in rows[:limit]]
        items = []
        if ids:
            pinned = set(db.scalars(select(DailyPin.task_sequence).where(
                DailyPin.user_id == user.id, DailyPin.day == today, DailyPin.task_sequence.in_(ids))))
            views = dict(task_views(db, user, sequences=ids))
            for row in rows[:limit]:
                item = dict(**views[row.sequence].model_dump(exclude_none=True), pinned=row.sequence in pinned)
                if include_returns and row.return_reason:
                    item["return_reason"] = row.return_reason
                items.append(item)
        groups = [] if before else db.scalars(involved_tasks(db, user, Task.group, scope=scope, archived=archived).distinct()).all()
        return {"items": items, "groups": groups, "next": rows[limit - 1].cursor if len(rows) > limit else None}

    return router

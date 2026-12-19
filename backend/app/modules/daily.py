from datetime import date, datetime, timedelta, timezone
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, StrictBool
from sqlalchemy import ForeignKey, case, delete, func, or_, select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.core.database import Base
from app.modules.collaboration import OwnerId
from app.modules.tasks import Assignment, Task, TaskEntry, TaskProgress, managed_sequences, task_snapshot, task_views
from app.modules.users.access import grants
from app.modules.users.models import User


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
    from app.modules.requests import RequestPart

    review = TaskProgress.stage == "review"
    sent = (Task.owner_id == user.id) & Assignment.assignee_id.is_not(None)
    actionable = sent & review
    if user.role != "captain" and not (user.role == "leader" and grants(user).cross_assign):
        # 派发授权本身不包含验收。跨组需求由原发起人统一验收。
        actionable &= or_(
            Task.sequence.in_(managed_sequences(db, user)),
            Task.sequence.in_(select(RequestPart.task_sequence).where(RequestPart.task_sequence.is_not(None))),
        )
    return {
        "review": actionable,
        "waiting": review & (Assignment.assignee_id == user.id),
        "following": sent & ~func.coalesce(actionable, False),
    }


def involved_tasks(user, *columns):
    # 分别利用 owner_id 和 assignee_id 索引，避免每次刷新遍历全队历史。
    sequences = select(Task.sequence).where(Task.owner_id == user.id).union_all(
        select(Assignment.task_sequence).where(Assignment.assignee_id == user.id))
    return (
        select(*columns).select_from(Task)
        .join(User, User.id == Task.owner_id)
        .outerjoin(Assignment, Assignment.task_sequence == Task.sequence)
        .outerjoin(TaskProgress, TaskProgress.task_sequence == Task.sequence)
        .where(User.tenant_key == user.tenant_key, Task.sequence.in_(sequences))
    )


def daily_rows(db, user, today, limit):
    # 评论不改变退回状态。只取当前负责人本次进行中的最近一次流程记录。
    last_action = (
        select(TaskEntry.id).where(TaskEntry.task_sequence == Task.sequence,
                                   TaskEntry.assignee_id == user.id, TaskEntry.kind != "comment")
        .order_by(TaskEntry.created_at.desc(), TaskEntry.id.desc()).limit(1).correlate(Task).scalar_subquery()
    )
    pinned = DailyPin.day.is_not(None)
    returned = TaskEntry.kind == "return"
    rank = case((pinned, 0), (returned, 1), (Task.due < today, 2), (Task.due == today, 3),
                (TaskProgress.stage == "doing", 4), else_=5)
    priority = case((Task.priority == "高", 0), (Task.priority == "中", 1), else_=2)
    query = (
        involved_tasks(user, Task.sequence, pinned.label("pinned"), rank.label("rank"),
                       TaskEntry.text, TaskEntry.filename)
        .outerjoin(DailyPin, (DailyPin.task_sequence == Task.sequence) & (DailyPin.user_id == user.id)
                   & (DailyPin.day == today))
        .outerjoin(TaskEntry, (TaskProgress.stage == "doing") & (TaskEntry.id == last_action) & returned)
        .where(~Task.done, or_(Assignment.assignee_id.is_(None), Assignment.assignee_id == user.id),
               TaskProgress.stage.is_distinct_from("review"))
        .order_by(rank, Task.due, priority, Task.sequence)
        .limit(limit + 1)
    )
    rows = db.execute(query).all()
    if rows and rows[0].rank == 5:
        return rows[:1], True, False
    active = [row for row in rows if row.rank < 5]
    return active[:limit], False, len(active) > limit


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
        totals = involved_tasks(user, Task.group, *(func.count().filter(test).label(key) for key, test in measures.items()))
        for values in db.execute(totals.group_by(Task.group)).mappings():
            groups.append(dict(name=values["group"], total=values["todo"] + values["done"], done=values["done"]))
            for key in stats:
                stats[key] += values[key]
        rows, recommended, more = daily_rows(db, user, today, limit)
        items = []
        if rows:
            tasks = dict(task_views(db, user, sequences=[r.sequence for r in rows]))
            for row in rows:
                view = tasks[row.sequence]
                items.append(dict(**view.model_dump(exclude_none=True), pinned=row.pinned,
                                  return_reason=row.text or row.filename))
        return dict(date=today, groups=groups, items=items, recommended=recommended, more=more,
                    waiting=stats.pop("waiting"), review=stats.pop("review"), following=stats.pop("following"),
                    stats=stats)

    @router.put("/{owner_id}/{task_id}/pin", status_code=204)
    def pin(owner_id: OwnerId, task_id: UUID, body: PinChange,
            user: User = Depends(current_user), db: Session = Depends(session)):
        task = task_snapshot(db, Task.owner_id == owner_id, Task.id == task_id)
        if not task or (task.assignee_id or task.owner_id) != user.id or db.get(User, owner_id).tenant_key != user.tenant_key:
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
    def page(status: Literal["all", "todo", "done", "today", "overdue", "review", "following", "waiting"] = "todo",
             group: list[str] = Query(default=[]), q: str = Query(default="", max_length=200),
             before: int | None = Query(default=None, gt=0, le=2**63 - 1), limit: int = Query(default=30, ge=1, le=100),
             user: User = Depends(current_user), db: Session = Depends(session)):
        today = beijing_day()
        db.connection().exec_driver_sql("BEGIN")
        query = involved_tasks(user, Task.sequence)
        if status != "all":
            query = query.where(Task.done == (status == "done"))
        if status == "today":
            query = query.where(Task.due == today)
        elif status == "overdue":
            query = query.where(Task.due < today)
        elif status in ("waiting", "review", "following"):
            query = query.where(follow_up_filters(db, user)[status])
        if group:
            query = query.where(Task.group.in_(group))
        if q.strip():
            query = query.where(Task.title.contains(q.strip(), autoescape=True))
        if before is not None:
            query = query.where(Task.sequence < before)
        ids = db.scalars(query.order_by(Task.sequence.desc()).limit(limit + 1)).all()
        items = []
        if ids:
            pinned = set(db.scalars(select(DailyPin.task_sequence).where(
                DailyPin.user_id == user.id, DailyPin.day == today, DailyPin.task_sequence.in_(ids[:limit]))))
            views = task_views(db, user, sequences=ids[:limit])
            items = [dict(**view.model_dump(exclude_none=True), pinned=seq in pinned)
                     for seq, view in views]
        groups = [] if before else db.scalars(involved_tasks(user, Task.group).distinct()).all()
        return {"items": items, "groups": groups, "next": ids[limit - 1] if len(ids) > limit else None}

    return router

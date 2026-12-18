from datetime import date
from time import time
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy import ForeignKey, UniqueConstraint, delete, or_, select, update
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Mapped, Session, aliased, mapped_column

from app.core.database import Base
from app.modules.users.models import Department, DirectoryMember, User, group_names


class Task(Base):
    __tablename__ = "tasks"
    __table_args__ = (UniqueConstraint("owner_id", "id"),)

    sequence: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    id: Mapped[UUID]
    title: Mapped[str]
    group: Mapped[str]
    priority: Mapped[str]
    due: Mapped[date]
    done: Mapped[bool]
    version: Mapped[int] = mapped_column(default=1)


class TaskEntry(Base):
    __tablename__ = "task_entries"
    id: Mapped[UUID] = mapped_column(primary_key=True)
    task_sequence: Mapped[int] = mapped_column(ForeignKey("tasks.sequence", ondelete="CASCADE"), index=True)
    author_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    assignee_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    kind: Mapped[str]
    text: Mapped[str]
    created_at: Mapped[float] = mapped_column(default=time)
    filename: Mapped[str | None]
    # 文件与提交记录一起提交、删除和备份。查询时间线时只读取元数据。
    content: Mapped[bytes | None] = mapped_column(deferred=True)


class Assignment(Base):
    __tablename__ = "task_assignments"
    task_sequence: Mapped[int] = mapped_column(ForeignKey("tasks.sequence", ondelete="CASCADE"), primary_key=True)
    assignee_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)


class TaskProgress(Base):
    __tablename__ = "task_progress"
    task_sequence: Mapped[int] = mapped_column(ForeignKey("tasks.sequence", ondelete="CASCADE"), primary_key=True)
    # 旧任务没有进度行，完成状态始终以 tasks.done 为准。
    stage: Mapped[str] = mapped_column(default="todo")
    shared_department: Mapped[str | None]


class TaskNotice(Base):
    __tablename__ = "task_notices"
    # 分配事件允许多次发生，截止提醒按任务、负责人和日期去重。
    __table_args__ = (UniqueConstraint("task_sequence", "assignee_id", "reminder_date"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    task_sequence: Mapped[int] = mapped_column(ForeignKey("tasks.sequence", ondelete="CASCADE"))
    assignee_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    reminder_date: Mapped[date | None]
    created_at: Mapped[float] = mapped_column(default=time)
    next_attempt: Mapped[float | None] = mapped_column(default=time, index=True)


class TaskFields(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    title: str = Field(min_length=1, max_length=80)
    group: str = Field(min_length=1)
    priority: Literal["高", "中", "低"]
    due: date
    done: StrictBool
    assignee_id: int | None = Field(default=None, gt=0)
    shared: StrictBool | None = None


class NewTask(TaskFields):
    id: UUID = Field(default_factory=uuid4)
    done: StrictBool = False


class TaskEdit(TaskFields):
    version: int = Field(ge=1)


class TaskView(TaskEdit):
    id: UUID
    assignee_name: str | None = None
    assigned_by: str | None = None
    sender_id: int | None = None
    stage: Literal["todo", "doing", "review", "done"] | None = None


class StatusChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sender_id: int = Field(gt=0)
    done: StrictBool
    version: int = Field(ge=1)


def visible_tasks(db, user, sequence=None):
    sender = aliased(User)
    assignee = aliased(User)
    query = (
        select(Task, sender.name, assignee.id, assignee.name, TaskProgress)
        .join(sender, sender.id == Task.owner_id)
        .outerjoin(Assignment, Assignment.task_sequence == Task.sequence)
        .outerjoin(assignee, assignee.id == Assignment.assignee_id)
        .outerjoin(TaskProgress, TaskProgress.task_sequence == Task.sequence)
        .where(sender.tenant_key == user.tenant_key, or_(Task.owner_id == user.id, assignee.id == user.id))
        .order_by(Task.sequence.desc())
    )
    if sequence is not None:
        query = query.where(Task.sequence == sequence)
    result = []
    for task, sender_name, target_id, target_name, progress in db.execute(query):
        view = TaskView.model_validate(task, from_attributes=True)
        if target_id is not None or progress:
            view.stage = task_stage(task, progress)
            if progress and progress.shared_department:
                view.shared = True
        if task.owner_id == user.id:
            view.assignee_id = target_id
            view.assignee_name = target_name
        else:
            view.sender_id = task.owner_id
            view.assigned_by = sender_name
        result.append(view)
    return result


def task_stage(task, progress):
    if task.done:
        return "done"
    return progress.stage if progress else "todo"


def update_progress(db, sequence, user, body, before=None):
    target = db.scalar(select(Assignment.assignee_id).filter_by(task_sequence=sequence))
    progress = db.get(TaskProgress, sequence)
    reassigned = before and before.assignee_id != target
    if target is not None and body.done and (not before or not before.done or reassigned):
        raise HTTPException(409, "分配任务需由负责人提交成果后验收。")
    if progress and (reassigned or (before and before.done != body.done)):
        progress.stage = "todo"
    if progress and (target is None or body.shared is False or (before and before.group != body.group)):
        progress.shared_department = None
    if not body.shared:
        return
    if user.role != "captain" or target is None:
        raise HTTPException(403, "仅队长可公开已分配任务。")
    if progress and progress.shared_department:
        return
    departments = db.scalars(select(Department.open_department_id).where(
        Department.tenant_key == user.tenant_key, Department.name == body.group
    )).all()
    if len(departments) != 1:
        raise HTTPException(422, "请先选择名称唯一的飞书部门。")
    if not progress:
        progress = TaskProgress(task_sequence=sequence)
        db.add(progress)
    progress.shared_department = departments[0]


def check_group(db, user, group):
    available = group_names(db, user.tenant_key) or ["视觉组", "机械组", "电控组", "运营组", "算法组", "队长团"]
    if group not in available:
        raise HTTPException(422, "小组已变更，请刷新后重新选择。")


def check_assignee(db, user, target):
    if target is None:
        return
    if user.role != "captain":
        raise HTTPException(403, "仅队长可分配任务")
    if target == user.id:
        raise HTTPException(422, "本人任务请选择个人任务。")
    eligible = select(User.id).join(DirectoryMember).where(
        User.id == target, User.active, User.tenant_key == user.tenant_key
    )
    if db.scalar(eligible) is None:
        raise HTTPException(404, "成员不可用，请重新同步飞书成员")


def cancel_notices(db, sequence):
    db.execute(update(TaskNotice).where(
        TaskNotice.task_sequence == sequence, TaskNotice.next_attempt.is_not(None)
    ).values(next_attempt=None))


def save_assignment(db, sequence, user, body, notifications_enabled):
    target = body.assignee_id
    previous = db.scalar(select(Assignment.assignee_id).filter_by(task_sequence=sequence))
    if previous == target:
        return
    if previous is not None:
        cancel_notices(db, sequence)
    if target is None:
        db.execute(delete(Assignment).where(Assignment.task_sequence == sequence))
    else:
        db.execute(insert(Assignment).values(task_sequence=sequence, assignee_id=target)
                   .on_conflict_do_update(index_elements=[Assignment.task_sequence], set_={"assignee_id": target}))
        if notifications_enabled and not body.done and target != user.id:
            db.add(TaskNotice(task_sequence=sequence, assignee_id=target))


def task_snapshot(db, *conditions):
    return db.execute(
        select(Task.sequence, Task.owner_id, Task.title, Task.group, Task.priority, Task.due,
               Task.done, Assignment.assignee_id)
        .outerjoin(Assignment, Assignment.task_sequence == Task.sequence)
        .where(*conditions)
    ).one_or_none()


def task_router(session, current_user, notifications_enabled, record_changes):
    router = APIRouter(prefix="/api/tasks")
    conflict = "任务已在其他页面修改，请刷新任务列表后重试。"

    def finish(db, user, sequence, before=None):
        view, = visible_tasks(db, user, sequence)
        if view.done:
            cancel_notices(db, sequence)
        record_changes(db, user, before, task_snapshot(db, Task.sequence == sequence))
        db.commit()
        return view

    @router.get("", response_model=list[TaskView], response_model_exclude_none=True)
    def list_tasks(user: User = Depends(current_user), db: Session = Depends(session)):
        return visible_tasks(db, user)

    @router.post("", response_model=TaskView, status_code=201, response_model_exclude_none=True)
    def create_task(body: NewTask, user: User = Depends(current_user), db: Session = Depends(session)):
        # 客户端重试使用同一个 ID，避免网络超时后重复创建。
        fields = body.model_dump(exclude={"assignee_id", "shared"})
        statement = insert(Task).values(owner_id=user.id, **fields).on_conflict_do_nothing()
        sequence = db.scalar(statement.returning(Task.sequence))
        check_assignee(db, user, body.assignee_id)
        if sequence is None:
            sequence = db.scalar(select(Task.sequence).filter_by(owner_id=user.id, id=body.id))
            existing, = visible_tasks(db, user, sequence)
            expected = body.model_dump()
            expected["shared"] = body.shared or None
            if existing.model_dump(include=NewTask.model_fields.keys()) != expected:
                raise HTTPException(409, conflict)
            return existing
        check_group(db, user, body.group)
        if body.assignee_id is not None:
            save_assignment(db, sequence, user, body, notifications_enabled)
        update_progress(db, sequence, user, body)
        return finish(db, user, sequence)

    def apply_change(db: Session, statement, owner_id: int, task_id: UUID, version: int):
        # 在同一条写语句中校验归属与版本，避免并发覆盖。
        owned = (Task.owner_id == owner_id, Task.id == task_id)
        before = task_snapshot(db, *owned, Task.version == version)
        result = db.scalar(statement.where(*owned, Task.version == version).returning(Task.sequence))
        if result is None:
            if db.scalar(select(Task.id).where(*owned)) is None:
                raise HTTPException(404, "任务不存在或已删除")
            raise HTTPException(409, conflict)
        if before is None or before.sequence != result:
            raise HTTPException(409, conflict)
        return before

    @router.put("/{task_id}", response_model=TaskView, response_model_exclude_none=True)
    def update_task(
        task_id: UUID, body: TaskEdit, user: User = Depends(current_user), db: Session = Depends(session)
    ):
        fields = body.model_dump(exclude={"version", "assignee_id", "shared"})
        statement = update(Task).values(**fields, version=Task.version + 1)
        before = apply_change(db, statement, user.id, task_id, body.version)
        if body.group != before.group:
            check_group(db, user, body.group)
        if "assignee_id" in body.model_fields_set:
            check_assignee(db, user, body.assignee_id)
            save_assignment(db, before.sequence, user, body, notifications_enabled)
        update_progress(db, before.sequence, user, body, before)
        return finish(db, user, before.sequence, before)

    @router.patch("/{task_id}/status", response_model=TaskView, response_model_exclude_none=True)
    def set_status(
        task_id: UUID, body: StatusChange, user: User = Depends(current_user), db: Session = Depends(session)
    ):
        # 旧客户端的完成按钮不能跳过验收。
        if not task_snapshot(db, Task.owner_id == body.sender_id, Task.id == task_id,
                             Assignment.assignee_id == user.id):
            raise HTTPException(404, "任务不存在或已撤回")
        raise HTTPException(409, "任务流程已升级，请刷新页面后在任务详情中提交成果。")

    @router.delete("/{task_id}", status_code=204)
    def delete_task(
        task_id: UUID, version: int = Query(ge=1),
        user: User = Depends(current_user), db: Session = Depends(session),
    ):
        # 在外键清空任务引用前归档整条时间线，同一事务内锁定并核对版本。
        before = apply_change(db, update(Task).values(version=Task.version), user.id, task_id, version)
        record_changes(db, user, before, None)
        db.execute(delete(Task).where(Task.sequence == before.sequence))
        db.commit()

    return router

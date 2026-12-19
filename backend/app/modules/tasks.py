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
from app.modules.users.access import audit, department_map, grants, group_leaders, member_in_group, scope_ids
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


class TaskScope(Base):
    __tablename__ = "task_scopes"

    task_sequence: Mapped[int] = mapped_column(ForeignKey("tasks.sequence", ondelete="CASCADE"), primary_key=True)
    group_id: Mapped[str]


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
    request_id: UUID | None = None
    can_manage: bool | None = None
    project_dispatched: bool | None = None
    schedule_only: bool | None = None
    sender_id: int | None = None
    stage: Literal["todo", "doing", "review", "done"] | None = None


class StatusChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sender_id: int = Field(gt=0)
    done: StrictBool
    version: int = Field(ge=1)


def migrate_task_scopes(connection):
    # 老任务只有部门名。无法唯一匹配的历史记录仅由管理员管理。
    groups = {}
    for tenant, name, open_id in connection.execute(select(
        Department.tenant_key, Department.name, Department.open_department_id,
    )):
        dept = Department(open_department_id=open_id)
        groups.setdefault((tenant, name), []).append(dept.public_id)
    tasks = (select(Task.sequence, User.tenant_key, Task.group)
             .join(User, User.id == Task.owner_id).join(Assignment, Assignment.task_sequence == Task.sequence))
    for sequence, tenant, name in connection.execute(tasks):
        ids = groups.get((tenant, name), [])
        if len(ids) == 1:
            connection.execute(insert(TaskScope).values(task_sequence=sequence, group_id=ids[0]))


def managed_sequences(db, user, *, project_access=True):
    from app.modules.requests import RequestPart
    from app.modules.research import ProjectMember, ProjectTask, ProjectTrash

    assigned = select(Assignment.task_sequence)
    if user.role == "captain":
        return assigned
    groups = scope_ids(db, user)
    conditions = [
        Assignment.task_sequence.in_(select(TaskScope.task_sequence).where(TaskScope.group_id.in_(groups))),
        Assignment.task_sequence.in_(select(RequestPart.task_sequence).where(RequestPart.target_id.in_(groups))),
    ]
    if project_access:
        # 关联旧任务只补充项目索引，不能扩大原任务的权限。
        managed = select(ProjectMember.project_id).where(
            ProjectMember.project_id.not_in(select(ProjectTrash.project_id)),
            ProjectMember.user_id == user.id, ProjectMember.access == "manage",
            ProjectMember.user_id.in_(select(DirectoryMember.user_id)),
        )
        conditions.append(Assignment.task_sequence.in_(select(ProjectTask.task_sequence).where(
            ProjectTask.dispatched, ProjectTask.project_id.in_(managed),
        )))
    return assigned.where(or_(*conditions))


def linked_request(db, sequence):
    from app.modules.requests import RequestPart

    return db.scalar(select(RequestPart.request_id).filter_by(task_sequence=sequence))


def can_manage(db, user, task, *, project_access=True):
    if task.assignee_id is None:
        return task.owner_id == user.id
    if task.assignee_id == user.id:
        return False
    if user.role == "captain":
        return True
    if task.owner_id == user.id and linked_request(db, task.sequence):
        return True
    if user.role == "leader" and task.owner_id == user.id and grants(user).cross_assign:
        return True
    allowed = managed_sequences(db, user, project_access=project_access)
    return db.scalar(allowed.where(Assignment.task_sequence == task.sequence)) is not None


def visible_tasks(db, user, sequence=None):
    return [view for _, view in task_views(db, user, sequence)]


def task_views(db, user, sequence=None, *, sequences=None, include_managed=False):
    from app.modules.requests import RequestPart
    from app.modules.research import ProjectTask

    sender = aliased(User)
    assignee = aliased(User)
    groups = scope_ids(db, user)
    query = (
        select(Task, sender.name, assignee.id, assignee.name, TaskProgress, RequestPart.request_id,
               ProjectTask.dispatched, TaskScope.group_id,
               Task.sequence.in_(managed_sequences(db, user)).label("managed"))
        .join(sender, sender.id == Task.owner_id)
        .outerjoin(Assignment, Assignment.task_sequence == Task.sequence)
        .outerjoin(assignee, assignee.id == Assignment.assignee_id)
        .outerjoin(TaskProgress, TaskProgress.task_sequence == Task.sequence)
        .outerjoin(RequestPart, RequestPart.task_sequence == Task.sequence)
        .outerjoin(ProjectTask, ProjectTask.task_sequence == Task.sequence)
        .outerjoin(TaskScope, TaskScope.task_sequence == Task.sequence)
        .where(sender.tenant_key == user.tenant_key)
        .order_by(Task.sequence.desc())
    )
    involved = or_(Task.owner_id == user.id, assignee.id == user.id)
    if sequence is not None or include_managed:
        involved = or_(involved, Task.sequence.in_(managed_sequences(db, user)))
    query = query.where(involved)
    if sequence is not None:
        query = query.where(Task.sequence == sequence)
    if sequences is not None:
        query = query.where(Task.sequence.in_(sequences))
    for task, sender_name, target_id, target_name, progress, request_id, dispatched, group_id, managed in db.execute(query):
        view = TaskView.model_validate(task, from_attributes=True)
        if dispatched:
            view.project_dispatched = True
        if target_id is not None or progress:
            view.stage = task_stage(task, progress)
            if progress and progress.shared_department:
                view.shared = True
        view.request_id = request_id
        if target_id and user.id != target_id:
            cross = task.owner_id == user.id and user.role == "leader" and grants(user).cross_assign
            view.can_manage = managed or bool(request_id) or cross
            if dispatched and managed and user.role != "captain" and group_id not in groups and not cross:
                view.schedule_only = True
            view.assignee_id = target_id
            view.assignee_name = target_name
        if task.owner_id != user.id:
            view.sender_id = task.owner_id
            view.assigned_by = sender_name
        yield task.sequence, view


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
    if user.role not in ("captain", "leader") or target is None:
        raise HTTPException(403, "只有管理员和组长可以公开已分配任务。")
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


def check_assignee(db, user, target, group, owner_id, *, project_id=None):
    from app.modules.research import ProjectMember

    if target is None:
        return None
    if project_id is None and user.role not in ("captain", "leader"):
        raise HTTPException(403, "仅管理员和组长可分配任务")
    if target in (user.id, owner_id):
        raise HTTPException(422, "不能把团队任务分配给自己或原发起人。")
    member = db.scalar(select(User).join(DirectoryMember).where(
        User.id == target, User.active, User.tenant_key == user.tenant_key
    ))
    if member is None:
        raise HTTPException(404, "成员不可用，请重新同步飞书成员")
    matches = [key for key, dept in department_map(db, user.tenant_key).items() if dept.name == group]
    if len(matches) != 1:
        raise HTTPException(422, "请先选择名称唯一的飞书部门。")
    group_id = matches[0]
    if project_id is not None and not db.get(ProjectMember, (project_id, target)):
        raise HTTPException(403, "只能给本项目成员派发任务。")
    if project_id is not None or user.role == "leader":
        if project_id is None and group_id not in scope_ids(db, user) and not grants(user).cross_assign:
            raise HTTPException(403, "超出管理范围，请发起跨组需求。")
        if not member_in_group(db, member, group_id):
            raise HTTPException(403, "负责人须属于所选小组或其下级小组。")
    return group_id


def set_scope(db, user, sequence, body, group_id, *, project_dispatch=False):
    from app.modules.inbox import notify_group

    if not group_id:
        db.execute(delete(TaskScope).where(TaskScope.task_sequence == sequence))
        return
    db.merge(TaskScope(task_sequence=sequence, group_id=group_id))
    if project_dispatch or user.role == "captain" or group_id not in scope_ids(db, user):
        leaders = group_leaders(db, user.tenant_key, group_id)
        recipients = [leader for leader in leaders if leader.id != body.assignee_id]
        notify_group(db, user, recipients, "直接派发了任务", body.title, body.group, sequence=sequence)
        if not project_dispatch and (recipients or user.role == "leader"):
            audit(db, user, "直接派发任务", f"{body.group} · {body.title}", db.get(User, body.assignee_id))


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


def dispatch_project_task(db, user, project_id, body: NewTask, notifications_enabled):
    from app.modules.inbox import record_task_changes

    group_id = check_assignee(db, user, body.assignee_id, body.group, user.id, project_id=project_id)
    fields = body.model_dump(exclude={"assignee_id", "shared"})
    statement = insert(Task).values(owner_id=user.id, **fields).on_conflict_do_nothing()
    sequence = db.scalar(statement.returning(Task.sequence))
    if sequence is None:
        raise HTTPException(409, "任务编号已使用，请刷新后核对。")
    save_assignment(db, sequence, user, body, notifications_enabled)
    set_scope(db, user, sequence, body, group_id, project_dispatch=True)
    record_task_changes(db, user, None, task_snapshot(db, Task.sequence == sequence))
    return sequence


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
        group_id = check_assignee(db, user, body.assignee_id, body.group, user.id)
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
            set_scope(db, user, sequence, body, group_id)
        update_progress(db, sequence, user, body)
        return finish(db, user, sequence)

    def apply_change(db: Session, user, statement, owner_id: int, task_id: UUID, version: int, edit=None):
        from app.modules.research import ProjectTask

        # 在同一条写语句中校验归属与版本，避免并发覆盖。
        owned = (Task.owner_id == owner_id, Task.id == task_id)
        before = task_snapshot(db, *owned)
        if not before or db.get(User, owner_id).tenant_key != user.tenant_key:
            raise HTTPException(404, "任务不存在或已删除")
        if not can_manage(db, user, before):
            raise HTTPException(404, "任务不存在或无权管理")
        if linked_request(db, before.sequence):
            raise HTTPException(409, "跨组子任务由需求统一管理。")
        project = db.get(ProjectTask, before.sequence)
        if project and project.dispatched:
            if edit and (edit.group != before.group or
                         ("assignee_id" in edit.model_fields_set and edit.assignee_id != before.assignee_id)):
                raise HTTPException(403, "项目任务须保留派发时的技术组和负责人。")
            if not can_manage(db, user, before, project_access=False) and (
                not edit or edit.title != before.title or edit.done != before.done or edit.shared is not None
            ):
                raise HTTPException(403, "项目管理授权仅允许调整优先级和期限。")
        result = db.scalar(statement.where(*owned, Task.version == version).returning(Task.sequence))
        if result != before.sequence:
            raise HTTPException(409, conflict)
        return before

    @router.get("/{owner_id}/{task_id}", response_model=TaskView, response_model_exclude_none=True)
    def get_task(owner_id: int, task_id: UUID, user: User = Depends(current_user), db: Session = Depends(session)):
        sequence = select(Task.sequence).filter_by(owner_id=owner_id, id=task_id).scalar_subquery()
        tasks = visible_tasks(db, user, sequence)
        if not tasks:
            raise HTTPException(404, "任务不存在或无权查看")
        return tasks[0]

    @router.put("/{owner_id}/{task_id}", response_model=TaskView, response_model_exclude_none=True)
    @router.put("/{task_id}", response_model=TaskView, response_model_exclude_none=True)
    def update_task(
        task_id: UUID, body: TaskEdit, owner_id: int | None = None, user: User = Depends(current_user), db: Session = Depends(session)
    ):
        fields = body.model_dump(exclude={"version", "assignee_id", "shared"})
        statement = update(Task).values(**fields, version=Task.version + 1)
        before = apply_change(db, user, statement, owner_id or user.id, task_id, body.version, body)
        if body.group != before.group:
            check_group(db, user, body.group)
        target = body.assignee_id if "assignee_id" in body.model_fields_set else before.assignee_id
        if before.owner_id != user.id and (target is None or body.group != before.group):
            raise HTTPException(403, "代管任务须保留所属小组和负责人。")
        if target != before.assignee_id or body.group != before.group:
            body.assignee_id = target
            group_id = check_assignee(db, user, target, body.group, before.owner_id)
            save_assignment(db, before.sequence, user, body, notifications_enabled)
            set_scope(db, user, before.sequence, body, group_id)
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

    @router.delete("/{owner_id}/{task_id}", status_code=204)
    @router.delete("/{task_id}", status_code=204)
    def delete_task(
        task_id: UUID, version: int = Query(ge=1), owner_id: int | None = None,
        user: User = Depends(current_user), db: Session = Depends(session),
    ):
        # 在外键清空任务引用前归档整条时间线，同一事务内锁定并核对版本。
        before = apply_change(db, user, update(Task).values(version=Task.version), owner_id or user.id, task_id, version)
        record_changes(db, user, before, None)
        db.execute(delete(Task).where(Task.sequence == before.sequence))
        db.commit()

    return router

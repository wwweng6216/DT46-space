from datetime import date
from time import time
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy import ForeignKey, UniqueConstraint, delete, or_, select, update
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Mapped, Session, aliased, mapped_column

from app.core.database import Base
from app.modules.task_files import FileView, TaskFile, active_file, attach_files, commit_files, source_disk_ids
from app.modules.users.access import department_map, group_leaders, member_in_group, scope_ids
from app.modules.users.models import Department, DepartmentMember, DirectoryMember, User, group_names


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


class TaskArchive(Base):
    __tablename__ = "task_archives"
    __table_args__ = {"sqlite_autoincrement": True}

    id: Mapped[int] = mapped_column(primary_key=True)
    task_sequence: Mapped[int] = mapped_column(ForeignKey("tasks.sequence", ondelete="CASCADE"), unique=True)
    archived_at: Mapped[float] = mapped_column(default=time)


class ArchiveChange(BaseModel):
    version: int = Field(ge=1)
    archived: StrictBool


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
    # 迁移生成的系统记录版本为 0，用户评论从 1 开始。
    revision: Mapped[int] = mapped_column(server_default="1")
    disk_id: Mapped[UUID | None]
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


class TaskInfo(Base):
    __tablename__ = "task_info"
    task_sequence: Mapped[int] = mapped_column(ForeignKey("tasks.sequence", ondelete="CASCADE"), primary_key=True)
    description: Mapped[str]


class Executor(Base):
    __tablename__ = "task_executors"
    task_sequence: Mapped[int] = mapped_column(ForeignKey("tasks.sequence", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True, index=True)


class Subtask(Base):
    __tablename__ = "subtasks"
    id: Mapped[UUID] = mapped_column(primary_key=True)
    task_sequence: Mapped[int] = mapped_column(ForeignKey("tasks.sequence", ondelete="CASCADE"), index=True)
    title: Mapped[str]
    assignee_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    done: Mapped[bool]
    position: Mapped[int]


TaskFilter = Literal["related", "responsible", "executing", "initiated", "review", "team"]
MemberId = Annotated[int, Field(gt=0, le=2**63 - 1)]


class SubtaskFields(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, from_attributes=True)
    id: UUID
    title: str = Field(min_length=1, max_length=200)
    assignee_id: MemberId
    done: StrictBool = False


class SubtaskChange(BaseModel):
    version: int = Field(ge=1)
    done: StrictBool


class TaskFields(BaseModel):
    description: str = Field(default="", max_length=100000)
    executor_ids: list[MemberId] = Field(default_factory=list, max_length=500)
    subtasks: list[SubtaskFields] = Field(default_factory=list, max_length=200)
    attachment_ids: list[UUID] = Field(default_factory=list, max_length=50)
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    title: str = Field(min_length=1, max_length=80)
    group: str = Field(min_length=1)
    priority: Literal["高", "中", "低"]
    due: date
    done: StrictBool
    assignee_id: MemberId | None = None
    shared: StrictBool | None = None


class NewTask(TaskFields):
    project_version: MemberId | None = None
    project_id: MemberId | None = None
    id: UUID = Field(default_factory=uuid4)
    done: StrictBool = False


class TaskEdit(TaskFields):
    version: int = Field(ge=1)


class TaskView(TaskEdit):
    id: UUID
    archived_at: float | None = None
    attachments: list[FileView] = Field(default_factory=list)
    can_review: bool = False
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


def review_condition(db, user):
    if user.role == "captain":
        return Task.sequence.is_not(None)
    allowed = Task.owner_id == user.id
    if user.role != "leader":
        return allowed
    groups = scope_ids(db, user)
    departments = [d.id for key, d in department_map(db, user.tenant_key).items() if key in groups]
    members = select(DepartmentMember.user_id).where(DepartmentMember.department_id.in_(departments))
    return or_(allowed, Task.owner_id.in_(members),
               Task.sequence.in_(select(TaskScope.task_sequence).where(TaskScope.group_id.in_(groups))),
               Task.sequence.in_(select(Assignment.task_sequence).where(Assignment.assignee_id.in_(members)).correlate(None)),
               Task.sequence.in_(select(Executor.task_sequence).where(Executor.user_id.in_(members))))


def can_review(db, user, task):
    return db.scalar(select(Task.sequence).where(Task.sequence == task.sequence, review_condition(db, user),
                                                Task.owner_id.in_(select(User.id).where(
                                                    User.tenant_key == user.tenant_key)))) is not None


def can_manage(db, user, task, *, project_access=True):
    if task.assignee_id == user.id or can_review(db, user, task):
        return True
    return project_access and db.scalar(managed_sequences(db, user).where(
        Assignment.task_sequence == task.sequence)) is not None


def schedule_only(dispatched, managed, reviewer, assignee_id, user_id):
    return bool(dispatched and managed and not reviewer and assignee_id != user_id)


def is_executor(db, user, sequence):
    return db.get(Executor, (sequence, user.id)) is not None


def all_complete(db, sequence):
    return db.scalar(select(Subtask.id).filter_by(task_sequence=sequence, done=False).limit(1)) is None


def scope_condition(db, user, scope):
    executing = Task.sequence.in_(select(Executor.task_sequence).filter_by(user_id=user.id))
    responsible = Assignment.assignee_id == user.id
    initiated = Task.owner_id == user.id
    if scope == "review":
        return ~Task.done & (TaskProgress.stage == "review") & review_condition(db, user)
    if scope == "team":
        return Task.sequence.is_not(None)
    if scope == "responsible":
        return responsible
    if scope == "executing":
        return executing
    if scope == "initiated":
        return initiated
    return or_(responsible, executing, initiated)


def visible_tasks(db, user, sequence=None):
    return [view for _, view in task_views(db, user, sequence)]


def task_views(db, user, sequence=None, *, sequences=None, include_managed=False, linkable=False):
    from app.modules.requests import RequestPart
    from app.modules.research import ProjectTask
    from app.modules.task_migration import migrated_children

    sender = aliased(User)
    assignee = aliased(User)
    query = (
        select(Task, TaskArchive.archived_at, sender.name, assignee.id, assignee.name, TaskProgress, RequestPart.request_id,
               ProjectTask.dispatched, TaskInfo.description, review_condition(db, user),
               Task.sequence.in_(managed_sequences(db, user)))
        .join(sender, sender.id == Task.owner_id)
        .outerjoin(TaskArchive, TaskArchive.task_sequence == Task.sequence)
        .outerjoin(Assignment, Assignment.task_sequence == Task.sequence)
        .outerjoin(assignee, assignee.id == Assignment.assignee_id)
        .outerjoin(TaskProgress, TaskProgress.task_sequence == Task.sequence)
        .outerjoin(RequestPart, RequestPart.task_sequence == Task.sequence)
        .outerjoin(ProjectTask, ProjectTask.task_sequence == Task.sequence)
        .outerjoin(TaskInfo, TaskInfo.task_sequence == Task.sequence)
        .where(sender.tenant_key == user.tenant_key, Task.sequence.not_in(migrated_children()))
        .order_by(Task.sequence.desc())
    )
    if sequence is not None:
        query = query.where(Task.sequence == sequence)
    elif sequences is not None:
        query = query.where(Task.sequence.in_(sequences))
    elif linkable:
        from app.modules.research import linked_sequence

        query = query.where(TaskArchive.id.is_(None), Task.sequence.not_in(select(linked_sequence())),
                            or_(Assignment.assignee_id == user.id, review_condition(db, user)))
    elif not include_managed:
        query = query.where(TaskArchive.id.is_(None), scope_condition(db, user, "related"))
    views = {}
    for task, archived_at, sender_name, target_id, target_name, progress, request_id, dispatched, description, reviewer, managed in db.execute(query):
        view = TaskView.model_validate(task, from_attributes=True)
        view.archived_at = archived_at
        view.description = description or ""
        view.can_review = reviewer
        view.can_manage = reviewer or target_id == user.id or managed
        view.project_dispatched = dispatched or None
        view.schedule_only = schedule_only(dispatched, managed, reviewer, target_id, user.id) or None
        view.stage = task_stage(task, progress)
        view.request_id = request_id
        view.assignee_id = target_id or task.owner_id
        view.assignee_name = target_name or sender_name
        if task.owner_id != user.id:
            view.sender_id = task.owner_id
            view.assigned_by = sender_name
        views[task.sequence] = view
    if not views:
        return
    for seq, uid in db.execute(select(Executor.task_sequence, Executor.user_id)
                               .where(Executor.task_sequence.in_(views)).order_by(Executor.user_id)):
        views[seq].executor_ids.append(uid)
    for sub in db.scalars(select(Subtask).where(Subtask.task_sequence.in_(views)).order_by(Subtask.position)):
        views[sub.task_sequence].subtasks.append(SubtaskFields.model_validate(sub))
    files = select(TaskFile.task_sequence, TaskFile.id, TaskFile.filename).where(
        active_file(), TaskFile.task_sequence.in_(views), TaskFile.entry_id.is_(None)).order_by(TaskFile.position)
    for seq, file_id, name in db.execute(files):
        views[seq].attachments.append(FileView(id=file_id, filename=name))
        views[seq].attachment_ids.append(file_id)
    yield from views.items()


def task_stage(task, progress):
    if task.done:
        return "done"
    return progress.stage if progress else "todo"


def save_details(db, user, sequence, body, previous=None):
    fields = body.model_fields_set
    if previous:
        for name in ("executor_ids", "subtasks", "attachment_ids", "description"):
            if name not in fields:
                setattr(body, name, getattr(previous, name))
    members = set(body.executor_ids)
    if len(members) != len(body.executor_ids):
        raise HTTPException(422, "执行人不能重复。")
    participants = members | {body.assignee_id}
    existing = set(previous.executor_ids) | {previous.assignee_id} if previous else set()
    new = participants - existing - {user.id}
    if new:
        available = select(User.id).join(DirectoryMember).where(
            User.id.in_(new), User.tenant_key == user.tenant_key, User.active)
        if new != set(db.scalars(available)):
            raise HTTPException(404, "成员不可用，请刷新通讯录。")
    old = {sub.id: sub for sub in previous.subtasks} if previous else {}
    ids = {sub.id for sub in body.subtasks}
    if len(ids) != len(body.subtasks):
        raise HTTPException(422, "子任务编号重复。")
    if ids - old.keys() and db.scalar(select(Subtask.id).where(Subtask.id.in_(ids - old.keys()))):
        raise HTTPException(409, "子任务编号已使用。")
    for sub in body.subtasks:
        if sub.assignee_id not in participants:
            raise HTTPException(422, "子任务只能分配给负责人或执行人。")
        original = old.get(sub.id)
        if sub.done != bool(original and original.done):
            raise HTTPException(409, "只有子任务执行人可以在任务详情中勾选或取消。")
        if sub.done and original.assignee_id != sub.assignee_id:
            raise HTTPException(409, "请先由原执行人取消勾选，再转交子任务。")
    changed = []
    if not previous or previous.description != body.description:
        db.merge(TaskInfo(task_sequence=sequence, description=body.description))
        changed.append("描述")
    if not previous or set(previous.executor_ids) != members:
        db.execute(delete(Executor).filter_by(task_sequence=sequence))
        db.add_all(Executor(task_sequence=sequence, user_id=uid) for uid in members)
        changed.append("执行人")
    if not previous or previous.subtasks != body.subtasks:
        if previous and previous.stage in ("review", "done"):
            raise HTTPException(409, "请先退回或重新打开任务，再调整子任务。")
        db.execute(delete(Subtask).filter_by(task_sequence=sequence))
        db.add_all(Subtask(task_sequence=sequence, position=index, **sub.model_dump())
                   for index, sub in enumerate(body.subtasks))
        changed.append("子任务")
    if not previous or previous.attachment_ids != body.attachment_ids:
        attach_files(db, user, sequence, body.attachment_ids)
        changed.append("附件")
    if not previous or previous.group != body.group:
        matches = [key for key, dept in department_map(db, user.tenant_key).items() if dept.name == body.group]
        if len(matches) == 1:
            db.merge(TaskScope(task_sequence=sequence, group_id=matches[0]))
        else:
            db.execute(delete(TaskScope).filter_by(task_sequence=sequence))
    if "shared" in fields:
        progress = db.get(TaskProgress, sequence)
        if not progress:
            progress = TaskProgress(task_sequence=sequence)
            db.add(progress)
        department = db.scalar(select(Department.open_department_id).filter_by(
            tenant_key=user.tenant_key, name=body.group))
        progress.shared_department = department if body.shared else None
    if previous and previous.assignee_id != body.assignee_id:
        if previous.done:
            raise HTTPException(409, "请先重新打开任务再转交。")
        progress = db.get(TaskProgress, sequence)
        if progress:
            progress.stage = "todo"
    return changed


def check_group(db, user, group):
    available = group_names(db, user.tenant_key) or ["视觉组", "机械组", "电控组", "运营组", "算法组", "队长团"]
    if group not in available:
        raise HTTPException(422, "小组已变更，请刷新后重新选择。")


def project_group(db, user, target, group, project_id, *, required=True):
    from app.modules.research import ProjectMember

    member = db.scalar(select(User).join(DirectoryMember).where(
        User.id == target, User.active, User.tenant_key == user.tenant_key
    ))
    matches = [key for key, dept in department_map(db, user.tenant_key).items() if dept.name == group]
    if not member:
        error = HTTPException(404, "成员不可用，请重新同步飞书成员")
    elif len(matches) != 1:
        error = HTTPException(422, "请先选择名称唯一的飞书部门。")
    elif not db.get(ProjectMember, (project_id, target)):
        error = HTTPException(403, "只能给本项目成员派发任务。")
    elif not member_in_group(db, member, matches[0]):
        error = HTTPException(403, "负责人须属于所选小组或其下级小组。")
    else:
        return matches[0]
    if required:
        raise error
    return None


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


def notify_project_leaders(db, user, body, group_id, sequence):
    from app.modules.inbox import notify_group

    leaders = group_leaders(db, user.tenant_key, group_id)
    recipients = [leader for leader in leaders if leader.id != body.assignee_id]
    notify_group(db, user, recipients, "直接派发了任务", body.title, body.group, sequence=sequence)


def dispatch_project_task(db, user, project_id, body: NewTask, notifications_enabled):
    from app.modules.inbox import record_task_changes

    group_id = project_group(db, user, body.assignee_id, body.group, project_id)
    fields = body.model_dump(include={"id", "title", "group", "priority", "due", "done"})
    statement = insert(Task).values(owner_id=user.id, **fields).on_conflict_do_nothing()
    sequence = db.scalar(statement.returning(Task.sequence))
    if sequence is None:
        raise HTTPException(409, "任务编号已使用，请刷新后核对。")
    save_assignment(db, sequence, user, body, notifications_enabled)
    db.add(TaskScope(task_sequence=sequence, group_id=group_id))
    notify_project_leaders(db, user, body, group_id, sequence)
    record_task_changes(db, user, None, task_snapshot(db, Task.sequence == sequence))
    return sequence


def task_router(session, current_user, notifications_enabled, record_changes):
    router = APIRouter(prefix="/api/tasks")
    conflict = "任务已在其他页面修改，请更新任务后重试。"

    def finish(db, user, sequence, before=None, previous=None, changed=None):
        view, = visible_tasks(db, user, sequence)
        after = task_snapshot(db, Task.sequence == sequence)
        record_changes(db, user, before, after, previous=previous, current=view, changed=changed)
        db.commit()
        return view

    @router.get("", response_model=list[TaskView], response_model_exclude_none=True)
    def list_tasks(linkable: bool = False, user: User = Depends(current_user), db: Session = Depends(session)):
        return [view for _, view in task_views(db, user, linkable=linkable)]

    @router.post("", response_model=TaskView, status_code=201, response_model_exclude_none=True)
    def create_task(body: NewTask, user: User = Depends(current_user), db: Session = Depends(session)):
        from app.modules.research import ProjectTask, prepare_project_task

        body.assignee_id = body.assignee_id or user.id
        body.executor_ids.sort()
        if body.done:
            raise HTTPException(409, "请提交成果后验收。")
        fields = body.model_dump(include={"id", "title", "group", "priority", "due", "done"})
        statement = insert(Task).values(owner_id=user.id, **fields).on_conflict_do_nothing()
        sequence = db.scalar(statement.returning(Task.sequence))
        if sequence is None:
            sequence = db.scalar(select(Task.sequence).filter_by(owner_id=user.id, id=body.id))
            existing = visible_tasks(db, user, sequence)
            keys = set(NewTask.model_fields) - {"project_id", "project_version", "shared"}
            link = db.get(ProjectTask, sequence)
            if (not existing or existing[0].model_dump(include=keys) != body.model_dump(include=keys)
                    or (link.project_id if link else None) != body.project_id):
                raise HTTPException(409, conflict)
            return existing[0]
        check_group(db, user, body.group)
        project_link = None
        if body.project_id is not None:
            project_link = prepare_project_task(db, user, sequence, body)
        elif body.project_version is not None:
            raise HTTPException(422, "请选择兵种项目。")
        save_details(db, user, sequence, body)
        save_assignment(db, sequence, user, body, notifications_enabled)
        if project_link is not None:
            db.add(project_link)
        return finish(db, user, sequence)

    def apply_change(db, user, statement, owner_id, task_id, version, edit=None):
        owned = (Task.owner_id == owner_id, Task.id == task_id)
        before = task_snapshot(db, *owned)
        if not before or db.get(User, owner_id).tenant_key != user.tenant_key or not can_manage(db, user, before):
            raise HTTPException(404, "任务不存在或无权管理")
        if linked_request(db, before.sequence):
            raise HTTPException(409, "请打开合并后的任务。")
        previous, = visible_tasks(db, user, before.sequence)
        if edit:
            if previous.archived_at is not None:
                raise HTTPException(409, "任务已归档，请先恢复。")
            if "assignee_id" not in edit.model_fields_set:
                edit.assignee_id = before.assignee_id
            elif edit.assignee_id is None:
                edit.assignee_id = before.owner_id
            if edit.done != before.done:
                raise HTTPException(409, "请通过任务详情提交、验收或重新打开。")
        if previous.schedule_only:
            if not edit or any(getattr(edit, key) != getattr(previous, key)
                               for key in edit.model_fields_set - {"due", "priority", "version"}):
                raise HTTPException(403, "项目管理授权仅允许调整优先级和期限。")
        result = db.scalar(statement.where(*owned, Task.version == version).returning(Task.sequence))
        if result != before.sequence:
            raise HTTPException(409, conflict)
        return before, previous

    @router.get("/legacy/{request_id}", response_model=TaskView, response_model_exclude_none=True)
    def legacy_task(request_id: UUID, user: User = Depends(current_user), db: Session = Depends(session)):
        from app.modules.task_migration import RequestTask

        sequence = db.scalar(select(RequestTask.task_sequence).filter_by(request_id=request_id))
        rows = visible_tasks(db, user, sequence) if sequence else []
        if not rows:
            raise HTTPException(404, "原需求已删除或不存在。")
        return rows[0]

    @router.patch("/{owner_id}/{task_id}/subtasks/{subtask_id}", response_model=TaskView, response_model_exclude_none=True)
    def toggle_subtask(owner_id: int, task_id: UUID, subtask_id: UUID, body: SubtaskChange,
                       user: User = Depends(current_user), db: Session = Depends(session)):
        before = task_snapshot(db, Task.owner_id == owner_id, Task.id == task_id)
        sub = db.get(Subtask, subtask_id)
        if not before or not sub or sub.task_sequence != before.sequence or db.get(User, owner_id).tenant_key != user.tenant_key:
            raise HTTPException(404, "子任务不存在。")
        if sub.assignee_id != user.id:
            raise HTTPException(403, "只有子任务执行人可以勾选。")
        progress = db.get(TaskProgress, before.sequence)
        if before.done or (progress and progress.stage == "review"):
            raise HTTPException(409, "任务已提交或完成。")
        updated = db.scalar(update(Task).where(Task.sequence == before.sequence, Task.version == body.version)
                            .values(version=Task.version + 1).returning(Task.sequence))
        if updated is None:
            raise HTTPException(409, conflict)
        auto_review = body.done and not sub.done
        sub.done = body.done
        if not progress:
            progress = TaskProgress(task_sequence=before.sequence)
            db.add(progress)
        auto_review = auto_review and all_complete(db, before.sequence)
        progress.stage = "review" if auto_review else "doing"
        action = "完成了子任务" if body.done else "重新打开了子任务"
        if auto_review:
            cancel_notices(db, before.sequence)
            action = "完成了最后一个子任务，任务自动进入待验收"
        record_changes(db, user, before, before, action=action, changed=[sub.title])
        view, = visible_tasks(db, user, before.sequence)
        db.commit()
        return view

    @router.get("/{owner_id}/{task_id}", response_model=TaskView, response_model_exclude_none=True)
    def get_task(owner_id: int, task_id: UUID, user: User = Depends(current_user), db: Session = Depends(session)):
        from app.modules.task_migration import parent_sequence

        sequence = db.scalar(select(Task.sequence).filter_by(owner_id=owner_id, id=task_id))
        tasks = visible_tasks(db, user, parent_sequence(db, sequence) or sequence) if sequence else []
        if not tasks:
            raise HTTPException(404, "任务不存在或无权查看")
        return tasks[0]

    @router.put("/{owner_id}/{task_id}", response_model=TaskView, response_model_exclude_none=True)
    @router.put("/{task_id}", response_model=TaskView, response_model_exclude_none=True)
    def update_task(
        task_id: UUID, body: TaskEdit, owner_id: int | None = None, user: User = Depends(current_user), db: Session = Depends(session)
    ):
        fields = body.model_dump(include={"title", "group", "priority", "due"})
        statement = update(Task).values(**fields, version=Task.version + 1)
        before, previous = apply_change(db, user, statement, owner_id or user.id, task_id, body.version, body)
        if body.group != before.group:
            check_group(db, user, body.group)
        changed = save_details(db, user, before.sequence, body, previous)
        save_assignment(db, before.sequence, user, body, notifications_enabled)
        return finish(db, user, before.sequence, before, previous, changed)

    @router.patch("/{task_id}/status", response_model=TaskView, response_model_exclude_none=True)
    def set_status(
        task_id: UUID, body: StatusChange, user: User = Depends(current_user), db: Session = Depends(session)
    ):
        # 旧客户端的完成按钮不能跳过验收。
        if not task_snapshot(db, Task.owner_id == body.sender_id, Task.id == task_id,
                             Assignment.assignee_id == user.id):
            raise HTTPException(404, "任务不存在或已撤回")
        raise HTTPException(409, "任务流程已升级，请刷新页面后在任务详情中提交成果。")

    @router.patch("/{owner_id}/{task_id}/archive", status_code=204)
    def archive_task(owner_id: int, task_id: UUID, body: ArchiveChange,
                     user: User = Depends(current_user), db: Session = Depends(session)):
        update_version = update(Task).values(version=Task.version + 1)
        before, previous = apply_change(db, user, update_version, owner_id, task_id, body.version)
        if not before.done:
            raise HTTPException(409, "验收通过后才能归档。")
        if body.archived == (previous.archived_at is not None):
            raise HTTPException(409, "归档状态已变更，请刷新后重试。")
        if body.archived:
            db.add(TaskArchive(task_sequence=before.sequence))
        else:
            db.execute(delete(TaskArchive).filter_by(task_sequence=before.sequence))
        record_changes(db, user, before, before, action="归档了任务" if body.archived else "从归档恢复了任务")
        db.commit()

    @router.delete("/{owner_id}/{task_id}", status_code=204)
    @router.delete("/{task_id}", status_code=204)
    def delete_task(
        task_id: UUID, version: int = Query(ge=1), owner_id: int | None = None,
        user: User = Depends(current_user), db: Session = Depends(session),
    ):
        # 在外键清空任务引用前归档整条时间线，同一事务内锁定并核对版本。
        before, previous = apply_change(db, user, update(Task).values(version=Task.version), owner_id or user.id, task_id, version)
        if before.done and previous.archived_at is None:
            raise HTTPException(409, "已完成任务请先归档，再从归档区永久删除。")
        record_changes(db, user, before, None)
        removed = source_disk_ids(db, before.sequence)
        db.execute(delete(Task).where(Task.sequence == before.sequence))
        commit_files(db, removed=removed)

    return router

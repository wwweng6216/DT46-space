from datetime import datetime, timedelta, timezone
from typing import Annotated, Literal
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Depends, Form, HTTPException, Path, Response, UploadFile
from sqlalchemy import case, func, insert, or_, select
from sqlalchemy.orm import Session, aliased

from app.modules.inbox import Activity, ActivityDetail, ActivityTrash, record_task_changes
from app.modules.tasks import (
    Assignment, Task, TaskEntry, TaskProgress, TaskView, can_manage, cancel_notices, linked_request,
    managed_sequences, task_snapshot, task_stage, visible_tasks,
)
from app.modules.users.models import Department, DepartmentMember, User

OwnerId = Annotated[int, Path(gt=0, le=2**63 - 1)]
Action = Literal["start", "comment", "submit", "approve", "return", "reopen"]
LABELS = {
    "start": "开始了任务", "comment": "评论了任务", "submit": "提交了验收",
    "approve": "验收通过", "return": "退回了成果", "reopen": "重新打开了任务",
}
MAX_FILE = 8 * 1024 * 1024


def link_previous_entries(connection):
    # 旧版先写协作记录再写动态。只关联同一事务时间窗口内双向唯一的候选，歧义时保留原快照。
    candidates = (
        select(Activity.id.label("activity_id"), TaskEntry.id.label("entry_id"),
               func.count().over(partition_by=Activity.id).label("entries"),
               func.count().over(partition_by=TaskEntry.id).label("events"))
        .join(TaskEntry, TaskEntry.task_sequence == Activity.task_sequence)
        .where(TaskEntry.author_id == Activity.actor_id,
               Activity.created_at.between(TaskEntry.created_at, TaskEntry.created_at + 0.1),
               or_(Activity.action == case(LABELS, value=TaskEntry.kind),
                   (TaskEntry.kind == "submit") & (Activity.action == "完成了任务")))
        .subquery()
    )
    matches = select(candidates.c.activity_id, candidates.c.entry_id).where(
        candidates.c.entries == 1, candidates.c.events == 1,
        candidates.c.activity_id.not_in(select(ActivityTrash.activity_id).where(ActivityTrash.purged)),
    )
    connection.execute(insert(ActivityDetail).from_select(["activity_id", "entry_id"], matches))


def board_data(db, user):
    owner = aliased(User)
    target = aliased(User)
    departments = select(Department.open_department_id).join(DepartmentMember).where(
        DepartmentMember.user_id == user.id, Department.tenant_key == user.tenant_key,
    )
    query = (
        select(Task, TaskProgress, target.id, target.name, owner.name,
               Task.sequence.in_(managed_sequences(db, user)).label("managed"))
        .join(owner, owner.id == Task.owner_id)
        .outerjoin(Assignment, Assignment.task_sequence == Task.sequence)
        .outerjoin(target, target.id == Assignment.assignee_id)
        .outerjoin(TaskProgress, TaskProgress.task_sequence == Task.sequence)
        .where(owner.tenant_key == user.tenant_key)
        .order_by(Task.group, Task.due, Task.sequence)
    )
    participant = or_(Task.owner_id == user.id, target.id == user.id)
    query = query.where(or_(participant, TaskProgress.shared_department.in_(departments),
                            Task.sequence.in_(managed_sequences(db, user))))
    today = datetime.now(timezone(timedelta(hours=8))).date()
    summary = {}
    cards = []
    for task, progress, target_id, target_name, owner_name, managed in db.execute(query):
        involved = user.id in (task.owner_id, target_id)
        shared = bool(progress and progress.shared_department)
        stage = task_stage(task, progress)
        overdue = not task.done and task.due < today
        if managed:
            group = summary.setdefault(task.group, dict(group=task.group, total=0, done=0, review=0, overdue=0))
            group["total"] += 1
            group["done"] += task.done
            group["review"] += stage == "review"
            group["overdue"] += overdue
        if involved or shared or managed:
            cards.append(dict(
                id=task.id, owner_id=task.owner_id, participant=involved, managed=managed, shared=shared,
                title=task.title, group=task.group, priority=task.priority, due=task.due,
                stage=stage, overdue=overdue, responsible=target_name or owner_name,
                assigned=target_id is not None,
            ))
    result = {"cards": cards}
    if user.role in ("captain", "leader"):
        result["summary"] = list(summary.values())
    return result


def require_task(db, user, owner_id, task_id):
    task = task_snapshot(db, Task.owner_id == owner_id, Task.id == task_id)
    if not task or db.get(User, owner_id).tenant_key != user.tenant_key or (
        user.id not in (owner_id, task.assignee_id) and not can_manage(db, user, task)
    ):
        raise HTTPException(404, "任务不存在或已撤回")
    return task


def entries_for(db, user, owner_id, task_id):
    task = require_task(db, user, owner_id, task_id)
    # 重新分配后，新负责人只能看到自己参与期间的记录。
    query = (
        select(TaskEntry, User.name).join(User, User.id == TaskEntry.author_id)
        .join(Task, Task.sequence == TaskEntry.task_sequence)
        .where(Task.owner_id == owner_id, Task.id == task_id, User.tenant_key == user.tenant_key)
    )
    if task.assignee_id == user.id:
        query = query.where(TaskEntry.assignee_id == user.id)
    elif user.id != owner_id:
        query = query.where(TaskEntry.assignee_id.is_not(None))
    return query


def next_stage(db, kind, current, before, user):
    if kind == "comment":
        return current
    worker = before.assignee_id or before.owner_id
    if kind in ("start", "submit") and user.id != worker:
        raise HTTPException(403, "只有负责人可以开始任务和提交成果。")
    if kind in ("approve", "return", "reopen"):
        if not can_manage(db, user, before):
            raise HTTPException(403, "没有验收、退回或重开此任务的权限。")
        if kind != "return" and linked_request(db, before.sequence):
            raise HTTPException(409, "请在跨组需求中统一验收。")
    transitions = {
        ("todo", "start"): "doing",
        ("todo", "submit"): "review" if before.assignee_id else "done",
        ("doing", "submit"): "review" if before.assignee_id else "done",
        ("review", "approve"): "done",
        ("review", "return"): "doing",
        ("done", "reopen"): "doing",
    }
    stage = transitions.get((current, kind))
    if not stage:
        raise HTTPException(409, "当前任务状态不支持此操作，请刷新后重试。")
    return stage


def read_attachment(file):
    filename = content = None
    if file:
        filename = (file.filename or "").replace("\\", "/").split("/")[-1].strip()
        content = file.file.read(MAX_FILE + 1)
        if len(content) > MAX_FILE:
            raise HTTPException(413, "单个附件不能超过 8 MB。")
        if not content or not filename or len(filename) > 180 or not filename.isprintable():
            raise HTTPException(422, "请检查文件名和文件内容。")
    return filename, content


def post_entry(db: Session, user: User, owner_id: int, task_id: UUID, *, kind: Action,
               version: int, request_id: UUID, text: str, file: UploadFile | None = None) -> TaskView:
    text = text.strip()
    filename, content = read_attachment(file)
    if kind in ("comment", "submit", "return") and not (text or content):
        raise HTTPException(422, "请填写说明或添加附件。")

    before = require_task(db, user, owner_id, task_id)
    previous = db.get(TaskEntry, request_id)
    if previous:
        if (previous.author_id, previous.task_sequence, previous.kind, previous.text, previous.filename,
            previous.content) != (user.id, before.sequence, kind, text, filename, content):
            raise HTTPException(409, "提交编号重复，请重新提交。")
        return visible_tasks(db, user, before.sequence)[0]
    task = db.get(Task, before.sequence)
    if version != task.version:
        raise HTTPException(409, "任务已变更，请重新打开后再提交。")
    progress = db.get(TaskProgress, task.sequence)
    stage = next_stage(db, kind, task_stage(task, progress), before, user)
    if kind != "comment":
        if not progress:
            progress = TaskProgress(task_sequence=task.sequence)
            db.add(progress)
        task.done = stage == "done"
        progress.stage = "todo" if task.done else stage
        task.version += 1
        if stage in ("review", "done"):
            cancel_notices(db, task.sequence)
    db.add(TaskEntry(id=request_id, task_sequence=task.sequence, author_id=user.id,
                     assignee_id=before.assignee_id, kind=kind, text=text, filename=filename, content=content))
    after = task_snapshot(db, Task.sequence == task.sequence)
    action = "完成了任务" if kind == "submit" and task.done else LABELS[kind]
    record_task_changes(db, user, before, after, action=action, entry_id=request_id)
    result = visible_tasks(db, user, task.sequence)[0]
    db.commit()
    return result


def collaboration_router(session, current_user):
    router = APIRouter(prefix="/api/tasks")

    @router.get("/board")
    def board(user: User = Depends(current_user), db: Session = Depends(session)):
        return board_data(db, user)

    @router.get("/{owner_id}/{task_id}/entries")
    def history(owner_id: OwnerId, task_id: UUID, user: User = Depends(current_user), db: Session = Depends(session)):
        query = entries_for(db, user, owner_id, task_id).order_by(TaskEntry.created_at)
        return [dict(id=item.id, author=name, kind=item.kind, text=item.text, filename=item.filename,
                     time=int(item.created_at * 1000)) for item, name in db.execute(query)]

    @router.get("/{owner_id}/{task_id}/entries/{entry_id}/file")
    def download(owner_id: OwnerId, task_id: UUID, entry_id: UUID,
                 user: User = Depends(current_user), db: Session = Depends(session)):
        query = entries_for(db, user, owner_id, task_id).where(TaskEntry.id == entry_id)
        row = db.execute(query.with_only_columns(TaskEntry.filename, TaskEntry.content)).one_or_none()
        if not row or not row.filename:
            raise HTTPException(404, "附件不存在或已撤回")
        return Response(row.content, media_type="application/octet-stream", headers={
            "Content-Disposition": "attachment; filename*=UTF-8''" + quote(row.filename, safe=""),
            "X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store",
        })

    @router.post("/{owner_id}/{task_id}/entries", response_model=TaskView, response_model_exclude_none=True)
    def post(owner_id: OwnerId, task_id: UUID, kind: Annotated[Action, Form()],
             version: Annotated[int, Form(ge=1)], request_id: Annotated[UUID, Form()],
             text: Annotated[str, Form(max_length=4000)] = "", file: UploadFile | None = None,
             user: User = Depends(current_user), db: Session = Depends(session)):
        return post_entry(db, user, owner_id, task_id, kind=kind, version=version,
                          request_id=request_id, text=text, file=file)

    return router

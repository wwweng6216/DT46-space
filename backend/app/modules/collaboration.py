from datetime import datetime, timedelta, timezone
from hashlib import sha256
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Form, HTTPException, Path, Query, Request, Response, UploadFile
from pydantic import BaseModel, Field, TypeAdapter
from sqlalchemy import ForeignKey, case, func, insert, or_, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Mapped, Session, aliased, mapped_column

from app.core.database import Base

from app.modules.inbox import Activity, ActivityDetail, ActivityTrash, record_task_changes, remove_comment_activity
from app.modules.task_files import (
    FileView, TaskFile, attach_files, download_response, files_for, task_file_router,
    active_file, attachment_name, commit_files, disk_response, same_attachment, source_disk_ids, trash_entry_file,
)
from app.modules.tasks import (
    Executor, MemberId, Subtask, TaskFilter, review_condition, all_complete, can_review, is_executor,
    Assignment, Task, TaskArchive, TaskEntry, TaskProgress, TaskView, can_manage, cancel_notices, linked_request,
    managed_sequences, task_snapshot, task_stage, visible_tasks,
)
from app.modules.users.models import User

OwnerId = Annotated[int, Path(gt=0, le=2**63 - 1)]
Action = Literal["start", "comment", "submit", "approve", "return", "reopen"]
LABELS = {
    "start": "开始了任务", "comment": "评论了任务", "submit": "提交了验收",
    "approve": "验收通过", "return": "退回了成果", "reopen": "重新打开了任务",
}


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


class BoardPosition(Base):
    __tablename__ = "board_positions"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    task_sequence: Mapped[int] = mapped_column(ForeignKey("tasks.sequence", ondelete="CASCADE"), primary_key=True)
    stage: Mapped[str]
    position: Mapped[int]


class BoardMove(BaseModel):
    owner_id: MemberId
    id: UUID
    anchor_owner_id: MemberId
    anchor_id: UUID
    stage: Literal["todo", "doing", "review", "done"]
    side: Literal["before", "after"]


def ordered_tasks(db, user, *columns, scope, lane=None):
    from app.modules.daily import involved_tasks

    stage = case((Task.done, "done"), else_=func.coalesce(TaskProgress.stage, "todo"))
    query = involved_tasks(db, user, *columns, stage.label("stage"), scope=scope)
    if lane is not None:
        query = query.where(stage == lane)
    return (query.outerjoin(BoardPosition, (BoardPosition.task_sequence == Task.sequence)
                            & (BoardPosition.user_id == user.id) & (BoardPosition.stage == stage))
            .order_by(BoardPosition.position.nulls_last(), Task.due, Task.sequence))


def reorder_board(db, user, move):
    query = ordered_tasks(db, user, Task.owner_id, Task.id, Task.sequence, scope="team", lane=move.stage)
    lane = {(row.owner_id, row.id): row.sequence for row in db.execute(query)}
    source = lane.get((move.owner_id, move.id))
    anchor = lane.get((move.anchor_owner_id, move.anchor_id))
    if not source or not anchor or source == anchor:
        raise HTTPException(409, "任务位置已变更，请刷新看板后重试。")
    order = list(lane.values())
    order.remove(source)
    order.insert(order.index(anchor) + (move.side == "after"), source)
    statement = sqlite_insert(BoardPosition)
    db.execute(statement.on_conflict_do_update(
        index_elements=["user_id", "task_sequence"],
        set_={"stage": statement.excluded.stage, "position": statement.excluded.position},
    ), [dict(user_id=user.id, task_sequence=seq, stage=move.stage, position=i)
        for i, seq in enumerate(order)])
    db.commit()


board_json = TypeAdapter(dict[str, list[dict]])


def board_data(db, user, scope):
    from app.modules.tasks import Subtask

    target = aliased(User)
    subtasks = (select(Subtask.task_sequence, func.count().label("total"),
                       func.count().filter(Subtask.done).label("completed"))
                .group_by(Subtask.task_sequence).subquery())
    query = (ordered_tasks(db, user, Task.id, Task.owner_id, Task.title, Task.group, Task.priority, Task.due,
                            Task.done, Task.version, target.id.label("assignee_id"),
                            func.coalesce(func.nullif(target.name, ""), User.name).label("responsible"),
                            Task.sequence.in_(managed_sequences(db, user)).label("managed"),
                            subtasks.c.total, subtasks.c.completed, review_condition(db, user).label("reviewer"),
                            Task.sequence.in_(select(Executor.task_sequence).filter_by(user_id=user.id)).label("executor"),
                            scope=scope)
             .outerjoin(target, target.id == Assignment.assignee_id)
             .outerjoin(subtasks, subtasks.c.task_sequence == Task.sequence))
    today = datetime.now(timezone(timedelta(hours=8))).date()
    summary = {}
    cards = []
    user_id = user.id
    for row in db.connection().execute(query):
        (task_id, owner_id, title, group, priority, due, done, version, assignee_id,
         responsible, managed, total, completed, reviewer, executor, stage) = row
        overdue = not done and due < today
        if managed:
            counts = summary.setdefault(group, dict(group=group, total=0, done=0, review=0, overdue=0))
            counts["total"] += 1
            counts["done"] += done
            counts["review"] += stage == "review"
            counts["overdue"] += overdue
        cards.append(dict(
            id=task_id, owner_id=owner_id, assignee_id=assignee_id, managed=managed,
            participant=user_id in (owner_id, assignee_id) or executor, shared=True,
            version=version, can_review=reviewer, can_manage=reviewer or assignee_id == user_id,
            can_start=executor or assignee_id == user_id,
            title=title, group=group, priority=priority, due=due,
            stage=stage, overdue=overdue, responsible=responsible,
            assigned=True, total=total or 0, completed=completed or 0,
        ))
    result = {"cards": cards}
    if user.role in ("captain", "leader"):
        result["summary"] = list(summary.values())
    return result


def require_task(db, user, owner_id, task_id, *, history=False):
    from app.modules.task_migration import RequestTask

    tenant = select(User.id).where(User.tenant_key == user.tenant_key)
    task = task_snapshot(db, Task.owner_id == owner_id, Task.id == task_id, Task.owner_id.in_(tenant))
    missing = HTTPException(404, "任务不存在或已撤回")
    if not task:
        raise missing
    request_id = linked_request(db, task.sequence)
    if request_id:
        # 旧需求链接可读合并后的历史，写入必须使用新任务的编号与版本。
        migrated = db.get(RequestTask, request_id)
        if migrated:
            if not history or migrated.task_sequence is None:
                raise missing
            task = task_snapshot(db, Task.sequence == migrated.task_sequence, Task.owner_id.in_(tenant))
            if not task:
                raise missing
        elif user.id not in (owner_id, task.assignee_id) and not can_manage(db, user, task):
            raise missing
    return task


def entries_for(db, user, owner_id, task_id, *, history=True):
    task = require_task(db, user, owner_id, task_id, history=history)
    query = (
        select(TaskEntry, User.name).join(User, User.id == TaskEntry.author_id)
        .where(TaskEntry.task_sequence == task.sequence, User.tenant_key == user.tenant_key)
    )
    if not linked_request(db, task.sequence):
        return query
    if task.assignee_id == user.id:
        query = query.where(TaskEntry.assignee_id == user.id)
    elif user.id != owner_id:
        query = query.where(TaskEntry.assignee_id.is_not(None))
    return query


def next_stage(db, kind, current, before, user):
    if kind == "comment":
        return current
    responsible = before.assignee_id or before.owner_id
    if kind == "start" and user.id != responsible and not is_executor(db, user, before.sequence):
        raise HTTPException(403, "只有负责人或执行人可以开始任务。")
    if kind == "submit" and user.id != responsible:
        raise HTTPException(403, "只有负责人可以提交成果。")
    if kind in ("approve", "return", "reopen"):
        allowed = (can_manage(db, user, before, project_access=False) if kind == "reopen"
                   else can_review(db, user, before))
        if not allowed:
            raise HTTPException(403, "没有验收、退回或重开此任务的权限。")
        if kind != "return" and linked_request(db, before.sequence):
            raise HTTPException(409, "请在跨组需求中统一验收。")
    if kind in ("submit", "approve") and not all_complete(db, before.sequence):
        raise HTTPException(409, "请先完成所有子任务。")
    if current == "review" and kind == "submit" and db.scalar(
        select(Subtask.id).filter_by(task_sequence=before.sequence).limit(1)
    ):
        return "review"
    transitions = {
        ("todo", "start"): "doing",
        ("todo", "submit"): "review",
        ("doing", "submit"): "review",
        ("review", "approve"): "done",
        ("review", "return"): "doing",
        ("done", "reopen"): "doing",
    }
    stage = transitions.get((current, kind))
    if not stage:
        raise HTTPException(409, "当前任务状态不支持此操作，请刷新后重试。")
    return stage


def post_entry(db: Session, user: User, owner_id: int, task_id: UUID, *, kind: Action,
               version: int, request_id: UUID, text: str, file: UploadFile | None = None,
               attachment_ids: list[UUID] | None = None, mention_ids: list[int] | None = None) -> TaskView:
    text = text.strip()
    filename = attachment_name(file)
    if kind in ("comment", "submit", "return") and not (text or filename or attachment_ids):
        raise HTTPException(422, "请填写说明或添加附件。")

    before = require_task(db, user, owner_id, task_id)
    previous = db.get(TaskEntry, request_id)
    if previous:
        if (previous.author_id, previous.task_sequence, previous.kind, previous.text, previous.filename) != (
                user.id, before.sequence, kind, text, filename) or not same_attachment(db, previous, file):
            raise HTTPException(409, "提交编号重复，请重新提交。")
        if [item.id for item in files_for(db, before.sequence, request_id)] != (attachment_ids or []):
            raise HTTPException(409, "提交编号重复，请重新提交。")
        return visible_tasks(db, user, before.sequence)[0]
    task = db.get(Task, before.sequence)
    if version != task.version:
        raise HTTPException(409, "任务已变更，请核对最新内容后再提交。")
    if db.scalar(select(TaskArchive.id).filter_by(task_sequence=before.sequence)):
        raise HTTPException(409, "任务已归档，请先恢复。")
    progress = db.get(TaskProgress, task.sequence)
    current = task_stage(task, progress)
    stage = next_stage(db, kind, current, before, user)
    if kind != "comment":
        if not progress:
            progress = TaskProgress(task_sequence=task.sequence)
            db.add(progress)
        task.done = stage == "done"
        progress.stage = "todo" if task.done else stage
        task.version += 1
        if stage in ("review", "done"):
            cancel_notices(db, task.sequence)
    disk_id = uuid4() if file else None
    db.add(TaskEntry(id=request_id, task_sequence=task.sequence, author_id=user.id,
                     assignee_id=before.assignee_id, kind=kind, text=text, filename=filename, disk_id=disk_id))
    if attachment_ids:
        attach_files(db, user, task.sequence, attachment_ids, request_id)
    after = task_snapshot(db, Task.sequence == task.sequence)
    action = "补交了成果" if kind == "submit" and current == "review" else LABELS[kind]
    record_task_changes(db, user, before, after, action=action, entry_id=request_id,
                        mention_ids=mention_ids if kind == "comment" else None)
    result = visible_tasks(db, user, task.sequence)[0]
    commit_files(db, upload=(file, disk_id) if file else None)
    return result


class CommentEdit(BaseModel):
    revision: int = Field(ge=1)
    text: str = Field(max_length=40000)
    attachment_ids: list[UUID] = Field(max_length=50)
    remove_file: bool = False


def own_comment(db, user, owner_id, task_id, entry_id, revision):
    query = entries_for(db, user, owner_id, task_id, history=False).where(TaskEntry.id == entry_id)
    entry = db.scalar(query)
    if not entry:
        raise HTTPException(404, "评论不存在或已删除。")
    if entry.kind != "comment" or not entry.revision or entry.author_id != user.id:
        raise HTTPException(403, "只能修改或删除自己的评论。")
    if db.scalar(select(TaskArchive.id).filter_by(task_sequence=entry.task_sequence)):
        raise HTTPException(409, "任务已归档，请先恢复。")
    if entry.revision != revision:
        raise HTTPException(409, "评论已更新，请取消后重新操作。")
    return entry


def collaboration_router(session, current_user):
    router = APIRouter(prefix="/api/tasks")

    router.include_router(task_file_router(session, current_user, entries_for))

    @router.get("/board", response_model=dict[str, list[dict]])
    def board(request: Request, scope: TaskFilter = "related", user: User = Depends(current_user),
              db: Session = Depends(session)):
        # 以当前账号实际可见的内容校验，顺序、权限、成员改名和跨日逾期都会改变结果。
        body = board_json.dump_json(board_data(db, user, scope))
        tag = '"' + sha256(body).hexdigest() + '"'
        headers = {"Cache-Control": "private, no-cache", "Vary": "Authorization", "ETag": "W/" + tag}
        validators = request.headers.get("if-none-match", "").split(",")
        if any(value.strip().removeprefix("W/") in (tag, "*") for value in validators):
            return Response(status_code=304, headers=headers)
        return Response(body, media_type="application/json", headers=headers)

    @router.put("/board/order", status_code=204)
    def reorder(move: BoardMove, user: User = Depends(current_user), db: Session = Depends(session)):
        reorder_board(db, user, move)

    @router.get("/{owner_id}/{task_id}/entries")
    def history(owner_id: OwnerId, task_id: UUID, user: User = Depends(current_user), db: Session = Depends(session)):
        entries = {}
        query = (entries_for(db, user, owner_id, task_id)
                 .add_columns(TaskFile.id, TaskFile.filename)
                 .outerjoin(TaskFile, (TaskFile.entry_id == TaskEntry.id) & active_file())
                 .order_by(TaskEntry.created_at, TaskEntry.id, TaskFile.position))
        for item, name, file_id, filename in db.execute(query):
            if item.id not in entries:
                entries[item.id] = dict(id=item.id, author=name, kind=item.kind, text=item.text,
                                        revision=item.revision, mine=item.author_id == user.id,
                                        filename=item.filename, attachments=[], time=int(item.created_at * 1000))
            if file_id:
                entries[item.id]["attachments"].append(FileView(id=file_id, filename=filename))
        return list(entries.values())

    @router.put("/{owner_id}/{task_id}/entries/{entry_id}", status_code=204)
    def edit_comment(owner_id: OwnerId, task_id: UUID, entry_id: UUID, body: CommentEdit,
                     user: User = Depends(current_user), db: Session = Depends(session)):
        entry = own_comment(db, user, owner_id, task_id, entry_id, body.revision)
        if body.remove_file and entry.filename:
            trash_entry_file(db, user, entry)
        entry.text = body.text.strip()
        if not (entry.text or entry.filename or body.attachment_ids):
            raise HTTPException(422, "请填写评论或添加附件。")
        attach_files(db, user, entry.task_sequence, body.attachment_ids, entry.id)
        entry.revision += 1
        db.commit()

    @router.delete("/{owner_id}/{task_id}/entries/{entry_id}", status_code=204)
    def delete_comment(owner_id: OwnerId, task_id: UUID, entry_id: UUID, revision: Annotated[int, Query(ge=1)],
                       user: User = Depends(current_user), db: Session = Depends(session)):
        entry = own_comment(db, user, owner_id, task_id, entry_id, revision)
        removed = source_disk_ids(db, entry.task_sequence, entry.id)
        remove_comment_activity(db, entry.id)
        db.delete(entry)
        commit_files(db, removed=removed)

    @router.get("/{owner_id}/{task_id}/entries/{entry_id}/file")
    def download(owner_id: OwnerId, task_id: UUID, entry_id: UUID,
                 user: User = Depends(current_user), db: Session = Depends(session)):
        query = entries_for(db, user, owner_id, task_id).where(TaskEntry.id == entry_id)
        row = db.execute(query.with_only_columns(TaskEntry.filename, TaskEntry.content, TaskEntry.disk_id)).one_or_none()
        if not row or not row.filename:
            raise HTTPException(404, "附件不存在或已撤回")
        if row.disk_id:
            return disk_response(db, row.disk_id, row.filename)
        return download_response(row.filename, row.content)

    @router.post("/{owner_id}/{task_id}/entries", response_model=TaskView, response_model_exclude_none=True)
    def post(owner_id: OwnerId, task_id: UUID, kind: Annotated[Action, Form()],
             version: Annotated[int, Form(ge=1)], request_id: Annotated[UUID, Form()],
             text: Annotated[str, Form(max_length=40000)] = "", file: UploadFile | None = None,
             attachment_ids: Annotated[list[UUID] | None, Form(max_length=50)] = None,
             mention_ids: Annotated[list[MemberId] | None, Form(max_length=500)] = None,
             user: User = Depends(current_user), db: Session = Depends(session)):
        return post_entry(db, user, owner_id, task_id, kind=kind, version=version,
                          request_id=request_id, text=text, file=file,
                          attachment_ids=attachment_ids, mention_ids=mention_ids)

    return router

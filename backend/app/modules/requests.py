from collections import defaultdict
from datetime import date
from time import time
from urllib.parse import quote
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import ForeignKey, or_, select
from sqlalchemy.orm import Mapped, Session, aliased, mapped_column, relationship

from app.core.database import Base
from app.modules.tasks import Assignment, Task, TaskProgress, task_stage
from app.modules.users.access import scope_ids
from app.modules.users.models import User


class CooperationRequest(Base):
    __tablename__ = "cooperation_requests"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    tenant_key: Mapped[str] = mapped_column(index=True)
    requester_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    requester: Mapped[User] = relationship(lazy="joined")
    origin_id: Mapped[str]
    origin_name: Mapped[str]
    title: Mapped[str]
    description: Mapped[str]
    priority: Mapped[str]
    due: Mapped[date]
    created_at: Mapped[float] = mapped_column(default=time)
    version: Mapped[int] = mapped_column(default=1)
    filename: Mapped[str | None]
    content: Mapped[bytes | None] = mapped_column(deferred=True)


class RequestPart(Base):
    __tablename__ = "request_parts"

    request_id: Mapped[UUID] = mapped_column(ForeignKey("cooperation_requests.id"), primary_key=True)
    target_id: Mapped[str] = mapped_column(primary_key=True)
    target_name: Mapped[str]
    due: Mapped[date]
    proposed_due: Mapped[date | None]
    reason: Mapped[str | None]
    status: Mapped[str] = mapped_column(default="pending")
    task_sequence: Mapped[int | None] = mapped_column(ForeignKey("tasks.sequence"), unique=True)


class RequestEvent(Base):
    __tablename__ = "request_events"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    request_id: Mapped[UUID] = mapped_column(ForeignKey("cooperation_requests.id"), index=True)
    actor_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    version: Mapped[int]
    kind: Mapped[str]
    target_id: Mapped[str | None]
    assignee_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    reason: Mapped[str | None]
    due: Mapped[date | None]
    created_at: Mapped[float] = mapped_column(default=time)


ACTIONS = {
    "accept": "接收了跨组需求", "reject": "驳回了跨组需求", "propose": "提议调整截止日期",
    "confirm": "确认了截止日期", "revise": "重新发起了跨组需求", "approve": "统一验收了跨组需求",
}


def visible_requests(user, scopes):
    query = select(CooperationRequest).where(CooperationRequest.tenant_key == user.tenant_key)
    if user.role == "captain":
        return query
    involved = (
        select(RequestPart.request_id)
        .outerjoin(Assignment, Assignment.task_sequence == RequestPart.task_sequence)
        .where(or_(RequestPart.target_id.in_(scopes), Assignment.assignee_id == user.id))
    )
    return query.where(or_(CooperationRequest.requester_id == user.id, CooperationRequest.origin_id.in_(scopes),
                           CooperationRequest.id.in_(involved)))


def find_request(db, user, scopes, request_id):
    item = db.scalar(visible_requests(user, scopes).filter_by(id=request_id))
    if not item:
        raise HTTPException(404, "需求不存在或无权查看。")
    return item


def parts_for(db, ids):
    query = (
        select(RequestPart, Task, TaskProgress, User)
        .outerjoin(Task, Task.sequence == RequestPart.task_sequence)
        .outerjoin(TaskProgress, TaskProgress.task_sequence == Task.sequence)
        .outerjoin(Assignment, Assignment.task_sequence == Task.sequence)
        .outerjoin(User, User.id == Assignment.assignee_id)
        .where(RequestPart.request_id.in_(ids)).order_by(RequestPart.target_id)
    )
    result = defaultdict(list)
    for row in db.execute(query):
        result[row.RequestPart.request_id].append(row)
    return result


def request_version(item, rows):
    # 退回、重交发生在任务接口，统一验收也要校验用户最后看到的各组成果版本。
    return item.version + sum(task.version - 1 for _, task, _, _ in rows if task)


def request_status(rows):
    if any(not task for _, task, _, _ in rows):
        return "pending"
    stages = {task_stage(task, progress) for _, task, progress, _ in rows}
    if stages == {"done"}:
        return "done"
    return "review" if stages == {"review"} else "doing"


def describe(item, rows, user, scopes):
    status = request_status(rows)
    manages = user.role == "captain" or user.id == item.requester_id
    parts = []
    for part, task, progress, assignee in rows:
        receiving = part.target_id in scopes
        parts.append(dict(
            target_id=part.target_id, target_name=part.target_name, status=part.status,
            due=part.due, proposed_due=part.proposed_due, reason=part.reason,
            task_id=task.id if task else None, task_version=task.version if task else None,
            stage=task_stage(task, progress) if task else None,
            assignee_id=assignee.id if assignee else None, assignee_name=assignee.name if assignee else None,
            can_open_task=bool(task and (manages or receiving or (assignee and user.id == assignee.id))),
            can_respond=False,
            can_revise=False,
        ))
    return dict(
        id=item.id, title=item.title, description=item.description, due=item.due, priority=item.priority,
        origin_id=item.origin_id, origin_name=item.origin_name, filename=item.filename,
        requester_id=item.requester_id, requester_name=item.requester.name, created_at=int(item.created_at * 1000),
        version=request_version(item, rows), status=status,
        can_approve=False, parts=parts,
    )


def details(db, item, user, scopes):
    result = describe(item, parts_for(db, [item.id])[item.id], user, scopes)
    assignee = aliased(User)
    events = (
        select(RequestEvent, User.name, assignee.name)
        .join(User, User.id == RequestEvent.actor_id)
        .outerjoin(assignee, assignee.id == RequestEvent.assignee_id)
        .where(RequestEvent.request_id == item.id).order_by(RequestEvent.version)
    )
    result["history"] = [dict(kind=event.kind, actor_name=actor, target_id=event.target_id,
                              reason=event.reason, due=event.due, assignee_name=name, time=int(event.created_at * 1000))
                         for event, actor, name in db.execute(events)]
    return result


def request_router(session, current_user):
    router = APIRouter(prefix="/api/requests")

    @router.get("")
    def listing(user: User = Depends(current_user), db: Session = Depends(session)):
        scopes = scope_ids(db, user)
        items = db.scalars(visible_requests(user, scopes).order_by(CooperationRequest.created_at.desc())).all()
        rows = parts_for(db, [item.id for item in items])
        return [describe(item, rows[item.id], user, scopes) for item in items]

    @router.get("/{request_id}")
    def detail(request_id: UUID, user: User = Depends(current_user), db: Session = Depends(session)):
        scopes = scope_ids(db, user)
        return details(db, find_request(db, user, scopes, request_id), user, scopes)

    @router.get("/{request_id}/file")
    def download(request_id: UUID, user: User = Depends(current_user), db: Session = Depends(session)):
        item = find_request(db, user, scope_ids(db, user), request_id)
        if not item.filename:
            raise HTTPException(404, "需求附件不存在。")
        return Response(item.content, media_type="application/octet-stream", headers={
            "Content-Disposition": "attachment; filename*=UTF-8''" + quote(item.filename, safe=""),
            "X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store",
        })

    @router.post("")
    @router.post("/{request_id}/actions")
    def retired(user: User = Depends(current_user)):
        raise HTTPException(409, "跨组需求已并入任务，请刷新页面后在任务管理中操作。")

    return router

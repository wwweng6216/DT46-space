from collections import defaultdict
from datetime import date
from time import time
from typing import Annotated, Literal
from urllib.parse import quote
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Form, HTTPException, Response, UploadFile
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import ForeignKey, or_, select
from sqlalchemy.orm import Mapped, Session, aliased, mapped_column, relationship

from app.core.database import Base
from app.modules.collaboration import LABELS, read_attachment
from app.modules.inbox import notify_group, record_task_changes
from app.modules.tasks import (
    Assignment, NewTask, Task, TaskEntry, TaskProgress, cancel_notices, save_assignment, task_snapshot, task_stage,
)
from app.modules.users.access import audit, department_map, group_leaders, member_in_group, scope_ids
from app.modules.users.models import DirectoryMember, User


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


class RequestAction(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    request_id: UUID
    version: int = Field(ge=1)
    kind: Literal["accept", "reject", "propose", "confirm", "revise", "approve"]
    target_id: str | None = None
    assignee_id: int | None = Field(default=None, gt=0, le=2**63 - 1)
    reason: str | None = Field(default=None, min_length=1, max_length=4000)
    due: date | None = None

    @model_validator(mode="after")
    def validate_action(self):
        if self.kind == "approve" and self.target_id is not None:
            raise ValueError("需求须统一验收。")
        if self.kind == "accept" and not self.assignee_id:
            raise ValueError("接收需求时请指定负责人。")
        if self.kind != "accept" and self.assignee_id is not None:
            raise ValueError("仅接收需求时可指派负责人。")
        if self.kind == "propose" and self.due is None:
            raise ValueError("请填写建议截止日期。")
        if self.kind not in ("propose", "revise") and self.due is not None:
            raise ValueError("仅协商或修改需求时可指定新的截止日期。")
        if self.kind in ("reject", "propose", "revise") and not self.reason:
            raise ValueError("请填写原因或修改说明。")
        return self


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


def can_review(item, rows, user):
    if user.id == item.requester_id:
        return True
    return user.role == "captain" and not any(assignee and assignee.id == user.id for _, _, _, assignee in rows)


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
            can_respond=receiving and part.status == "pending",
            can_revise=(manages or item.origin_id in scopes) and part.status in ("proposed", "rejected"),
        ))
    return dict(
        id=item.id, title=item.title, description=item.description, due=item.due, priority=item.priority,
        origin_id=item.origin_id, origin_name=item.origin_name, filename=item.filename,
        requester_id=item.requester_id, requester_name=item.requester.name, created_at=int(item.created_at * 1000),
        version=request_version(item, rows), status=status,
        can_approve=status == "review" and can_review(item, rows, user), parts=parts,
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


def notify_leaders(db, user, item, part, action):
    leaders = group_leaders(db, user.tenant_key, part.target_id)
    if not leaders:
        leaders = db.scalars(select(User).filter_by(tenant_key=user.tenant_key, active=True, role="captain")).all()
    notify_group(db, user, leaders, action, item.title, part.target_name, item.id)


def assign_task(db, user, item, part, assignee_id, notifications_enabled):
    from app.modules.research import Project, ProjectTask

    assignee = db.scalar(select(User).join(DirectoryMember).where(
        User.id == assignee_id, User.active, User.tenant_key == user.tenant_key,
    ))
    if not assignee or assignee.id == item.requester_id or not member_in_group(db, assignee, part.target_id):
        raise HTTPException(422, "请指派接收组内有效成员，负责人不能是发起人。")
    fields = NewTask(title=item.title, priority=item.priority, group=part.target_name,
                     due=part.due, assignee_id=assignee.id)
    task = Task(owner_id=item.requester_id, **fields.model_dump(exclude={"assignee_id", "shared"}))
    db.add(task)
    db.flush()
    part.task_sequence = task.sequence
    part.status = "accepted"
    save_assignment(db, task.sequence, item.requester, fields, notifications_enabled)
    if item.origin_id.startswith("project:"):
        project_id = int(item.origin_id.split(":")[1])
        if db.get(Project, project_id):
            db.add(ProjectTask(task_sequence=task.sequence, project_id=project_id, dispatched=False, vehicle_ids=[]))
    record_task_changes(db, user, None, task_snapshot(db, Task.sequence == task.sequence))


def approve_all(db, user, item, rows):
    if not can_review(item, rows, user):
        raise HTTPException(403, "仅发起人或未承担此需求任务的管理员可统一验收。")
    if request_status(rows) != "review":
        raise HTTPException(409, "所有接收组均提交成果后才能统一验收。")
    for _, task, progress, assignee in rows:
        before = task_snapshot(db, Task.sequence == task.sequence)
        task.done = True
        task.version += 1
        progress.stage = "todo"
        cancel_notices(db, task.sequence)
        entry = TaskEntry(id=uuid4(), task_sequence=task.sequence, author_id=user.id,
                          assignee_id=assignee.id, kind="approve", text="跨组需求统一验收通过")
        db.add(entry)
        after = task_snapshot(db, Task.sequence == task.sequence)
        record_task_changes(db, user, before, after, action=LABELS["approve"], entry_id=entry.id)


def respond(db, user, scopes, item, part, body, notifications_enabled):
    if body.kind in ("confirm", "revise"):
        if user.role != "captain" and user.id != item.requester_id and item.origin_id not in scopes:
            raise HTTPException(403, "仅发起方可确认或调整需求。")
        if part.status not in ("proposed", "rejected") or (body.kind == "confirm" and part.status != "proposed"):
            raise HTTPException(409, "当前状态无法确认或调整需求。")
        part.due = part.proposed_due if body.kind == "confirm" else body.due or part.due
        part.proposed_due = None
        part.reason = body.reason
        part.status = "pending"
        notify_leaders(db, user, item, part, ACTIONS[body.kind])
        return
    if part.target_id not in scopes:
        raise HTTPException(403, "仅接收组负责人或管理员可响应需求。")
    if part.status != "pending":
        raise HTTPException(409, "该组已响应，请刷新需求。")
    if body.kind == "accept":
        assign_task(db, user, item, part, body.assignee_id, notifications_enabled)
        return
    part.reason = body.reason
    part.proposed_due = body.due
    part.status = "proposed" if body.kind == "propose" else "rejected"
    recipients = [item.requester] + group_leaders(db, item.tenant_key, item.origin_id)
    notify_group(db, user, recipients, ACTIONS[body.kind], item.title, part.target_name, item.id)


def request_router(session, current_user, notifications_enabled):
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

    @router.post("", status_code=201)
    def create(id: Annotated[UUID, Form()], title: Annotated[str, Form(max_length=80)],
               description: Annotated[str, Form(max_length=4000)], priority: Annotated[Literal["高", "中", "低"], Form()],
               due: Annotated[date, Form()], target_ids: Annotated[list[str], Form()],
               origin_id: Annotated[str, Form()] = "",
               project_id: Annotated[int | None, Form(gt=0, le=2**63 - 1)] = None,
               file: UploadFile | None = None, user: User = Depends(current_user), db: Session = Depends(session)):
        from app.modules.research import ProjectMember, get_project

        scopes = scope_ids(db, user)
        groups = department_map(db, user.tenant_key)
        if project_id is not None:
            project = get_project(db, user, project_id)
            member = db.get(ProjectMember, (project_id, user.id))
            if user.role != "captain" and not (member and member.lead and db.get(DirectoryMember, user.id)):
                raise HTTPException(403, "仅项目负责人或管理员可发起项目需求。")
            origin_id = f"project:{project_id}"
            origin_name = project.name
        else:
            if origin_id not in scopes:
                raise HTTPException(403, "仅发起组负责人或管理员可发起需求。")
            origin_name = groups[origin_id].name
        targets = set(target_ids)
        if not targets or origin_id in targets or len(targets) != len(target_ids) or not targets <= groups.keys():
            raise HTTPException(422, "请选择一个或多个不同于发起组的有效接收组。")
        if not title.strip() or not description.strip():
            raise HTTPException(422, "请填写需求标题和说明。")
        filename, content = read_attachment(file)
        fields = dict(tenant_key=user.tenant_key, requester_id=user.id, title=title.strip(), description=description.strip(),
                      priority=priority, due=due, origin_id=origin_id, filename=filename, content=content)
        previous = db.get(CooperationRequest, id)
        if previous:
            existing = set(db.scalars(select(RequestPart.target_id).filter_by(request_id=id)))
            if existing != targets or any(getattr(previous, key) != value for key, value in fields.items()):
                raise HTTPException(409, "需求编号重复，请重新发起。")
            return details(db, previous, user, scopes)
        item = CooperationRequest(id=id, origin_name=origin_name, **fields)
        db.add(item)
        db.flush()
        for target in target_ids:
            part = RequestPart(request_id=id, target_id=target, target_name=groups[target].name, due=due)
            db.add(part)
            notify_leaders(db, user, item, part, "发起了跨组需求")
        audit(db, user, "发起了跨组需求", f"{item.title} · {item.id}")
        result = details(db, item, user, scopes)
        db.commit()
        return result

    @router.post("/{request_id}/actions")
    def action(request_id: UUID, body: RequestAction,
               user: User = Depends(current_user), db: Session = Depends(session)):
        scopes = scope_ids(db, user)
        item = find_request(db, user, scopes, request_id)
        event = dict(request_id=item.id, actor_id=user.id, **body.model_dump(exclude={"request_id"}))
        previous = db.get(RequestEvent, body.request_id)
        if previous:
            if any(getattr(previous, key) != value for key, value in event.items()):
                raise HTTPException(409, "操作编号重复，请重新提交。")
            return details(db, item, user, scopes)
        rows = parts_for(db, [item.id])[item.id]
        if request_version(item, rows) != body.version:
            raise HTTPException(409, "需求或任务进度已变化，请刷新后重试。")
        if body.kind == "approve":
            approve_all(db, user, item, rows)
        else:
            part = next((row.RequestPart for row in rows if row.RequestPart.target_id == body.target_id), None)
            if not part:
                raise HTTPException(422, "请选择此需求的接收组。")
            respond(db, user, scopes, item, part, body, notifications_enabled)
        db.add(RequestEvent(id=body.request_id, **event))
        item.version += 1
        audit(db, user, ACTIONS[body.kind], f"{item.title} · {item.id}")
        result = details(db, item, user, scopes)
        db.commit()
        return result

    return router

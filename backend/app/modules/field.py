from time import time
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import Field, HttpUrl, StrictBool
from sqlalchemy import JSON, ForeignKey, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.core.database import Base
from app.modules.research import (
    Id, Name, Project, ProjectChange, ProjectTask, Registration, ResearchInput, Season, VehicleLog,
    advance_version, change_project, finish, get_project, project_owner, project_registration, require_team, validate_vehicles,
)
from app.modules.tasks import Task, task_views
from app.modules.users.models import DirectoryMember, User


class FieldSession(Base):
    __tablename__ = "field_sessions"

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"), index=True)
    actor_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    starts_at: Mapped[int]
    participant_ids: Mapped[list[int]] = mapped_column(JSON)
    vehicle_ids: Mapped[list[int]] = mapped_column(JSON)
    items: Mapped[str]
    document_url: Mapped[str]
    result: Mapped[str] = mapped_column(default="")


class Fault(Base):
    __tablename__ = "vehicle_faults"

    id: Mapped[int] = mapped_column(primary_key=True)
    vehicle_id: Mapped[int] = mapped_column(ForeignKey("vehicle_registrations.id"), index=True)
    session_id: Mapped[int | None] = mapped_column(ForeignKey("field_sessions.id"))
    description: Mapped[str]
    status: Mapped[str] = mapped_column(default="quick")
    module: Mapped[str] = mapped_column(default="")
    severity: Mapped[str | None]
    owner_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    reproduction: Mapped[str] = mapped_column(default="")
    task_sequence: Mapped[int | None] = mapped_column(
        ForeignKey("project_tasks.task_sequence", ondelete="SET NULL"), index=True,
    )


class FaultEvent(Base):
    __tablename__ = "fault_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    fault_id: Mapped[int] = mapped_column(ForeignKey("vehicle_faults.id"), index=True)
    actor_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[float] = mapped_column(default=time)
    kind: Mapped[str]
    note: Mapped[str]


Detail = Annotated[str, Field(min_length=1, max_length=2000)]


class SessionPlan(ProjectChange):
    starts_at: int = Field(gt=0, le=253402300799999, strict=True)
    participant_ids: list[Id] = Field(min_length=1)
    vehicle_ids: list[Id] = Field(default_factory=list)
    items: Detail
    document_url: Annotated[HttpUrl, Field(max_length=2048)] | Literal[""] = ""


class SessionResult(ProjectChange):
    result: Detail


class QuickFault(ProjectChange):
    vehicle_id: Id | None = None
    session_id: Id | None = None
    description: Detail


class RepairTask(ResearchInput):
    owner_id: Id
    task_id: UUID


class Ticket(ProjectChange):
    module: Name
    severity: Literal["normal", "critical"]
    owner_id: Id
    reproduction: Detail
    task: RepairTask | None = None


class Fix(ProjectChange):
    solution: Detail


class Retest(ProjectChange):
    passed: StrictBool
    evidence: Detail


def active_critical_faults():
    return select(Fault).where(Fault.severity == "critical", Fault.status != "closed")


def log_critical_status(db, user, vehicle_id):
    # 有多张工单时，优先显示尚未修复的关键故障和对应负责人。
    current = db.scalar(active_critical_faults().filter_by(vehicle_id=vehicle_id).order_by(
        (Fault.status == "open").desc(), Fault.id.desc(),
    ).limit(1))
    if current:
        status = "blocked" if current.status == "open" else "retest"
        note = f"关键故障 #{current.id} · {current.module} · {current.description}"
    else:
        status = "pending"
        note = "关键故障已全部复测通过，等待确认车况。"
    db.add(VehicleLog(registration_id=vehicle_id, actor_id=user.id, status=status, note=note,
                      owner_id=current.owner_id if current else None))


def record_event(db, user, project, fault, kind, note):
    actions = {"quick": "快记故障", "open": "升级工单", "edit": "编辑工单",
               "fix": "提交修复", "pass": "复测通过", "fail": "复测失败"}
    db.add(FaultEvent(fault_id=fault.id, actor_id=user.id, kind=kind, note=note))
    if fault.severity == "critical":
        log_critical_status(db, user, fault.vehicle_id)
    return finish(db, user, project, actions[kind], f"故障 #{fault.id} · {note}")


def get_fault(db, user, project_id, fault_id):
    fault = db.scalar(select(Fault).join(Registration).join(Project).join(Season).where(
        Season.tenant_key == user.tenant_key, Registration.project_id == project_id, Fault.id == fault_id,
    ))
    if not fault:
        raise HTTPException(404, "本项目中没有该故障。")
    return fault


def get_session(db, project_id, session_id):
    plan = db.get(FieldSession, session_id)
    if not plan or plan.project_id != project_id:
        raise HTTPException(404, "本项目中没有该联调记录。")
    return plan


def repair_sequence(db, user, project_id, task):
    sequence = db.scalar(select(Task.sequence).join(ProjectTask, ProjectTask.task_sequence == Task.sequence)
                         .where(ProjectTask.project_id == project_id, Task.owner_id == task.owner_id,
                                Task.id == task.task_id))
    if sequence is None or not next(task_views(db, user, sequence), None):
        raise HTTPException(404, "修复任务不存在或不可见。")
    return sequence


def project_faults(db, user, rows):
    faults = {}
    visible = {}
    sequences = {f.task_sequence for f in rows if f.task_sequence is not None}
    if sequences:
        for sequence, view in task_views(db, user, sequences=sequences, include_managed=True):
            visible[sequence] = dict(owner_id=view.sender_id or user.id, task_id=view.id)
    for fault in rows:
        faults[fault.id] = dict(
            id=fault.id, vehicle_id=fault.vehicle_id, session_id=fault.session_id, description=fault.description,
            status=fault.status, module=fault.module, severity=fault.severity, owner_id=fault.owner_id,
            reproduction=fault.reproduction, task=visible.get(fault.task_sequence), history=[],
        )
    if faults:
        events = (select(FaultEvent, User.name).join(User)
                  .where(FaultEvent.fault_id.in_(faults)).order_by(FaultEvent.id))
        for event, actor in db.execute(events):
            faults[event.fault_id]["history"].append(dict(
                kind=event.kind, actor=actor, created_at=int(event.created_at * 1000), note=event.note,
            ))
    return list(faults.values())


def field_router(session, current_user):
    router = APIRouter(prefix="/api/research/projects/{project_id}")

    @router.get("/field")
    def field(project_id: Id, view: Literal["faults", "sessions", "logs"] = "faults",
              offset: int = Query(0, ge=0, le=2**63 - 1), version: Id | None = None,
              user: User = Depends(current_user), db: Session = Depends(session)) -> dict:
        db.connection().exec_driver_sql("BEGIN")
        require_team(db, user)
        project = get_project(db, user, project_id)
        if offset and version != project.version:
            raise HTTPException(409, "现场记录有更新，请重新加载。")
        result = dict(version=project.version, next=None, faults=[], sessions=[], logs=[])
        limit = 20

        def page(statement):
            rows = db.execute(statement.offset(offset).limit(limit + 1)).all()
            if len(rows) > limit:
                result["next"] = offset + limit
            return rows[:limit]

        if view == "faults":
            statement = (select(Fault).join(Registration).where(Registration.project_id == project_id)
                         .order_by(Fault.status == "closed", Fault.id.desc()))
            result["faults"] = project_faults(db, user, [fault for fault, in page(statement)])
        elif view == "sessions":
            statement = select(FieldSession, User.name).join(User).where(
                FieldSession.project_id == project_id,
            ).order_by(FieldSession.starts_at.desc(), FieldSession.id.desc())
            sessions = {
                s.id: dict(id=s.id, actor=actor, starts_at=s.starts_at, vehicle_ids=s.vehicle_ids,
                           participant_ids=s.participant_ids, items=s.items, document_url=s.document_url,
                           result=s.result, issues=[]) for s, actor in page(statement)
            }
            if sessions:
                issues = select(Fault.session_id, Fault.id, Fault.vehicle_id, Fault.description, Fault.status).where(
                    Fault.session_id.in_(sessions),
                ).order_by(Fault.id.desc())
                for session_id, fault_id, car, description, status in db.execute(issues):
                    sessions[session_id]["issues"].append(dict(id=fault_id, vehicle_id=car,
                                                              description=description, status=status))
            result["sessions"] = list(sessions.values())
        else:
            statement = (select(VehicleLog, User.name).join(Registration).join(User, User.id == VehicleLog.actor_id)
                         .where(Registration.project_id == project_id).order_by(VehicleLog.id.desc()))
            result["logs"] = [
                dict(vehicle_id=log.registration_id, status=log.status, owner_id=log.owner_id,
                     note=log.note, actor=actor, created_at=int(log.created_at * 1000))
                for log, actor in page(statement)
            ]
        return result

    @router.post("/sessions")
    def schedule(project_id: Id, body: SessionPlan, user: User = Depends(current_user), db: Session = Depends(session)):
        project = change_project(db, user, project_id, body)
        validate_vehicles(db, project_id, body.vehicle_ids)
        members = db.scalars(select(User.id).join(DirectoryMember).where(
            User.tenant_key == user.tenant_key, User.active, User.id.in_(body.participant_ids),
        )).all()
        if len(members) != len(body.participant_ids):
            raise HTTPException(422, "请选择不重复的在队成员。")
        plan = FieldSession(project_id=project_id, actor_id=user.id, **body.model_dump(mode="json", exclude={"version"}))
        db.add(plan)
        db.flush()
        return finish(db, user, project, "安排联调", f"联调 #{plan.id} · {plan.items}")

    @router.post("/sessions/{session_id}/result")
    def result(project_id: Id, session_id: Id, body: SessionResult,
               user: User = Depends(current_user), db: Session = Depends(session)):
        project = change_project(db, user, project_id, body)
        plan = get_session(db, project_id, session_id)
        if plan.result:
            raise HTTPException(409, "本次联调已记录结果。")
        plan.result = body.result
        return finish(db, user, project, "记录联调结果", f"联调 #{plan.id} · {plan.result}")

    @router.post("/faults")
    def report(project_id: Id, body: QuickFault, user: User = Depends(current_user), db: Session = Depends(session)):
        require_team(db, user)
        project = get_project(db, user, project_id)
        advance_version(project, body)
        if body.vehicle_id is not None:
            validate_vehicles(db, project_id, [body.vehicle_id])
        if body.session_id is not None:
            plan = get_session(db, project_id, body.session_id)
            if body.vehicle_id is not None and body.vehicle_id not in plan.vehicle_ids:
                raise HTTPException(422, "请选择本次联调的车辆。")
        registration = body.vehicle_id or project_registration(db, user, project_id)
        fault = Fault(vehicle_id=registration, session_id=body.session_id, description=body.description)
        db.add(fault)
        db.flush()
        return record_event(db, user, project, fault, "quick", body.description)

    @router.put("/faults/{fault_id}")
    def ticket(project_id: Id, fault_id: Id, body: Ticket,
               user: User = Depends(current_user), db: Session = Depends(session)):
        project = change_project(db, user, project_id, body)
        fault = get_fault(db, user, project_id, fault_id)
        if fault.status not in ("quick", "open"):
            raise HTTPException(409, "只能编辑快记或待修复工单。")
        if fault.severity == "critical" and body.severity != "critical":
            raise HTTPException(409, "关键故障需要复测通过后关闭。")
        owner = project_owner(db, user, project_id, body.owner_id)
        if body.task:
            fault.task_sequence = repair_sequence(db, user, project_id, body.task)
        elif "task" in body.model_fields_set and fault.task_sequence is not None:
            # 看不到原任务时，编辑表单中的空值不能移除原关联。
            if next(task_views(db, user, fault.task_sequence), None):
                fault.task_sequence = None
        kind = "open" if fault.status == "quick" else "edit"
        fault.status = "open"
        fault.module, fault.severity = body.module, body.severity
        fault.owner_id, fault.reproduction = owner.id, body.reproduction
        severity = "关键" if body.severity == "critical" else "一般"
        note = f"{body.module} · {severity} · {owner.name} · {body.reproduction}"
        return record_event(db, user, project, fault, kind, note)

    @router.post("/faults/{fault_id}/fix")
    def fix(project_id: Id, fault_id: Id, body: Fix,
            user: User = Depends(current_user), db: Session = Depends(session)):
        require_team(db, user)
        fault = get_fault(db, user, project_id, fault_id)
        project = change_project(db, user, project_id, body, fault_owner_id=fault.owner_id)
        if fault.status != "open":
            raise HTTPException(409, "仅待修复工单可提交修复方案。")
        fault.status = "retest"
        return record_event(db, user, project, fault, "fix", body.solution)

    @router.post("/faults/{fault_id}/retest")
    def retest(project_id: Id, fault_id: Id, body: Retest,
               user: User = Depends(current_user), db: Session = Depends(session)):
        project = change_project(db, user, project_id, body)
        fault = get_fault(db, user, project_id, fault_id)
        if fault.status != "retest":
            raise HTTPException(409, "请先提交修复方案。")
        fault.status = "closed" if body.passed else "open"
        return record_event(db, user, project, fault, "pass" if body.passed else "fail", body.evidence)

    return router

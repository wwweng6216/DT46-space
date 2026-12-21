from datetime import date, datetime, time, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.modules.daily import beijing_day
from app.modules.field import Fault, FaultEvent, FieldSession
from app.modules.planning import Dependency, plan
from app.modules.research import (
    Project, ProjectMember, ProjectTask, Registration, Season, Vehicle, active_projects, linked_sequence,
    project_task_views, require_team,
)
from app.modules.tasks import Assignment, Task, TaskEntry
from app.modules.users.models import User


BEIJING = timezone(timedelta(hours=8))


def monday(day):
    return day - timedelta(days=day.weekday())


def projects_for(db, user):
    projects = select(Project).join(Season).where(active_projects(), Season.tenant_key == user.tenant_key)
    if user.role != "captain":
        projects = projects.join(ProjectMember).where(ProjectMember.user_id == user.id)
    return {p.id: p for p in db.scalars(projects.order_by(Project.id.desc()))}


def weekly_report(db, user, start):
    end = start + timedelta(days=7)
    since = datetime.combine(start, time.min, BEIJING).timestamp()
    until = datetime.combine(end, time.min, BEIJING).timestamp()
    projects = projects_for(db, user)
    report = dict(start=start, end=end - timedelta(days=1), projects=[])
    if not projects:
        return report
    groups = {pid: dict(id=pid, name=p.name, accepted=0, sessions=0, passed=0, failed=0, records=[])
              for pid, p in projects.items()}

    # 只算当前分配下最后一次验收，重开未结的任务不计入已交付。
    latest = func.max(TaskEntry.created_at)
    approved = (select(ProjectTask.task_sequence, ProjectTask.project_id, latest)
                .select_from(ProjectTask).join(Task, Task.sequence == linked_sequence())
                .join(Assignment, Assignment.task_sequence == Task.sequence)
                .join(TaskEntry, TaskEntry.task_sequence == Task.sequence)
                .where(ProjectTask.project_id.in_(projects), Task.done, TaskEntry.kind == "approve",
                       TaskEntry.assignee_id == Assignment.assignee_id)
                .group_by(ProjectTask.task_sequence, ProjectTask.project_id)
                .having(latest >= since, latest < until))
    accepted = {sequence: (pid, at) for sequence, pid, at in db.execute(approved)}
    if accepted:
        for sequence, task in project_task_views(db, user, ProjectTask.task_sequence.in_(accepted)).items():
            pid, at = accepted[sequence]
            groups[pid]["accepted"] += 1
            groups[pid]["records"].append(dict(kind="task", at=int(at * 1000), title=task.title,
                                               owner_id=task.sender_id or user.id, task_id=task.id))

    sessions = select(FieldSession).where(FieldSession.project_id.in_(projects), FieldSession.result != "",
                                          FieldSession.starts_at >= since * 1000, FieldSession.starts_at < until * 1000)
    for item in db.scalars(sessions):
        group = groups[item.project_id]
        group["sessions"] += 1
        group["records"].append(dict(kind="session", id=item.id, at=item.starts_at, title=item.items,
                                     note=item.result, url=item.document_url))
    retests = (select(Registration.project_id, Fault.id, Fault.description, FaultEvent)
               .select_from(FaultEvent).join(Fault).join(Registration)
               .where(Registration.project_id.in_(projects), FaultEvent.kind.in_(("pass", "fail")),
                      FaultEvent.created_at >= since, FaultEvent.created_at < until))
    for pid, fault_id, title, event in db.execute(retests):
        group = groups[pid]
        group["passed" if event.kind == "pass" else "failed"] += 1
        group["records"].append(dict(kind=event.kind, id=fault_id, at=int(event.created_at * 1000),
                                     title=title, note=event.note))
    for group in groups.values():
        if group["records"]:
            group["records"].sort(key=lambda row: row["at"], reverse=True)
            report["projects"].append(group)
    return report


def risks(db, user):
    projects = projects_for(db, user)
    if not projects:
        return []
    managers = set(projects) if user.role == "captain" else set(db.scalars(
        select(ProjectMember.project_id).where(ProjectMember.project_id.in_(projects),
            ProjectMember.user_id == user.id, ProjectMember.access == "manage")
    ))
    entries = []
    # 现场负责人处理修复，项目管理者处理复测。普通成员仅接收自己的待修复项。
    faults = (select(Registration.project_id, Vehicle.code, Fault)
              .select_from(Fault).join(Registration).join(Vehicle)
              .where(Registration.project_id.in_(projects), Fault.severity == "critical", Fault.status != "closed")
              .order_by(Fault.id))
    for pid, code, fault in db.execute(faults):
        if pid not in managers and (fault.owner_id != user.id or fault.status != "open"):
            continue
        entries.append(dict(project_id=pid, project=projects[pid].name, kind="fault", id=fault.id,
                            title=f"{code} · {fault.description}" if code else fault.description, owner_id=fault.owner_id,
                            reason="待复测" if fault.status == "retest" else "关键故障待修复"))

    # 和甘特图共用裁剪后的依赖图。只提醒有前置关系且计划受影响的项。
    linked = select(ProjectTask.project_id).join(Dependency, Dependency.source == ProjectTask.task_sequence).where(
        ProjectTask.project_id.in_(managers)).distinct().order_by(ProjectTask.project_id)
    for pid in db.scalars(linked):
        schedule = plan(db, user, projects[pid])
        for kind in ("tasks", "milestones", "checkpoints"):
            for row in schedule[kind]:
                if not row["predecessors"] or not row["risks"]:
                    continue
                entries.append(dict(project_id=pid, project=projects[pid].name, kind=kind,
                                    id=row["sequence"] if kind == "tasks" else row["id"],
                                    title=row.get("title") or row.get("name"),
                                    reason="、".join(row["risks"]), due=row.get("due") or row.get("planned"),
                                    predecessors=row["predecessors"]))
    return entries


def report_router(session, current_user):
    router = APIRouter(prefix="/api/research")

    @router.get("/weekly")
    def weekly(week: date | None = None, user: User = Depends(current_user), db: Session = Depends(session)) -> dict:
        today = beijing_day()
        if week and not date(1970, 1, 1) <= week <= today:
            raise HTTPException(422, "请选择有效的周报日期。")
        db.connection().exec_driver_sql("BEGIN")
        require_team(db, user)
        return weekly_report(db, user, monday(week or today))

    @router.get("/risks")
    def current_risks(user: User = Depends(current_user), db: Session = Depends(session)) -> list:
        db.connection().exec_driver_sql("BEGIN")
        require_team(db, user)
        return risks(db, user)

    return router

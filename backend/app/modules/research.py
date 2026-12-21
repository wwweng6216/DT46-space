from datetime import date
from time import time
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy import JSON, ForeignKey, UniqueConstraint, delete, func, select, update
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.core.database import Base
from app.modules.inbox import Activity
from app.modules.tasks import (
    NewTask, Task, can_manage, dispatch_project_task, notify_project_leaders, project_group, task_snapshot, task_views,
)
from app.modules.users.access import audit
from app.modules.users.models import DirectoryMember, User


class Season(Base):
    __tablename__ = "seasons"
    __table_args__ = (UniqueConstraint("tenant_key", "name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_key: Mapped[str]
    name: Mapped[str]


class Project(Base):
    __tablename__ = "projects"
    __table_args__ = (UniqueConstraint("season_id", "name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    season_id: Mapped[int] = mapped_column(ForeignKey("seasons.id"))
    name: Mapped[str]
    version: Mapped[int] = mapped_column(default=1)


class ProjectTrash(Base):
    __tablename__ = "project_trash"

    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"), primary_key=True)
    deleted_at: Mapped[int]


class RetiredProjectId(Base):
    __tablename__ = "retired_project_ids"

    id: Mapped[int] = mapped_column(primary_key=True)


def active_projects():
    return Project.id.not_in(select(ProjectTrash.project_id))


class ProjectMember(Base):
    __tablename__ = "project_members"

    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    access: Mapped[str]
    lead: Mapped[bool]


class ProjectRole(Base):
    __tablename__ = "project_roles"
    __table_args__ = (UniqueConstraint("project_id", "discipline", "user_id"),)

    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True)
    position: Mapped[int] = mapped_column(primary_key=True)
    discipline: Mapped[str]
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))


class Vehicle(Base):
    __tablename__ = "vehicles"
    __table_args__ = (UniqueConstraint("tenant_key", "code"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_key: Mapped[str]
    code: Mapped[str]


class Registration(Base):
    __tablename__ = "vehicle_registrations"
    __table_args__ = (UniqueConstraint("project_id", "vehicle_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"))
    vehicle_id: Mapped[int] = mapped_column(ForeignKey("vehicles.id"))


class VehicleLog(Base):
    __tablename__ = "vehicle_logs"

    id: Mapped[int] = mapped_column(primary_key=True)
    registration_id: Mapped[int] = mapped_column(ForeignKey("vehicle_registrations.id"), index=True)
    status: Mapped[str]
    note: Mapped[str]
    owner_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    actor_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[float] = mapped_column(default=time)


class Milestone(Base):
    __tablename__ = "milestones"
    __table_args__ = (UniqueConstraint("project_id", "name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"))
    name: Mapped[str]
    planned: Mapped[date]
    actual: Mapped[date | None]


class ProjectTask(Base):
    __tablename__ = "project_tasks"

    # 撤回分配变回私人任务时，同时移除项目关联。
    task_sequence: Mapped[int] = mapped_column(
        ForeignKey("task_assignments.task_sequence", ondelete="CASCADE"), primary_key=True,
    )
    # 合并的跨组需求可涉及多个项目。每个项目保留独立的排期、依赖与故障外键。
    parent_sequence: Mapped[int | None] = mapped_column(ForeignKey("tasks.sequence", ondelete="CASCADE"))
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"), index=True)
    dispatched: Mapped[bool]
    vehicle_ids: Mapped[list[int]] = mapped_column(JSON, default=list)


def linked_sequence():
    return func.coalesce(ProjectTask.parent_sequence, ProjectTask.task_sequence)


def project_task_views(db, user, *filters):
    # 对外展示统一任务，排期、故障和统计仍用各自项目内的关联序号。
    links = dict(db.execute(select(ProjectTask.task_sequence, linked_sequence()).where(*filters)).all())
    if not links:
        return {}
    views = dict(task_views(db, user, sequences=set(links.values()), include_managed=True))
    return {sequence: views[target] for sequence, target in links.items() if target in views}


Id = Annotated[int, Field(gt=0, le=2**63 - 1)]
Name = Annotated[str, Field(min_length=1, max_length=80)]
Access = Literal["coordinate", "dispatch", "manage"]
ACCESS_NAMES = {"coordinate": "协调", "dispatch": "派发", "manage": "项目管理"}


class ResearchInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class NewSeason(ResearchInput):
    name: Name


class NewProject(NewSeason):
    season_id: Id


class ProjectChange(ResearchInput):
    version: Id


class MemberChange(ProjectChange):
    access: Access | None
    lead: StrictBool = False


class DisciplineLead(ResearchInput):
    discipline: str = Field(min_length=1, max_length=32)
    user_id: Id


class ProjectGrant(ResearchInput):
    user_id: Id
    access: Access | None


class ProjectTeam(ResearchInput):
    lead_id: Id | None
    roles: list[DisciplineLead] = Field(max_length=64)
    changes: list[ProjectGrant] = Field(max_length=500)


class ProjectEdit(ProjectChange):
    name: Name
    team: ProjectTeam | None = None


class NewVehicle(ProjectChange):
    code: str = Field(min_length=1, max_length=40)


class VehicleChange(ProjectChange):
    status: Literal["pending", "blocked", "retest", "ready"]
    note: str = Field(default="", max_length=1000)
    owner_id: Id | None = None


class MilestoneChange(ProjectChange):
    name: Name
    planned: date
    actual: date | None = None


class TaskScopeChange(ProjectChange):
    vehicle_ids: list[Id] = Field(default_factory=list)


class TaskLink(TaskScopeChange):
    owner_id: Id
    task_id: UUID
    task_version: Id


class Dispatch(TaskScopeChange):
    id: UUID
    title: Name
    group: Name
    priority: Literal["高", "中", "低"]
    due: date
    assignee_id: Id


def get_project(db, user, project_id):
    project = db.scalar(select(Project).join(Season).where(
        Project.id == project_id, Season.tenant_key == user.tenant_key, active_projects(),
    ))
    if project is None:
        raise HTTPException(404, "项目不存在。")
    return project


def require_captain(user):
    if user.role != "captain":
        raise HTTPException(403, "仅管理员可设置赛季、项目、参赛车辆与授权。")


def require_team(db, user):
    if user.role != "captain" and not db.get(DirectoryMember, user.id):
        raise HTTPException(403, "请先同步飞书成员。")


def advance_version(project, body):
    # current_user 在读取权限前已取得 SQLite 写锁。
    if project.version != body.version:
        raise HTTPException(409, "项目已变更，请刷新后重试。")
    project.version += 1


def take_from_trash(db, user, project_id, body):
    require_captain(user)
    item = db.scalar(select(Project).join(Season).join(ProjectTrash).where(
        Project.id == project_id, Season.tenant_key == user.tenant_key,
    ))
    if not item:
        raise HTTPException(404, "回收站中没有该项目。")
    advance_version(item, body)
    db.execute(delete(ProjectTrash).where(ProjectTrash.project_id == project_id))
    return item


def change_project(db, user, project_id, body, *, dispatch=False, fault_owner_id=None):
    project = get_project(db, user, project_id)
    if user.role != "captain":
        member = db.get(ProjectMember, (project_id, user.id))
        if not member or not db.get(DirectoryMember, user.id) or not (
            member.access == "manage" or (dispatch and member.access == "dispatch") or user.id == fault_owner_id
        ):
            raise HTTPException(403, "没有此项目的操作权限。")
    advance_version(project, body)
    return project


def finish(db, user, item, action, detail="", target=None):
    label = f"{item.name} (#{item.id})"
    audit(db, user, action, f"{label} · {detail}" if detail else label, target)
    result = {"id": item.id}
    db.commit()
    return result


def member_for(db, user, user_id):
    member = db.scalar(select(User).join(DirectoryMember).where(
        User.tenant_key == user.tenant_key, User.active, User.id == user_id,
    ))
    if not member:
        raise HTTPException(404, "成员不存在或已停用。")
    return member


def project_owner(db, user, project_id, owner_id):
    owner = member_for(db, user, owner_id)
    if not db.get(ProjectMember, (project_id, owner_id)):
        raise HTTPException(422, "请选择项目内的负责人。")
    return owner


def can_request_for_project(db, user, project_id):
    if user.role == "captain":
        return True
    if not db.get(DirectoryMember, user.id):
        return False
    member = db.get(ProjectMember, (project_id, user.id))
    if not member:
        return False
    if member.lead:
        return True
    return db.scalar(select(ProjectRole.user_id).filter_by(project_id=project_id, user_id=user.id)) is not None


def prepare_project_task(db, user, sequence, body):
    project = get_project(db, user, body.project_id)
    member = db.get(ProjectMember, (project.id, user.id))
    dispatch = user.role == "captain" or (
        member is not None and member.access in ("dispatch", "manage")
        and db.get(DirectoryMember, user.id) is not None
    )
    unrestricted = can_request_for_project(db, user, project.id)
    if not unrestricted and not dispatch:
        raise HTTPException(403, "无权向该项目添加任务。")
    if body.project_version is not None:
        advance_version(project, ProjectChange(version=body.project_version))
    elif not unrestricted:
        raise HTTPException(409, "请从兵种项目打开新建任务。")

    # 项目负责人可以跨组安排任务，只有项目内派发才授予项目管理员排期权限。
    group_id = None
    if dispatch and body.project_version is not None:
        group_id = project_group(db, user, body.assignee_id, body.group, project.id, required=not unrestricted)
    if not unrestricted and body.executor_ids:
        members = set(db.scalars(select(ProjectMember.user_id).filter_by(project_id=project.id)))
        if not set(body.executor_ids) <= members:
            raise HTTPException(403, "执行人须属于本项目。")
    if group_id:
        notify_project_leaders(db, user, body, group_id, sequence)
    audit(db, user, "新建研发任务", f"{project.name} (#{project.id}) · {body.title}")
    return ProjectTask(task_sequence=sequence, project_id=project.id, dispatched=group_id is not None, vehicle_ids=[])


def update_project_team(db, user, project, team):
    pairs = {(role.discipline.casefold(), role.user_id) for role in team.roles}
    if len(pairs) != len(team.roles):
        raise HTTPException(422, "同一分工中不能重复选择同一成员。")
    if any(role.discipline in {"总负责人", "项目总负责人"} for role in team.roles):
        raise HTTPException(422, "请在项目总负责人一栏设置总负责人。")
    changes = {grant.user_id: grant.access for grant in team.changes}
    if len(changes) != len(team.changes):
        raise HTTPException(422, "请勿重复设置同一成员的权限。")
    owners = {role.user_id for role in team.roles}
    if team.lead_id:
        owners.add(team.lead_id)
    ids = owners.union(changes)
    names = dict(db.execute(select(User.id, User.name).join(DirectoryMember).where(
        User.tenant_key == user.tenant_key, User.active, User.id.in_(ids),
    )).all())
    if names.keys() != ids:
        raise HTTPException(404, "成员不存在或已停用，请刷新后重新选择。")

    members = {m.user_id: m for m in db.scalars(select(ProjectMember).filter_by(project_id=project.id))}
    details = []
    for uid, access in changes.items():
        if access is None:
            if uid in owners or uid not in members:
                raise HTTPException(422, "请检查移出的成员及其负责的分工。")
            db.delete(members.pop(uid))
        elif uid in members:
            members[uid].access = access
        else:
            members[uid] = ProjectMember(project_id=project.id, user_id=uid, access=access)
            db.add(members[uid])
        details.append(f"{names[uid]} (#{uid}) → {ACCESS_NAMES.get(access, '移出项目')}")
    if not owners.issubset(members):
        raise HTTPException(422, "请将负责人加入项目成员。")
    for member in members.values():
        member.lead = member.user_id == team.lead_id
    if team.lead_id:
        details.append(f"总负责人：{names[team.lead_id]} (#{team.lead_id})")
    else:
        details.append("暂未指定总负责人")
    db.execute(delete(ProjectRole).where(ProjectRole.project_id == project.id))
    for index, role in enumerate(team.roles):
        db.add(ProjectRole(project_id=project.id, position=index, **role.model_dump()))
        details.append(f"{role.discipline}：{names[role.user_id]} (#{role.user_id})")
    return "、".join(details)


def project_registration(db, user, project_id):
    # 旧版车况和故障表必须引用登记记录。空编号保留给项目本身，不参与实体车登记。
    unit = db.scalar(select(Vehicle).filter_by(tenant_key=user.tenant_key, code=""))
    if not unit:
        unit = Vehicle(tenant_key=user.tenant_key, code="")
        db.add(unit)
        db.flush()
    registration = db.scalar(select(Registration).filter_by(project_id=project_id, vehicle_id=unit.id))
    if not registration:
        registration = Registration(project_id=project_id, vehicle_id=unit.id)
        db.add(registration)
        db.flush()
    return registration.id


def validate_vehicles(db, project_id, ids):
    if not ids:
        return
    selected = db.scalars(select(Registration.id).where(
        Registration.project_id == project_id, Registration.id.in_(ids),
    )).all()
    if len(selected) != len(ids):
        raise HTTPException(422, "请选择本项目中不重复的车辆。")


def condition(log=None, actor=None, locked=False):
    return dict(status=log.status if log else "pending", locked=locked,
                note=log.note if log else "", owner_id=log.owner_id if log else None,
                updated_by=actor, updated_at=int(log.created_at * 1000) if log else None)


def overview(db, user):
    from app.modules.field import active_critical_faults

    require_team(db, user)
    seasons = db.scalars(select(Season).filter_by(tenant_key=user.tenant_key).order_by(Season.id.desc()))
    result = dict(seasons=[dict(id=s.id, name=s.name) for s in seasons])
    if user.role == "captain":
        trash = (select(Project, ProjectTrash.deleted_at).join(Season).join(ProjectTrash)
                 .where(Season.tenant_key == user.tenant_key)
                 .order_by(ProjectTrash.deleted_at.desc(), Project.id.desc()))
        result["trash"] = [
            dict(id=p.id, season_id=p.season_id, name=p.name, version=p.version, deleted_at=deleted_at)
            for p, deleted_at in db.execute(trash)
        ]
    projects = {}
    for p in db.scalars(select(Project).join(Season).where(
        Season.tenant_key == user.tenant_key, active_projects(),
    ).order_by(Project.id.desc())):
        projects[p.id] = dict(id=p.id, season_id=p.season_id, name=p.name, version=p.version,
                              access="manage" if user.role == "captain" else None, members=[], vehicles=[], condition=condition(),
                              roles=[], milestones=[], tasks=[], task_count=0, done_count=0)
    result["projects"] = list(projects.values())
    if not projects:
        return result

    members = select(ProjectMember.project_id, ProjectMember.user_id, ProjectMember.access,
                     ProjectMember.lead, User.name).join(User).join(DirectoryMember).where(
        ProjectMember.project_id.in_(projects), User.tenant_key == user.tenant_key, User.active,
    ).order_by(ProjectMember.lead.desc(), User.name, User.id)
    for project_id, user_id, access, lead, name in db.execute(members):
        p = projects[project_id]
        p["members"].append(dict(user_id=user_id, name=name, access=access, lead=lead))
        if user_id == user.id and user.role != "captain":
            p["access"] = access

    roles = select(ProjectRole, User.name).join(User).join(DirectoryMember).where(
        ProjectRole.project_id.in_(projects), User.tenant_key == user.tenant_key, User.active,
    ).order_by(ProjectRole.project_id, ProjectRole.position)
    for role, name in db.execute(roles):
        projects[role.project_id]["roles"].append(dict(discipline=role.discipline, user_id=role.user_id, name=name))

    latest = select(func.max(VehicleLog.id)).group_by(VehicleLog.registration_id).correlate(None)
    vehicles = (
        select(Registration, Vehicle.code, VehicleLog, User.name,
               active_critical_faults().filter_by(vehicle_id=Registration.id).exists())
        .join(Vehicle, Vehicle.id == Registration.vehicle_id)
        .outerjoin(VehicleLog, (VehicleLog.registration_id == Registration.id) & VehicleLog.id.in_(latest))
        .outerjoin(User, User.id == VehicleLog.actor_id)
        .where(Registration.project_id.in_(projects)).order_by(Vehicle.code)
    )
    # 兼容旧项目的多车记录：未修复的关键故障优先于待复测，其余采用最新车况。
    ranks = {}
    for registration, code, log, actor, locked in db.execute(vehicles):
        pid = registration.project_id
        state = condition(log, actor, locked)
        if code:
            projects[pid]["vehicles"].append(dict(id=registration.id, code=code, **state))
        rank = (locked, locked and state["status"] == "blocked", log.id if log else 0)
        if pid not in ranks or rank > ranks[pid]:
            ranks[pid] = rank
            projects[pid]["condition"] = state
    milestones = select(Milestone).where(Milestone.project_id.in_(projects)).order_by(Milestone.planned, Milestone.id)
    for m in db.scalars(milestones):
        projects[m.project_id]["milestones"].append(dict(id=m.id, name=m.name, planned=m.planned, actual=m.actual))

    counts = (select(ProjectTask.project_id, func.count(), func.count().filter(Task.done))
              .select_from(ProjectTask).join(Task, Task.sequence == linked_sequence())
              .where(ProjectTask.project_id.in_(projects)).group_by(ProjectTask.project_id))
    for project_id, total, done in db.execute(counts):
        projects[project_id].update(task_count=total, done_count=done)
    if any(p["task_count"] for p in projects.values()):
        visible = project_task_views(db, user, ProjectTask.project_id.in_(projects))
        if visible:
            links = (select(ProjectTask.task_sequence, ProjectTask.project_id, ProjectTask.vehicle_ids)
                     .where(ProjectTask.task_sequence.in_(visible)).order_by(ProjectTask.task_sequence.desc()))
            for sequence, project_id, vehicle_ids in db.execute(links):
                view = visible[sequence]
                projects[project_id]["tasks"].append(dict(owner_id=view.sender_id or user.id, vehicle_ids=vehicle_ids,
                                                          task=view.model_dump(exclude_none=True)))
    return result


def research_router(session, current_user, notifications_enabled):
    router = APIRouter(prefix="/api/research")

    @router.get("")
    def summary(user: User = Depends(current_user), db: Session = Depends(session)) -> dict:
        db.connection().exec_driver_sql("BEGIN")
        return overview(db, user)

    @router.post("/seasons")
    def season(body: NewSeason, user: User = Depends(current_user), db: Session = Depends(session)):
        require_captain(user)
        created = db.scalar(insert(Season).values(tenant_key=user.tenant_key, name=body.name)
                            .on_conflict_do_nothing().returning(Season))
        if not created:
            raise HTTPException(409, "该赛季已存在。")
        return finish(db, user, created, "创建赛季")

    @router.post("/projects")
    def project(body: NewProject, user: User = Depends(current_user), db: Session = Depends(session)):
        require_captain(user)
        season = db.get(Season, body.season_id)
        if not season or season.tenant_key != user.tenant_key:
            raise HTTPException(404, "赛季不存在。")
        # SQLite 会复用已删除的最大主键。旧链接和保留的跨组需求仍引用原编号。
        latest = db.scalar(select(func.max(Project.id))) or 0
        retired = db.scalar(select(func.max(RetiredProjectId.id))) or 0
        created = db.scalar(insert(Project).values(id=max(latest, retired) + 1, **body.model_dump())
                            .on_conflict_do_nothing().returning(Project))
        if not created:
            raise HTTPException(409, "该赛季已有同名项目，请检查项目列表和回收站。")
        return finish(db, user, created, "创建项目", season.name)

    @router.put("/projects/{project_id}")
    def edit_project(project_id: Id, body: ProjectEdit, user: User = Depends(current_user), db: Session = Depends(session)):
        from app.modules.requests import CooperationRequest

        require_captain(user)
        item = change_project(db, user, project_id, body)
        if db.scalar(select(Project.id).where(Project.season_id == item.season_id,
                                              Project.name == body.name, Project.id != project_id)):
            raise HTTPException(409, "该赛季已有同名项目，请检查项目列表和回收站。")
        details = []
        if item.name != body.name:
            details.append(f"原名称：{item.name}")
            item.name = body.name
            db.execute(update(CooperationRequest).where(
                CooperationRequest.tenant_key == user.tenant_key, CooperationRequest.origin_id == f"project:{project_id}",
            ).values(origin_name=body.name))
        if body.team is not None:
            details.append(update_project_team(db, user, item, body.team))
        return finish(db, user, item, "修改兵种项目", " · ".join(details))

    @router.delete("/projects/{project_id}")
    def remove(project_id: Id, body: ProjectChange, user: User = Depends(current_user), db: Session = Depends(session)):
        require_captain(user)
        item = change_project(db, user, project_id, body)
        db.add(ProjectTrash(project_id=project_id, deleted_at=int(time() * 1000)))
        return finish(db, user, item, "项目移入回收站")

    @router.post("/projects/{project_id}/restore")
    def restore(project_id: Id, body: ProjectChange, user: User = Depends(current_user), db: Session = Depends(session)):
        item = take_from_trash(db, user, project_id, body)
        return finish(db, user, item, "恢复项目")

    @router.delete("/projects/{project_id}/purge")
    def purge(project_id: Id, body: ProjectChange, user: User = Depends(current_user), db: Session = Depends(session)):
        from app.modules.field import Fault, FaultEvent, FieldSession

        item = take_from_trash(db, user, project_id, body)
        registrations = select(Registration.id).where(Registration.project_id == project_id)
        faults = select(Fault.id).where(Fault.vehicle_id.in_(registrations))
        db.execute(delete(FaultEvent).where(FaultEvent.fault_id.in_(faults)))
        db.execute(delete(Fault).where(Fault.vehicle_id.in_(registrations)))
        db.execute(delete(VehicleLog).where(VehicleLog.registration_id.in_(registrations)))
        # 删除登记和任务关联，保留车辆、任务。计划依赖和开始日期由外键级联清理。
        for model in (FieldSession, Registration, ProjectTask, Milestone, ProjectMember):
            db.execute(delete(model).where(model.project_id == project_id))
        db.add(RetiredProjectId(id=project_id))
        db.delete(item)
        return finish(db, user, item, "彻底删除兵种项目")

    @router.put("/projects/{project_id}/members/{user_id}")
    def membership(project_id: Id, user_id: Id, body: MemberChange,
                   user: User = Depends(current_user), db: Session = Depends(session)):
        require_captain(user)
        project = change_project(db, user, project_id, body)
        target = member_for(db, user, user_id)
        member = db.get(ProjectMember, (project_id, user_id))
        before = ACCESS_NAMES[member.access] if member else "未加入"
        if member and member.lead:
            before += "（负责人）"
        if body.access is None:
            if not member:
                raise HTTPException(404, "该成员未加入项目。")
            db.execute(delete(ProjectRole).filter_by(project_id=project_id, user_id=user_id))
            db.delete(member)
            after = "移出项目"
        else:
            after = ACCESS_NAMES[body.access]
            if body.lead:
                previous = db.scalar(select(ProjectMember).filter_by(project_id=project_id, lead=True))
                if previous and previous.user_id != user_id:
                    previous.lead = False
                    audit(db, user, "解除项目负责人", project.name, db.get(User, previous.user_id))
                after += "（负责人）"
            db.merge(ProjectMember(project_id=project_id, user_id=user_id, access=body.access, lead=body.lead))
        return finish(db, user, project, "变更项目授权", f"{before} → {after}", target)

    @router.post("/projects/{project_id}/vehicles")
    def register(project_id: Id, body: NewVehicle, user: User = Depends(current_user), db: Session = Depends(session)):
        require_captain(user)
        project = change_project(db, user, project_id, body)
        vehicle = db.scalar(select(Vehicle).filter_by(tenant_key=user.tenant_key, code=body.code))
        if not vehicle:
            vehicle = Vehicle(tenant_key=user.tenant_key, code=body.code)
            db.add(vehicle)
            db.flush()
        existing = db.scalar(select(Registration.id).join(Project).where(
            Project.season_id == project.season_id, Registration.vehicle_id == vehicle.id,
        ))
        if existing:
            raise HTTPException(409, "这台车本赛季已登记。")
        db.add(Registration(project_id=project_id, vehicle_id=vehicle.id))
        return finish(db, user, project, "登记参赛车辆", body.code)

    def record_condition(db, user, project, body, vehicle_id, code=""):
        if body.status == "blocked" and (not body.note or not body.owner_id):
            raise HTTPException(422, "请填写阻塞原因并指定负责人。")
        if body.status == "ready" and not body.note:
            raise HTTPException(422, "请填写可上场的确认依据。")
        if body.owner_id is not None:
            project_owner(db, user, project.id, body.owner_id)
        db.add(VehicleLog(registration_id=vehicle_id, actor_id=user.id, **body.model_dump(exclude={"version"})))
        return finish(db, user, project, "记录车况", " · ".join(filter(None, (code, body.status, body.note))))

    @router.put("/projects/{project_id}/status")
    def status(project_id: Id, body: VehicleChange, user: User = Depends(current_user), db: Session = Depends(session)):
        from app.modules.field import active_critical_faults

        project = change_project(db, user, project_id, body)
        if db.scalar(active_critical_faults().join(Registration).where(Registration.project_id == project_id)):
            raise HTTPException(409, "请先完成本项目所有关键故障的复测。")
        return record_condition(db, user, project, body, project_registration(db, user, project_id))

    @router.put("/projects/{project_id}/vehicles/{vehicle_id}")
    def vehicle(project_id: Id, vehicle_id: Id, body: VehicleChange,
                user: User = Depends(current_user), db: Session = Depends(session)):
        from app.modules.field import active_critical_faults

        project = change_project(db, user, project_id, body)
        registration = db.get(Registration, vehicle_id)
        if not registration or registration.project_id != project_id:
            raise HTTPException(404, "本项目中没有该车辆。")
        code = db.get(Vehicle, registration.vehicle_id).code
        if not code:
            raise HTTPException(404, "本项目中没有该车辆。")
        if db.scalar(active_critical_faults().filter_by(vehicle_id=vehicle_id)):
            raise HTTPException(409, "请先完成该车所有关键故障的复测。")
        return record_condition(db, user, project, body, vehicle_id, code)

    @router.post("/projects/{project_id}/milestones")
    @router.put("/projects/{project_id}/milestones/{milestone_id}")
    def milestone(project_id: Id, body: MilestoneChange, milestone_id: Id | None = None,
                  user: User = Depends(current_user), db: Session = Depends(session)):
        project = change_project(db, user, project_id, body)
        existing = db.scalar(select(Milestone.id).filter_by(project_id=project_id, name=body.name))
        if existing and existing != milestone_id:
            raise HTTPException(409, "项目中已有同名里程碑。")
        if milestone_id is None:
            db.add(Milestone(project_id=project_id, **body.model_dump(exclude={"version"})))
        else:
            item = db.get(Milestone, milestone_id)
            if not item or item.project_id != project_id:
                raise HTTPException(404, "里程碑不存在。")
            item.name, item.planned, item.actual = body.name, body.planned, body.actual
        return finish(db, user, project, "更新里程碑", f"{body.name} · {body.planned} · {body.actual or '未完成'}")

    @router.post("/projects/{project_id}/links")
    def link(project_id: Id, body: TaskLink, user: User = Depends(current_user), db: Session = Depends(session)):
        from app.modules.task_migration import migrated_children

        project = change_project(db, user, project_id, body)
        validate_vehicles(db, project_id, body.vehicle_ids)
        task = task_snapshot(db, Task.owner_id == body.owner_id, Task.id == body.task_id,
                             Task.sequence.not_in(migrated_children()))
        if (not task or not task.assignee_id or db.get(User, body.owner_id).tenant_key != user.tenant_key
                or not can_manage(db, user, task)):
            raise HTTPException(404, "任务不存在或无权关联。")
        if db.get(Task, task.sequence).version != body.task_version:
            raise HTTPException(409, "任务已变更，请刷新后重试。")
        existing = db.scalar(select(ProjectTask).where(
            ProjectTask.project_id == project_id, linked_sequence() == task.sequence,
        ))
        if existing:
            existing.vehicle_ids = body.vehicle_ids
        else:
            if db.scalar(select(ProjectTask.task_sequence).where(linked_sequence() == task.sequence)):
                raise HTTPException(409, "任务已关联其他项目。")
            db.add(ProjectTask(task_sequence=task.sequence, project_id=project_id,
                               dispatched=False, vehicle_ids=body.vehicle_ids))
            db.execute(update(Activity).where(Activity.task_sequence == task.sequence).values(shared_completion=False))
        return finish(db, user, project, "关联研发任务", task.title)

    @router.delete("/projects/{project_id}/links")
    def unlink(project_id: Id, body: TaskLink, user: User = Depends(current_user), db: Session = Depends(session)):
        project = change_project(db, user, project_id, body)
        row = db.execute(select(ProjectTask, Task).join(Task, Task.sequence == linked_sequence()).where(
            ProjectTask.project_id == project_id, Task.owner_id == body.owner_id, Task.id == body.task_id,
        )).one_or_none()
        if not row:
            raise HTTPException(404, "项目中没有这项任务。")
        link, task = row
        if task.version != body.task_version:
            raise HTTPException(409, "任务已变更，请刷新后重试。")
        db.delete(link)
        return finish(db, user, project, "解除任务关联", task.title)

    @router.post("/projects/{project_id}/tasks")
    def dispatch(project_id: Id, body: Dispatch, user: User = Depends(current_user), db: Session = Depends(session)):
        project = change_project(db, user, project_id, body, dispatch=True)
        validate_vehicles(db, project_id, body.vehicle_ids)
        fields = NewTask(**body.model_dump(exclude={"version", "vehicle_ids"}))
        sequence = dispatch_project_task(db, user, project_id, fields, notifications_enabled)
        db.add(ProjectTask(task_sequence=sequence, project_id=project_id, dispatched=True, vehicle_ids=body.vehicle_ids))
        return finish(db, user, project, "派发研发任务", fields.title, db.get(User, fields.assignee_id))

    return router

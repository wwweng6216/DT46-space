import re
from datetime import datetime, time, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, literal, or_, select, union_all
from sqlalchemy.orm import Session

from app.modules.daily import beijing_day
from app.modules.field import Fault, FaultEvent, FieldSession
from app.modules.research import Id, Project, ProjectMember, ProjectTask, Registration, Season, active_projects, member_for, require_team
from app.modules.tasks import Assignment, Executor, Task, TaskEntry, TaskProgress, managed_sequences
from app.modules.users.access import scope_ids
from app.modules.users.models import Department, DepartmentMember, User


PAGE_SIZE = 20
Period = Literal["all", "this_week", "last_week"]


def project_scope(db, user, member):
    if user.id == member.id or user.role == "captain":
        return None
    groups = scope_ids(db, user)
    if any(department.public_id in groups for department in member.departments):
        return None
    # 项目管理者仅查双方当前所在的项目，派发和协调授权不含档案统计。
    joined = select(ProjectMember.project_id).where(ProjectMember.user_id == member.id)
    return select(ProjectMember.project_id).join(Project).join(Season).where(
        active_projects(), Season.tenant_key == user.tenant_key, ProjectMember.user_id == user.id,
        ProjectMember.access == "manage", ProjectMember.project_id.in_(joined),
    )


def sources(db, user, member, projects, shared):
    # 重开后再次验收只计最近一次。先按来源归并，再按时间筛选，避免跨周重复。
    tasks = (
        select(literal("task").label("kind"), Task.sequence.label("source_id"),
               (func.max(TaskEntry.created_at) * 1000).label("at"))
        .join(Assignment, Assignment.task_sequence == Task.sequence)
        .join(TaskEntry, TaskEntry.task_sequence == Task.sequence)
        .join(User, User.id == Task.owner_id)
        .where(User.tenant_key == user.tenant_key, Task.done, TaskEntry.kind == "approve",
               or_(Assignment.assignee_id == member.id, Task.sequence.in_(
                   select(Executor.task_sequence).where(Executor.user_id == member.id))))
        .group_by(Task.sequence)
    )
    participants = func.json_each(FieldSession.participant_ids).table_valued("value")
    sessions = (
        select(literal("session"), FieldSession.id, FieldSession.starts_at).join(Project).join(Season)
        .where(active_projects(), Season.tenant_key == user.tenant_key, FieldSession.result != "",
               select(participants.c.value).where(participants.c.value == member.id).exists())
    )
    retests = (
        select(literal("retest"), FaultEvent.id, FaultEvent.created_at * 1000)
        .join(Fault).join(Registration).join(Project).join(Season)
        .where(active_projects(), Season.tenant_key == user.tenant_key, FaultEvent.actor_id == member.id,
               FaultEvent.kind.in_(("pass", "fail")))
    )
    if shared:
        # 与小组看板共享范围一致，只展示摘要。现场记录本身队内可读。
        departments = select(Department.open_department_id).join(DepartmentMember).where(
            DepartmentMember.user_id == user.id, Department.tenant_key == user.tenant_key,
        )
        tasks = tasks.join(TaskProgress, TaskProgress.task_sequence == Task.sequence).where(
            TaskProgress.shared_department.in_(departments))
        retests = retests.where(FaultEvent.kind == "pass")
    elif member.id != user.id:
        tasks = tasks.where(Task.sequence.in_(managed_sequences(db, user)))
        if projects is not None:
            tasks = tasks.where(Task.sequence.in_(select(ProjectTask.task_sequence).where(
                ProjectTask.dispatched, ProjectTask.project_id.in_(projects))))
            sessions = sessions.where(Project.id.in_(projects))
            retests = retests.where(Project.id.in_(projects))
    return union_all(tasks, sessions, retests).subquery()


def delivery_links(text):
    urls = re.findall(r"""https?://[^\s<>"'，。；、！？【】（）]+""", text, re.IGNORECASE)
    return list(dict.fromkeys(url.rstrip(".,;!?)]}") for url in urls))


def task_details(db, member, ids, shared):
    items = {}
    tasks = select(Task, User.name).join(User, User.id == Task.owner_id).where(Task.sequence.in_(ids))
    for task, owner in db.execute(tasks):
        item = dict(title=task.title, scope=task.group)
        if not shared:
            item.update(owner_id=task.owner_id, task_id=task.id, links=[], collaborators=[owner], rework=0)
        items[task.sequence] = item
    if shared:
        return items

    # 只读取当前负责人的记录。附件留在受权限控制的原任务中。
    relevant = (TaskEntry.task_sequence.in_(ids), TaskEntry.assignee_id == member.id)
    last_submit = (
        select(TaskEntry.id, func.row_number().over(
            partition_by=TaskEntry.task_sequence, order_by=(TaskEntry.created_at.desc(), TaskEntry.id.desc()),
        ).label("rank")).where(*relevant, TaskEntry.kind == "submit", TaskEntry.author_id == member.id)
    ).subquery()
    entries = select(TaskEntry.task_sequence, TaskEntry.text).join(last_submit, TaskEntry.id == last_submit.c.id)
    for sequence, text in db.execute(entries.where(last_submit.c.rank == 1)):
        items[sequence]["links"] = delivery_links(text)
    authors = (
        select(TaskEntry.task_sequence, User.id, User.name,
               func.count().filter(TaskEntry.kind.in_(("return", "reopen"))))
        .join(User, User.id == TaskEntry.author_id)
        .where(*relevant, User.tenant_key == member.tenant_key, User.id != member.id)
        .group_by(TaskEntry.task_sequence, User.id).order_by(User.name)
    )
    for sequence, author_id, name, count in db.execute(authors):
        if author_id != items[sequence]["owner_id"]:
            items[sequence]["collaborators"].append(name)
        items[sequence]["rework"] += count
    return items


def page_items(db, member, rows, shared):
    ids = {"task": [], "session": [], "retest": []}
    for row in rows:
        ids[row.kind].append(row.source_id)
    items = {"task": {}, "session": {}, "retest": {}}
    if ids["task"]:
        items["task"] = task_details(db, member, ids["task"], shared)
    if ids["session"]:
        sessions = (select(FieldSession, Project.name, Season.name).select_from(FieldSession)
                    .join(Project).join(Season).where(FieldSession.id.in_(ids["session"])))
        for plan, project, season in db.execute(sessions):
            item = dict(title=plan.items, scope=f"{season} · {project}", result=plan.result,
                        links=[plan.document_url] if plan.document_url else [])
            if not shared:
                item["participant_ids"] = plan.participant_ids
            items["session"][plan.id] = item
    if ids["retest"]:
        events = (select(FaultEvent, Fault.description, Project.name, Season.name)
                  .select_from(FaultEvent).join(Fault).join(Registration).join(Project).join(Season)
                  .where(FaultEvent.id.in_(ids["retest"])))
        for event, description, project, season in db.execute(events):
            items["retest"][event.id] = dict(title=description, scope=f"{season} · {project}",
                                             fault_id=event.fault_id, passed=event.kind == "pass", result=event.note)
    return [dict(kind=row.kind, source_id=row.source_id, at=int(row.at), **items[row.kind][row.source_id])
            for row in rows]


def portfolio_router(session, current_user):
    router = APIRouter(prefix="/api/portfolio")

    @router.get("")
    def portfolio(member_id: Id | None = None, period: Period = "all", view: Literal["details", "shared"] = "details",
                  offset: int = Query(0, ge=0, le=2**63 - 1), user: User = Depends(current_user),
                  db: Session = Depends(session)) -> dict:
        db.connection().exec_driver_sql("BEGIN")
        require_team(db, user)
        member = user if member_id in (None, user.id) else member_for(db, user, member_id)
        projects = project_scope(db, user, member)
        can_detail = projects is None or db.scalar(select(projects.exists()))
        shared = view == "shared" or not can_detail
        source = sources(db, user, member, projects, shared)
        query = select(source)
        if period != "all":
            today = beijing_day()
            monday = today - timedelta(days=today.weekday(), weeks=int(period == "last_week"))
            start = datetime.combine(monday, time.min, timezone(timedelta(hours=8)))
            end = start + timedelta(weeks=1)
            query = query.where(source.c.at >= start.timestamp() * 1000, source.c.at < end.timestamp() * 1000)
        stats = None
        if not shared:
            stats = dict(task=0, session=0, retest=0)
            counts = query.with_only_columns(source.c.kind, func.count()).group_by(source.c.kind)
            stats.update(db.execute(counts).all())
        page = query.order_by(source.c.at.desc(), source.c.kind, source.c.source_id.desc())
        rows = db.execute(page.offset(offset).limit(PAGE_SIZE + 1)).all()
        return dict(view="shared" if shared else "details", can_detail=can_detail, stats=stats,
                    items=page_items(db, member, rows[:PAGE_SIZE], shared),
                    previous=max(0, offset - PAGE_SIZE) if offset else None,
                    next=offset + PAGE_SIZE if len(rows) > PAGE_SIZE else None)

    return router

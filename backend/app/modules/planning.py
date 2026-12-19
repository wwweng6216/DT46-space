from datetime import date
from graphlib import CycleError, TopologicalSorter
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import CheckConstraint, ForeignKey, UniqueConstraint, select, update
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.core.database import Base
from app.modules.daily import beijing_day
from app.modules.research import (
    Id, Milestone, Name, Project, ProjectChange, ProjectTask, change_project, finish, get_project,
    require_captain, require_team,
)
from app.modules.tasks import task_views
from app.modules.users.models import User


class Checkpoint(Base):
    __tablename__ = "season_checkpoints"
    __table_args__ = (UniqueConstraint("season_id", "name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    season_id: Mapped[int] = mapped_column(ForeignKey("seasons.id"))
    name: Mapped[str]
    planned: Mapped[date]


class TaskStart(Base):
    __tablename__ = "project_task_starts"

    task_sequence: Mapped[int] = mapped_column(
        ForeignKey("project_tasks.task_sequence", ondelete="CASCADE"), primary_key=True,
    )
    start: Mapped[date]


class Dependency(Base):
    __tablename__ = "project_dependencies"
    __table_args__ = (
        CheckConstraint("(task IS NOT NULL) + (milestone IS NOT NULL) + (checkpoint IS NOT NULL) = 1"),
        UniqueConstraint("source", "task"),
        UniqueConstraint("source", "milestone"),
        UniqueConstraint("source", "checkpoint"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    source: Mapped[int] = mapped_column(ForeignKey("project_tasks.task_sequence", ondelete="CASCADE"))
    task: Mapped[int | None] = mapped_column(ForeignKey("project_tasks.task_sequence", ondelete="CASCADE"))
    milestone: Mapped[int | None] = mapped_column(ForeignKey("milestones.id", ondelete="CASCADE"))
    checkpoint: Mapped[int | None] = mapped_column(ForeignKey("season_checkpoints.id", ondelete="CASCADE"))


Kind = Literal["task", "milestone", "checkpoint"]


class DependencyChange(ProjectChange):
    source: Id
    kind: Kind
    target: Id


class CheckpointChange(ProjectChange):
    name: Name
    planned: date


class StartChange(ProjectChange):
    start: date | None


def project_sequences(project_id):
    return select(ProjectTask.task_sequence).where(ProjectTask.project_id == project_id)


def visible_tasks(db, user, project_id):
    return dict(task_views(db, user, sequences=project_sequences(project_id), include_managed=True))


def plan(db, user, project):
    today = beijing_day()
    views = visible_tasks(db, user, project.id)
    starts = dict(db.execute(select(TaskStart.task_sequence, TaskStart.start).where(
        TaskStart.task_sequence.in_(views),
    )).all())
    tasks = {
        seq: dict(sequence=seq, owner_id=view.sender_id or user.id, id=view.id, title=view.title,
                  assignee=view.assignee_name or user.name, start=starts.get(seq), due=view.due,
                  done=view.done, predecessors=[], risks=[])
        for seq, view in views.items()
    }
    milestones = {
        m.id: dict(id=m.id, name=m.name, planned=m.planned, actual=m.actual, predecessors=[], risks=[])
        for m in db.scalars(select(Milestone).filter_by(project_id=project.id).order_by(Milestone.planned, Milestone.id))
    }
    checkpoints = {
        c.id: dict(id=c.id, name=c.name, planned=c.planned, predecessors=[], risks=[])
        for c in db.scalars(select(Checkpoint).filter_by(season_id=project.season_id)
                            .order_by(Checkpoint.planned, Checkpoint.id))
    }

    # 先裁剪不可见的边，再计算影响，避免从公开节点反推受限任务。
    for edge in db.scalars(select(Dependency).where(Dependency.source.in_(views)).order_by(Dependency.id)):
        target = tasks.get(edge.task) or milestones.get(edge.milestone) or checkpoints.get(edge.checkpoint)
        if target:
            target["predecessors"].append(edge.source)

    def assess(row, deadline):
        pending = [tasks[seq] for seq in row["predecessors"] if not tasks[seq]["done"]]
        if any(previous["due"] > deadline for previous in pending):
            row["risks"].append("前置日期冲突")
        if any(previous["risks"] for previous in pending):
            row["risks"].append("受前置任务影响")

    order = TopologicalSorter({seq: task["predecessors"] for seq, task in tasks.items()})
    for seq in order.static_order():
        task = tasks[seq]
        if task["done"]:
            continue
        if task["due"] < today:
            task["risks"].append("已逾期")
        if task["start"] and task["start"] > task["due"]:
            task["risks"].append("开始晚于截止")
        assess(task, task["start"] or task["due"])
    for item in milestones.values():
        if not item["actual"]:
            if item["planned"] < today:
                item["risks"].append("已逾期")
            assess(item, item["planned"])
    for item in checkpoints.values():
        assess(item, item["planned"])
    return dict(version=project.version, today=today, tasks=list(tasks.values()),
                milestones=list(milestones.values()), checkpoints=list(checkpoints.values()))


def change_dependency(db, user, project_id, body, *, remove=False):
    project = change_project(db, user, project_id, body)
    tasks = visible_tasks(db, user, project_id)
    if body.source not in tasks or (body.kind == "task" and body.target not in tasks):
        raise HTTPException(404, "任务不存在或不可见。")
    if body.kind == "milestone":
        node = db.get(Milestone, body.target)
        if not node or node.project_id != project_id:
            raise HTTPException(404, "本项目中没有该里程碑。")
    if body.kind == "checkpoint":
        node = db.get(Checkpoint, body.target)
        if not node or node.season_id != project.season_id:
            raise HTTPException(404, "本赛季中没有该节点。")

    values = {"source": body.source, body.kind: body.target}
    existing = db.scalar(select(Dependency).filter_by(**values))
    if remove:
        if not existing:
            raise HTTPException(404, "依赖不存在。")
        db.delete(existing)
    else:
        if existing:
            raise HTTPException(409, "该依赖已存在。")
        if body.kind == "task":
            # 校验完整项目图，包含当前操作者无权查看的中间节点。
            graph = TopologicalSorter()
            for source, target in db.execute(select(Dependency.source, Dependency.task).where(
                Dependency.source.in_(project_sequences(project_id)), Dependency.task.is_not(None),
            )):
                graph.add(target, source)
            graph.add(body.target, body.source)
            try:
                graph.prepare()
            except CycleError:
                raise HTTPException(409, "任务依赖不能形成循环。") from None
        db.add(Dependency(**values))
    label = {"task": "任务", "milestone": "里程碑", "checkpoint": "赛季节点"}[body.kind]
    return finish(db, user, project, "移除依赖" if remove else "添加依赖",
                  f"任务 #{body.source} → {label} #{body.target}")


def planning_router(session, current_user):
    router = APIRouter(prefix="/api/research/projects/{project_id}/plan")

    @router.get("")
    def read(project_id: Id, user: User = Depends(current_user), db: Session = Depends(session)) -> dict:
        db.connection().exec_driver_sql("BEGIN")
        require_team(db, user)
        return plan(db, user, get_project(db, user, project_id))

    @router.post("/dependencies")
    def add(project_id: Id, body: DependencyChange, user: User = Depends(current_user), db: Session = Depends(session)):
        return change_dependency(db, user, project_id, body)

    @router.delete("/dependencies/{source}/{kind}/{target}")
    def remove(project_id: Id, source: Id, kind: Kind, target: Id, version: Id,
               user: User = Depends(current_user), db: Session = Depends(session)):
        body = DependencyChange(source=source, kind=kind, target=target, version=version)
        return change_dependency(db, user, project_id, body, remove=True)

    @router.put("/tasks/{sequence}/start")
    def set_start(project_id: Id, sequence: Id, body: StartChange,
                  user: User = Depends(current_user), db: Session = Depends(session)):
        project = change_project(db, user, project_id, body)
        task = visible_tasks(db, user, project_id).get(sequence)
        if not task:
            raise HTTPException(404, "任务不存在或不可见。")
        if body.start is not None:
            if body.start > task.due:
                raise HTTPException(422, "开始日期不能晚于截止日期。")
            db.merge(TaskStart(task_sequence=sequence, start=body.start))
        elif existing := db.get(TaskStart, sequence):
            db.delete(existing)
        return finish(db, user, project, "调整任务开始日期", f"任务 #{sequence} · {body.start or '清除'}")

    @router.post("/checkpoints")
    @router.put("/checkpoints/{checkpoint_id}")
    def checkpoint(project_id: Id, body: CheckpointChange, checkpoint_id: Id | None = None,
                   user: User = Depends(current_user), db: Session = Depends(session)):
        require_captain(user)
        project = change_project(db, user, project_id, body)
        existing = db.scalar(select(Checkpoint.id).filter_by(season_id=project.season_id, name=body.name))
        if existing and existing != checkpoint_id:
            raise HTTPException(409, "赛季中已有同名节点。")
        if checkpoint_id is None:
            db.add(Checkpoint(season_id=project.season_id, name=body.name, planned=body.planned))
        else:
            node = db.get(Checkpoint, checkpoint_id)
            if not node or node.season_id != project.season_id:
                raise HTTPException(404, "本赛季中没有该节点。")
            node.name, node.planned = body.name, body.planned
        # 同一赛季的项目共用节点，其他项目打开的旧表单也需失效。
        db.execute(update(Project).where(Project.season_id == project.season_id, Project.id != project.id)
                   .values(version=Project.version + 1))
        return finish(db, user, project, "更新赛季节点", f"{body.name} · {body.planned}")

    return router

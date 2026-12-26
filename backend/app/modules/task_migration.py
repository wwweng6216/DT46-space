"""将旧需求合并到任务。与建表共用启动时的 SQLite 写事务。"""

from collections import defaultdict
from uuid import UUID, uuid4

from sqlalchemy import ForeignKey, delete, insert, inspect, select, update
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.core.database import Base
from app.modules.field import Fault
from app.modules.inbox import Activity, GroupNotice
from app.modules.planning import Dependency, TaskStart
from app.modules.requests import ACTIONS, CooperationRequest, RequestEvent, RequestPart, parts_for, request_status
from app.modules.research import Project, ProjectTask, Season
from app.modules.task_files import TaskFile
from app.modules.tasks import Assignment, Executor, Subtask, Task, TaskEntry, TaskInfo, TaskNotice, TaskProgress, TaskScope
from app.modules.users.models import User


class RequestTask(Base):
    __tablename__ = "migrated_request_tasks"

    request_id: Mapped[UUID] = mapped_column(ForeignKey("cooperation_requests.id"), primary_key=True)
    # 删除父任务后保留迁移标记，防止下次启动重建任务或恢复旧子任务。
    task_sequence: Mapped[int | None] = mapped_column(ForeignKey("tasks.sequence", ondelete="SET NULL"), unique=True)


def migrated_children():
    return (select(RequestPart.task_sequence).join(RequestTask, RequestTask.request_id == RequestPart.request_id)
            .where(RequestPart.task_sequence.is_not(None)))


def parent_sequence(db, child_sequence):
    return db.scalar(select(RequestTask.task_sequence).join(RequestPart, RequestPart.request_id == RequestTask.request_id)
                     .where(RequestPart.task_sequence == child_sequence))


class ArchivedDependency(Base):
    __tablename__ = "archived_request_dependencies"

    # 原始序号仅作快照，项目清理和 SQLite 序号复用不能改写迁移记录。
    id: Mapped[int] = mapped_column(primary_key=True)
    request_id: Mapped[UUID]
    project_id: Mapped[int]
    dependency_id: Mapped[int]
    source: Mapped[int]
    task: Mapped[int | None]
    milestone: Mapped[int | None]
    checkpoint: Mapped[int | None]
    reason: Mapped[str]


def reaches(graph, start, goal):
    pending = [start]
    seen = set()
    while pending:
        node = pending.pop()
        if node == goal:
            return True
        if node not in seen:
            seen.add(node)
            pending.extend(graph.get(node, ()))
    return False


def rewire_dependencies(db, request_id, project_id, sources, target):
    # 先固定未参与合并的边，再按原顺序处理变更。A → X → B 在合并 A、B 后会产生回路。
    graph = defaultdict(set)
    changed = []
    statement = (select(Dependency).join(ProjectTask, ProjectTask.task_sequence == Dependency.source)
                 .where(ProjectTask.project_id == project_id).order_by(Dependency.id))
    for edge in db.scalars(statement):
        if edge.source in sources or edge.task in sources:
            changed.append(edge)
        elif edge.task is not None:
            graph[edge.source].add(edge.task)
    seen = set()
    # 已保留的项目别名也可能出现在原边上。先删除被跳过的边，再更新保留的边，避免唯一键冲突。
    retained = []
    for edge in changed:
        source = target if edge.source in sources else edge.source
        task = target if edge.task in sources else edge.task
        key = (source, task, edge.milestone, edge.checkpoint)
        if source == task:
            reason = "self"
        elif key in seen:
            reason = "duplicate"
        elif task is not None and reaches(graph, task, source):
            reason = "cycle"
        else:
            seen.add(key)
            if task is not None:
                graph[source].add(task)
            retained.append((edge, source, task))
            continue
        db.add(ArchivedDependency(request_id=request_id, project_id=project_id, dependency_id=edge.id,
                                  source=edge.source, task=edge.task, milestone=edge.milestone,
                                  checkpoint=edge.checkpoint, reason=reason))
        db.delete(edge)
    db.flush()
    for edge, source, task in retained:
        edge.source, edge.task = source, task
    db.flush()


def migrate_project(db, item, children, sequence):
    groups = defaultdict(list)
    links = select(ProjectTask).where(ProjectTask.task_sequence.in_(children)).order_by(ProjectTask.task_sequence)
    for link in db.scalars(links):
        groups[link.project_id].append(link)
    primary = db.get(ProjectTask, sequence)
    project_id = primary.project_id if primary else None
    if project_id is None and item.origin_id.startswith("project:"):
        project_id = db.scalar(select(Project.id).join(Season).where(
            Project.id == int(item.origin_id.split(":")[1]), Season.tenant_key == item.tenant_key,
        ))
    if project_id is None:
        if not groups:
            return
        project_id = next(iter(groups))
    if not primary:
        primary = ProjectTask(task_sequence=sequence, project_id=project_id, dispatched=False, vehicle_ids=[])
        db.add(primary)
        db.flush()
    groups[project_id].append(primary)
    for pid, project_links in groups.items():
        # 主项目直接关联父任务，其他项目各保留一个项目内序号作为别名。
        link = primary if pid == project_id else project_links[0]
        if link != primary:
            link.parent_sequence = sequence
        link.vehicle_ids = sorted({vehicle for row in project_links for vehicle in row.vehicle_ids})
        target = link.task_sequence
        sources = {row.task_sequence for row in project_links}
        rewire_dependencies(db, item.id, pid, sources, target)
        if len(sources) == 1:
            continue
        start = db.scalar(select(TaskStart.start).where(TaskStart.task_sequence.in_(sources)).order_by(TaskStart.start))
        if start:
            db.merge(TaskStart(task_sequence=target, start=start))
        redundant = sources - {target}
        db.execute(update(Fault).where(Fault.task_sequence.in_(redundant)).values(task_sequence=target))
        db.execute(delete(ProjectTask).where(ProjectTask.task_sequence.in_(redundant)))


def migrate_history(db, item, parts, children, sequence, responsible):
    for model in (TaskEntry, TaskFile, Activity):
        db.execute(update(model).where(model.task_sequence.in_(children)).values(task_sequence=sequence))
    db.execute(update(TaskNotice).where(TaskNotice.task_sequence.in_(children)).values(next_attempt=None))
    notices = select(GroupNotice.activity_id).where(GroupNotice.request_id == item.id)
    db.execute(update(Activity).where(Activity.id.in_(notices)).values(task_sequence=sequence))
    if item.filename and item.content is not None:
        db.add(TaskFile(task_sequence=sequence, uploader_id=item.requester_id, created_at=item.created_at,
                        filename=item.filename, content=item.content))
    db.add(TaskEntry(id=uuid4(), task_sequence=sequence, author_id=item.requester_id, assignee_id=responsible,
                     kind="comment", revision=0, text="发起了跨组需求", created_at=item.created_at))
    groups = {part.target_id: part.target_name for part, *_ in parts}
    events = select(RequestEvent).filter_by(request_id=item.id).order_by(RequestEvent.version)
    for event in db.scalars(events):
        assignee = db.get(User, event.assignee_id) if event.assignee_id else None
        fields = [ACTIONS.get(event.kind, event.kind), groups.get(event.target_id),
                  assignee.name if assignee else None, event.due, event.reason]
        db.add(TaskEntry(id=uuid4(), task_sequence=sequence, author_id=event.actor_id,
                         assignee_id=event.assignee_id or responsible, kind="comment", revision=0,
                         text=" · ".join(str(value) for value in fields if value), created_at=event.created_at))


def migrate_request(db, item):
    parts = parts_for(db, [item.id])[item.id]
    children = [task.sequence for _, task, _, _ in parts if task]
    members = [member for _, _, _, member in parts if member]
    responsible = next((member.id for member in members if member.active), item.requester_id)
    status = request_status(parts)
    duplicate = db.scalar(select(Task.sequence).filter_by(owner_id=item.requester_id, id=item.id))
    parent = Task(id=uuid4() if duplicate else item.id, owner_id=item.requester_id, title=item.title,
                  group=item.origin_name, due=item.due, priority=item.priority, done=status == "done")
    db.add(parent)
    db.flush()
    sequence = parent.sequence
    db.add(RequestTask(request_id=item.id, task_sequence=sequence))
    db.add(Assignment(task_sequence=sequence, assignee_id=responsible))
    db.add(TaskInfo(task_sequence=sequence, description=item.description))
    if not item.origin_id.startswith("project:"):
        db.add(TaskScope(task_sequence=sequence, group_id=item.origin_id))
    if status in ("doing", "review") or (status == "pending" and children):
        db.add(TaskProgress(task_sequence=sequence, stage="review" if status == "review" else "doing"))
    for member_id in {member.id for member in members} - {responsible}:
        db.add(Executor(task_sequence=sequence, user_id=member_id))
    for position, (part, task, progress, member) in enumerate(parts):
        submitted = progress is not None and progress.stage == "review"
        db.add(Subtask(id=uuid4(), task_sequence=sequence, position=position, title=part.target_name,
                       assignee_id=member.id if member else responsible, done=bool(task and (task.done or submitted))))
    db.flush()
    migrate_history(db, item, parts, children, sequence, responsible)
    migrate_project(db, item, children, sequence)


def migrate_tasks(connection):
    needs_aliases = "parent_sequence" not in {c["name"] for c in inspect(connection).get_columns("project_tasks")}
    if needs_aliases:
        connection.exec_driver_sql(
            "ALTER TABLE project_tasks ADD COLUMN parent_sequence INTEGER REFERENCES tasks(sequence) ON DELETE CASCADE"
        )
    with Session(connection) as db:
        if needs_aliases:
            # 兼容已执行旧版合并的数据库：修复既有回路，补齐其他项目的别名。
            previous = select(CooperationRequest, RequestTask.task_sequence).join(RequestTask)
            for item, sequence in db.execute(previous):
                children = select(RequestPart.task_sequence).filter_by(request_id=item.id)
                if sequence is None:
                    db.execute(delete(ProjectTask).where(ProjectTask.task_sequence.in_(children)))
                else:
                    migrate_project(db, item, db.scalars(children).all(), sequence)
        pending = select(CooperationRequest).where(CooperationRequest.id.not_in(select(RequestTask.request_id)))
        for item in db.scalars(pending.order_by(CooperationRequest.created_at)):
            migrate_request(db, item)
        personal = select(Task.sequence, Task.owner_id).where(Task.sequence.not_in(select(Assignment.task_sequence)))
        db.execute(insert(Assignment).from_select(["task_sequence", "assignee_id"], personal))
        db.commit()

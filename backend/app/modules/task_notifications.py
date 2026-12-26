from collections import defaultdict
from datetime import date
from time import time
from uuid import UUID, uuid4

from sqlalchemy import ForeignKey, select, update
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Mapped, Session, aliased, mapped_column

from app.core.database import Base
from app.modules.daily import beijing_day
from app.modules.inbox import Activity, GroupNotice, Notification, next_activity_id
from app.modules.task_migration import migrated_children
from app.modules.tasks import Assignment, Executor, Subtask, Task, TaskNotice, TaskProgress, review_condition, task_stage
from app.modules.users.models import DirectoryMember, User


class TaskEventNotice(Base):
    __tablename__ = "task_event_notices"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    task_sequence: Mapped[int] = mapped_column(ForeignKey("tasks.sequence", ondelete="CASCADE"))
    recipient_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    entry_id: Mapped[UUID | None] = mapped_column(ForeignKey("task_entries.id", ondelete="CASCADE"))
    heading: Mapped[str]
    created_at: Mapped[float] = mapped_column(default=time)
    next_attempt: Mapped[float | None] = mapped_column(default=time, index=True)


def queue_event(db, sequence, recipient_ids, heading, entry_id=None):
    db.add_all(TaskEventNotice(task_sequence=sequence, recipient_id=uid, heading=heading, entry_id=entry_id)
               for uid in set(recipient_ids))


def awaiting_work():
    review = select(TaskProgress.task_sequence).where(TaskProgress.stage == "review")
    return ~Task.done & Task.sequence.not_in(review) & Task.sequence.not_in(migrated_children())


def unfinished_executors():
    assigned = select(Subtask.id).where(Subtask.task_sequence == Executor.task_sequence,
                                        Subtask.assignee_id == Executor.user_id)
    return select(Executor.task_sequence, Executor.user_id).where(
        ~assigned.exists() | assigned.where(~Subtask.done).exists(),
    )


def recipients_for_due(db, tasks, today):
    recipients = defaultdict(set)
    overdue = defaultdict(list)
    for task, responsible, tenant in tasks:
        recipients[task.sequence].add(responsible)
        if task.due < today:
            overdue[tenant].append(task.sequence)
    for sequence, uid in db.execute(unfinished_executors().where(Executor.task_sequence.in_(recipients))):
        recipients[sequence].add(uid)

    for tenant, sequences in overdue.items():
        leaders = select(User).join(DirectoryMember).where(
            User.tenant_key == tenant, User.active, User.role.in_(("leader", "captain")),
        )
        for leader in db.scalars(leaders):
            related = select(Task.sequence).where(Task.sequence.in_(sequences), review_condition(db, leader))
            for sequence in db.scalars(related):
                recipients[sequence].add(leader.id)
    return recipients


def enqueue_due(engine, today: date | None = None):
    today = today or beijing_day()
    with Session(engine) as db:
        db.connection().exec_driver_sql("BEGIN IMMEDIATE")
        tasks = db.execute(
            select(Task, Assignment.assignee_id, User.tenant_key)
            .join(Assignment, Assignment.task_sequence == Task.sequence).join(User, User.id == Task.owner_id)
            .where(Task.due <= today, awaiting_work())
        ).all()
        if not tasks:
            return
        recipients = recipients_for_due(db, tasks, today)
        members = dict(db.execute(select(User.id, User.tenant_key).join(DirectoryMember).where(User.active)).all())
        for task, _, tenant in tasks:
            ids = [uid for uid in recipients[task.sequence] if members.get(uid) == tenant]
            if not ids:
                continue
            # 同一日期只给新增收件人生成站内提醒，飞书重试复用同一个 UUID。
            rows = [dict(task_sequence=task.sequence, assignee_id=uid, reminder_date=today) for uid in ids]
            statement = insert(TaskNotice).on_conflict_do_nothing().returning(TaskNotice.assignee_id)
            added = db.scalars(statement, rows).all()
            if not added:
                continue
            activity = Activity(id=next_activity_id(), actor_id=task.owner_id, owner_id=task.owner_id,
                                tenant_key=tenant, task_sequence=task.sequence, title=task.title, group=task.group,
                                action=reminder_heading(task, today), shared_completion=False)
            db.add(activity)
            db.flush()
            db.add(GroupNotice(activity_id=activity.id))
            db.add_all(Notification(activity_id=activity.id, recipient_id=uid) for uid in added)
        db.commit()


def reminder_heading(task, day):
    return "任务今日截止" if task.due == day else "任务已逾期"


def still_responsible(db, task, user, day):
    executor = unfinished_executors().filter_by(task_sequence=task.sequence, user_id=user.id)
    if db.scalar(executor) is not None:
        return True
    if task.due >= day or user.role not in ("leader", "captain"):
        return False
    return db.scalar(select(Task.sequence).where(Task.sequence == task.sequence, review_condition(db, user))) is not None


def claim_card(engine, settings, notice_id, model=TaskNotice):
    # 租约覆盖网络发送，重试时保持消息 UUID，领取时重新检查人员与任务状态。
    now = time()
    owner = aliased(User)
    with Session(engine) as db:
        notice = db.scalar(update(model).where(model.id == notice_id, model.next_attempt <= now)
                           .values(next_attempt=now + 90).returning(model))
        if notice is None:
            return None
        event = model is TaskEventNotice
        recipient = notice.recipient_id if event else notice.assignee_id
        query = (
            select(Task, User, Assignment.assignee_id).join(Assignment, Assignment.task_sequence == Task.sequence)
            .join(owner, owner.id == Task.owner_id).join(User, User.id == recipient)
            .join(DirectoryMember, DirectoryMember.user_id == User.id)
            .where(Task.sequence == notice.task_sequence, User.active, User.tenant_key == settings.FEISHU_TENANT_KEY,
                   owner.tenant_key == User.tenant_key)
        )
        if event:
            query = query.where(Task.sequence.not_in(migrated_children()))
        else:
            query = query.where(awaiting_work())
            if notice.reminder_date:
                query = query.where(Task.due <= notice.reminder_date)
            else:
                query = query.where(Assignment.assignee_id == recipient)
        row = db.execute(query).one_or_none()
        if not row or now - notice.created_at >= 1800:
            notice.next_attempt = None
            db.commit()
            return None
        task, user, responsible = row
        if event:
            heading = notice.heading
        elif notice.reminder_date:
            heading = reminder_heading(task, notice.reminder_date)
            if recipient != responsible and not still_responsible(db, task, user, notice.reminder_date):
                notice.next_attempt = None
                db.commit()
                return None
        else:
            heading = "你有一项新任务"
        sender = "me" if task.owner_id == recipient else task.owner_id
        card = dict(recipient=user.open_id, title=task.title, due=task.due, task_key=f"{sender}/{task.id}",
                    heading=heading, message_uuid=notice.id)
        if settings.card_actions_enabled and not event and recipient == responsible:
            card.update(version=task.version, stage=task_stage(task, db.get(TaskProgress, task.sequence)))
        db.commit()
        return card

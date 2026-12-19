import json
from datetime import date, timedelta
from hashlib import sha256
from time import time
from urllib.parse import urljoin
from uuid import UUID, uuid4

from sqlalchemy import ForeignKey, delete, func, select, update
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.core.database import Base
from app.integrations.feishu import send_card
from app.modules.daily import beijing_day, daily_rows, follow_up_filters, involved_tasks
from app.modules.reports import monday, risks, weekly_report
from app.modules.tasks import Task
from app.modules.users.models import DirectoryMember, User


class DigestNotice(Base):
    __tablename__ = "digest_notices"

    # 每位成员每类只保留最近一次，周期或风险内容改变时替换发送 UUID。
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    kind: Mapped[str] = mapped_column(primary_key=True)
    id: Mapped[UUID] = mapped_column(unique=True)
    stamp: Mapped[str]
    created_at: Mapped[float]
    next_attempt: Mapped[float | None] = mapped_column(index=True)


def members(settings):
    return select(User).join(DirectoryMember).where(User.tenant_key == settings.FEISHU_TENANT_KEY, User.active)


def risk_stamp(rows):
    return sha256(json.dumps(rows, sort_keys=True, default=str).encode()).hexdigest()


def enqueue_digests(engine, settings, kind):
    today = beijing_day()
    period = monday(today) - timedelta(days=7) if kind == "weekly" else today
    with Session(engine) as db:
        recipients = db.scalars(members(settings)).all()
        pending = {}
        for user in recipients:
            if kind == "risks":
                rows = risks(db, user)
                if not rows:
                    continue
                pending[user.id] = risk_stamp(rows)
            else:
                pending[user.id] = period.isoformat()
        # 先完成只读计算，再以短事务替换变化的记录。清除已消失的风险，允许下次重开时再次提醒。
        if kind == "risks":
            db.execute(delete(DigestNotice).where(
                DigestNotice.kind == kind, DigestNotice.user_id.not_in(pending),
                DigestNotice.user_id.in_(select(User.id).where(User.tenant_key == settings.FEISHU_TENANT_KEY)),
            ))
        if pending:
            now = time()
            statement = insert(DigestNotice)
            new = statement.excluded
            db.execute(statement.on_conflict_do_update(
                index_elements=["user_id", "kind"], where=DigestNotice.stamp != new.stamp,
                set_=dict(id=new.id, stamp=new.stamp, created_at=new.created_at, next_attempt=new.next_attempt),
            ), [dict(user_id=uid, kind=kind, id=uuid4(), stamp=stamp, created_at=now, next_attempt=now)
                for uid, stamp in pending.items()])
        db.commit()


def daily_message(db, user, today):
    rows, recommended, more = daily_rows(db, user, today, 5)
    if recommended:
        rows = []
    review = follow_up_filters(db, user)["review"]
    count = db.scalar(involved_tasks(user, func.count()).where(~Task.done, review))
    lines = []
    if rows:
        titles = dict(db.execute(select(Task.sequence, Task.title).where(
            Task.sequence.in_([row.sequence for row in rows]))).all())
        labels = ["置顶", "退回", "逾期", "今天截止", "进行中"]
        lines = [f"{labels[row.rank]} · {titles[row.sequence][:80]}" for row in rows]
        if more:
            lines.append("更多任务请在工作台查看")
    if count:
        lines.append(f"待我验收 · {count} 项")
    if lines:
        return "今日待办", lines, "/", "打开工作台"


def digest_message(db, user, notice):
    if notice.kind == "daily":
        day = date.fromisoformat(notice.stamp)
        if day == beijing_day():
            return daily_message(db, user, day)
    elif notice.kind == "weekly":
        monday_date = date.fromisoformat(notice.stamp)
        report = weekly_report(db, user, monday_date)
        if report["projects"]:
            lines = [
                f"{p['name']} · 验收 {p['accepted']} · 联调 {p['sessions']} · 复测通过 {p['passed']} / 失败 {p['failed']}"
                for p in report["projects"]
            ]
            heading = f"研发周报 · {monday_date:%m/%d} – {report['end']:%m/%d}"
            return heading, lines, "/research?view=weekly&week=" + notice.stamp, "查看周报"
    else:
        rows = risks(db, user)
        if rows and risk_stamp(rows) == notice.stamp:
            lines = [f"{r['project']} · {r['reason']} · {r['title'][:80]}" for r in rows]
            return f"研发风险 · {len(rows)} 项", lines, "/research?view=risks", "处理风险"


def claim_digest(engine, settings, notice_id):
    now = time()
    with Session(engine, expire_on_commit=False) as db:
        notice = db.scalar(update(DigestNotice).where(
            DigestNotice.id == notice_id, DigestNotice.next_attempt <= now,
        ).values(next_attempt=now + 90).returning(DigestNotice))
        if not notice:
            return None
        db.commit()
        # 队列只保存日期或指纹。发送和重试时均重新核对通讯录、项目授权、任务可见性。
        db.connection().exec_driver_sql("BEGIN")
        user = db.scalar(members(settings).where(User.id == notice.user_id))
        message = digest_message(db, user, notice) if user and now - notice.created_at < 1800 else None
        if message:
            heading, lines, path, button = message
            if len(lines) > 8:
                lines = lines[:8] + [f"另有 {len(lines) - 8} 项"]
            return dict(recipient=user.open_id, heading=heading, text="\n".join(lines), path=path,
                        button=button, message_uuid=notice.id)
        db.rollback()
        db.execute(update(DigestNotice).where(DigestNotice.id == notice_id).values(next_attempt=None))
        db.commit()


def send_digest(client, settings, *, recipient, heading, text, path, button, message_uuid):
    url = urljoin(settings.FEISHU_REDIRECT_URI, path)
    return send_card(client, recipient, heading, text, url, button, message_uuid)

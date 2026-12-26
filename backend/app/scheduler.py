import logging
from datetime import datetime, timedelta, timezone
from functools import partial
from time import time

import httpx2
from apscheduler.schedulers.background import BackgroundScheduler
from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.integrations.feishu import authorize_app, send_expense_card, send_task_card
from app.modules.digests import DigestNotice, claim_digest, enqueue_digests, send_digest
from app.modules.inbox import Activity, ExpenseNotice
from app.modules.task_notifications import TaskEventNotice, claim_card, enqueue_due
from app.modules.task_files import clean_files
from app.modules.tasks import TaskNotice
from app.modules.users.directory import sync_directory
from app.modules.users.models import DirectoryMember, User

BEIJING = timezone(timedelta(hours=8))
logger = logging.getLogger(__name__)


def claim_expense_card(engine, settings, notice_id):
    now = time()
    with Session(engine) as db:
        notice = db.scalar(update(ExpenseNotice).where(
            ExpenseNotice.id == notice_id, ExpenseNotice.next_attempt <= now,
        ).values(next_attempt=now + 90).returning(ExpenseNotice))
        if notice is None:
            return None
        row = db.execute(
            select(Activity.action, User.open_id).join(User, User.id == Activity.owner_id)
            .join(DirectoryMember, DirectoryMember.user_id == User.id)
            .where(Activity.id == notice.activity_id, Activity.tenant_key == settings.FEISHU_TENANT_KEY,
                   User.tenant_key == Activity.tenant_key, User.active)
        ).one_or_none()
        if not row or now - notice.created_at >= 1800:
            notice.next_attempt = None
            db.commit()
            return None
        card = dict(recipient=row.open_id, heading=row.action, expense_id=notice.expense_id, message_uuid=notice.id)
        db.commit()
        return card


def dispatch(engine, settings):
    if not settings.FEISHU_NOTIFICATIONS_ENABLED:
        return
    deliver(engine, settings, TaskNotice, claim_card, send_task_card)
    deliver(engine, settings, TaskEventNotice, partial(claim_card, model=TaskEventNotice), send_task_card)
    deliver(engine, settings, ExpenseNotice, claim_expense_card, send_expense_card)
    if settings.FEISHU_DIGESTS_ENABLED:
        deliver(engine, settings, DigestNotice, claim_digest, send_digest)


def deliver(engine, settings, model, claim, send):
    with Session(engine) as db:
        pending = db.scalars(select(model.id).where(model.next_attempt <= time())
                             .order_by(model.next_attempt).limit(50)).all()
    if not pending:
        return
    with httpx2.Client(timeout=8) as client:
        for notice_id in pending:
            card = claim(engine, settings, notice_id)
            if not card:
                continue
            try:
                if "Authorization" not in client.headers:
                    authorize_app(client, settings)
                send(client, settings, **card)
            except (httpx2.HTTPError, ValueError, KeyError, TypeError, AttributeError) as exc:
                logger.warning("Feishu card deferred: %s (%s)", notice_id, type(exc).__name__)
                if "Authorization" not in client.headers:
                    break
                continue
            with Session(engine) as db:
                db.execute(update(model).where(model.id == notice_id).values(next_attempt=None))
                db.commit()


def refresh_directory(engine, settings):
    with Session(engine) as db:
        try:
            sync_directory(db, settings)
        except HTTPException as exc:
            logger.warning("Feishu directory sync skipped: %s", exc.detail)
        else:
            logger.info("Feishu directory synced")


def start_scheduler(engine, settings):
    scheduler = BackgroundScheduler(timezone=BEIJING)
    scheduler.add_job(clean_files, "cron", hour=4, args=[engine])
    scheduler.add_job(enqueue_due, "cron", hour=9, minute=0, args=[engine], misfire_grace_time=60)
    if settings.FEISHU_NOTIFICATIONS_ENABLED:
        if settings.FEISHU_DIGESTS_ENABLED:
            scheduler.add_job(enqueue_digests, "cron", hour=9, minute=0, args=[engine, settings, "daily"],
                              misfire_grace_time=60)
            scheduler.add_job(enqueue_digests, "cron", day_of_week="mon", hour=9, minute=15,
                              args=[engine, settings, "weekly"], misfire_grace_time=60)
            scheduler.add_job(enqueue_digests, "interval", minutes=5, args=[engine, settings, "risks"])
        scheduler.add_job(dispatch, "interval", seconds=10, args=[engine, settings])
    if settings.FEISHU_DIRECTORY_SYNC_MINUTES:
        scheduler.add_job(refresh_directory, "interval", minutes=settings.FEISHU_DIRECTORY_SYNC_MINUTES,
                          args=[engine, settings], next_run_time=datetime.now(BEIJING), misfire_grace_time=60)
    scheduler.start()
    return scheduler

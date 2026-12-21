import unittest
from datetime import timedelta
from time import time
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.modules.daily import beijing_day
from app.modules.digests import DigestNotice, claim_digest, enqueue_digests
from app.modules.reports import monday
from app.modules.users.models import DirectoryMember
from app.scheduler import dispatch, enqueue_due, start_scheduler

if __package__:
    from . import test_portfolio
else:
    import test_portfolio


class ReportTests(unittest.TestCase):
    fixtures = test_portfolio.PortfolioTests
    call = fixtures.call
    create = fixtures.create
    project = fixtures.project
    change = fixtures.change
    grant = fixtures.grant
    report = fixtures.report
    field = fixtures.field
    action = fixtures.action

    def setUp(self):
        self.fixtures.setUp(self)
        self.settings = Settings(_env_file=None, FEISHU_TENANT_KEY="school", FEISHU_NOTIFICATIONS_ENABLED=True,
                                 FEISHU_DIGESTS_ENABLED=True)
        self.today = beijing_day()

    def notice(self, kind, name="队员"):
        with Session(self.engine) as db:
            return db.get(DigestNotice, (self.ids[name], kind))

    def enqueue(self, kind):
        enqueue_digests(self.engine, self.settings, kind)

    def claim(self, notice):
        return claim_digest(self.engine, self.settings, notice.id)

    def test_daily_merged_delivery_retry_no_empty_or_private_card_to_others(self):
        for title in ["交付 A", "交付 B"]:
            self.change("POST", "tasks", **{**self.task, "title": title, "id": str(uuid4()), "due": str(self.today)})
        self.call("POST", "tasks", "队员", 201, json=dict(group="视觉", title="私人事项", priority="中",
                                                      due=str(self.today)))
        self.enqueue("daily")
        before = self.notice("daily")
        self.assertIsNone(self.claim(self.notice("daily", "旁观者")))
        with patch("app.scheduler.authorize_app"), patch("app.modules.digests.send_card") as send:
            send.side_effect = ValueError
            with self.assertLogs("app.scheduler", level="WARNING"):
                dispatch(self.engine, self.settings)
            self.assertEqual(send.call_count, 1)
            args = send.call_args.args
            self.assertEqual(args[1], "队员")
            for title in ["交付 A", "交付 B", "私人事项"]:
                self.assertIn(title, args[3])
            self.assertEqual(args[-1], before.id)
            self.enqueue("daily")
            self.assertEqual(self.notice("daily").id, before.id)
            with Session(self.engine) as db:
                db.execute(update(DigestNotice).where(DigestNotice.id == before.id).values(next_attempt=0))
                db.commit()
            send.side_effect = None
            dispatch(self.engine, self.settings)
            self.assertEqual(send.call_args.args[-1], before.id)
            self.assertEqual(send.call_count, 2)
            self.enqueue("daily")
            self.assertIsNone(self.notice("daily").next_attempt)

    def test_changes_recheck_scope_and_clear_risks(self):
        path = self.report("底盘掉电")
        self.change("PUT", path, **self.ticket)
        self.enqueue("risks")
        first = self.notice("risks")
        self.assertIn("底盘掉电", self.claim(first)["text"])
        self.assertIsNone(self.notice("risks", "旁观者"))
        self.enqueue("risks")
        self.assertEqual(first.id, self.notice("risks").id)
        manager = self.notice("risks", "负责人")
        self.change("POST", path + "/fix", solution="换线")
        self.assertIsNone(self.claim(manager))
        self.enqueue("risks")
        self.assertIsNone(self.notice("risks"))
        latest = self.notice("risks", "负责人")
        self.assertNotEqual(manager.id, latest.id)
        self.assertIn("待复测", self.claim(latest)["text"])
        self.change("POST", path + "/retest", passed=False, evidence="仍掉电")
        self.enqueue("risks")
        self.assertNotEqual(first.id, self.notice("risks").id)
        self.grant("队员", None)
        self.assertIsNone(self.claim(self.notice("risks")))
        self.change("POST", path + "/fix", solution="换电池")
        self.change("POST", path + "/retest", passed=True, evidence="通过")
        self.enqueue("risks")
        self.assertIsNone(self.notice("risks", "负责人"))

    def test_plan_risk_filtered_and_rechecked_on_directory_removal(self):
        for days in (5, 2):
            self.change("POST", "tasks", **{**self.task, "id": str(uuid4()),
                        "title": f"第{days}天任务", "due": str(self.today + timedelta(days=days))})
        tasks = self.call("GET", f"research/projects/{self.pid}/plan")["tasks"]
        source, target = sorted(tasks, key=lambda item: item["due"], reverse=True)
        self.change("POST", "plan/dependencies", source=source["sequence"], kind="task", target=target["sequence"])
        self.assertEqual(self.call("GET", "research/risks", "旁观者"), [])
        row, = self.call("GET", "research/risks", "负责人")
        self.assertEqual(row["reason"], "前置日期冲突")
        self.enqueue("risks")
        notice = self.notice("risks", "负责人")
        with Session(self.engine) as db:
            db.delete(db.get(DirectoryMember, self.ids["负责人"]))
            db.commit()
        self.assertIsNone(self.claim(notice))
        self.call("GET", "research/risks", "负责人", 403)

    def test_weekly_sources_week_boundaries_and_revocation(self):
        self.change("POST", "tasks", **self.task)
        self.action("submit", "测试完成")
        self.action("approve", actor="队长")
        self.change("POST", "sessions", starts_at=int(time() * 1000), vehicle_ids=[self.car],
                    participant_ids=[self.ids["队员"]], items="测试电源")
        session, = self.field(view="sessions")["sessions"]
        self.change("POST", f"sessions/{session['id']}/result", result="正常")
        path = self.report()
        self.change("PUT", path, **self.ticket)
        self.change("POST", path + "/fix", solution="换线")
        self.change("POST", path + "/retest", passed=True, evidence="通过")
        report = self.call("GET", "research/weekly", "队员")
        self.assertEqual(report["start"], str(monday(self.today)))
        group, = report["projects"]
        self.assertEqual((group["accepted"], group["sessions"], group["passed"]), (1, 1, 1))
        self.assertEqual(len(group["records"]), 3)
        self.assertEqual(self.call("GET", "research/weekly", "旁观者")["projects"], [])
        self.assertEqual(self.call("GET", "research/weekly", params={"week": self.today - timedelta(days=7)})["projects"], [])
        with patch("app.modules.digests.beijing_day", return_value=self.today + timedelta(days=7)):
            self.enqueue("weekly")
        card = self.claim(self.notice("weekly"))
        self.assertIn("联调 1", card["text"])
        self.assertIn(str(monday(self.today)), card["path"])
        self.grant("负责人", None)
        self.assertIsNone(self.claim(self.notice("weekly", "负责人")))

    def test_digest_schedule_keeps_individual_due_reminders(self):
        with patch("app.scheduler.BackgroundScheduler") as scheduler:
            start_scheduler(None, self.settings)
            jobs = scheduler.return_value.add_job.call_args_list
            self.assertEqual({job.kwargs["args"][-1] for job in jobs if job.args[0] == enqueue_digests},
                             {"daily", "weekly", "risks"})
            self.assertEqual(sum(job.args[0] == enqueue_due for job in jobs), 1)
            self.assertEqual(len(jobs), 5)

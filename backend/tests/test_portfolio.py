import unittest
from datetime import datetime, timedelta, timezone
from time import time
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy.orm import Session

from app.modules.field import FieldSession
from app.modules.research import Season
from app.modules.users.models import DirectoryMember, User

if __package__:
    from . import test_field
else:
    import test_field


class PortfolioTests(unittest.TestCase):
    setUp = test_field.FieldTests.setUp
    call = test_field.FieldTests.call
    create = test_field.FieldTests.create
    project = test_field.FieldTests.project
    change = test_field.FieldTests.change
    grant = test_field.FieldTests.grant
    field = test_field.FieldTests.field
    report = test_field.FieldTests.report

    def portfolio(self, actor="队员", member="队员", expected=200, **params):
        return self.call("GET", "portfolio", actor, expected, params=dict(member_id=self.ids[member], **params))

    def action(self, kind, text="", actor="队员"):
        path = f"tasks/{self.ids['队长']}/{self.task['id']}"
        version = self.call("GET", path)["version"]
        self.call("POST", path + "/entries", actor, data=dict(kind=kind, text=text, version=version,
                                                              request_id=str(uuid4())))

    def test_acceptance_rework_reopen_and_sharing(self):
        self.call("POST", "tasks", "队员", 409, json=dict(
            id=str(uuid4()), group="视觉", title="跳过验收", done=True, priority="中", due="2027-01-10"))
        self.call("POST", "tasks", expected=201, json=dict(**self.task, shared=True))
        self.action("submit", "旧稿 https://old.example.com")
        self.action("return", "补测试", "组长")
        url = "https://example.feishu.cn/docx/final"
        self.action("submit", f"新版 {url}，见附件 {url} javascript:alert(1)")
        self.assertEqual(self.portfolio("队长")["items"], [])
        self.action("approve", actor="队长")
        for actor in ["队员", "组长", "队长"]:
            result = self.portfolio(actor)
            self.assertEqual(result["stats"], dict(task=1, session=0, retest=0))
            item, = result["items"]
            self.assertEqual(item["task_id"], self.task["id"])
            self.assertEqual(item["links"], [url])
            self.assertEqual(item["rework"], 1)
            self.assertEqual(set(item["collaborators"]), {"组长", "队长"})
        public = self.portfolio("旁观者")
        self.assertEqual(public["view"], "shared")
        self.assertIsNone(public["stats"])
        item, = public["items"]
        self.assertEqual(item["title"], self.task["title"])
        self.assertNotIn("task_id", item)
        self.assertNotIn("补测试", str(public))
        self.assertNotIn(url, str(public))
        self.action("reopen", actor="队长")
        self.assertEqual(self.portfolio()["items"], [])
        self.action("submit", "终稿")
        self.action("approve", actor="队长")
        self.assertEqual(self.portfolio()["stats"]["task"], 1)
        self.assertEqual(self.portfolio()["items"][0]["rework"], 2)

    def test_project_scope_and_revocation(self):
        self.change("POST", "tasks", vehicle_ids=[self.car, self.other], **self.task)
        self.action("submit", "专属成果")
        self.action("approve", actor="队长")
        self.task.update(id=str(uuid4()), title="普通任务")
        self.call("POST", "tasks", expected=201, json=self.task)
        self.action("submit", "另一份成果")
        self.action("approve", actor="队长")
        self.assertEqual(self.portfolio("队长")["stats"]["task"], 2)
        self.assertEqual(self.portfolio("负责人")["stats"]["task"], 1)
        self.assertEqual(self.portfolio("旁观者")["items"], [])
        self.grant("负责人", "dispatch")
        self.assertIsNone(self.portfolio("负责人")["stats"])
        self.assertEqual(self.portfolio("负责人")["items"], [])
        with Session(self.engine) as db:
            db.delete(db.get(DirectoryMember, self.ids["组长"]))
            db.get(User, self.ids["旁观者"]).tenant_key = "other"
            db.commit()
        self.portfolio("组长", expected=403)
        self.portfolio("队长", "旁观者", 404)

    def test_field_sources_and_cross_tenant_filter(self):
        self.change("POST", "sessions", starts_at=int(time() * 1000), items="测车",
                    document_url="https://example.com/log", vehicle_ids=[self.car, self.other],
                    participant_ids=[self.ids["队员"], self.ids["负责人"]])
        session, = self.field(view="sessions")["sessions"]
        self.assertEqual(self.portfolio()["items"], [])
        self.change("POST", f"sessions/{session['id']}/result", result="供电异常")
        path = self.report()
        self.change("PUT", path, **self.ticket)
        for passed in [False, True]:
            self.change("POST", path + "/fix", solution="维修")
            self.change("POST", path + "/retest", "负责人", passed=passed, evidence="复测记录")
        own = self.portfolio("负责人", "负责人")
        self.assertEqual(own["stats"], dict(task=0, session=1, retest=2))
        self.assertEqual(self.portfolio()["stats"]["retest"], 0)
        public = self.portfolio("旁观者", "负责人")
        self.assertIsNone(public["stats"])
        self.assertIn("https://example.com/log", str(public))
        self.assertNotIn("participant_ids", str(public))
        with Session(self.engine) as db:
            db.query(Season).update({Season.tenant_key: "other"})
            db.commit()
        self.assertEqual(self.portfolio("负责人", "负责人")["items"], [])

    def test_beijing_week_edges_and_paging(self):
        monday = datetime(2026, 12, 14, tzinfo=timezone(timedelta(hours=8)))
        start = int(monday.timestamp() * 1000)
        with Session(self.engine) as db:
            for index in range(-1, 21):
                db.add(FieldSession(project_id=self.pid, actor_id=self.ids["队长"], starts_at=start + index,
                                    participant_ids=[self.ids["队员"]], vehicle_ids=[self.car],
                                    items=str(index), result="已测", document_url=""))
            db.commit()
        with patch("app.modules.portfolio.beijing_day", return_value=monday.date()):
            last = self.portfolio(period="last_week")
            self.assertEqual([row["title"] for row in last["items"]], ["-1"])
            first = self.portfolio(period="this_week")
            self.assertEqual(first["stats"]["session"], 21)
            self.assertEqual(len(first["items"]), 20)
            second = self.portfolio(period="this_week", offset=first["next"])
            self.assertEqual([row["title"] for row in second["items"]], ["0"])
            self.assertIsNone(second["next"])
        self.portfolio(period="unknown", expected=422)

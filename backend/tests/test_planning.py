import unittest
from datetime import date
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.planning import Dependency, TaskStart
from app.modules.users.models import DirectoryMember

if __package__:
    from . import test_research
else:
    import test_research


class PlanningTests(unittest.TestCase):
    # 使用研究项目的原有租户、角色和 API 客户端，避免重复执行其测试用例。
    call = test_research.ResearchTests.call
    create = test_research.ResearchTests.create
    project = test_research.ResearchTests.project
    change = test_research.ResearchTests.change
    grant = test_research.ResearchTests.grant

    def setUp(self):
        test_research.ResearchTests.setUp(self)
        self.enterContext(patch("app.modules.planning.beijing_day", return_value=date(2027, 1, 10)))
        self.grant("负责人", "manage")
        self.grant("队员")

    def plan(self, actor="队长", expected=200):
        return self.call("GET", f"research/projects/{self.pid}/plan", actor, expected)

    def task_row(self, name, due, *, legacy=False):
        data = {**self.task, "id": str(uuid4()), "title": name, "due": due}
        if legacy:
            self.call("POST", "tasks", expected=201, json=data)
            self.change("POST", "links", task_id=data["id"], owner_id=self.ids["队长"], task_version=1)
        else:
            self.change("POST", "tasks", **data)
        return next(item for item in self.plan()["tasks"] if item["id"] == data["id"])

    def link(self, source, target, kind="task", **kwargs):
        self.change("POST", "plan/dependencies", source=source, target=target, kind=kind, **kwargs)

    def unlink(self, source, target, kind="task", actor="队长", expected=200):
        path = f"research/projects/{self.pid}/plan/dependencies/{source}/{kind}/{target}"
        self.call("DELETE", path, actor, expected, params={"version": self.plan()["version"]})

    def test_transitive_conflicts_and_overdue_without_rescheduling(self):
        a = self.task_row("设计", "2027-01-09")["sequence"]
        b = self.task_row("装配", "2027-01-20")["sequence"]
        c = self.task_row("联调", "2027-01-25")["sequence"]
        self.change("POST", "milestones", name="上场", planned="2027-01-30")
        milestone = self.plan()["milestones"][0]["id"]
        self.change("POST", "plan/checkpoints", name="分区赛", planned="2027-02-02")
        checkpoint = self.plan()["checkpoints"][0]["id"]
        version = self.plan()["version"]
        self.link(a, b, actor="负责人")
        self.link(b, c, expected=409, version=version)
        self.link(b, c)
        self.link(a, b, expected=409)
        self.link(c, a, expected=409)
        self.link(c, c, expected=409)
        self.link(c, milestone, "milestone")
        self.link(b, checkpoint, "checkpoint")
        plan = self.plan("负责人")
        tasks = {item["sequence"]: item for item in plan["tasks"]}
        self.assertEqual(tasks[a]["risks"], ["已逾期"])
        for row in [tasks[b], tasks[c], plan["milestones"][0], plan["checkpoints"][0]]:
            self.assertEqual(row["risks"], ["受前置任务影响"])
        self.assertEqual(tasks[c]["due"], "2027-01-25")
        self.assertEqual(plan["milestones"][0]["planned"], "2027-01-30")
        self.unlink(a, b, actor="负责人")
        self.assertEqual(self.plan()["milestones"][0]["risks"], [])
        path = f"plan/tasks/{c}/start"
        self.change("PUT", path, start="2027-01-26", expected=422)
        self.change("PUT", path, start="2027-01-19", actor="负责人")
        plan = self.plan()
        self.assertEqual(next(t for t in plan["tasks"] if t["sequence"] == c)["risks"], ["前置日期冲突"])
        self.assertEqual(plan["milestones"][0]["risks"], ["受前置任务影响"])
        self.change("PUT", path, start=None)
        self.assertEqual(self.plan()["milestones"][0]["risks"], [])
        self.unlink(c, milestone, "milestone")
        self.assertEqual(self.plan()["milestones"][0]["predecessors"], [])
        self.assertTrue(any(row["action"] == "添加依赖" for row in self.call("GET", "members/audit")))

    def test_hidden_middle_of_chain_cannot_leak_or_allow_cycles(self):
        a = self.task_row("加工", "2027-01-12")["sequence"]
        hidden = self.task_row("受限记录", "2027-01-09", legacy=True)
        b = hidden["sequence"]
        c = self.task_row("验收", "2027-01-20")["sequence"]
        self.link(a, b)
        self.link(b, c)
        self.change("POST", "milestones", name="首测", planned="2027-02-03")
        milestone = self.plan()["milestones"][0]["id"]
        self.link(b, milestone, "milestone")
        self.change("PUT", f"plan/tasks/{b}/start", start="2027-01-08")
        self.assertEqual(self.plan("旁观者")["tasks"], [])
        visible = self.plan("负责人")
        self.assertEqual({t["sequence"] for t in visible["tasks"]}, {a, c})
        for item in [*visible["tasks"], *visible["milestones"]]:
            self.assertEqual(item["predecessors"], [])
            self.assertEqual(item["risks"], [])
        self.link(c, a, actor="负责人", expected=409)
        self.link(c, b, actor="负责人", expected=404)
        self.unlink(b, c, actor="负责人", expected=404)
        self.link(c, a, actor="队员", expected=403)
        self.change("PUT", f"plan/tasks/{b}/start", actor="负责人", start=None, expected=404)
        edit = dict(version=1, done=False, group="视觉", title=hidden["title"], priority="中",
                    due=hidden["due"], assignee_id=None)
        self.call("PUT", f"tasks/{hidden['id']}", json=edit)
        with Session(self.engine) as db:
            self.assertIsNone(db.scalar(select(Dependency)))
            self.assertIsNone(db.get(TaskStart, b))
            db.delete(db.get(DirectoryMember, self.ids["负责人"]))
            db.commit()
        self.plan("负责人", 403)

    def test_season_nodes_share_dates_but_project_edges_remain_local(self):
        fields = dict(name="区域赛", planned="2027-03-01")
        self.change("POST", "plan/checkpoints", "负责人", 403, **fields)
        self.change("POST", "plan/checkpoints", **fields)
        self.change("POST", "plan/checkpoints", expected=409, **fields)
        node = self.plan("旁观者")["checkpoints"][0]
        seq = self.task_row("终检", "2027-04-01")["sequence"]
        self.link(seq, node["id"], "checkpoint")
        self.assertEqual(self.plan()["checkpoints"][0]["risks"], ["前置日期冲突"])
        original = self.pid
        version = self.plan()["version"]
        self.pid = self.call("POST", "research/projects", json=dict(
            season_id=self.project()["season_id"], name="英雄",
        ))["id"]
        self.assertEqual(self.plan()["checkpoints"], [node])
        self.change("PUT", f"plan/checkpoints/{node['id']}", name="区域赛", planned="2027-04-02")
        self.link(seq, node["id"], "checkpoint", expected=404)
        self.pid = original
        self.assertEqual(self.plan()["checkpoints"][0]["risks"], [])
        self.change("POST", "plan/checkpoints", version=version, expected=409, name="旧日期", planned="2027-03-25")
        self.pid = self.create("2028")
        self.assertEqual(self.plan()["checkpoints"], [])
        self.change("PUT", f"plan/checkpoints/{node['id']}", expected=404, **fields)

import unittest
from uuid import uuid4

from sqlalchemy.orm import Session

from app.modules.field import Fault
from app.modules.research import Season
from app.modules.users.models import DirectoryMember

if __package__:
    from . import test_research
else:
    import test_research


class FieldTests(unittest.TestCase):
    call = test_research.ResearchTests.call
    create = test_research.ResearchTests.create
    project = test_research.ResearchTests.project
    change = test_research.ResearchTests.change
    grant = test_research.ResearchTests.grant

    def setUp(self):
        test_research.ResearchTests.setUp(self)
        self.grant("负责人", "manage")
        self.grant("队员")
        self.change("POST", "vehicles", code="03")
        self.change("POST", "vehicles", code="04")
        self.car, self.other = [v["id"] for v in self.project()["vehicles"]]
        self.ticket = dict(module="底盘", severity="critical", owner_id=self.ids["队员"], reproduction="起步加速")

    def field(self, actor="队长", expected=200, **params):
        return self.call("GET", f"research/projects/{self.pid}/field", actor, expected, params=params)

    def report(self, description="掉电", **fields):
        self.change("POST", "faults", "旁观者", vehicle_id=self.car, description=description, **fields)
        return f"faults/{self.field()['faults'][0]['id']}"

    def assert_status(self, status, locked=True):
        first, second = self.project("旁观者")["vehicles"]
        self.assertEqual((first["status"], first["locked"]), (status, locked))
        self.assertEqual((second["status"], second["locked"]), ("pending", False))

    def test_project_condition_respects_legacy_faults_across_registrations(self):
        path = self.report()
        self.change("PUT", path, **self.ticket)
        self.change("PUT", f"vehicles/{self.other}", status="ready", note="另一台已通过")
        self.change("PUT", "status", expected=409, status="ready", note="覆盖")
        self.assertEqual(self.project()["condition"]["status"], "blocked")
        self.change("POST", path + "/fix", solution="更换电池")
        self.assertEqual(self.project()["condition"]["status"], "retest")
        self.change("POST", path + "/retest", passed=True, evidence="启动成功")
        self.change("PUT", "status", status="ready", note="整体已通过")
        self.assertEqual(self.project()["condition"]["note"], "整体已通过")
        self.assertEqual(len(self.project()["vehicles"]), 2)

    def test_critical_failure_reopens_with_history_and_invalidates_previous_confirmation(self):
        vehicle = f"vehicles/{self.car}"
        self.change("PUT", vehicle, "负责人", status="ready", note="首轮通过")
        path = self.report()
        self.assert_status("ready", False)
        self.change("PUT", path, "队员", 403, **self.ticket)
        self.change("POST", path + "/fix", expected=409, solution="未开工单")
        self.change("PUT", path, "负责人", **self.ticket)
        self.assert_status("blocked")
        self.change("PUT", path, expected=409, **{**self.ticket, "severity": "normal"})
        self.change("PUT", vehicle, expected=409, status="ready", note="覆盖")
        self.change("POST", path + "/retest", expected=409, passed=True, evidence="无方案")
        self.change("POST", path + "/fix", "旁观者", 403, solution="移除")
        self.change("POST", path + "/fix", "队员", solution="更换电池")
        self.assert_status("retest")
        self.change("PUT", vehicle, expected=409, status="pending")
        self.change("POST", path + "/retest", "队员", 403, passed=True, evidence="自测")
        self.change("POST", path + "/retest", expected=422, passed=False, evidence=" ")
        self.change("POST", path + "/retest", "负责人", passed=False, evidence="仍然掉电")
        self.assert_status("blocked")
        self.change("POST", path + "/fix", "队员", solution="更换线束")
        self.change("POST", path + "/retest", "负责人", passed=True, evidence="连续十次启动通过")
        self.assert_status("pending", False)
        self.change("PUT", path, expected=409, **self.ticket)
        self.change("PUT", vehicle, "负责人", status="ready", note="线束复测通过")
        self.assert_status("ready", False)
        field = self.field("旁观者")
        self.assertEqual(field["version"], self.project()["version"])
        fault, = field["faults"]
        self.assertEqual(fault["status"], "closed")
        history = fault["history"]
        self.assertEqual([e["kind"] for e in history], ["quick", "open", "fix", "fail", "fix", "pass"])
        self.assertEqual((history[3]["note"], history[4]["actor"]), ("仍然掉电", "队员"))
        logs = self.field("旁观者", view="logs")["logs"]
        self.assertEqual([log["status"] for log in logs],
                         ["ready", "pending", "retest", "blocked", "retest", "blocked", "ready"])
        self.assertEqual(logs[0]["actor"], "负责人")
        self.assertTrue(any(a["action"] == "复测失败" for a in self.call("GET", "members/audit")))

    def test_multiple_faults_prioritize_open_critical_and_check_current_owner_access(self):
        first = self.report()
        self.change("PUT", first, **self.ticket)
        second = self.report("转向失灵")
        self.change("PUT", second, **{**self.ticket, "owner_id": self.ids["负责人"]})
        self.change("POST", second + "/fix", solution="更换电机")
        self.assert_status("blocked")
        self.assertEqual(self.project()["vehicles"][0]["owner_id"], self.ids["队员"])
        self.grant("队员", None)
        self.change("POST", first + "/fix", "队员", 403, solution="撤权后")
        self.change("POST", first + "/fix", solution="更换线束")
        self.assert_status("retest")
        self.change("POST", first + "/retest", passed=True, evidence="已通过")
        self.assert_status("retest")
        self.change("POST", second + "/retest", passed=True, evidence="已通过")
        self.assert_status("pending", False)

    def test_joint_session_permissions_scope_and_version(self):
        plan = dict(starts_at=1799000000000, items="场地测试", participant_ids=[self.ids["队员"], self.ids["旁观者"]],
                    vehicle_ids=[self.car, self.other], document_url="https://example.feishu.cn/docx/abc")
        self.change("POST", "sessions", "队员", 403, **plan)
        for invalid in (dict(vehicle_ids=[self.car] * 2), dict(participant_ids=[self.ids["队员"]] * 2),
                        dict(document_url="javascript:alert(1)"), dict(document_url="https://a.com/" + "b" * 2040)):
            self.change("POST", "sessions", expected=422, **{**plan, **invalid})
        self.change("POST", "sessions", "负责人", **plan)
        session, = self.field("旁观者", view="sessions")["sessions"]
        self.assertEqual(session, dict(**plan, actor="负责人", id=session["id"], result="", issues=[]))
        path = f"sessions/{session['id']}/result"
        self.change("POST", path, "队员", 403, result="测试")
        version = self.project()["version"]
        fault = self.report(session_id=session["id"])
        self.change("POST", path, expected=409, version=version, result="旧版本")
        self.change("POST", path, "负责人", result="发现底盘问题")
        self.change("POST", path, expected=409, result="覆盖")
        recorded, = self.field(view="sessions")["sessions"]
        self.assertEqual(recorded["result"], "发现底盘问题")
        self.assertEqual(recorded["issues"][0]["description"], "掉电")
        self.assertEqual(self.field()["faults"][0]["session_id"], session["id"])
        self.change("POST", "vehicles", code="05")
        extra = self.project()["vehicles"][-1]["id"]
        self.change("POST", "faults", expected=422, vehicle_id=extra, session_id=session["id"], description="未参与")
        self.pid = self.create("2028")
        self.change("POST", "vehicles", code="03")
        car = self.project()["vehicles"][0]["id"]
        self.change("POST", "faults", expected=404, vehicle_id=car, session_id=session["id"], description="跨赛季")
        self.change("POST", "faults", expected=422, vehicle_id=self.car, description="旧车")
        self.change("PUT", fault, expected=404, **self.ticket)
        self.change("POST", path, expected=404, result="跨赛季")
        self.assertEqual(self.field(), dict(version=self.project()["version"], next=None, faults=[], sessions=[], logs=[]))
        with Session(self.engine) as db:
            db.delete(db.get(DirectoryMember, self.ids["旁观者"]))
            db.commit()
        self.field("旁观者", 403)
        self.change("POST", "faults", "旁观者", 403, vehicle_id=car, description="撤权后")

    def test_field_pages_prioritize_active_and_require_consistent_version(self):
        self.report("待处理")
        with Session(self.engine) as db:
            db.add_all(Fault(vehicle_id=self.car, description=str(i), status="closed") for i in range(21))
            db.commit()
        first = self.field()
        self.assertEqual(first["faults"][0]["description"], "待处理")
        self.assertEqual(first["next"], 20)
        cursor = dict(offset=first["next"], version=first["version"])
        last = self.field(**cursor)
        self.assertIsNone(last["next"])
        self.assertEqual(len({f["id"] for f in first["faults"] + last["faults"]}), 22)
        self.report("新增")
        self.field(expected=409, **cursor)

    def test_foreign_project_hides_fault_even_on_owner_fix_path(self):
        path = self.report()
        self.change("PUT", path, **self.ticket)
        season = self.project()["season_id"]
        with Session(self.engine) as db:
            db.get(Season, season).tenant_key = "another-school"
            db.commit()
        self.field("队长", 404)
        base = f"research/projects/{self.pid}/"
        body = dict(version=1, solution="越权操作")
        hidden = self.call("POST", base + path + "/fix", "队员", 404, json=body)
        missing = self.call("POST", base + "faults/9999/fix", "队员", 404, json=body)
        self.assertEqual(hidden, missing)

    def test_restricted_repair_task_hidden_and_withdrawal_keeps_fault(self):
        path = self.report()
        ref = dict(owner_id=self.ids["队长"], task_id=self.task["id"])
        ticket = {**self.ticket, "severity": "normal", "task": ref}
        self.call("POST", "tasks", expected=201, json=self.task)
        self.change("PUT", path, expected=404, **ticket)
        self.change("POST", "links", task_version=1, **ref)
        self.change("PUT", path, "负责人", 404, **ticket)
        self.change("PUT", path, **ticket)
        self.assert_status("pending", False)
        for actor in ("旁观者", "负责人"):
            field = self.field(actor)
            self.assertIsNone(field["faults"][0]["task"])
            self.assertNotIn(self.task["id"], str(field))
            self.assertNotIn(self.task["title"], str(field))
        self.change("PUT", path, "负责人", **{**ticket, "task": None})
        self.assertEqual(self.field("队员")["faults"][0]["task"], ref)
        self.change("PUT", path, expected=404, **{**ticket, "task": {**ref, "task_id": str(uuid4())}})
        edit = {k: v for k, v in self.task.items() if k not in ("id", "assignee_id")}
        self.call("PUT", f"tasks/{self.task['id']}", json=dict(**edit, version=1, done=False, assignee_id=None))
        fault, = self.field()["faults"]
        self.assertIsNone(fault["task"])
        self.assertEqual(fault["status"], "open")

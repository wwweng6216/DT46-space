import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.database import create_database
from app.core.security import issue_token
from app.main import create_app
from app.modules.field import Fault, FaultEvent, FieldSession
from app.modules.planning import Dependency, TaskStart
from app.modules.research import Milestone, ProjectMember, ProjectTask, Registration, Vehicle, VehicleLog
from app.modules.tasks import Task
from app.modules.users.access import MemberAccess
from app.modules.users.models import Department, DepartmentMember, DirectoryMember, User


class ResearchTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        settings = Settings(_env_file=None, DATABASE_URL=f"sqlite:///{Path(temp) / 'research.db'}",
                            JWT_SECRET_KEY="research-only-" * 4, FEISHU_TENANT_KEY="school", FEISHU_APP_ID="cli_test")
        self.client = self.enterContext(TestClient(create_app(settings)))
        self.engine = create_database(settings.DATABASE_URL)
        self.addCleanup(self.engine.dispose)
        with Session(self.engine) as db:
            team = Department(tenant_key="school", name="视觉", open_department_id="vision")
            roles = {"队长": "captain", "组长": "leader", "协调员": "member", "队员": "member",
                     "负责人": "member", "旁观者": "member"}
            users = {name: User(tenant_key="school", name=name, open_id=name, role=role)
                     for name, role in roles.items()}
            db.add_all([team, *users.values()])
            db.flush()
            self.ids = {name: user.id for name, user in users.items()}
            self.headers = {name: {"Authorization": f"Bearer {issue_token(settings, user.id)}"}
                            for name, user in users.items()}
            for user in users.values():
                db.add(DirectoryMember(user_id=user.id))
                db.add(DepartmentMember(user_id=user.id, department_id=team.id))
            db.add(MemberAccess(user_id=self.ids["组长"], managed_groups=[team.public_id]))
            db.commit()
        self.pid = self.create("2027")
        self.task = dict(id=str(uuid4()), group="视觉", title="升级算法", priority="中",
                         due="2027-01-10", assignee_id=self.ids["队员"])

    def call(self, method, url, actor="队长", expected=200, **kwargs):
        response = self.client.request(method, "/api/" + url, headers=self.headers[actor], **kwargs)
        self.assertEqual(response.status_code, expected, response.text)
        if response.content:
            return response.json()

    def create(self, season):
        sid = self.call("POST", "research/seasons", json=dict(name=season))["id"]
        return self.call("POST", "research/projects", json=dict(season_id=sid, name="全向步兵"))["id"]

    def project(self, actor="队长"):
        return next(p for p in self.call("GET", "research", actor)["projects"] if p["id"] == self.pid)

    def change(self, method, path, actor="队长", expected=200, **fields):
        if "version" not in fields:
            fields["version"] = self.project()["version"]
        return self.call(method, f"research/projects/{self.pid}/{path}", actor, expected, json=fields)

    def grant(self, name, access="coordinate", **kwargs):
        return self.change("PUT", f"members/{self.ids[name]}", access=access, **kwargs)

    def test_project_operations_without_vehicle_registration(self):
        self.grant("负责人", "manage")
        self.grant("队员")
        self.assertEqual(self.project()["condition"]["status"], "pending")
        self.change("PUT", "status", "队员", 403, status="ready", note="自测")
        self.change("PUT", "status", "负责人", status="ready", note="验收通过")
        self.assertEqual(self.project()["condition"]["note"], "验收通过")
        self.change("POST", "tasks", **self.task)
        self.change("POST", "sessions", participant_ids=[self.ids["队员"]], items="首测",
                    starts_at=1799000000000, document_url="")
        field = f"research/projects/{self.pid}/field"
        session, = self.call("GET", field + "?view=sessions")["sessions"]
        self.change("POST", "faults", "队员", description="无法启动", session_id=session["id"])
        fault, = self.call("GET", field)["faults"]
        self.change("PUT", f"faults/{fault['id']}", module="底盘", severity="critical",
                    owner_id=self.ids["队员"], reproduction="上电")
        project = self.project()
        self.assertEqual(project["vehicles"], [])
        self.assertEqual(project["task_count"], 1)
        self.assertTrue(project["condition"]["locked"])
        self.assertEqual(project["condition"]["status"], "blocked")
        self.change("PUT", "status", expected=409, status="ready", note="覆盖")
        self.change("POST", f"faults/{fault['id']}/fix", "队员", solution="重新接线")
        self.assertEqual(self.project()["condition"]["status"], "retest")
        self.change("POST", f"faults/{fault['id']}/retest", passed=True, evidence="复测通过")
        self.assertFalse(self.project()["condition"]["locked"])
        self.change("PUT", "status", status="ready", note="可上场")
        self.assertEqual(self.call("GET", field + "?view=logs")["logs"][0]["note"], "可上场")

    def test_project_trash_preserves_links_and_checks_access_and_version(self):
        self.grant("负责人", "manage", lead=True)
        self.grant("队员")
        self.change("POST", "vehicles", code="03")
        car = self.project()["vehicles"][0]["id"]
        self.change("POST", "tasks", vehicle_ids=[car], **self.task)
        self.change("POST", "milestones", name="首测", planned="2027-01-10")
        self.change("POST", "sessions", vehicle_ids=[car], participant_ids=[self.ids["队员"]],
                    items="测试", starts_at=1799000000000, document_url="")
        path = f"research/projects/{self.pid}"
        old = self.project()
        name = dict(name="  步兵 A  ", version=old["version"])
        self.call("PUT", path, "负责人", 403, json=name)
        self.call("PUT", path, json=name)
        project = self.project()
        self.assertEqual(project["name"], "步兵 A")
        self.call("DELETE", path, expected=409, json=dict(version=old["version"]))
        change = dict(version=project["version"])
        self.call("DELETE", path, "负责人", 403, json=change)
        self.call("DELETE", path, json=change)
        overview = self.call("GET", "research")
        self.assertEqual(overview["projects"], [])
        self.assertNotIn("trash", self.call("GET", "research", "负责人"))
        item, = overview["trash"]
        self.assertEqual(item["id"], self.pid)
        self.call("GET", path + "/field", expected=404)
        self.call("GET", path + "/plan", expected=404)
        self.call("PUT", path, expected=404, json=name)
        self.call("POST", "research/projects", expected=409, json=dict(name=item["name"], season_id=item["season_id"]))
        self.call("POST", path + "/restore", expected=409, json=change)
        restore = dict(version=item["version"])
        self.call("POST", path + "/restore", "负责人", 403, json=restore)
        self.call("POST", path + "/restore", json=restore)
        self.call("POST", path + "/restore", expected=404, json=restore)
        self.assertEqual(self.call("GET", "research")["trash"], [])
        self.assertEqual(self.project(), {**project, "version": item["version"] + 1})
        self.assertEqual(self.call("GET", path + "/field?view=sessions")["sessions"][0]["items"], "测试")

    def test_purge_only_removes_trashed_project_records(self):
        other = self.pid
        self.change("POST", "vehicles", code="03")
        self.change("PUT", f"vehicles/{self.project()['vehicles'][0]['id']}", status="ready", note="已检查")
        unrelated = self.project()
        self.pid = self.create("2028")
        self.grant("队员")
        self.change("POST", "vehicles", code="03")
        car = self.project()["vehicles"][0]["id"]
        self.change("PUT", f"vehicles/{car}", status="ready", note="首次联调")
        self.change("POST", "sessions", vehicle_ids=[car], participant_ids=[self.ids["队员"]],
                    items="测试", starts_at=1799000000000, document_url="")
        path = f"research/projects/{self.pid}"
        session = self.call("GET", path + "/field?view=sessions")["sessions"][0]
        self.change("POST", "faults", vehicle_id=car, session_id=session["id"], description="掉电")
        self.change("POST", "tasks", vehicle_ids=[car], **self.task)
        self.change("POST", "milestones", name="首测", planned="2027-01-10")
        plan = self.call("GET", path + "/plan")
        sequence = plan["tasks"][0]["sequence"]
        self.change("PUT", f"plan/tasks/{sequence}/start", start="2027-01-01")
        self.change("POST", "plan/dependencies", source=sequence, target=plan["milestones"][0]["id"], kind="milestone")
        project = self.project()
        old = dict(version=project["version"])
        purge = path + "/purge"
        self.call("DELETE", purge, expected=404, json=old)
        self.call("DELETE", path, json=old)
        item, = self.call("GET", "research")["trash"]
        body = dict(version=item["version"])
        self.call("DELETE", purge, "队员", 403, json=body)
        self.call("DELETE", purge, expected=409, json=old)
        self.call("DELETE", purge, json=body)
        self.call("DELETE", purge, expected=404, json=body)
        self.call("POST", path + "/restore", expected=404, json=body)
        self.assertEqual(self.call("GET", "research")["trash"], [])
        self.pid = other
        self.assertEqual(self.project(), unrelated)
        with Session(self.engine) as db:
            for model in (ProjectTask, ProjectMember, Fault, FaultEvent, FieldSession, Milestone, Dependency, TaskStart):
                self.assertIsNone(db.scalar(select(model)), model)
            for model in (Vehicle, Registration, VehicleLog, Task):
                self.assertEqual(db.scalar(select(func.count()).select_from(model)), 1, model)
        self.assertEqual(self.call("GET", "tasks", "队员")[0]["id"], self.task["id"])

    def test_purged_project_task_survives_name_reuse(self):
        project = self.project()
        task = self.call("POST", "tasks", expected=201, json={**self.task, "project_id": self.pid})
        path = f"research/projects/{self.pid}"
        self.call("DELETE", path, json=dict(version=project["version"]))
        item, = self.call("GET", "research")["trash"]
        self.call("DELETE", path + "/purge", json=dict(version=item["version"]))
        self.pid = self.call("POST", "research/projects", json=dict(
            name=project["name"], season_id=project["season_id"]))["id"]
        self.assertNotEqual(self.pid, project["id"])
        self.call("PUT", f"research/projects/{self.pid}", json=dict(name="新项目", version=1))
        self.assertEqual(self.call("GET", "tasks")[0]["id"], task["id"])
        self.assertEqual(self.project()["task_count"], 0)

    def edit_team(self, actor="队长", expected=200, *, version=None, changes=None, **team):
        data = dict(name="步兵改", version=version or self.project()["version"], team=dict(**team, changes=changes or []))
        return self.call("PUT", f"research/projects/{self.pid}", actor, expected, json=data)

    def test_project_team_updates_are_atomic(self):
        uid = self.ids["队员"]
        self.edit_team(expected=422, lead_id=uid, roles=[], changes=[dict(user_id=self.ids["组长"], access="manage")])
        self.assertEqual(self.project()["name"], "全向步兵")
        self.assertEqual(self.project()["members"], [])
        self.edit_team(lead_id=uid, roles=[], changes=[dict(user_id=uid, access="coordinate")])
        self.assertEqual(self.project()["name"], "步兵改")
        self.assertTrue(self.project()["members"][0]["lead"])
        self.edit_team(lead_id=None, roles=[], changes=[dict(user_id=uid, access="manage")])
        self.assertEqual(self.project("队员")["access"], "manage")
        self.edit_team(lead_id=None, roles=[], changes=[dict(user_id=uid, access=None)])
        self.assertEqual(self.project()["members"], [])

    def test_discipline_leads_can_request_only_for_their_project(self):
        self.grant("负责人", lead=True)
        self.grant("协调员")
        uid = self.ids["队员"]
        roles = [dict(discipline=" 机械 ", user_id=uid), dict(discipline="自定义分工", user_id=uid)]
        roles.append(dict(discipline="机械", user_id=self.ids["组长"]))
        changes = [dict(user_id=uid, access="coordinate"), dict(user_id=self.ids["组长"], access="dispatch")]
        body = dict(lead_id=self.ids["协调员"], roles=roles, changes=changes)
        version = self.project()["version"]
        self.edit_team("负责人", 403, **body)
        self.edit_team(expected=422, lead_id=uid, roles=[])
        self.edit_team(expected=422, lead_id=None, roles=roles + [dict(discipline="机械", user_id=uid)])
        self.edit_team(expected=404, lead_id=None, roles=[dict(discipline="硬件", user_id=999)])
        self.edit_team(version=version, **body)
        self.edit_team(expected=409, version=version, **body)
        project = self.project("队员")
        self.assertEqual(project["access"], "coordinate")
        self.assertEqual(self.project("组长")["access"], "dispatch")
        self.assertEqual([r["discipline"] for r in project["roles"]], ["机械", "自定义分工", "机械"])
        self.assertEqual([m["name"] for m in project["members"] if m["lead"]], ["协调员"])
        self.change("PUT", "status", "队员", 403, status="ready")
        self.change("POST", "tasks", "队员", 403, **self.task)

        def request(actor, expected, pid=self.pid):
            self.call("POST", "tasks", actor, expected, json={
                **self.task, "id": str(uuid4()), "project_id": pid, "description": "复测"})

        request("队员", 201)
        request("队员", 403, self.create("2028"))
        request("负责人", 403)
        request("协调员", 201)
        self.edit_team(lead_id=None, roles=[dict(discipline="机械", user_id=self.ids["负责人"])])
        request("队员", 403)
        request("负责人", 201)
        self.grant("负责人", None)
        request("负责人", 403)
        self.assertEqual(self.project()["roles"], [])
        self.edit_team(lead_id=None, roles=roles[:2])
        with Session(self.engine) as db:
            db.delete(db.get(DirectoryMember, uid))
            db.commit()
        request("队员", 403)
        self.assertEqual(self.project()["roles"], [])
        self.edit_team(expected=404, lead_id=None, roles=roles)

    def test_discipline_leads_follow_trash_restore_and_purge(self):
        from app.modules.research import ProjectRole

        self.grant("队员")
        self.edit_team(lead_id=None, roles=[dict(discipline="导航", user_id=self.ids["队员"])])
        path = f"research/projects/{self.pid}"
        for action in ("restore", "purge"):
            version = self.project()["version"]
            self.call("DELETE", path, json=dict(version=version))
            self.edit_team(expected=404, version=version + 1, lead_id=None, roles=[])
            self.change("POST" if action == "restore" else "DELETE", action, version=version + 1)
            if action == "restore":
                self.assertEqual(self.project()["roles"][0]["name"], "队员")
        with Session(self.engine) as db:
            self.assertIsNone(db.scalar(select(ProjectRole)))

    def test_project_lead_direct_assignment_and_review(self):
        self.grant("协调员", lead=True)
        self.grant("旁观者")
        fields = {**self.task, "project_id": self.pid, "description": "复测"}
        self.call("POST", "tasks", "旁观者", 403, json=fields)
        item = self.call("POST", "tasks", "协调员", 201, json=fields)
        self.call("PUT", f"research/projects/{self.pid}", json=dict(name="步兵 B", version=self.project()["version"]))
        self.assertEqual(self.project()["tasks"][0]["task"]["id"], item["id"])
        task = f"tasks/{self.ids['协调员']}/{item['id']}/entries"
        self.call("POST", task, "队员", data=dict(
            kind="submit", version=item["version"], request_id=str(uuid4()), text="已复测"))
        self.call("POST", task, "协调员", data=dict(
            kind="approve", version=item["version"] + 1, request_id=str(uuid4())))
        self.assertEqual(self.project()["done_count"], 1)
        self.grant("协调员", None)
        self.call("POST", "tasks", "协调员", 403, json={**fields, "id": str(uuid4())})

    def test_registration_history_milestones_and_stale_writes(self):
        self.grant("队员")
        self.grant("负责人", "manage")
        self.change("POST", "vehicles", code="03")
        self.change("POST", "vehicles", code="04")
        self.change("POST", "vehicles", code="03", expected=409)
        project = self.project()
        self.assertFalse(any(m["lead"] for m in project["members"]))
        first, second = project["vehicles"]
        path = f"vehicles/{second['id']}"
        blocked = dict(status="blocked", note="编码器故障", owner_id=self.ids["队员"])
        self.change("PUT", path, "队员", 403, **blocked)
        self.change("PUT", path, "负责人", 422, status="blocked")
        self.change("PUT", path, "负责人", **blocked)
        self.change("PUT", path, "负责人", 409, version=project["version"], status="pending")
        milestone = dict(name="首次联调", planned="2027-02-01")
        self.change("POST", "milestones", "负责人", **milestone)
        item, = self.project()["milestones"]
        self.change("PUT", f"milestones/{item['id']}", "负责人", **milestone, actual="2027-02-03")
        visible = self.project("旁观者")
        self.assertEqual(visible["milestones"][0]["actual"], "2027-02-03")
        car3, car4 = visible["vehicles"]
        self.assertEqual(car3, first)
        self.assertEqual((car4["status"], car4["note"], car4["updated_by"]), ("blocked", "编码器故障", "负责人"))
        self.change("PUT", path, status="ready", note="联调通过")
        self.pid = self.create("2028")
        self.change("POST", "vehicles", code="04")
        self.assertEqual(self.project()["vehicles"][0]["status"], "pending")
        self.change("PUT", path, expected=404, **blocked)
        with Session(self.engine) as db:
            self.assertEqual(db.scalar(select(func.count()).select_from(Vehicle)), 2)
            self.assertEqual(db.scalar(select(func.count()).select_from(VehicleLog)), 2)

    def test_scoped_dispatch_review_and_revocation(self):
        self.grant("协调员", lead=True)
        self.grant("队员", "manage")
        self.grant("负责人", "manage")
        self.change("POST", "vehicles", code="03")
        self.change("POST", "vehicles", code="04")
        vehicles = [v["id"] for v in self.project()["vehicles"]]
        self.change("POST", "tasks", "协调员", 403, **self.task)
        self.grant("协调员", "dispatch", lead=True)
        self.call("POST", "tasks", "协调员", 201, json={**self.task, "id": str(uuid4())})
        self.assertEqual(self.project()["task_count"], 0)
        self.change("POST", "tasks", "协调员", 403, **{**self.task, "assignee_id": self.ids["旁观者"]})
        self.change("POST", "tasks", "协调员", 422, vehicle_ids=[vehicles[0]] * 2, **self.task)
        self.change("POST", "tasks", "协调员", vehicle_ids=vehicles, **self.task)
        self.change("POST", "tasks", "协调员", 409, vehicle_ids=vehicles, **self.task)
        self.assertEqual(self.project("负责人")["task_count"], 1)
        self.assertEqual(self.project("旁观者")["task_count"], 1)
        self.assertEqual(len(self.project("旁观者")["tasks"]), 1)
        self.assertEqual(self.project("队员")["tasks"][0]["vehicle_ids"], vehicles)
        self.assertEqual(self.call("GET", "inbox", "组长")["items"][0]["action"], "直接派发了任务")
        task = f"tasks/{self.ids['协调员']}/{self.task['id']}"
        self.assertTrue(self.call("GET", task, "协调员")["can_manage"])
        self.assertTrue(self.call("GET", task, "负责人")["schedule_only"])
        self.assertTrue(self.call("GET", task, "队员")["project_dispatched"])
        self.assertNotIn("schedule_only", self.call("GET", task, "组长"))
        edit = {k: v for k, v in self.task.items() if k != "id"}
        edit.update(version=1, priority="高", done=False)
        self.call("PUT", task, "负责人", 403, json={**edit, "title": "改名"})
        self.call("PUT", task, "负责人", 403, json={**edit, "shared": True})
        self.call("DELETE", task + "?version=1", "负责人", 403)
        self.call("PUT", task, "负责人", json=edit)
        self.call("POST", task + "/entries", "队员", data=dict(
            kind="submit", text="升级完成", version=2, request_id=str(uuid4()),
        ))
        daily = self.call("GET", "tasks/today", "协调员")
        self.assertEqual((daily["review"], daily["following"]), (1, 1))
        data = dict(kind="approve", version=3, request_id=str(uuid4()))
        self.call("POST", task + "/entries", "队员", 403, data=data)
        self.grant("负责人", None)
        self.assertFalse(self.call("GET", task, "负责人")["can_manage"])
        self.call("GET", task + "/entries", "负责人")
        self.call("POST", task + "/entries", "负责人", 403, data=data)
        self.grant("协调员", "manage")
        self.assertEqual(self.call("GET", "tasks/today", "协调员")["review"], 1)
        self.call("POST", task + "/entries", "协调员", data=data)
        self.assertEqual(self.project()["done_count"], 1)
        self.assertEqual(self.call("GET", "activity", "旁观者")["items"], [])
        self.assertTrue(any(row["action"] == "变更项目授权" for row in self.call("GET", "members/audit")))
        with Session(self.engine) as db:
            self.assertEqual(db.scalar(select(func.count()).select_from(Task)), 2)
            self.assertEqual(db.scalar(select(func.count()).select_from(ProjectTask)), 1)

    def test_project_grants_do_not_follow_users_to_other_projects_or_survive_directory_removal(self):
        self.grant("负责人", "manage")
        self.grant("队员")
        self.change("POST", "tasks", **self.task)
        task = f"tasks/{self.ids['队长']}/{self.task['id']}"
        self.call("GET", task, "负责人")
        first = self.pid
        self.pid = self.create("2028")
        self.grant("队员")
        self.change("POST", "tasks", "负责人", 403, **{**self.task, "id": str(uuid4())})
        self.grant("负责人")
        self.change("POST", "tasks", **{**self.task, "id": str(uuid4())})
        self.assertFalse(self.project("负责人")["tasks"][0]["task"]["can_manage"])
        self.pid = first
        with Session(self.engine) as db:
            db.delete(db.get(DirectoryMember, self.ids["负责人"]))
            db.commit()
        self.assertFalse(self.call("GET", task, "负责人")["can_manage"])
        self.call("GET", "research", "负责人", 403)
        self.change("POST", "tasks", "负责人", 403, **{**self.task, "id": str(uuid4())})

    def test_unified_project_task_and_unlink(self):
        self.grant("协调员", "dispatch")
        self.grant("队员")
        self.grant("负责人", "manage")
        version = self.project()["version"]
        fields = dict(self.task, project_id=self.pid, project_version=version, description="核对图纸",
                      executor_ids=[self.ids["协调员"]], subtasks=[dict(
                          id=str(uuid4()), title="检查", assignee_id=self.ids["队员"])])
        self.call("POST", "tasks", "协调员", 403, json={**fields, "assignee_id": self.ids["旁观者"]})
        self.call("POST", "tasks", "协调员", 409, json={**fields, "project_version": version - 1})
        created = self.call("POST", "tasks", "协调员", 201, json=fields)
        self.assertTrue(created["project_dispatched"])
        self.assertEqual(created["description"], fields["description"])
        self.assertEqual(self.call("POST", "tasks", "协调员", 201, json=fields), created)
        self.assertTrue(self.project("负责人")["tasks"][0]["task"]["schedule_only"])
        ref = dict(task_id=created["id"], owner_id=self.ids["协调员"], task_version=1)
        self.assertEqual(self.call("GET", "tasks?linkable=true"), [])
        self.change("DELETE", "links", "队员", 403, **ref)
        self.change("DELETE", "links", "负责人", 409, **{**ref, "task_version": 2})
        self.change("DELETE", "links", "负责人", **ref)
        self.assertEqual(self.project()["task_count"], 0)
        task = self.call("GET", f"tasks/{ref['owner_id']}/{created['id']}", "负责人")
        self.assertFalse(task["can_manage"])
        self.assertEqual(task["subtasks"], created["subtasks"])
        self.assertEqual(self.call("GET", "tasks?linkable=true")[0]["id"], created["id"])
        self.assertEqual(self.call("GET", "tasks?linkable=true", "旁观者"), [])
        self.change("DELETE", "links", "负责人", 404, **ref)

    def test_links_keep_source_permissions_and_disappear_on_deletion(self):
        self.grant("负责人", "manage")
        personal = {k: v for k, v in self.task.items() if k != "assignee_id"}
        self.call("POST", "tasks", expected=201, json=personal)
        link = dict(task_id=self.task["id"], owner_id=self.ids["队长"], task_version=1)
        self.change("POST", "links", **link)
        edit = {k: v for k, v in self.task.items() if k != "id"}
        task = f"tasks/{self.task['id']}"
        self.call("PUT", task, json=dict(**edit, version=1, done=False))
        self.change("POST", "links", expected=409, **link)
        link["task_version"] = 2
        self.change("POST", "links", "负责人", 404, **link)
        self.change("POST", "links", **link)
        self.assertFalse(self.project("负责人")["tasks"][0]["task"]["can_manage"])
        self.assertEqual(self.project("队员")["task_count"], 1)
        self.change("POST", "vehicles", code="03")
        car = self.project()["vehicles"][0]["id"]
        self.change("POST", "links", vehicle_ids=[car], **link)
        self.assertEqual(self.project("组长")["tasks"][0]["vehicle_ids"], [car])
        edit["assignee_id"] = None
        self.call("PUT", task, json=dict(**edit, version=2, done=False))
        self.assertEqual(self.project()["task_count"], 1)
        self.assertEqual(len(self.call("GET", "tasks")), 1)
        self.call("DELETE", task + "?version=3", expected=204)
        self.assertEqual(self.project()["task_count"], 0)

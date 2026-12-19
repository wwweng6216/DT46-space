import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from unittest.mock import DEFAULT, patch
from uuid import uuid4

from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.database import create_database
from app.core.security import issue_token
from app.main import create_app
from app.modules.inbox import record_task_changes
from app.modules.tasks import Task, TaskEntry, TaskNotice
from app.modules.users.access import MemberAccess
from app.modules.users.models import Department, DepartmentMember, DepartmentParent, DirectoryMember, User


class RequestTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        settings = Settings(
            _env_file=None, DATABASE_URL=f"sqlite:///{Path(temp.name) / 'requests.db'}",
            JWT_SECRET_KEY="tests-only-" * 4, FEISHU_APP_ID="cli_test", FEISHU_TENANT_KEY="school",
            FEISHU_NOTIFICATIONS_ENABLED=True,
        )
        self.enterContext(patch("app.main.start_scheduler"))
        self.client = self.enterContext(TestClient(create_app(settings)))
        self.engine = create_database(settings.DATABASE_URL)
        self.addCleanup(self.engine.dispose)
        with Session(self.engine) as db:
            departments = [Department(tenant_key="school", open_department_id=name, name=name)
                           for name in ("视觉", "电控", "机械", "底盘")]
            users = [User(tenant_key="school", name=name, open_id=name)
                     for name in ("队长", "发起人", "电控组长", "机械组长", "电控队员", "底盘队员", "旁观者")]
            users[0].role = "captain"
            db.add_all(departments + users)
            db.flush()
            self.origin, self.control, self.mech, self.chassis = [d.public_id for d in departments]
            self.headers = [{"Authorization": f"Bearer {issue_token(settings, u.id)}"} for u in users]
            self.ids = [u.id for u in users]
            for lead, group in zip(users[1:4], departments):
                lead.role = "leader"
                db.add(MemberAccess(user_id=lead.id, managed_groups=[group.public_id]))
            db.add_all(DirectoryMember(user_id=u.id) for u in users)
            db.add(DepartmentParent(parent_id=departments[2].id, child_id=departments[3].id))
            for user, group in zip(users[1:], (0, 1, 2, 1, 3, 0)):
                db.add(DepartmentMember(user_id=user.id, department_id=departments[group].id))
            db.commit()
        self.form = dict(id=str(uuid4()), origin_id=self.origin, target_ids=[self.control, self.mech],
                         title="调试底盘", description="合并各组测试结果", due="2027-01-10", priority="高")
        self.path = "/api/requests/" + self.form["id"]

    def create(self, actor=1, **fields):
        return self.client.post("/api/requests", headers=self.headers[actor], data={**self.form, **fields},
                                files={"file": ("../说明.txt", b"request")})

    def detail(self, actor=1):
        response = self.client.get(self.path, headers=self.headers[actor])
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def act(self, actor, kind, target=None, expected=200, **data):
        body = dict(request_id=str(uuid4()), kind=kind, target_id=target)
        if "version" not in data:
            body["version"] = self.detail()["version"]
        response = self.client.post(self.path + "/actions", json={**body, **data}, headers=self.headers[actor])
        self.assertEqual(response.status_code, expected, response.text)
        return response.json()

    def entry(self, actor, part, kind, expected=200):
        path = f"/api/tasks/{self.ids[1]}/{part['task_id']}/entries"
        response = self.client.post(path, headers=self.headers[actor], data=dict(
            request_id=str(uuid4()), version=part["task_version"], kind=kind, text="验收记录",
        ))
        self.assertEqual(response.status_code, expected, response.text)
        return response.json()

    def test_daily_pin_handoff_and_quick_delivery(self):
        def today(actor):
            response = self.client.get("/api/tasks/today", headers=self.headers[actor])
            response.raise_for_status()
            return response.json()

        task = dict(id=str(uuid4()), group="电控", title="联调", priority="高", due="2099-01-01",
                    assignee_id=self.ids[4])
        self.client.post("/api/tasks", headers=self.headers[0], json=task).raise_for_status()
        path = f"/api/tasks/{self.ids[0]}/{task['id']}"
        self.assertEqual(today(0)["items"], [])
        self.assertEqual(today(0)["following"], 1)
        self.assertTrue(today(4)["recommended"])
        for actor in (0, 6):
            self.assertEqual(self.client.put(path + "/pin", headers=self.headers[actor],
                                             json={"pinned": True}).status_code, 404)
        self.client.put(path + "/pin", headers=self.headers[4], json={"pinned": True}).raise_for_status()
        self.assertTrue(today(4)["items"][0]["pinned"])
        with patch("app.modules.daily.beijing_day", return_value=date(1999, 5, 1)):
            self.assertFalse(today(4)["items"][0]["pinned"])
        submit = dict(kind="submit", text="https://example.org/result", request_id=str(uuid4()), version=1)
        for _ in range(2):
            self.client.post(path + "/entries", data=submit, headers=self.headers[4]).raise_for_status()
        self.assertEqual(today(4)["items"], [])
        self.assertEqual(today(4)["waiting"], 1)
        self.assertEqual(today(0)["review"], 1)
        self.client.post(path + "/entries", headers=self.headers[0], data=dict(
            kind="return", version=2, request_id=str(uuid4()), text="补测")).raise_for_status()
        self.assertEqual(today(4)["items"][0]["return_reason"], "补测")
        self.client.post(path + "/entries", headers=self.headers[4], data=dict(
            kind="submit", version=3, request_id=str(uuid4())), files={"file": ("result.txt", b"ok")}).raise_for_status()
        self.assertEqual(today(4)["waiting"], 1)
        self.assertEqual(today(6)["items"], [])

    def test_daily_priority_history_and_search(self):
        headers = self.headers[4]
        for i in range(9):
            task = dict(id=str(uuid4()), group="电控", title=f"测试 {i}", priority="中",
                        due="2000-01-01" if i == 0 else "2099-02-02", done=i > 4)
            self.client.post("/api/tasks", headers=headers, json=task).raise_for_status()
        summary = self.client.get("/api/tasks/today", headers=headers).json()
        self.assertEqual([t["title"] for t in summary["items"]], ["测试 0"])
        self.assertEqual(summary["stats"]["done"], 4)
        url = "/api/tasks/page?status=done&limit=2"
        first = self.client.get(url, headers=headers).json()
        second = self.client.get(url + f"&before={first['next']}", headers=headers).json()
        self.assertIsNone(second["next"])
        self.assertEqual(len({t["id"] for t in first["items"] + second["items"]}), 4)
        search = "/api/tasks/page?status=all&q=测试%205"
        self.assertEqual(len(self.client.get(search, headers=headers).json()["items"]), 1)
        self.assertEqual(self.client.get(search, headers=self.headers[0]).json()["items"], [])

    def test_managed_scope_cross_assignment_and_private_activity(self):
        user = self.headers
        task = dict(id=str(uuid4()), group="底盘", title="校验", priority="中", due="2027-01-09")
        assigned = dict(**task, assignee_id=self.ids[5])
        personal = self.client.post("/api/tasks", headers=user[5], json=task)
        personal.raise_for_status()
        own = f"/api/tasks/{self.ids[5]}/{task['id']}"
        for actor in (0, 3, 1):
            self.assertEqual(self.client.get(own, headers=user[actor]).status_code, 404)
            self.assertEqual(self.client.get(own + "/entries", headers=user[actor]).status_code, 404)
        self.assertEqual(self.client.post("/api/tasks", headers=user[1], json=assigned).status_code, 403)
        self.assertEqual(self.client.post("/api/tasks", headers=user[3],
                                          json={**assigned, "assignee_id": self.ids[4]}).status_code, 403)
        with Session(self.engine) as db:
            db.get(MemberAccess, self.ids[1]).cross_assign = True
            db.commit()
        self.client.post("/api/tasks", headers=user[1], json=assigned).raise_for_status()
        notice, = self.client.get("/api/inbox", headers=user[3]).json()["items"]
        self.assertEqual(notice["action"], "直接派发了任务")
        self.assertTrue(notice["linked"])
        board = self.client.get("/api/tasks/board", headers=user[3]).json()
        self.assertEqual([card["title"] for card in board["cards"]], ["校验"])
        self.assertEqual(board["summary"][0]["total"], 1)
        url = f"/api/tasks/{self.ids[1]}/{task['id']}"
        self.assertTrue(self.client.get(url, headers=user[3]).json()["can_manage"])
        self.assertEqual(self.client.get(url, headers=user[2]).status_code, 404)
        self.assertEqual(self.client.get(url + "/entries", headers=user[2]).status_code, 404)
        edit = {**assigned, "version": 1, "done": False, "title": "调整"}
        del edit["id"]
        self.assertEqual(self.client.put(url, headers=user[3], json={**edit, "assignee_id": None}).status_code, 403)
        self.client.put(url, headers=user[3], json=edit).raise_for_status()
        part = dict(task_id=task["id"], task_version=2)
        self.entry(5, part, "start")
        part["task_version"] = 3
        self.entry(5, part, "submit")
        part["task_version"] = 4
        self.entry(3, part, "approve")
        event, = self.client.get("/api/activity", headers=user[3]).json()["items"]
        self.assertTrue(event["can_delete"])
        path = "/api/activity/" + event["id"]
        self.client.delete(path, headers=user[3]).raise_for_status()
        self.client.delete(path + "/purge", headers=user[3]).raise_for_status()
        previous, = self.client.get("/api/activity", headers=user[3]).json()["items"]
        self.assertTrue(previous["can_delete"])
        path = "/api/activity/" + previous["id"]
        self.client.delete(path, headers=user[3]).raise_for_status()
        self.assertEqual(self.client.delete(path + "/purge", headers=user[3]).status_code, 404)
        self.client.put(path + "/restore", headers=user[3]).raise_for_status()
        with Session(self.engine) as db:
            db.get(MemberAccess, self.ids[1]).cross_assign = False
            db.commit()
        self.assertEqual(self.client.put(url, headers=user[1], json={**edit, "version": 5}).status_code, 404)

    def test_request_visibility_responses_and_retry(self):
        self.assertEqual(self.create(actor=6).status_code, 403)
        self.assertEqual(self.create(actor=2).status_code, 403)
        for targets in ([self.origin], [self.control] * 2, ["bad"]):
            self.assertEqual(self.create(target_ids=targets).status_code, 422)
        response = self.create()
        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual(self.create().json(), response.json())
        self.assertEqual(self.create(title="其他标题").status_code, 409)
        alerts = self.client.get("/api/inbox", headers=self.headers[2]).json()["items"]
        self.assertEqual([item["request_id"] for item in alerts], [self.form["id"]])
        self.assertEqual(self.client.get("/api/requests", headers=self.headers[6]).json(), [])
        for url in (self.path, self.path + "/file"):
            self.assertEqual(self.client.get(url, headers=self.headers[6]).status_code, 404)
        self.assertEqual(self.client.get(self.path + "/file", headers=self.headers[2]).content, b"request")
        self.assertEqual(self.detail(2)["filename"], "说明.txt")
        self.act(2, "reject", self.mech, reason="不归本组", expected=403)
        self.act(2, "reject", self.control, reason=" ", expected=422)
        self.act(2, "reject", self.control, reason="时间冲突")
        self.act(2, "accept", self.control, assignee_id=self.ids[4], expected=409)
        self.act(1, "revise", self.control, reason="调整排期", due="2027-01-12")
        self.act(3, "propose", self.mech, reason="测试时间", due="2027-01-13")
        confirmed = self.act(1, "confirm", self.mech)
        part = next(p for p in confirmed["parts"] if p["target_id"] == self.mech)
        self.assertEqual((part["status"], part["due"], part["proposed_due"]), ("pending", "2027-01-13", None))
        for invalid in (1, 5, 6):
            self.act(2, "accept", self.control, assignee_id=self.ids[invalid], expected=422)
        acceptance = dict(request_id=str(uuid4()), version=self.detail()["version"], assignee_id=self.ids[4])
        result = self.act(2, "accept", self.control, **acceptance)
        self.assertEqual(self.act(2, "accept", self.control, **acceptance), result)
        self.act(2, "reject", self.control, expected=409, reason="重复编号",
                 request_id=acceptance["request_id"], version=acceptance["version"])
        self.act(3, "accept", self.mech, assignee_id=self.ids[5], version=acceptance["version"], expected=409)
        self.assertEqual(len(self.detail(4)["history"]), 5)
        with Session(self.engine) as db:
            task = db.scalars(select(Task)).one()
            self.assertEqual((task.owner_id, task.group, task.due.isoformat()), (self.ids[1], "电控", "2027-01-12"))
            self.assertEqual(db.scalars(select(TaskNotice.assignee_id)).all(), [self.ids[4]])

    def test_linked_task_cannot_be_repurposed_or_deleted(self):
        self.assertEqual(self.create().status_code, 201)
        result = self.act(2, "accept", self.control, assignee_id=self.ids[4])
        part = next(p for p in result["parts"] if p["target_id"] == self.control)
        task_url = f"/api/tasks/{self.ids[1]}/{part['task_id']}"
        self.assertEqual(self.client.get(task_url, headers=self.headers[2]).json()["request_id"], self.form["id"])
        other_part = next(p for p in self.detail(3)["parts"] if p["target_id"] == self.control)
        self.assertFalse(other_part["can_open_task"])
        self.assertEqual(self.client.get(task_url, headers=self.headers[3]).status_code, 404)
        path = "/api/tasks/" + part["task_id"]
        edit = dict(version=part["task_version"], title="其他任务", group="电控", priority="低",
                    due="2027-01-10", done=False)
        self.assertEqual(self.client.put(path, headers=self.headers[1], json=edit).status_code, 409)
        self.assertEqual(self.client.delete(path, headers=self.headers[1], params={"version": 1}).status_code, 409)
        self.assertEqual(self.detail()["version"], result["version"])

    def test_single_group_without_attachment_and_admin_approval(self):
        form = {**self.form, "target_ids": [self.mech]}
        response = self.client.post("/api/requests", headers=self.headers[1], data=form)
        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual(self.client.get(self.path + "/file", headers=self.headers[0]).status_code, 404)
        with Session(self.engine) as db:
            db.get(User, self.ids[5]).active = False
            outsider = User(tenant_key="other", open_id="外校", name="外校")
            db.add(outsider)
            db.flush()
            outsider_id = outsider.id
            db.add(DirectoryMember(user_id=outsider_id))
            db.commit()
        self.act(3, "accept", self.mech, assignee_id=self.ids[5], expected=422)
        self.act(3, "accept", self.mech, assignee_id=outsider_id, expected=422)
        part = self.act(0, "accept", self.mech, assignee_id=self.ids[3])["parts"][0]
        self.entry(3, part, "start")
        part["task_version"] += 1
        self.entry(3, part, "submit")
        with Session(self.engine) as db:
            db.get(User, self.ids[3]).role = "captain"
            db.commit()
        self.assertFalse(self.detail(3)["can_approve"])
        self.act(3, "approve", expected=403)
        self.assertEqual(self.act(0, "approve")["status"], "done")
        self.assertEqual(self.client.get("/api/activity", headers=self.headers[6]).json()["items"], [])

    def test_simultaneous_acceptance_creates_one_assignment(self):
        response = self.create(target_ids=[self.control])
        self.assertEqual(response.status_code, 201, response.text)
        version = response.json()["version"]

        def accept(actor):
            return self.client.post(self.path + "/actions", headers=self.headers[actor], json=dict(
                kind="accept", request_id=str(uuid4()), version=version,
                target_id=self.control, assignee_id=self.ids[4],
            )).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(pool.map(accept, (0, 2)), [200, 409])
        self.assertEqual(len(self.detail()["history"]), 1)
        with Session(self.engine) as db:
            self.assertEqual(db.scalar(select(func.count()).select_from(Task)), 1)
            self.assertEqual(db.scalar(select(func.count()).select_from(TaskNotice)), 1)

    def test_review_includes_every_current_submission(self):
        self.assertEqual(self.create().status_code, 201)
        self.act(2, "accept", self.control, assignee_id=self.ids[4])
        self.act(3, "accept", self.mech, assignee_id=self.ids[5])
        for actor in (4, 5):
            self.act(1, "approve", expected=409)
            part = next(p for p in self.detail()["parts"] if p["assignee_id"] == self.ids[actor])
            self.entry(actor, part, "start")
            part["task_version"] += 1
            self.entry(actor, part, "submit")
        ready = self.detail()
        self.assertTrue(ready["can_approve"])
        self.assertEqual(ready["status"], "review")
        self.act(2, "approve", expected=403)
        part = next(p for p in ready["parts"] if p["target_id"] == self.mech)
        self.assertEqual(part["due"], self.form["due"])
        self.entry(1, part, "approve", expected=409)
        self.entry(1, part, "return")
        self.act(1, "approve", expected=409)
        part["task_version"] += 1
        self.entry(5, part, "submit")
        self.act(1, "approve", version=ready["version"], expected=409)
        approval = dict(version=self.detail()["version"], request_id=str(uuid4()))
        # 第二组写入失败时，第一组的验收、通知和版本也必须回滚。
        with patch("app.modules.requests.record_task_changes", wraps=record_task_changes,
                   side_effect=[DEFAULT, HTTPException(503, "测试回滚")]):
            self.act(1, "approve", expected=503, **approval)
        self.assertEqual(self.detail()["status"], "review")
        result = self.act(1, "approve", **approval)
        self.assertEqual(self.act(1, "approve", **approval), result)
        self.assertEqual(result["status"], "done")
        self.assertEqual([p["stage"] for p in result["parts"]], ["done", "done"])
        self.entry(1, result["parts"][0], "reopen", expected=409)
        with Session(self.engine) as db:
            self.assertEqual(db.scalar(select(func.count()).select_from(TaskEntry).filter_by(kind="approve")), 2)

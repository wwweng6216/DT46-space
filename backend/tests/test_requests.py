import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.database import create_database
from app.core.security import issue_token
from app.main import create_app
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
        self.task = dict(id=str(uuid4()), group="视觉", title="调试底盘", description="合并各组测试结果",
                         due="2027-01-10", priority="高", assignee_id=self.ids[4], executor_ids=[self.ids[5]])
        self.path = f"/api/tasks/{self.ids[1]}/{self.task['id']}"

    def entry(self, actor, part, kind, expected=200):
        path = f"/api/tasks/{self.ids[1]}/{part['task_id']}/entries"
        response = self.client.post(path, headers=self.headers[actor], data=dict(
            request_id=str(uuid4()), version=part["task_version"], kind=kind, text="验收记录",
        ))
        self.assertEqual(response.status_code, expected, response.text)
        return response.json()

    def test_personal_board_order_with_shared_task_ids(self):
        task = dict(self.task, executor_ids=[self.ids[5]])
        for actor in (1, 4):
            self.client.post("/api/tasks", headers=self.headers[actor], json=task).raise_for_status()

        def cards(actor):
            return self.client.get("/api/tasks/board?scope=team", headers=self.headers[actor]).json()["cards"]

        first, second = cards(5)
        self.assertTrue(first["can_start"])
        self.assertFalse(first["can_manage"])
        self.assertTrue(cards(1)[0]["can_manage"])
        move = dict(id=task["id"], owner_id=second["owner_id"], anchor_id=task["id"],
                    anchor_owner_id=first["owner_id"], stage="todo", side="before")
        path = "/api/tasks/board/order"
        for _ in range(2):
            self.assertEqual(self.client.put(path, headers=self.headers[5], json=move).status_code, 204)
        self.assertEqual(cards(5), [second, first])
        self.assertEqual([c["owner_id"] for c in cards(4)], [first["owner_id"], second["owner_id"]])
        move["stage"] = "done"
        self.assertEqual(self.client.put(path, headers=self.headers[5], json=move).status_code, 409)
        self.assertEqual(cards(5), [second, first])

    def test_board_revalidation_checks_access_scope_and_personal_order(self):
        for actor in (1, 4):
            self.client.post("/api/tasks", headers=self.headers[actor], json=self.task).raise_for_status()
        path = "/api/tasks/board"
        team = path + "?scope=team"
        first = self.client.get(team, headers=self.headers[5]).raise_for_status()
        self.assertEqual(first.headers["vary"], "Authorization")
        self.assertEqual(first.headers["cache-control"], "private, no-cache")
        tag = first.headers["etag"]
        check = {"If-None-Match": tag}
        headers = {**self.headers[5], **check}
        unchanged = self.client.get(team, headers=headers)
        self.assertEqual((unchanged.status_code, unchanged.content), (304, b""))
        self.assertEqual(unchanged.headers["etag"], tag)
        self.assertEqual(self.client.get(team, headers=check).status_code, 401)
        self.assertEqual(self.client.get(team, headers={**self.headers[1], **check}).status_code, 200)
        self.assertEqual(self.client.get(path + "?scope=initiated", headers=headers).json()["cards"], [])

        anchor, moved = first.json()["cards"]
        order = dict(owner_id=moved["owner_id"], id=moved["id"], anchor_owner_id=anchor["owner_id"],
                     anchor_id=anchor["id"], stage="todo", side="before")
        self.client.put(path + "/order", headers=self.headers[5], json=order).raise_for_status()
        changed = self.client.get(team, headers=headers)
        self.assertNotEqual(changed.headers["etag"], tag)
        self.assertEqual(changed.json()["cards"], [moved, anchor])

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
        reviewer = today(0)
        self.assertEqual(reviewer["review"], 1)
        self.assertEqual([item["id"] for item in reviewer["review_items"]], [task["id"]])
        self.assertEqual(today(6)["review_items"], [])
        self.client.post(path + "/entries", headers=self.headers[0], data=dict(
            kind="return", version=2, request_id=str(uuid4()), text="补测")).raise_for_status()
        self.client.post(path + "/entries", headers=self.headers[4], data=dict(
            kind="comment", version=3, request_id=str(uuid4()), text="收到")).raise_for_status()
        summary = today(4)
        self.assertEqual(summary["items"][0]["return_reason"], "补测")
        self.assertEqual(summary["returned"], 1)
        self.assertEqual(today(0)["returned"], 0)
        self.assertEqual(self.client.get("/api/tasks/page", headers=self.headers[4]).json()["items"],
                         summary["items"])
        returned = "/api/tasks/page?status=returned"
        page = self.client.get(returned + "&group=电控&q=联调", headers=self.headers[4]).raise_for_status().json()
        self.assertEqual(page["items"], summary["items"])
        for actor, query in ((0, "&scope=team"), (4, "&q=未匹配"), (4, "&group=机械")):
            self.assertEqual(self.client.get(returned + query, headers=self.headers[actor]).json()["items"], [])
        self.client.post(path + "/entries", headers=self.headers[4], data=dict(
            kind="submit", version=3, request_id=str(uuid4())), files={"file": ("result.txt", b"ok")}).raise_for_status()
        self.assertEqual(today(4)["waiting"], 1)
        self.assertEqual(today(4)["returned"], 0)
        self.assertEqual(self.client.get(returned, headers=self.headers[4]).json()["items"], [])
        self.assertEqual(today(6)["items"], [])

    def test_daily_review_and_rework_counts_include_tasks_beyond_first_page(self):
        task_ids = []
        for i in range(6):
            task = dict(self.task, id=str(uuid4()), title=f"联调 {i}", due=f"2027-01-0{i + 1}")
            self.client.post("/api/tasks", headers=self.headers[1], json=task).raise_for_status()
            self.entry(4, dict(task_id=task["id"], task_version=1), "submit")
            task_ids.append(task["id"])

        def today(actor):
            return self.client.get("/api/tasks/today?limit=1", headers=self.headers[actor]).raise_for_status().json()

        self.assertEqual(today(1)["review"], 6)
        self.assertEqual([item["id"] for item in today(1)["review_items"]], task_ids[:5])
        for task_id in task_ids[:2]:
            self.entry(1, dict(task_id=task_id, task_version=2), "return")
        self.client.put(f"/api/tasks/{self.ids[1]}/{task_ids[1]}/pin", headers=self.headers[4],
                        json={"pinned": True}).raise_for_status()
        summary = today(4)
        self.assertEqual(summary["returned"], 2)
        self.assertTrue(summary["more"])
        self.assertEqual([item["id"] for item in summary["items"]], [task_ids[1]])
        self.assertEqual(today(5)["returned"], 0)
        page = "/api/tasks/page?status=returned&limit=1"
        first = self.client.get(page, headers=self.headers[4]).json()
        second = self.client.get(page + f"&before={first['next']}", headers=self.headers[4]).json()
        self.assertEqual([item["id"] for item in first["items"] + second["items"]], task_ids[1::-1])
        self.assertIsNone(second["next"])

    def test_daily_priority_history_and_search(self):
        headers = self.headers[4]
        for i in range(9):
            task = dict(id=str(uuid4()), group="电控", title=f"测试 {i}", priority="中",
                        due="2000-01-01" if i == 0 else "2099-02-02")
            self.client.post("/api/tasks", headers=headers, json=task).raise_for_status()
            if i > 4:
                path = f"/api/tasks/{self.ids[4]}/{task['id']}/entries"
                for version, kind in enumerate(("submit", "approve"), 1):
                    self.client.post(path, headers=headers, data=dict(
                        request_id=str(uuid4()), version=version, kind=kind, text="已完成")).raise_for_status()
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

    def test_public_cross_assignment_and_managed_activity(self):
        user = self.headers
        task = dict(id=str(uuid4()), group="底盘", title="校验", priority="中", due="2027-01-09")
        assigned = dict(**task, assignee_id=self.ids[5])
        personal = self.client.post("/api/tasks", headers=user[5], json=task)
        personal.raise_for_status()
        own = f"/api/tasks/{self.ids[5]}/{task['id']}"
        for actor in (0, 3, 1):
            self.assertEqual(self.client.get(own, headers=user[actor]).status_code, 200)
            self.assertEqual(self.client.get(own + "/entries", headers=user[actor]).status_code, 200)
        self.client.post("/api/tasks", headers=user[1], json=assigned).raise_for_status()
        notice, = self.client.get("/api/inbox", headers=user[5]).json()["items"]
        self.assertEqual(notice["action"], "分配了任务")
        self.assertTrue(notice["linked"])
        board = self.client.get("/api/tasks/board?scope=team", headers=user[3]).json()
        self.assertEqual(len(board["cards"]), 2)
        self.assertEqual(board["summary"][0]["total"], 2)
        url = f"/api/tasks/{self.ids[1]}/{task['id']}"
        self.assertTrue(self.client.get(url, headers=user[3]).json()["can_manage"])
        self.assertFalse(self.client.get(url, headers=user[2]).json()["can_manage"])
        self.assertEqual(self.client.get(url + "/entries", headers=user[2]).status_code, 200)
        edit = {**assigned, "version": 1, "done": False, "title": "调整"}
        del edit["id"]
        self.assertEqual(self.client.put(url, headers=user[2], json=edit).status_code, 404)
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
        self.assertEqual(self.client.put(url, headers=user[1], json={**edit, "version": 5, "done": True}).status_code, 200)

    def test_old_request_writes_require_refresh(self):
        for url in ("/api/requests", f"/api/requests/{uuid4()}/actions"):
            result = self.client.post(url, headers=self.headers[1], data={"title": "旧页面"})
            self.assertEqual(result.status_code, 409)
        self.assertEqual(self.client.get("/api/requests", headers=self.headers[1]).json(), [])

    def test_direct_assignment_retry_and_tenant_validation(self):
        def send(**patch):
            return self.client.post("/api/tasks", headers=self.headers[1], json={**self.task, **patch})

        with Session(self.engine) as db:
            db.get(User, self.ids[6]).active = False
            outsider = User(tenant_key="other", open_id="外校", name="外校")
            db.add(outsider)
            db.flush()
            outsider_id = outsider.id
            db.add(DirectoryMember(user_id=outsider_id))
            db.commit()
        for uid in (self.ids[6], outsider_id):
            self.assertEqual(send(assignee_id=uid).status_code, 404)
            self.assertEqual(send(executor_ids=[uid]).status_code, 404)
        first = send()
        self.assertEqual(first.status_code, 201, first.text)
        self.assertEqual(send().json(), first.json())
        self.assertEqual(send(title="不同").status_code, 409)
        with Session(self.engine) as db:
            self.assertEqual(db.scalar(select(func.count()).select_from(Task)), 1)
            self.assertEqual(db.scalar(select(func.count()).select_from(TaskNotice)), 1)

    def test_simultaneous_review_records_one_approval(self):
        self.client.post("/api/tasks", headers=self.headers[1], json=self.task).raise_for_status()
        part = dict(task_id=self.task["id"], task_version=1)
        self.entry(5, part, "submit", 403)
        self.entry(4, part, "submit")
        for actor in (0, 1, 2, 3):
            page = self.client.get("/api/tasks/page?scope=review", headers=self.headers[actor]).json()
            self.assertEqual([item["id"] for item in page["items"]], [self.task["id"]])
        def approve(actor):
            return self.client.post(self.path + "/entries", headers=self.headers[actor], data=dict(
                kind="approve", request_id=str(uuid4()), version=2)).status_code
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(pool.map(approve, (0, 2)), [200, 409])
        with Session(self.engine) as db:
            self.assertEqual(db.scalar(select(func.count()).select_from(TaskEntry).filter_by(kind="approve")), 1)

    def test_review_rollback_rework_and_retry(self):
        self.client.post("/api/tasks", headers=self.headers[1], json=self.task).raise_for_status()
        part = dict(task_id=self.task["id"], task_version=1)
        self.entry(4, part, "submit")
        part["task_version"] = 2
        self.entry(1, part, "return")
        part["task_version"] = 3
        self.entry(4, part, "submit")
        approval = dict(kind="approve", version=4, request_id=str(uuid4()))
        def approve():
            return self.client.post(self.path + "/entries", headers=self.headers[3], data=approval)
        with patch("app.modules.collaboration.record_task_changes", side_effect=HTTPException(503, "测试回滚")):
            self.assertEqual(approve().status_code, 503)
        self.assertEqual(self.client.get(self.path, headers=self.headers[1]).json()["stage"], "review")
        result = approve()
        self.assertTrue(result.json()["done"])
        self.assertEqual(approve().json(), result.json())

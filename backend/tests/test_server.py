import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import date
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs
from uuid import uuid4

import httpx2
from fastapi.testclient import TestClient

from app.core.config import Settings


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db = Path(self.temp.name) / "data" / "test.db"
        self.settings = Settings(
            _env_file=None,
            DATABASE_URL=f"sqlite:///{self.db}",
            JWT_SECRET_KEY="tests-only-" * 4,
            FEISHU_APP_ID="cli_test",
            FEISHU_APP_SECRET="test-only",
            FEISHU_TENANT_KEY="school",
        )

    def client(self):
        from app.main import create_app

        return TestClient(create_app(self.settings))

    def test_without_feishu_only_health_is_available(self):
        self.settings.FEISHU_APP_ID = ""
        with self.client() as client:
            self.assertEqual(client.get("/api/health").json(), {"status": "ok"})
            self.assertEqual(client.get("/api/users/me").status_code, 401)
            response = client.post("/api/auth/feishu", json={"code": "test"})
            self.assertEqual(response.status_code, 503)
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("PRAGMA journal_mode").fetchone(), ("wal",))

    def login(self, client, tenant="school", name="小明", open_id="ou_123"):
        def feishu(request):
            if request.url.path == "/oauth/v3/token":
                self.assertEqual(parse_qs(request.content.decode())["code"], ["test"])
                return httpx2.Response(200, json={"access_token": "external"})
            self.assertEqual(request.url.path, "/open-apis/authen/v1/user_info")
            self.assertEqual(request.headers["authorization"], "Bearer external")
            return httpx2.Response(200, json={"code": 0, "data": {
                "tenant_key": tenant, "open_id": open_id, "name": name,
            }})

        upstream = httpx2.Client(transport=httpx2.MockTransport(feishu))
        with patch("app.integrations.feishu.httpx2.Client", return_value=upstream):
            return client.post("/api/auth/feishu", json={"code": "test"})

    def test_login_persists_identity_and_updates_name_after_restart(self):
        with self.client() as client:
            login = self.login(client)
            self.assertEqual(login.status_code, 200)
            token = login.json()["access_token"]
            headers = {"Authorization": f"Bearer {token}"}
            profile = client.get("/api/users/me", headers=headers).json()
            self.assertEqual(profile["name"], "小明")

        with self.client() as client:
            self.assertEqual(client.get("/api/users/me", headers=headers).json(), profile)
            self.assertEqual(self.login(client, name="小林").status_code, 200)
            updated = client.get("/api/users/me", headers=headers).json()
            self.assertEqual(updated["id"], profile["id"])
            self.assertEqual(updated["name"], "小林")
            bad = {"Authorization": f"Bearer {token}bad"}
            self.assertEqual(client.get("/api/users/me", headers=bad).status_code, 401)

    def test_other_organization_cannot_create_user(self):
        with self.client() as client:
            self.assertEqual(self.login(client, tenant="other").status_code, 403)
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM users").fetchone(), (0,))

    def test_disabled_member_loses_access_even_with_existing_token(self):
        with self.client() as client:
            token = self.login(client).json()["access_token"]
            with closing(sqlite3.connect(self.db)) as db:
                db.execute("UPDATE users SET active = 0")
                db.commit()
            headers = {"Authorization": f"Bearer {token}"}
            self.assertEqual(client.get("/api/users/me", headers=headers).status_code, 403)
            self.assertEqual(client.get("/api/tasks", headers=headers).status_code, 403)
            self.assertEqual(self.login(client).status_code, 403)

    task = {
        "id": "e68ef947-8c55-40f6-a4c7-4297cb4508ff",
        "title": "完成算法联调", "group": "算法组", "priority": "高", "due": "2027-01-09",
    }

    def auth(self, client, open_id="ou_123"):
        token = self.login(client, open_id=open_id).json()["access_token"]
        return {"Authorization": f"Bearer {token}"}

    def test_tasks_persist_across_restarts_and_can_be_reopened_and_deleted(self):
        with self.client() as client:
            client.headers.update(self.auth(client))
            created = client.post("/api/tasks", json={**self.task, "title": " 完成算法联调 "})
            self.assertEqual(created.status_code, 201)
            self.assertEqual(created.json(), {**self.task, "done": False, "version": 1})
            client.post("/api/tasks", json=self.task)
            self.assertEqual(client.get("/api/tasks").json(), [created.json()])
            path = "/api/tasks/" + self.task["id"]
            edit = {**created.json(), "title": "检查结果", "group": "队长团",
                    "priority": "低", "due": "2027-01-10", "done": True}
            del edit["id"]
            saved = client.put(path, json=edit)
            self.assertEqual(saved.json(), {**edit, "id": self.task["id"], "version": 2})
            self.assertEqual(client.put(path, json=edit).status_code, 409)
            self.assertEqual(client.delete(path + "?version=1").status_code, 409)

        with self.client() as client:
            client.headers.update(self.auth(client))
            self.assertEqual(client.get("/api/tasks").json(), [saved.json()])
            reopened = client.put(path, json={**edit, "version": 2, "done": False})
            self.assertFalse(reopened.json()["done"])
            self.assertEqual(client.delete(path + "?version=3").status_code, 204)
            self.assertEqual(client.get("/api/tasks").json(), [])

    def test_tasks_are_private_even_if_another_member_knows_the_id(self):
        with self.client() as client:
            self.assertEqual(client.get("/api/tasks").status_code, 401)
            self.assertEqual(client.post("/api/tasks", json=self.task).status_code, 401)
            owner = self.auth(client)
            other = self.auth(client, "ou_456")
            created = client.post("/api/tasks", headers=owner, json=self.task)
            self.assertEqual(client.get("/api/tasks", headers=other).json(), [])
            fields = created.json()
            path = "/api/tasks/" + fields.pop("id")
            self.assertEqual(client.put(path, headers=other, json={**fields, "done": True}).status_code, 404)
            self.assertEqual(client.delete(path + "?version=1", headers=other).status_code, 404)
            self.assertEqual(client.get("/api/tasks", headers=owner).json(), [created.json()])

    def test_invalid_task_data_cannot_be_saved(self):
        with self.client() as client:
            client.headers.update(self.auth(client))
            for invalid in ({"title": "  "}, {"title": "a" * 81}, {"due": "2026-02-30"},
                            {"group": "陌生组"}, {"priority": "urgent"}, {"owner_id": 1}):
                with self.subTest(invalid=invalid):
                    result = client.post("/api/tasks", json={**self.task, **invalid})
                    self.assertEqual(result.status_code, 422)
            self.assertEqual(client.get("/api/tasks").json(), [])

    def captain(self, client):
        headers = self.auth(client)
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("UPDATE users SET role='captain' WHERE open_id='ou_123'")
            db.commit()
        return headers

    def sync_directory(self, client, headers, *, fail=False, moved=False, incomplete=False, scheduled=False):
        def feishu(request):
            path = request.url.path
            if path.endswith("/tenant_access_token/internal"):
                return httpx2.Response(200, json={"code": 0, "tenant_access_token": "test"})
            self.assertEqual(request.headers["authorization"], "Bearer test")
            if path.endswith("/scopes"):
                data = {"user_ids": ["ou_123"], "has_more": True, "page_token": "page2"}
                if request.url.params.get("page_token") == "page2":
                    data = {"department_ids": ["od_1"], "has_more": False}
            elif path.endswith("/children"):
                self.assertEqual(request.url.params["fetch_child"], "false")
                child = path.endswith("/od_1/children")
                data = {"items": [{"open_department_id": "od_2"}] if child else [], "has_more": False}
            elif path.endswith("/departments/batch"):
                self.assertEqual(set(request.url.params.get_list("department_ids")), {"od_1", "od_2"})
                items = [{"open_department_id": "od_1", "name": "算法组"}]
                if incomplete != "department":
                    items.append({"open_department_id": "od_2", "name": "硬件组" if moved else "导航组"})
                data = {"items": items}
            elif path.endswith("/find_by_department"):
                items = [{"open_id": "ou_456"}]
                if moved and request.url.params["department_id"] == "od_1":
                    items = []
                data = {"items": items, "has_more": False}
            elif path.endswith("/employees/mget"):
                body = json.loads(request.content)
                self.assertCountEqual(body["required_fields"], ["base_info.employee_id", "base_info.name"])
                self.assertEqual(request.url.params["employee_id_type"], "open_id")
                names = {"ou_123": "", "ou_456": "林同学" if moved else "小林"}
                data = {"employees": [{"base_info": {
                    "employee_id": uid, "name": {"name": {
                        "default_value": "小明" if uid == "ou_123" else "用户123",
                        "i18n_value": {"zh_cn": names[uid]},
                    }},
                }} for uid in reversed(body["employee_ids"])]}
                if incomplete == "employee":
                    data["employees"].pop()
            else:
                self.assertTrue(path.endswith("/users/batch"))
                if fail:
                    return httpx2.Response(403, json={"code": 99991672})
                names = {"ou_123": "小明", "ou_456": "用户123"}
                data = {"items": [{"open_id": uid, "name": names[uid]}
                                  for uid in request.url.params.get_list("user_ids")]}
            return httpx2.Response(200, json={"code": 0, "data": data})

        upstream = httpx2.Client(transport=httpx2.MockTransport(feishu))
        with patch("app.integrations.feishu.httpx2.Client", return_value=upstream):
            if scheduled:
                from app.core.database import create_database
                from app.scheduler import refresh_directory

                engine = create_database(self.settings.DATABASE_URL)
                self.addCleanup(engine.dispose)
                refresh_directory(engine, self.settings)
                return client.get("/api/members", headers=headers)
            return client.post("/api/members/sync", headers=headers)

    def test_legacy_finance_migration_and_departure(self):
        from app.integrations.feishu import FeishuDirectory, FeishuUser

        with self.client() as client:
            admin = self.captain(client)
            member = self.auth(client, "ou_456")
            self.sync_directory(client, admin).raise_for_status()
            with closing(sqlite3.connect(self.db)) as db:
                db.execute("UPDATE users SET role='finance' WHERE open_id='ou_456'")
                db.commit()
        for _ in range(2):
            with self.client() as client:
                profile = client.get("/api/users/me", headers=member).json()
                self.assertEqual(profile["role"], "member")
                self.assertTrue(profile["finance"])
                self.assertTrue(client.get("/api/users/me", headers=admin).json()["finance"])
        with self.client() as client:
            identity = FeishuUser(tenant_key="school", open_id="ou_123", name="小明")
            remaining = FeishuDirectory(users=[identity], departments={}, parents={}, members={})
            with patch("app.modules.users.directory.fetch_directory", return_value=remaining):
                client.post("/api/members/sync", headers=admin).raise_for_status()
            self.assertEqual(client.get("/api/users/me", headers=member).status_code, 403)
            self.assertEqual(self.login(client, open_id="ou_456").status_code, 403)

    def test_access_versions_hierarchy_and_last_admin(self):
        with self.client() as client:
            admin = self.captain(client)
            other = self.auth(client, "ou_456")
            self.sync_directory(client, admin).raise_for_status()
            me = client.get("/api/users/me", headers=admin).json()
            groups = {row["name"]: row["id"] for row in me["group_tree"]}
            member = client.get("/api/users/me", headers=other).json()
            roster = client.get("/api/members", headers=other).json()
            self.assertEqual(len(roster), 2)
            self.assertNotIn("finance", next(row for row in roster if row["id"] == me["id"]))
            url = f"/api/members/{member['id']}/access"
            change = dict(role="leader", managed_groups=[groups["算法组"]], finance=False,
                          budget=True, cross_assign=False, manage_members=True, access_version=0)
            self.assertEqual(client.put(url, headers=other, json=change).status_code, 403)
            self.assertEqual(client.put(url, headers=admin, json=change).status_code, 204)
            self.assertEqual(client.put(url, headers=admin, json=change).status_code, 409)
            self.sync_directory(client, other, moved=True).raise_for_status()
            leader = client.get("/api/users/me", headers=other).json()
            self.assertCountEqual(leader["scope"], groups.values())
            self.assertEqual(client.get("/api/expenses/summary", headers=other).json(), [])
            self.assertEqual(client.get("/api/expenses/export", headers=other).status_code, 403)
            self.assertEqual(client.get("/api/members/audit", headers=other).status_code, 403)
            self_url = f"/api/members/{me['id']}/access"
            self.assertEqual(client.put(self_url, headers=admin, json=change).status_code, 409)
            change.update(role="captain", managed_groups=[], access_version=1)
            client.put(url, headers=admin, json=change).raise_for_status()
            self.assertEqual(client.get("/api/expenses/export", headers=other).status_code, 403)
            change.update(role="member", access_version=0)
            client.put(self_url, headers=other, json=change).raise_for_status()
            self.assertEqual(client.put(url, headers=admin, json=change).status_code, 403)
            self.assertGreaterEqual(len(client.get("/api/members/audit", headers=other).json()), 3)

    def test_directory_changes_update_profiles_and_preserve_existing_tasks(self):
        with self.client() as client:
            captain = self.captain(client)
            member = self.auth(client, "ou_456")
            self.sync_directory(client, captain).raise_for_status()
            profile = client.get("/api/users/me", headers=member).json()
            self.assertCountEqual(profile["departments"], ["算法组", "导航组"])
            groups = {g["name"]: g for g in profile["group_tree"]}
            self.assertIsNone(groups["算法组"]["parent"])
            self.assertEqual(groups["导航组"]["parent"], groups["算法组"]["id"])
            self.assertCountEqual(profile["department_ids"], [g["id"] for g in groups.values()])
            task = {**self.task, "group": "导航组", "assignee_id": profile["id"]}
            client.post("/api/tasks", headers=captain, json=task).raise_for_status()
            for missing in ("department", "employee"):
                self.assertEqual(self.sync_directory(client, captain, incomplete=missing).status_code, 502)
                self.assertEqual(client.get("/api/users/me", headers=member).json(), profile)
            roster = self.sync_directory(client, captain, moved=True, scheduled=True).json()
            self.assertEqual(next(m for m in roster if m["id"] == profile["id"])["departments"], ["硬件组"])
            self.login(client, open_id="ou_456", name="旧昵称").raise_for_status()
            current = client.get("/api/users/me", headers=member).json()
            self.assertEqual(current["name"], "林同学")
            self.assertEqual(current["department_ids"], [groups["导航组"]["id"]])
            self.assertCountEqual(current["groups"], ["硬件组", "算法组"])
            existing, = client.get("/api/tasks", headers=captain).json()
            self.assertEqual(existing["assignee_name"], "林同学")
            fields = {**task, "done": False, "version": 1, "title": "调整历史任务"}
            path = "/api/tasks/" + fields.pop("id")
            self.assertEqual(client.put(path, headers=captain, json=fields).json()["group"], "导航组")
            self.assertEqual(client.post("/api/tasks", headers=captain, json={"group": "导航组",
                             "title": "测试", "priority": "中", "due": self.task["due"]}).status_code, 422)

    def test_directory_schedule_runs_without_task_notifications(self):
        from app.scheduler import start_scheduler

        self.settings.FEISHU_DIRECTORY_SYNC_MINUTES = 30
        with patch("app.scheduler.BackgroundScheduler") as scheduler:
            start_scheduler(None, self.settings)
            scheduler.return_value.add_job.assert_called_once()
            self.assertEqual(scheduler.return_value.add_job.call_args.kwargs["minutes"], 30)

    def test_roster_sync_is_captain_only_and_preserves_roles_and_disabled_users(self):
        with self.client() as client:
            captain = self.captain(client)
            member = self.auth(client, "ou_456")
            self.assertEqual(client.get("/api/members", headers=member).status_code, 403)
            self.assertEqual(client.post("/api/members/sync", headers=member).status_code, 403)
            roster = self.sync_directory(client, captain)
            self.assertEqual(roster.status_code, 200)
            self.assertEqual({(m["name"], m["role"]) for m in roster.json()},
                             {("小明", "captain"), ("小林", "member")})
            self.assertEqual(self.sync_directory(client, captain).json(), roster.json())
            self.assertEqual(self.sync_directory(client, captain, fail=True).status_code, 502)
            self.assertEqual(client.get("/api/members", headers=captain).json(), roster.json())
            with closing(sqlite3.connect(self.db)) as db:
                db.execute("UPDATE users SET active=0 WHERE open_id='ou_456'")
                db.commit()
            self.assertEqual(len(self.sync_directory(client, captain).json()), 1)
            self.assertEqual(client.get("/api/tasks", headers=member).status_code, 403)

    def entry(self, client, headers, owner, kind, version, text="", file=None, key=None):
        path = f"/api/tasks/{owner}/{self.task['id']}/entries"
        return client.post(path, headers=headers, data={
            "request_id": str(key or uuid4()), "kind": kind, "version": version, "text": text,
        }, files={"file": file} if file else None)

    def test_personal_progress_survives_edit_and_history_is_private(self):
        with self.client() as client:
            user = self.auth(client)
            other = self.auth(client, "ou_other")
            owner = client.get("/api/users/me", headers=user).json()["id"]
            client.post("/api/tasks", headers=user, json=self.task).raise_for_status()
            self.entry(client, user, owner, "start", 1).raise_for_status()
            edit = {**self.task, "done": False, "title": "修改任务名称", "version": 2}
            path = "/api/tasks/" + edit.pop("id")
            self.assertEqual(client.put(path, headers=user, json=edit).json()["stage"], "doing")
            self.assertEqual(client.get("/api/tasks/board", headers=other).json()["cards"], [])
            too_big = ("large.dat", bytes(8 * 1024 * 1024 + 1))
            self.assertEqual(self.entry(client, user, owner, "submit", 3, file=too_big).status_code, 413)
            result = self.entry(client, user, owner, "submit", 3, file=("成果.txt", b"result"))
            self.assertTrue(result.json()["done"])
            entries = f"/api/tasks/{owner}/{self.task['id']}/entries"
            history = client.get(entries, headers=user).json()
            self.assertEqual(len(history), 2)
            download = entries + "/" + history[-1]["id"] + "/file"
            self.assertEqual(client.get(download, headers=other).status_code, 404)
            client.delete(path + "?version=4", headers=user).raise_for_status()
            client.post("/api/tasks", headers=user, json=self.task).raise_for_status()
            self.assertEqual(client.get(download, headers=user).status_code, 404)
            self.assertEqual(client.get(entries, headers=user).json(), [])

    def test_board_reviews_and_private_attachments(self):
        with self.client() as client:
            captain = self.captain(client)
            member = self.auth(client, "ou_456")
            other = self.auth(client, "ou_789")
            self.sync_directory(client, captain).raise_for_status()
            owner = client.get("/api/users/me", headers=captain).json()["id"]
            target = client.get("/api/users/me", headers=member).json()["id"]
            task = {**self.task, "assignee_id": target, "shared": True, "due": "2000-01-01"}
            client.post("/api/tasks", headers=captain, json=task).raise_for_status()
            board = "/api/tasks/board"
            self.assertEqual(client.get(board, headers=other).json()["cards"], [])
            with closing(sqlite3.connect(self.db)) as db:
                db.execute("INSERT INTO directory_members SELECT id FROM users WHERE open_id='ou_789'")
                db.execute("INSERT INTO department_members SELECT u.id,d.id FROM users u, departments d "
                           "WHERE u.open_id='ou_789' AND d.name='算法组'")
                db.commit()
            shared = client.get(board, headers=other).json()
            self.assertEqual(shared["cards"][0]["title"], task["title"])
            self.assertFalse(shared["cards"][0]["participant"])
            self.assertNotIn("summary", shared)
            self.assertEqual(client.get("/api/tasks", headers=other).json(), [])
            self.assertEqual(client.get(board, headers=captain).json()["summary"][0]["overdue"], 1)
            path = f"/api/tasks/{owner}/{task['id']}/entries"
            self.assertEqual(client.get(path, headers=other).status_code, 404)
            self.assertEqual(self.entry(client, other, owner, "comment", 1, "越权").status_code, 404)
            self.assertEqual(self.entry(client, member, owner, "submit", 1, "提前提交").status_code, 409)
            self.assertEqual(self.entry(client, member, owner, "start", 1).json()["stage"], "doing")
            self.assertEqual(self.entry(client, member, owner, "submit", 2).status_code, 422)
            key = uuid4()
            for _ in range(2):
                self.entry(client, captain, owner, "comment", 2, "请附上日志", key=key).raise_for_status()
            result = self.entry(client, member, owner, "submit", 2, "第一版", ("日志.txt", b"ok"))
            self.assertEqual(result.json()["stage"], "review")
            history = client.get(path, headers=captain).json()
            self.assertEqual([item["kind"] for item in history], ["start", "comment", "submit"])
            download = path + "/" + history[-1]["id"] + "/file"
            self.assertEqual(client.get(download, headers=other).status_code, 404)
            self.assertEqual(client.get(download, headers=captain).content, b"ok")
            self.assertEqual(self.entry(client, member, owner, "approve", 3).status_code, 403)
            self.assertEqual(self.entry(client, captain, owner, "return", 3, "补充数据").json()["stage"], "doing")
            self.entry(client, member, owner, "submit", 4, "更新结果").raise_for_status()
            self.assertEqual(self.entry(client, captain, owner, "approve", 3).status_code, 409)
            self.assertTrue(self.entry(client, captain, owner, "approve", 5).json()["done"])
            summary = client.get(board, headers=captain).json()["summary"][0]
            self.assertEqual((summary["done"], summary["overdue"]), (1, 0))
        with self.client() as client:
            self.assertEqual(client.get(download, headers=member).content, b"ok")
            self.entry(client, captain, owner, "reopen", 6).raise_for_status()
            fields = {**self.task, "version": 7, "assignee_id": None, "done": False}
            client.put("/api/tasks/" + fields.pop("id"), json=fields, headers=captain).raise_for_status()
            self.assertEqual(client.get(download, headers=member).status_code, 404)
            self.assertEqual(client.get(board, headers=other).json()["cards"], [])
            self.assertEqual(client.get(board, headers=captain).json()["summary"], [])

    def test_activity_groups_before_pagination_and_keeps_task_timeline(self):
        with self.client() as client:
            user = self.auth(client)
            owner = client.get("/api/users/me", headers=user).json()["id"]
            other = self.auth(client, "ou_456")
            client.post("/api/tasks", headers=user, json=self.task).raise_for_status()
            client.post("/api/tasks", headers=user, json={**self.task, "id": str(uuid4())}).raise_for_status()
            path = "/api/tasks/" + self.task["id"]
            fields = {**self.task, "title": "新标题", "done": False, "version": 1}
            fields.pop("id")
            client.put(path, headers=user, json=fields).raise_for_status()
            self.entry(client, user, owner, "comment", 2, "联调完成", ("记录.txt", b"ok")).raise_for_status()
            page = client.get("/api/activity?limit=1", headers=user).json()
            latest, = page["items"]
            self.assertTrue(page["has_more"])
            self.assertEqual(latest["count"], 3)
            self.assertEqual(latest["title"], "新标题")
            older = client.get("/api/activity?before=" + latest["id"], headers=user).json()
            self.assertEqual(len(older["items"]), 1)
            self.assertEqual(older["items"][0]["count"], 1)
            timeline = "/api/activity/" + latest["id"] + "/history"
            self.assertEqual(client.get(timeline, headers=other).status_code, 404)
            entries = client.get(timeline, headers=user).json()["items"]
            self.assertEqual([e["action"] for e in entries], ["评论了任务", "更新了任务", "创建了任务"])
            self.assertEqual(entries[0]["text"], "联调完成")
            self.assertEqual(entries[0]["filename"], "记录.txt")
            self.assertIn("新标题", entries[1]["text"])
            hidden = "/api/activity/" + entries[1]["id"]
            client.delete(hidden, headers=user).raise_for_status()
            self.assertEqual(client.get(hidden + "/history", headers=user).status_code, 404)
            self.assertEqual(len(client.get(timeline, headers=user).json()["items"]), 2)
            client.put(hidden + "/restore", headers=user).raise_for_status()
            client.delete(path + "?version=2", headers=user).raise_for_status()
            client.post("/api/tasks", headers=user, json=self.task).raise_for_status()
            rows = client.get("/api/activity", headers=user).json()["items"]
            self.assertEqual([r["count"] for r in rows], [1, 4, 1])
            archived = client.get(timeline, headers=user).json()["items"]
            self.assertEqual(archived[0]["action"], "删除了任务")
            self.assertFalse(any(row["linked"] for row in archived))

    def test_preexisting_activity_links_only_unambiguous_comments(self):
        with self.client() as client:
            user = self.auth(client)
            owner = client.get("/api/users/me", headers=user).json()["id"]
            client.post("/api/tasks", headers=user, json=self.task).raise_for_status()
            self.entry(client, user, owner, "comment", 1, "已有的评论").raise_for_status()
            latest, = client.get("/api/activity", headers=user).json()["items"]
            path = "/api/activity/" + latest["id"] + "/history"
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("DROP TABLE activity_details")
            db.commit()
        with self.client() as client:
            self.assertEqual(client.get(path, headers=user).json()["items"][0]["text"], "已有的评论")
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("DROP TABLE activity_details")
            db.execute("INSERT INTO task_entries SELECT ?, task_sequence, author_id, assignee_id, kind, "
                       "'另一条评论', created_at, filename, content FROM task_entries", (uuid4().hex,))
            db.commit()
        with self.client() as client:
            self.assertNotIn("text", client.get(path, headers=user).json()["items"][0])

    def test_activity_trash_permissions_restore_and_permanent_removal(self):
        with self.client() as client:
            captain = self.captain(client)
            member = self.auth(client, "ou_456")
            roster = self.sync_directory(client, captain).json()
            target = next(m["id"] for m in roster if m["role"] == "member")
            client.post("/api/tasks", headers=captain, json={**self.task, "assignee_id": target}).raise_for_status()
            first, = client.get("/api/activity", headers=member).json()["items"]
            self.assertFalse(first["can_delete"])
            path = "/api/activity/" + first["id"]
            trash = "/api/activity/trash"
            self.assertEqual(client.delete(path, headers=member).status_code, 404)
            self.assertEqual(client.delete(path + "/purge", headers=captain).status_code, 404)
            client.delete(path, headers=captain).raise_for_status()
            self.assertEqual(client.get("/api/activity", headers=member).json()["items"], [])
            self.assertEqual(client.get(trash, headers=member).json()["items"], [])
            self.assertEqual(client.put(path + "/restore", headers=member).status_code, 404)
            self.assertEqual(client.delete(path + "/purge", headers=member).status_code, 404)
            self.assertEqual(client.get(trash, headers=captain).json()["items"][0]["id"], first["id"])
            client.put(path + "/restore", headers=captain).raise_for_status()
            self.assertEqual(client.get("/api/activity", headers=member).json()["items"], [first])
            client.delete(path, headers=captain).raise_for_status()
            client.delete(path + "/purge", headers=captain).raise_for_status()
            self.assertEqual(client.put(path + "/restore", headers=captain).status_code, 404)
            self.assertEqual(client.get(trash, headers=captain).json()["items"], [])
            self.assertEqual(client.get("/api/inbox", headers=member).json()["unread"], 1)
            client.get(path + "/task", headers=member).raise_for_status()
            self.assertEqual(client.get(path + "/task", headers=captain).status_code, 404)
            self.assertEqual(len(client.get("/api/tasks", headers=captain).json()), 1)

    def test_private_activity_purge_erases_snapshot_without_reusing_links(self):
        with self.client() as client:
            captain = self.captain(client)
            member = self.auth(client, "ou_456")
            client.post("/api/tasks", headers=member, json=self.task).raise_for_status()
            first, = client.get("/api/activity", headers=member).json()["items"]
            self.assertTrue(first["can_delete"])
            path = "/api/activity/" + first["id"]
            self.assertEqual(client.delete(path, headers=captain).status_code, 404)
            client.delete(path, headers=member).raise_for_status()
            self.assertEqual(client.get("/api/activity/trash", headers=captain).json()["items"], [])
            client.delete(path + "/purge", headers=member).raise_for_status()
            with closing(sqlite3.connect(self.db)) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM activity_logs").fetchone(), (0,))
            client.post("/api/tasks", headers=member, json={**self.task, "id": str(uuid4())}).raise_for_status()
            latest, = client.get("/api/activity", headers=member).json()["items"]
            self.assertGreater(int(latest["id"]), int(first["id"]))
            self.assertEqual(client.delete(path, headers=member).status_code, 404)

    def test_bulk_trash_is_atomic_and_checks_every_item(self):
        with self.client() as client:
            captain = self.captain(client)
            member = self.auth(client, "ou_456")
            trash = "/api/activity/trash"
            for user in (captain, captain, member):
                client.post("/api/tasks", headers=user, json={**self.task, "id": str(uuid4())}).raise_for_status()
                latest = client.get("/api/activity", headers=user).json()["items"][0]
                client.delete("/api/activity/" + latest["id"], headers=user).raise_for_status()
            ids = [row["id"] for row in client.get(trash, headers=captain).json()["items"]]
            self.assertEqual(len(ids), 2)
            def batch(action, selected):
                return client.post(trash + "/batch", headers=captain, json={"action": action, "ids": selected})
            self.assertEqual(batch("restore", []).status_code, 422)
            self.assertEqual(batch("purge", [*ids, latest["id"]]).status_code, 404)
            self.assertEqual(len(client.get(trash, headers=captain).json()["items"]), 2)
            batch("restore", ids).raise_for_status()
            self.assertEqual(client.get(trash, headers=captain).json()["items"], [])
            for key in ids:
                client.delete("/api/activity/" + key, headers=captain).raise_for_status()
            batch("purge", ids).raise_for_status()
            self.assertEqual(batch("restore", ids).status_code, 404)
            self.assertEqual(client.get(trash, headers=captain).json()["items"], [])
            self.assertEqual(len(client.get(trash, headers=member).json()["items"]), 1)
            self.assertEqual(len(client.get("/api/tasks", headers=captain).json()), 2)

    def test_inbox_clear_completed_is_personal_and_rechecks_task_state(self):
        with self.client() as client:
            captain = self.captain(client)
            member = self.auth(client, "ou_456")
            roster = self.sync_directory(client, captain).json()
            owner = next(m["id"] for m in roster if m["role"] == "captain")
            target = next(m["id"] for m in roster if m["role"] == "member")
            task = {**self.task, "assignee_id": target}
            client.post("/api/tasks", headers=captain, json=task).raise_for_status()
            def inbox(user=member):
                return client.get("/api/inbox", headers=user).json()
            first = inbox()["items"][0]["id"]
            done = f"/api/inbox/{first}/complete"
            self.assertEqual(client.put(done, headers=captain, params={"completed": True}).status_code, 404)
            client.put(done, headers=member, params={"completed": True}).raise_for_status()
            self.assertEqual(inbox()["unread"], 0)
            self.assertEqual(inbox()["completed_count"], 1)
            client.put(done, headers=member, params={"completed": False}).raise_for_status()
            self.assertEqual(inbox()["completed_count"], 0)
            self.entry(client, member, owner, "start", 1).raise_for_status()
            self.entry(client, member, owner, "submit", 2, "已完成").raise_for_status()
            self.assertEqual(inbox(captain)["completed_count"], 0)
            self.entry(client, captain, owner, "approve", 3).raise_for_status()
            self.assertEqual(inbox()["completed_count"], 2)
            self.assertTrue(all(item["task_done"] for item in inbox()["items"]))
            cutoff = inbox()["items"][0]["id"]
            clear = "/api/inbox/clear-completed?through=" + cutoff
            self.entry(client, captain, owner, "reopen", 4).raise_for_status()
            self.assertEqual(client.put(clear, headers=member).json()["cleared"], 0)
            client.put(done, headers=member, params={"completed": True}).raise_for_status()
            client.put(f"/api/inbox/{inbox()['items'][0]['id']}/complete", headers=member,
                       params={"completed": True}).raise_for_status()
            self.assertEqual(client.put(clear, headers=member).json()["cleared"], 1)
            self.assertEqual(client.put(clear, headers=member).json()["cleared"], 0)
            self.assertEqual(len(inbox()["items"]), 2)
            self.assertEqual(inbox()["completed_count"], 1)
            self.assertEqual(inbox()["unread"], 1)
            self.assertEqual(len(inbox(captain)["items"]), 2)
            self.assertEqual(client.get("/api/activity", headers=member).json()["items"][0]["count"], 5)
            self.assertFalse(client.get("/api/tasks", headers=member).json()[0]["done"])
        with self.client() as client:
            self.assertEqual(len(inbox()["items"]), 2)

    def test_inbox_assignment_completion_and_read_scope(self):
        with self.client() as client:
            captain = self.captain(client)
            member = self.auth(client, "ou_456")
            other = self.auth(client, "ou_789")
            roster = self.sync_directory(client, captain).json()
            target = next(m["id"] for m in roster if m["role"] == "member")
            owner = next(m["id"] for m in roster if m["role"] == "captain")
            task = {**self.task, "assignee_id": target}
            for _ in range(2):
                client.post("/api/tasks", headers=captain, json=task).raise_for_status()
            inbox = client.get("/api/inbox", headers=member)
            self.assertEqual(inbox.status_code, 200)
            first, = inbox.json()["items"]
            self.assertEqual(first["action"], "分配了任务")
            self.assertTrue(first["unread"])
            self.assertEqual(client.get("/api/inbox", headers=captain).json()["unread"], 0)
            self.assertEqual(client.get("/api/activity", headers=other).json()["items"], [])
            link = f"/api/activity/{first['id']}/task"
            self.assertEqual(client.get(link, headers=member).json()["sender_id"], owner)
            self.assertEqual(client.get(link, headers=other).status_code, 404)
            read = f"/api/inbox/{first['id']}/read"
            self.assertEqual(client.put(read, headers=other).status_code, 404)
            self.assertEqual(client.get("/api/inbox", headers=member).json()["unread"], 1)
            for _ in range(2):
                self.assertEqual(client.put(read, headers=member).status_code, 204)
            path = "/api/tasks/" + task["id"]
            status = {"sender_id": owner, "done": True, "version": 1}
            self.assertEqual(client.patch(path + "/status", headers=member, json=status).status_code, 409)
            self.entry(client, member, owner, "start", 1).raise_for_status()
            self.entry(client, member, owner, "submit", 2, "已完成").raise_for_status()
            feedback = client.get("/api/inbox", headers=captain).json()["items"][0]
            self.assertEqual(feedback["action"], "提交了验收")
            self.assertEqual(feedback["title"], task["title"])
            feedback_path = "/api/activity/" + feedback["id"]
            client.delete(feedback_path, headers=captain).raise_for_status()
            self.assertEqual(client.get("/api/activity/trash", headers=member).json()["items"][0]["id"], feedback["id"])
            client.put(feedback_path + "/restore", headers=member).raise_for_status()
            self.entry(client, captain, owner, "approve", 3).raise_for_status()
            self.assertEqual(client.get("/api/inbox", headers=member).json()["items"][0]["action"], "验收通过")
            with closing(sqlite3.connect(self.db)) as db:
                db.execute("INSERT INTO directory_members SELECT id FROM users WHERE open_id='ou_789'")
                db.commit()
            public, = client.get("/api/activity", headers=other).json()["items"]
            self.assertEqual(public["title"], task["group"])
            self.assertFalse(public["linked"])
            self.assertEqual(public["count"], 1)
            timeline = f"/api/activity/{public['id']}/history"
            public_event, = client.get(timeline, headers=other).json()["items"]
            self.assertEqual(public_event["title"], task["group"])
            self.assertNotIn("已完成", str(public_event))
            self.assertEqual(len(client.get(timeline, headers=member).json()["items"]), 4)
            self.assertEqual(client.get(f"/api/activity/{public['id']}/task", headers=other).status_code, 404)
            self.entry(client, member, owner, "comment", 4, "收到").raise_for_status()
            client.put("/api/inbox/read-all", params={"through": feedback["id"]}, headers=captain).raise_for_status()
        with self.client() as client:
            self.assertEqual(client.get("/api/inbox", headers=member).json()["unread"], 1)
            latest = client.get("/api/inbox?limit=1", headers=captain).json()
            self.assertEqual(latest["unread"], 1)
            self.assertTrue(latest["has_more"])
            cursor = latest["items"][0]["id"]
            older = client.get(f"/api/inbox?before={cursor}", headers=captain).json()
            self.assertFalse(older["items"][0]["unread"])
            self.assertEqual(older["items"][0]["id"], feedback["id"])

    def test_activity_privacy_changes_revocation_and_deletion(self):
        with self.client() as client:
            captain = self.captain(client)
            member = self.auth(client, "ou_456")
            roster = self.sync_directory(client, captain).json()
            target = next(m["id"] for m in roster if m["role"] == "member")
            client.post("/api/tasks", headers=captain, json=self.task).raise_for_status()
            self.assertEqual(client.get("/api/activity", headers=member).status_code, 200)
            self.assertEqual(client.get("/api/activity", headers=member).json()["items"], [])
            fields = {**self.task, "done": False, "assignee_id": target}
            path = "/api/tasks/" + fields.pop("id")
            for version, changes in enumerate([{}, {}, {"title": "联调变更"},
                                                {"title": "私人修改", "assignee_id": None}], 1):
                client.put(path, headers=captain, json={**fields, **changes, "version": version}).raise_for_status()
            events = client.get("/api/inbox", headers=member).json()["items"]
            self.assertEqual([e["action"] for e in events], ["撤回了任务", "更新了任务", "分配了任务"])
            self.assertEqual(events[0]["title"], "联调变更")
            self.assertFalse(any(e["linked"] for e in events))
            timeline = "/api/activity/" + events[0]["id"] + "/history"
            history = client.get(timeline, headers=member).json()["items"]
            self.assertEqual(len(history), 3)
            self.assertNotIn("私人修改", str(history))
            client.put(path, headers=captain, json={**fields, "version": 5}).raise_for_status()
            client.delete(path + "?version=6", headers=captain).raise_for_status()
            client.post("/api/tasks", headers=captain, json={**self.task, "assignee_id": target}).raise_for_status()
            old_link = f"/api/activity/{events[-1]['id']}/task"
            self.assertEqual(client.get(old_link, headers=member).status_code, 404)
            inbox = client.get("/api/inbox", headers=member).json()
            self.assertEqual(inbox["items"][1]["action"], "删除了任务")
            self.assertTrue(inbox["items"][0]["linked"])
            self.assertEqual(client.get("/api/inbox").status_code, 401)

    def notification_setup(self, client, *, fail_first=False):
        from app.core.database import create_database
        from app.scheduler import dispatch

        captain = self.captain(client)
        roster = self.sync_directory(client, captain).json()
        target = next(m["id"] for m in roster if m["role"] == "member")
        engine = create_database(self.settings.DATABASE_URL)
        self.addCleanup(engine.dispose)
        messages = []

        def feishu(request):
            if request.url.path.endswith("/tenant_access_token/internal"):
                return httpx2.Response(200, json={"code": 0, "tenant_access_token": "test"})
            self.assertEqual(request.headers["authorization"], "Bearer test")
            self.assertEqual(request.url.path, "/open-apis/im/v1/messages")
            self.assertEqual(request.url.params["receive_id_type"], "open_id")
            payload = json.loads(request.content)
            self.assertEqual(payload["receive_id"], "ou_456")
            self.assertEqual(payload["msg_type"], "interactive")
            messages.append(payload)
            if fail_first and len(messages) == 1:
                return httpx2.Response(200, json={"code": 99991400})
            return httpx2.Response(200, json={"code": 0, "data": {"message_id": "msg"}})

        def deliver():
            upstream = httpx2.Client(transport=httpx2.MockTransport(feishu))
            with patch("app.integrations.feishu.httpx2.Client", return_value=upstream):
                dispatch(engine, self.settings)

        client.headers.update(captain)
        return engine, {**self.task, "assignee_id": target}, messages, deliver

    def invoice_pdf(self):
        from io import BytesIO
        from pypdf import PdfWriter

        data = BytesIO()
        writer = PdfWriter()
        writer.add_blank_page(width=420, height=300)
        writer.write(data)
        return data.getvalue()

    def expense(self, client, headers, **changes):
        fields = {"id": str(uuid4()), "title": "=采购", "group": "算法组", "cents": "12345", **changes}
        return client.post("/api/expenses", headers=headers, data=fields,
                           files={"invoice": ("test.PDF", self.invoice_pdf(), "application/pdf")})

    def test_invoice_only_accepts_pdf_and_preserves_legacy_jpeg_and_payment(self):
        from io import BytesIO
        from PIL import Image

        image = BytesIO()
        Image.new("RGB", (32, 32), "white").save(image, "JPEG")
        jpeg = image.getvalue()
        pdf = self.invoice_pdf()
        with self.client() as client:
            captain = self.captain(client)
            self.sync_directory(client, captain).raise_for_status()
            fields = {"id": str(uuid4()), "title": "采购", "group": "算法组", "cents": "12345"}
            for name, data in (("x.jpg", jpeg), ("x.pdf", jpeg), ("x.jpg", pdf), ("x.pdf", pdf[:-10]),
                               ("x.pdf", b"%PDF-1.7\ninvalid\n%%EOF"), ("x.pdf", pdf + b" " * (8 * 1024**2))):
                with self.subTest(name=name, size=len(data)):
                    files = {"invoice": (name, data, "application/pdf"), "payment": ("pay.jpg", jpeg, "image/jpeg")}
                    self.assertEqual(client.post("/api/expenses", headers=captain, data=fields, files=files).status_code, 422)
            files = {"payment": ("pay.jpg", jpeg, "image/jpeg")}
            created = client.post("/api/expenses", headers=captain, data=fields, files=files)
            self.assertEqual(created.status_code, 201)
            path = "/api/expenses/" + fields["id"]
            self.assertEqual(client.get(path + "/payment", headers=captain).content, jpeg)
            with closing(sqlite3.connect(self.db)) as db:
                db.execute("UPDATE expenses SET invoice = payment")
                db.commit()
            old = client.get(path + "/invoice", headers=captain)
            self.assertEqual(old.headers["content-type"], "image/jpeg")
            self.assertEqual(old.content, jpeg)

    def test_expense_privacy_roles_and_export(self):
        from io import BytesIO
        from openpyxl import load_workbook

        with self.client() as client:
            captain = self.captain(client)
            member = self.auth(client, "ou_456")
            self.sync_directory(client, captain).raise_for_status()
            target = client.get("/api/users/me", headers=member).json()["id"]
            role = f"/api/members/{target}/finance"
            created = self.expense(client, captain)
            self.assertEqual(created.status_code, 201)
            key = created.json()["id"]
            path = "/api/expenses/" + key
            self.assertEqual(self.expense(client, captain, id=key).status_code, 201)
            self.assertEqual(self.expense(client, captain, id=key, cents="25").status_code, 409)
            self.assertEqual(client.get("/api/expenses", headers=member).json(), [])
            self.assertEqual(client.get(path + "/invoice", headers=member).status_code, 404)
            self.assertEqual(client.get("/api/expenses/export", headers=member).status_code, 403)
            self.assertEqual(client.put(role, headers=member, json={"enabled": True}).status_code, 403)
            def act(actor, action):
                return client.post(path, headers=actor, json={"action": action})
            self.assertEqual(act(captain, "approve").status_code, 403)
            self.assertEqual(act(member, "approve").status_code, 403)
            client.put(role, headers=captain, json={"enabled": True}).raise_for_status()
            self.sync_directory(client, captain).raise_for_status()
            invoice = client.get(path + "/invoice", headers=member)
            self.assertEqual(invoice.headers["content-type"], "application/pdf")
            self.assertEqual(invoice.content, self.invoice_pdf())
            self.assertEqual(act(member, "pay").status_code, 409)
            self.assertEqual(act(member, "approve").json()["status"], "approved")
            self.assertEqual(act(member, "approve").status_code, 409)
            paid = act(member, "pay").json()
            self.assertEqual(paid["status"], "paid")
            self.assertEqual(act(member, "pay").status_code, 409)
            report = client.get("/api/expenses/export", headers=member,
                                params={"status": "paid", "month": paid["paid_at"][:7], "group": "算法组"})
            book = load_workbook(BytesIO(report.content))
            self.assertEqual(book.active.max_row, 2)
            self.assertIn(123.45, [c.value for c in book.active[2]])
            self.assertEqual(next(c.data_type for c in book.active[2] if c.value == "=采购"), "s")
            self.assertIn(123.45, [c.value for c in book.worksheets[1][2]])
            client.put(role, headers=captain, json={"enabled": False}).raise_for_status()
            self.assertEqual(client.get(path + "/invoice", headers=member).status_code, 404)
            self.assertEqual(len(client.get("/api/inbox", headers=captain).json()["items"]), 2)

    def test_expense_rejection_private_inbox_and_card_retry(self):
        self.settings.FEISHU_NOTIFICATIONS_ENABLED = True
        with patch("app.main.start_scheduler"), self.client() as client:
            engine, _, messages, deliver = self.notification_setup(client, fail_first=True)
            member = self.auth(client, "ou_456")
            created = self.expense(client, member)
            self.assertEqual(created.status_code, 201)
            key = created.json()["id"]
            path = "/api/expenses/" + key
            self.assertEqual(client.post(path, json={"action": "reject"}).status_code, 422)
            rejected = client.post(path, json={"action": "reject", "reason": "补充凭证"})
            self.assertEqual(rejected.json()["status"], "rejected")
            self.assertEqual(client.post(path, json={"action": "approve"}).status_code, 409)
            self.assertEqual(client.get("/api/expenses", headers=member).json()[0]["reason"], "补充凭证")
            self.assertEqual(client.get("/api/activity", headers=member).json()["items"], [])
            self.assertEqual(client.get("/api/activity").json()["items"], [])
            notice, = client.get("/api/inbox", headers=member).json()["items"]
            self.assertEqual(notice["expense_id"], key)
            self.assertTrue(notice["unread"])
            with self.assertLogs("app.scheduler", level="WARNING"):
                deliver()
            deliver()
            self.assertEqual(len(messages), 1)
            with engine.begin() as db:
                db.exec_driver_sql("UPDATE expense_notices SET next_attempt=0")
            deliver()
            self.assertEqual(len(messages), 2)
            self.assertEqual(messages[0]["uuid"], messages[1]["uuid"])
            self.assertIn("/expenses?expense=" + key, messages[0]["content"])
            self.assertNotIn("补充凭证", messages[0]["content"])

    def test_expense_requires_valid_amount_group_and_evidence(self):
        with self.client() as client:
            captain = self.captain(client)
            self.sync_directory(client, captain).raise_for_status()
            for change in ({"cents": "0"}, {"cents": "1.23"}, {"group": "虚构"}, {"title": "  "}):
                self.assertEqual(self.expense(client, captain, **change).status_code, 422)
            fields = {"id": str(uuid4()), "title": "采购", "group": "算法组", "cents": "12345"}
            for files in ({}, {"payment": ("x.jpg", b"invalid", "image/jpeg")}):
                response = client.post("/api/expenses", headers=captain, data=fields, files=files)
                self.assertEqual(response.status_code, 422)
            self.assertEqual(client.get("/api/expenses", headers=captain).json(), [])

    def test_task_notifications_and_daily_deduplication(self):
        from app.scheduler import enqueue_due

        self.settings.FEISHU_NOTIFICATIONS_ENABLED = True
        with patch("app.main.start_scheduler"), self.client() as client:
            engine, task, messages, deliver = self.notification_setup(client)
            for _ in range(2):
                self.assertEqual(client.post("/api/tasks", json=task).status_code, 201)
            path = "/api/tasks/" + task.pop("id")
            updated = {**task, "version": 1, "done": False, "title": "更新后的任务"}
            self.assertEqual(client.put(path, json=updated).status_code, 200)
            deliver()
            enqueue_due(engine, date(2027, 1, 8))
            deliver()
            self.assertEqual(len(messages), 1)
            card = json.loads(messages[0]["content"])
            self.assertIn(updated["title"], messages[0]["content"])
            self.assertIn(task["due"], messages[0]["content"])
            self.assertEqual(card["elements"][-1]["actions"][0]["url"],
                             "http://127.0.0.1:5173/tasks?task=1/" + self.task["id"])
            for _ in range(2):
                enqueue_due(engine, date.fromisoformat(task["due"]))
                deliver()
            self.assertEqual(len(messages), 2)
            self.assertIn("今日截止", messages[1]["content"])
            self.assertNotEqual(messages[0]["uuid"], messages[1]["uuid"])

    def test_task_notification_retry_and_ineligible_recipients(self):
        from app.scheduler import enqueue_due

        self.settings.FEISHU_NOTIFICATIONS_ENABLED = True
        with patch("app.main.start_scheduler"), self.client() as client:
            engine, task, messages, deliver = self.notification_setup(client, fail_first=True)
            client.post("/api/tasks", json=task).raise_for_status()
            with self.assertLogs("app.scheduler", level="WARNING"):
                deliver()
            deliver()
            self.assertEqual(len(messages), 1)
            with engine.begin() as db:
                db.exec_driver_sql("UPDATE task_notices SET next_attempt=0")
            deliver()
            self.assertEqual(len(messages), 2)
            self.assertEqual(messages[0]["uuid"], messages[1]["uuid"])
            enqueue_due(engine, date.fromisoformat(task["due"]))
            with engine.begin() as db:
                db.exec_driver_sql("DELETE FROM directory_members")
            deliver()
            self.assertEqual(len(messages), 2)

    def test_cancel_pending_task_notifications(self):
        from app.scheduler import enqueue_due

        self.settings.FEISHU_NOTIFICATIONS_ENABLED = True
        with patch("app.main.start_scheduler"), self.client() as client:
            engine, task, messages, deliver = self.notification_setup(client)
            client.post("/api/tasks", json=task).raise_for_status()
            path = "/api/tasks/" + task.pop("id")
            enqueue_due(engine, date.fromisoformat(task["due"]))
            edit = {**task, "done": False}
            client.put(path, json={**edit, "version": 1, "assignee_id": None}).raise_for_status()
            deliver()
            client.put(path, json={**edit, "version": 2}).raise_for_status()
            self.assertEqual(client.put(path, json={**edit, "version": 3, "done": True}).status_code, 409)
            member = self.auth(client, "ou_456")
            owner = client.get("/api/users/me").json()["id"]
            self.entry(client, member, owner, "start", 3).raise_for_status()
            self.entry(client, member, owner, "submit", 4, "成果").raise_for_status()
            enqueue_due(engine, date.fromisoformat(task["due"]))
            deliver()
            self.assertEqual(messages, [])
            client.put(path, json={**edit, "version": 5, "assignee_id": None}).raise_for_status()
            client.put(path, json={**edit, "version": 6}).raise_for_status()
            deliver()
            self.assertEqual(len(messages), 1)

    def test_assignment_visibility_status_and_revocation(self):
        with self.client() as client:
            captain = self.captain(client)
            sync = self.sync_directory(client, captain)
            self.assertEqual(sync.status_code, 200)
            target = next(m["id"] for m in sync.json() if m["role"] == "member")
            member = self.auth(client, "ou_456")
            other = self.auth(client, "ou_789")
            private = client.post("/api/tasks", headers=other, json=self.task)
            self.assertEqual(private.status_code, 201)
            self.assertEqual(client.get("/api/tasks", headers=captain).json(), [])
            data = {**self.task, "assignee_id": target}
            self.assertEqual(client.post("/api/tasks", headers=other, json=data).status_code, 403)
            self.assertEqual(client.post("/api/tasks", headers=captain,
                                         json={**data, "assignee_id": 9999}).status_code, 404)
            created = client.post("/api/tasks", headers=captain, json=data)
            self.assertEqual(created.json()["assignee_id"], target)
            self.assertEqual(client.get("/api/tasks", headers=other).json(), [private.json()])

        with self.client() as client:
            received, = client.get("/api/tasks", headers=member).json()
            self.assertEqual(received["assigned_by"], "小明")
            path = "/api/tasks/" + self.task["id"]
            edit = {**self.task, "version": 1, "done": False}
            del edit["id"]
            self.assertEqual(client.put(path, headers=member, json=edit).status_code, 404)
            self.assertEqual(client.delete(path + "?version=1", headers=member).status_code, 404)
            status = {"version": 1, "done": True, "sender_id": received["sender_id"]}
            self.assertEqual(client.patch(path + "/status", headers=other, json=status).status_code, 404)
            self.entry(client, member, received["sender_id"], "start", 1).raise_for_status()
            self.assertEqual(client.patch(path + "/status", headers=member, json=status).status_code, 409)
            self.assertFalse(client.get("/api/tasks", headers=captain).json()[0]["done"])
            revoked = client.put(path, headers=captain, json={**edit, "version": 2, "assignee_id": None})
            self.assertEqual(revoked.status_code, 200)
            self.assertEqual(client.get("/api/tasks", headers=member).json(), [])
            self.assertEqual(client.patch(path + "/status", headers=member,
                                          json={**status, "version": 3}).status_code, 404)

    def test_in_memory_database_is_visible_to_request_threads(self):
        self.settings.DATABASE_URL = "sqlite:///:memory:"
        with self.client() as client:
            self.assertEqual(client.get("/api/health").status_code, 200)

    def test_production_rejects_placeholder_secret(self):
        with self.assertRaises(ValueError):
            Settings(_env_file=None, APP_ENV="prod", JWT_SECRET_KEY="change-me-in-production")

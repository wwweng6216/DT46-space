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
            owner = client.get("/api/users/me").json()["id"]
            self.assertEqual(created.json()["assignee_id"], owner)
            self.assertEqual(created.json()["title"], self.task["title"])
            self.assertEqual(created.json()["stage"], "todo")
            retry = client.post("/api/tasks", json=self.task)
            self.assertEqual(retry.json(), created.json())
            self.assertEqual(client.get("/api/tasks").json(), [created.json()])
            path = "/api/tasks/" + self.task["id"]
            edit = {"title": "检查结果", "group": "队长团", "version": 1,
                    "priority": "低", "due": "2027-01-10", "done": False}
            self.assertEqual(client.put(path, json={**edit, "done": True}).status_code, 409)
            saved = client.put(path, json=edit)
            self.assertEqual(saved.json(), {**created.json(), **edit, "version": 2})
            self.assertEqual(client.put(path, json=edit).status_code, 409)
            self.assertEqual(client.delete(path + "?version=1").status_code, 409)
            self.entry(client, {}, owner, "submit", 2, "联调记录").raise_for_status()
            approved = self.entry(client, {}, owner, "approve", 3)
            self.assertTrue(approved.json()["done"])

        with self.client() as client:
            client.headers.update(self.auth(client))
            self.assertEqual(client.get("/api/tasks").json(), [approved.json()])
            reopened = self.entry(client, {}, owner, "reopen", 4)
            self.assertFalse(reopened.json()["done"])
            self.assertEqual(client.delete(path + "?version=5").status_code, 204)
            self.assertEqual(client.get("/api/tasks").json(), [])

    def test_other_member_can_read_but_cannot_edit_or_delete(self):
        with self.client() as client:
            self.assertEqual(client.get("/api/tasks").status_code, 401)
            self.assertEqual(client.post("/api/tasks", json=self.task).status_code, 401)
            owner = self.auth(client)
            other = self.auth(client, "ou_456")
            created = client.post("/api/tasks", headers=owner, json=self.task)
            self.assertEqual(client.get("/api/tasks", headers=other).json(), [])
            fields = {**self.task, "version": 1, "done": False, "title": "改标题"}
            path = f"/api/tasks/{created.json()['assignee_id']}/" + fields.pop("id")
            self.assertFalse(client.get(path, headers=other).json()["can_manage"])
            self.assertEqual(client.put(path, headers=other, json=fields).status_code, 404)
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
            jobs = scheduler.return_value.add_job.call_args_list
            self.assertEqual([job.args[0].__name__ for job in jobs], ["clean_files", "enqueue_due", "refresh_directory"])
            self.assertEqual(jobs[-1].kwargs["minutes"], 30)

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

    def test_self_assigned_progress_survives_edit_and_requires_review(self):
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
            with patch("app.modules.task_files.MAX_FILE", 8 * 1024 * 1024):
                self.assertEqual(self.entry(client, user, owner, "submit", 3, file=too_big).status_code, 413)
            result = self.entry(client, user, owner, "submit", 3, file=("成果.txt", b"result"))
            self.assertEqual(result.json()["stage"], "review")
            self.assertFalse(result.json()["done"])
            entries = f"/api/tasks/{owner}/{self.task['id']}/entries"
            history = client.get(entries, headers=user).json()
            self.assertEqual(len(history), 2)
            download = entries + "/" + history[-1]["id"] + "/file"
            self.assertEqual(client.get(download, headers=other).content, b"result")
            client.delete(path + "?version=4", headers=user).raise_for_status()
            client.post("/api/tasks", headers=user, json=self.task).raise_for_status()
            self.assertEqual(client.get(download, headers=user).status_code, 404)
            self.assertEqual(client.get(entries, headers=user).json(), [])

    def test_board_reviews_and_attachment_history_after_transfer(self):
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
            shared = client.get(board + "?scope=team", headers=other).json()
            self.assertEqual(shared["cards"][0]["title"], task["title"])
            self.assertFalse(shared["cards"][0]["participant"])
            self.assertNotIn("summary", shared)
            self.assertEqual(client.get("/api/tasks", headers=other).json(), [])
            self.assertEqual(client.get(board, headers=captain).json()["summary"][0]["overdue"], 1)
            path = f"/api/tasks/{owner}/{task['id']}/entries"
            self.assertEqual(client.get(path, headers=other).json(), [])
            self.entry(client, other, owner, "comment", 1, "建议增加测试").raise_for_status()
            self.assertEqual(self.entry(client, other, owner, "start", 1).status_code, 403)
            self.assertEqual(self.entry(client, member, owner, "submit", 1).status_code, 422)
            self.assertEqual(self.entry(client, member, owner, "start", 1).json()["stage"], "doing")
            self.assertEqual(self.entry(client, member, owner, "submit", 2).status_code, 422)
            key = uuid4()
            for _ in range(2):
                self.entry(client, captain, owner, "comment", 2, "请附上日志", key=key).raise_for_status()
            result = self.entry(client, member, owner, "submit", 2, "第一版", ("日志.txt", b"ok"))
            self.assertEqual(result.json()["stage"], "review")
            history = client.get(path, headers=captain).json()
            self.assertEqual([item["kind"] for item in history], ["comment", "start", "comment", "submit"])
            download = path + "/" + history[-1]["id"] + "/file"
            self.assertEqual(client.get(download, headers=other).content, b"ok")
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
            self.assertEqual(client.get(download, headers=member).content, b"ok")
            self.assertEqual(client.get(board, headers=other).json()["cards"], [])
            self.assertEqual(client.get(board, headers=captain).json()["cards"][0]["assignee_id"], owner)
            self.assertEqual(self.entry(client, member, owner, "submit", 8, "旧结果").status_code, 403)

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
            def summary():
                return client.get("/api/activity/summary", headers=user).raise_for_status().json()

            self.assertEqual(summary(), {"latest": latest["id"], "unread": page["unread"]})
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
            self.assertEqual(summary()["latest"], latest["id"])
            client.put(hidden + "/restore", headers=user).raise_for_status()
            client.delete(path + "?version=2", headers=user).raise_for_status()
            client.post("/api/tasks", headers=user, json=self.task).raise_for_status()
            rows = client.get("/api/activity", headers=user).json()["items"]
            self.assertEqual([r["count"] for r in rows], [1, 4, 1])
            archived = client.get(timeline, headers=user).json()["items"]
            self.assertEqual(archived[0]["action"], "删除了任务")
            self.assertFalse(any(row["linked"] for row in archived))

    def test_activity_pagination_with_long_threads_and_legacy_snapshots(self):
        with self.client() as client, closing(sqlite3.connect(self.db)) as db:
            user = self.auth(client)
            client.post("/api/tasks", headers=user, json=self.task).raise_for_status()
            # 已删除任务的两条旧记录，一条独立快照，再接同一任务的大量更新。
            db.executemany("""INSERT INTO activity_logs
                (id, tenant_key, actor_id, owner_id, task_sequence, action, title, "group",
                 shared_completion, created_at) VALUES (?, 'school', 1, 1, ?, '更新', '联调', '算法组', 0, 1)""",
                [(2, None), (3, None), (4, None)] + [(i, 1) for i in range(5, 605)])
            db.execute("INSERT INTO activity_details (activity_id, archived_as) VALUES (2, 3), (3, 3)")
            db.commit()
            page = client.get("/api/activity?limit=1", headers=user).raise_for_status().json()
            self.assertTrue(page["has_more"])
            latest, = page["items"]
            self.assertEqual((latest["id"], latest["thread_id"], latest["count"]), ("604", "1", 601))
            older = client.get("/api/activity?before=604&limit=2", headers=user).raise_for_status().json()
            self.assertFalse(older["has_more"])
            self.assertEqual([(row["id"], row["count"]) for row in older["items"]], [("4", 1), ("3", 2)])
            for key, expected in ((4, ["4"]), (2, ["3", "2"])):
                history = client.get(f"/api/activity/{key}/history", headers=user).raise_for_status().json()
                self.assertEqual([item["id"] for item in history["items"]], expected)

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
            db.execute("INSERT INTO task_entries (id, task_sequence, author_id, assignee_id, kind, text, "
                       "created_at, filename, content) SELECT ?, task_sequence, author_id, assignee_id, kind, "
                       "'另一条评论', created_at, filename, content FROM task_entries", (uuid4().hex,))
            db.commit()
        with self.client() as client:
            self.assertNotIn("text", client.get(path, headers=user).json()["items"][0])

    def test_remove_activity_thread_checks_count_and_every_permission(self):
        with self.client() as client:
            captain = self.captain(client)
            member = self.auth(client, "ou_456")
            roster = self.sync_directory(client, captain).json()
            target = next(m["id"] for m in roster if m["role"] == "member")
            client.post("/api/tasks", headers=captain, json={**self.task, "assignee_id": target}).raise_for_status()
            owner = client.get("/api/users/me", headers=captain).json()["id"]
            self.entry(client, member, owner, "comment", 1, "已收到").raise_for_status()
            feed = "/api/activity"
            latest, = client.get(feed, headers=captain).json()["items"]
            self.assertEqual(latest["count"], 2)
            path = feed + "/" + latest["id"]
            self.assertEqual(client.delete(path + "/thread?count=1", headers=captain).status_code, 409)
            self.assertFalse(client.get(feed, headers=member).json()["items"][0]["can_delete"])
            self.assertEqual(client.delete(path + "/thread?count=2", headers=member).status_code, 403)
            self.assertEqual(client.get(feed + "/trash", headers=captain).json()["items"], [])
            client.delete(path + "/thread?count=2", headers=captain).raise_for_status()
            self.assertEqual(client.get(feed, headers=captain).json()["items"], [])
            self.assertEqual(client.get(feed, headers=member).json()["items"], [])
            ids = [row["id"] for row in client.get(feed + "/trash", headers=captain).json()["items"]]
            self.assertEqual(len(ids), 2)
            client.post(feed + "/trash/batch", headers=captain, json={"action": "restore", "ids": ids}).raise_for_status()
            self.assertEqual(client.get(feed, headers=captain).json()["items"], [latest])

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
            self.assertEqual(client.get("/api/activity/summary", headers=member).json(),
                             {"latest": first["id"], "unread": 1})
            self.assertEqual(client.get("/api/activity/summary", headers=other).json(),
                             {"latest": None, "unread": 0})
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
            self.assertEqual(client.get("/api/activity/summary", headers=member).json()["unread"], 0)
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
            self.assertTrue(all(e["linked"] for e in events))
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

    def notification_setup(self, client, *, fail_first=False, recipients=("ou_456",)):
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
            self.assertIn(payload["receive_id"], recipients)
            self.assertEqual(payload["msg_type"], "interactive")
            messages.append(payload)
            if fail_first and len(messages) == 1:
                return httpx2.Response(200, json={"code": 99991400})
            return httpx2.Response(200, json={"code": 0, "data": {"message_id": "msg"}})

        def deliver():
            client_type = httpx2.Client

            def upstream(**options):
                return client_type(transport=httpx2.MockTransport(feishu), **options)

            with patch("app.integrations.feishu.httpx2.Client", side_effect=upstream):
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
            files = {"payment": ("pay.jpg", jpeg, "image/jpeg"), "purchase": ("order.jpg", jpeg, "image/jpeg")}
            created = client.post("/api/expenses", headers=captain, data=fields, files=files)
            self.assertEqual(created.status_code, 201)
            path = "/api/expenses/" + fields["id"]
            self.assertEqual(client.get(path + "/payment", headers=captain).content, jpeg)
            self.assertTrue(created.json()["purchase"])
            self.assertEqual(client.get(path + "/purchase", headers=captain).content, jpeg)
            member = self.auth(client, "ou_456")
            self.assertEqual(client.get(path + "/purchase", headers=member).status_code, 404)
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
            self.assertEqual(book.sheetnames, ["报销统计", "报销明细", "打款汇总"])
            self.assertEqual(book.active.max_row, 5)
            self.assertEqual(book.active["B5"].value, "=采购")
            self.assertEqual(book.active["B5"].data_type, "s")
            self.assertEqual(book.active["H5"].value, 123.45)
            self.assertEqual(book["报销明细"]["D2"].data_type, "s")
            self.assertIn(123.45, [c.value for c in book["打款汇总"][2]])
            client.put(role, headers=captain, json={"enabled": False}).raise_for_status()
            self.assertEqual(client.get(path + "/invoice", headers=member).status_code, 404)
            self.assertEqual(len(client.get("/api/inbox", headers=captain).json()["items"]), 2)

    def test_expense_export_selection_requires_finance_and_current_versions(self):
        from io import BytesIO
        from openpyxl import load_workbook

        with self.client() as client:
            captain = self.captain(client)
            self.sync_directory(client, captain).raise_for_status()
            member = self.auth(client, "ou_456")
            selected = self.expense(client, member, title="采购开发板").json()
            self.expense(client, member, title="采购电机").raise_for_status()
            path = "/api/expenses/export"
            versions = {selected["id"]: selected["version"]}
            self.assertEqual(client.post(path, headers=member, json=versions).status_code, 403)
            self.assertEqual(client.post(path, headers=captain, json={}).status_code, 422)
            self.assertEqual(client.post(path, headers=captain, json={**versions, str(uuid4()): 1}).status_code, 409)
            exported = client.post(path, headers=captain, json=versions)
            exported.raise_for_status()
            book = load_workbook(BytesIO(exported.content))
            self.assertEqual(book.active.max_row, 5)
            self.assertEqual(book.active["B5"].value, "采购开发板")
            self.assertEqual(book["报销明细"].max_row, 2)
            self.assertEqual(book["报销明细"]["D2"].value, "采购开发板")
            client.post("/api/expenses/" + selected["id"], headers=captain, json={"action": "approve"}).raise_for_status()
            self.assertEqual(client.post(path, headers=captain, json=versions).status_code, 409)

    def test_expense_price_comparison_and_independent_statistics(self):
        from io import BytesIO
        from openpyxl import load_workbook

        with self.client() as client:
            captain = self.captain(client)
            self.sync_directory(client, captain).raise_for_status()
            member = self.auth(client, "ou_456")
            export = "/api/expenses/export"
            empty = load_workbook(BytesIO(client.get(export, headers=captain).content)).active
            self.assertEqual(empty.max_row, 4)
            self.assertEqual(empty["A2"].value, 0)
            for bad in ("-1", "1.2", "1000000000"):
                self.assertEqual(self.expense(client, member, payment_cents=bad).status_code, 422)
            fields = {"total": "163", "number": "00123456789012345678", "issued_on": "2026-04-10",
                      "seller_name": "=公司", "items": [{"name": "电机"}, {"name": "驱动板"}]}
            claim = self.expense(client, member, payment_cents="15800", purchase_cents="16000",
                                 invoice_edit=json.dumps(fields)).json()
            self.assertEqual(claim["payment_cents"], 15800)
            path = "/api/expenses/" + claim["id"]
            edit = {"group": "算法组", "title": "采购", "cents": 15000, "version": 1, "purchase_cents": 15900}
            changed = client.put(path, headers=captain, data=edit).json()
            self.assertEqual((changed["purchase_cents"], changed["payment_cents"]), (15900, 15800))
            self.expense(client, member, title="旧单").raise_for_status()
            book = load_workbook(BytesIO(client.get(export, headers=captain).content))
            sheet = book.active
            self.assertEqual(sheet.freeze_panes, "C5")
            self.assertEqual([c.value for c in sheet[4][2:8]], ["发票价", "支付价", "购买价", "最低价", "差价", "申请金额"])
            self.assertEqual([c.value for c in sheet[5][2:5]], [None] * 3)
            self.assertEqual([c.value for c in sheet[6][1:5]], ["电机；驱动板", 163, 158, 159])
            self.assertEqual(sheet["K6"].value, fields["number"])
            self.assertEqual(sheet["L6"].data_type, "s")
            self.assertIn("COUNT(C5:E5)=3", sheet["F5"].value)
            self.assertIn("MIN(C6:E6)", sheet["F6"].value)
            self.assertIn("F5:F6", sheet["A2"].value)
            self.assertIn("G5:G6", sheet["G2"].value)
            for row in sheet:
                for cell in row:
                    if cell.data_type == "f":
                        self.assertNotIn("!", cell.value)
            edit.update(version=2, purchase_cents="", payment_cents="0")
            cleared = client.put(path, headers=member, data=edit).json()
            self.assertIsNone(cleared["purchase_cents"])
            self.assertEqual(cleared["payment_cents"], 0)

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
            engine, task, messages, deliver = self.notification_setup(client, recipients=("ou_456", "ou_123"))
            client.post("/api/tasks", json=task).raise_for_status()
            path = "/api/tasks/" + task.pop("id")
            enqueue_due(engine, date.fromisoformat(task["due"]))
            edit = {**task, "done": False}
            client.put(path, json={**edit, "version": 1, "assignee_id": None}).raise_for_status()
            deliver()
            self.assertEqual([m["receive_id"] for m in messages], ["ou_456"])
            self.assertIn("任务安排有变更", messages.pop()["content"])
            client.put(path, json={**edit, "version": 2}).raise_for_status()
            self.assertEqual(client.put(path, json={**edit, "version": 3, "done": True}).status_code, 409)
            member = self.auth(client, "ou_456")
            owner = client.get("/api/users/me").json()["id"]
            self.entry(client, member, owner, "start", 3).raise_for_status()
            self.entry(client, member, owner, "submit", 4, "成果").raise_for_status()
            enqueue_due(engine, date.fromisoformat(task["due"]))
            deliver()
            self.assertEqual([m["receive_id"] for m in messages], ["ou_123"])
            self.assertIn("提交了验收", messages.pop()["content"])
            client.put(path, json={**edit, "version": 5, "assignee_id": None}).raise_for_status()
            client.put(path, json={**edit, "version": 6}).raise_for_status()
            deliver()
            self.assertEqual([m["receive_id"] for m in messages], ["ou_456", "ou_456"])
            self.assertIn("你有一项新任务", messages[0]["content"])
            self.assertIn("任务安排有变更", messages[1]["content"])

    def test_assignment_visibility_status_and_revocation(self):
        with self.client() as client:
            captain = self.captain(client)
            sync = self.sync_directory(client, captain)
            self.assertEqual(sync.status_code, 200)
            target = next(m["id"] for m in sync.json() if m["role"] == "member")
            member = self.auth(client, "ou_456")
            other = self.auth(client, "ou_789")
            personal = client.post("/api/tasks", headers=other, json=self.task)
            self.assertEqual(personal.status_code, 201)
            self.assertEqual(client.get("/api/tasks", headers=captain).json(), [])
            data = {**self.task, "assignee_id": target}
            self.assertEqual(client.post("/api/tasks", headers=other, json=data).status_code, 409)
            self.assertEqual(client.post("/api/tasks", headers=captain,
                                         json={**data, "assignee_id": 9999}).status_code, 404)
            created = client.post("/api/tasks", headers=captain, json=data)
            self.assertEqual(created.json()["assignee_id"], target)
            self.assertEqual(client.get("/api/tasks", headers=other).json(), [personal.json()])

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
            assigned_path = f"/api/tasks/{received['sender_id']}/{received['id']}"
            updated = client.put(assigned_path, headers=member, json={**edit, "title": "负责人更新"})
            self.assertEqual(updated.json()["title"], "负责人更新")
            self.entry(client, member, received["sender_id"], "start", 2).raise_for_status()
            self.assertEqual(client.patch(path + "/status", headers=member, json=status).status_code, 409)
            self.assertFalse(client.get("/api/tasks", headers=captain).json()[0]["done"])
            revoked = client.put(path, headers=captain, json={**edit, "version": 3, "assignee_id": None})
            self.assertEqual(revoked.status_code, 200)
            self.assertEqual(revoked.json()["assignee_id"], received["sender_id"])
            self.assertFalse(client.get(assigned_path, headers=member).json()["can_manage"])
            self.assertEqual(client.get("/api/tasks", headers=member).json(), [])
            self.assertEqual(client.patch(path + "/status", headers=member,
                                          json={**status, "version": 4}).status_code, 404)

    def test_in_memory_database_is_visible_to_request_threads(self):
        self.settings.DATABASE_URL = "sqlite:///:memory:"
        with self.client() as client:
            self.assertEqual(client.get("/api/health").status_code, 200)

    def test_production_rejects_placeholder_secret(self):
        with self.assertRaises(ValueError):
            Settings(_env_file=None, APP_ENV="prod", JWT_SECRET_KEY="change-me-in-production")
    invoice_text = """电子发票（普通发票）
发票号码：24312000000123456789
开票日期：2024年03月15日
购 名称：哈尔滨工业大学
买 统一社会信用代码/纳税人识别号：12230000414002191T
方
信
息
销 名称：哈尔滨市南岗区鑫达五金商店
售 统一社会信用代码/纳税人识别号：92230103MA1B8XYZ1K
方
信
息
项目名称 规格型号 单位 数量 单价 金额 税率/征收率 税额
*五金*螺栓 M6x30 个 50 0.80 40.00 13% 5.20
合 计 ¥40.00 ¥5.20
价税合计（大写） 肆拾伍圆贰角整 （小写）¥45.20
开票人：王芳"""

    legacy_invoice_text = """增值税电子普通发票
发票代码：011002100311
发票号码：12345678
开票日期：2021年03月15日
购买方 名 称：哈尔滨工业大学 纳税人识别号：12230000414002191T
销售方 名称：哈尔滨市南岗区鑫达五金商店 纳税人识别号：92230103MA1B8XYZ1K
货物或应税劳务、服务名称 规格型号 单位 数量 单价 金额 税率 税额
*文具*笔记本 本 10 12.00 120.00 13% 15.60
*文具*中性笔 支 20 3.00 60.00 13% 7.80
合 计 ¥180.00 ¥23.40
价税合计（大写） 贰佰零叁圆肆角整 （小写）¥203.40"""

    def test_invoice_fields_parse_from_pdf_text_layer(self):
        from app.modules.invoices import extract_text, has_fields, parse_invoice_text

        self.assertEqual(parse_invoice_text(self.invoice_text), {
            "number": "24312000000123456789", "issued_on": "2024-03-15",
            "buyer_name": "哈尔滨工业大学", "buyer_tax_id": "12230000414002191T",
            "seller_name": "哈尔滨市南岗区鑫达五金商店", "seller_tax_id": "92230103MA1B8XYZ1K",
            "items": [{"name": "螺栓", "quantity": "50", "unit_price": "0.80", "amount": "40.00"}],
            "amount_cents": 4000, "tax_cents": 520, "total_cents": 4520,
        })
        self.assertEqual(parse_invoice_text(self.legacy_invoice_text), {
            "number": "12345678", "issued_on": "2021-03-15",
            "buyer_name": "哈尔滨工业大学", "buyer_tax_id": "12230000414002191T",
            "seller_name": "哈尔滨市南岗区鑫达五金商店", "seller_tax_id": "92230103MA1B8XYZ1K",
            "items": [
                {"name": "笔记本", "quantity": "10", "unit_price": "12.00", "amount": "120.00"},
                {"name": "中性笔", "quantity": "20", "unit_price": "3.00", "amount": "60.00"},
            ],
            "amount_cents": 18000, "tax_cents": 2340, "total_cents": 20340,
        })
        # 数量列留空时只取单价和金额。
        service = parse_invoice_text("*研发和技术服务*技术服务费  1000.00 1000.00 6% 60.00")
        self.assertEqual(service["items"], [
            {"name": "技术服务费", "quantity": None, "unit_price": "1000.00", "amount": "1000.00"},
        ])
        self.assertFalse(has_fields(parse_invoice_text("")))
        self.assertFalse(has_fields(parse_invoice_text("无法识别的乱码 0000")))
        self.assertEqual(extract_text(self.invoice_pdf()), "")
        with self.assertLogs("pypdf._reader", "WARNING"):
            self.assertEqual(extract_text(b"not a pdf file"), "")

    def test_expense_invoice_fields_parsing_manual_edit_and_export(self):
        from io import BytesIO
        from openpyxl import load_workbook

        with self.client() as client:
            captain = self.captain(client)
            self.sync_directory(client, captain).raise_for_status()
            member = self.auth(client, "ou_456")
            with patch("app.modules.invoices.extract_text", return_value=self.invoice_text):
                parsed = self.expense(client, member)
            self.assertEqual(parsed.status_code, 201)
            fields = parsed.json()["invoice_fields"]
            self.assertEqual(fields["source"], "pdf")
            self.assertEqual(fields["number"], "24312000000123456789")
            self.assertEqual(fields["buyer_name"], "哈尔滨工业大学")
            self.assertEqual(fields["seller_name"], "哈尔滨市南岗区鑫达五金商店")
            self.assertEqual(fields["items"][0]["unit_price"], "0.80")
            self.assertEqual(fields["total_cents"], 4520)

            # 图片型 PDF 读不到文本层，留给财务补填。
            scanned = self.expense(client, member)
            self.assertEqual(scanned.status_code, 201)
            self.assertEqual(scanned.json()["invoice_fields"]["source"], "none")
            self.assertIsNone(scanned.json()["invoice_fields"]["number"])

            # 只有付款截图的单据没有发票信息，申请人可以自己补填。
            image = BytesIO()
            from PIL import Image

            Image.new("RGB", (32, 32), "white").save(image, "JPEG")
            paid_only = client.post("/api/expenses", headers=member, data={
                "id": str(uuid4()), "title": "只有付款截图", "group": "算法组", "cents": "500",
            }, files={"payment": ("pay.jpg", image.getvalue(), "image/jpeg")})
            self.assertEqual(paid_only.status_code, 201)
            self.assertIsNone(paid_only.json()["invoice_fields"])
            no_invoice = {"number": "12345678", "item_name": "螺栓", "unit_price": "0.80"}
            own = client.put("/api/expenses/" + paid_only.json()["id"] + "/invoice",
                             headers=member, json=no_invoice)
            self.assertEqual(own.status_code, 200)
            self.assertEqual(own.json()["invoice_fields"]["source"], "manual")

            target = client.get("/api/users/me", headers=member).json()["id"]
            client.put(f"/api/members/{target}/finance", headers=captain, json={"enabled": True}).raise_for_status()
            self.sync_directory(client, captain).raise_for_status()
            edit = {"number": "12345678", "issued_on": "2024-03-15", "buyer_name": "哈尔滨工业大学",
                    "buyer_tax_id": "12230000414002191T", "seller_name": "鑫达五金商店",
                    "item_name": "螺栓", "unit_price": "0.8", "total": "45.2"}
            path = "/api/expenses/" + scanned.json()["id"] + "/invoice"
            self.assertEqual(client.put(path, headers=member, json={**edit, "unknown": 1}).status_code, 422)
            self.assertEqual(client.put("/api/expenses/" + str(uuid4()) + "/invoice",
                                        headers=member, json=edit).status_code, 404)
            corrected = client.put(path, headers=member, json=edit)
            self.assertEqual(corrected.status_code, 200)
            manual = corrected.json()["invoice_fields"]
            self.assertEqual(manual["source"], "manual")
            self.assertEqual(manual["number"], "12345678")
            self.assertEqual(manual["issued_on"], "2024-03-15")
            self.assertEqual(manual["items"], [
                {"name": "螺栓", "quantity": None, "unit_price": "0.80", "amount": "45.20"},
            ])
            self.assertEqual(manual["total_cents"], 4520)
            # 重传同一单据是幂等重试，不能覆盖财务已填写的发票信息。
            retried = self.expense(client, member, id=scanned.json()["id"])
            self.assertEqual(retried.status_code, 201)
            self.assertEqual(retried.json()["invoice_fields"]["source"], "manual")
            self.assertEqual(retried.json()["invoice_fields"]["number"], "12345678")

            report = client.get("/api/expenses/export", headers=member)
            sheet = load_workbook(BytesIO(report.content))["报销明细"]
            header = [cell.value for cell in sheet[1]]
            self.assertEqual(header[12:19], ["发票号码", "开票日期", "购买方", "销售方", "项目", "单价", "价税合计（元）"])
            rows = {row[3].value: row for row in sheet.iter_rows(min_row=2)}
            exported = rows["=采购"]
            self.assertEqual([cell.value for cell in exported[12:19]], [
                "24312000000123456789", "2024-03-15", "哈尔滨工业大学", "哈尔滨市南岗区鑫达五金商店",
                "螺栓", "0.80", 45.2,
            ])

        with self.client() as client:
            client.headers.update(self.auth(client, "ou_456"))
            restored = client.get("/api/expenses").json()
            self.assertEqual(len(restored), 3)
            self.assertEqual(next(item for item in restored if item["id"] == scanned.json()["id"])
                             ["invoice_fields"]["source"], "manual")

    def test_invoice_partial_edit_preserves_all_lines_and_tax_details(self):
        from io import BytesIO
        from openpyxl import load_workbook

        with self.client() as client:
            captain = self.captain(client)
            self.sync_directory(client, captain).raise_for_status()
            member = self.auth(client, "ou_456")
            with patch("app.modules.invoices.extract_text", return_value=self.legacy_invoice_text):
                claim = self.expense(client, member).json()
            path = "/api/expenses/" + claim["id"] + "/invoice"
            original = client.get(path, headers=member).content
            before = claim["invoice_fields"]
            changed = client.put(path, headers=member, json={"buyer_name": "新抬头"}).json()
            self.assertEqual(changed["invoice_fields"], {**before, "source": "manual", "buyer_name": "新抬头"})
            legacy = client.put(path, headers=captain, json={
                "item_name": "记事本", "unit_price": "12", "total": "203.40",
            }).json()["invoice_fields"]
            lines = before["items"]
            lines[0]["name"] = "记事本"
            self.assertEqual(legacy["items"], lines)
            lines[0]["unit_price"] = None
            lines[1]["name"] = "黑色中性笔"
            edit = {"items": lines, "buyer_tax_id": None, "amount": "181", "tax": "22.40"}
            corrected = client.put(path, headers=member, json=edit).json()["invoice_fields"]
            self.assertEqual(corrected["items"], lines)
            self.assertIsNone(corrected["buyer_tax_id"])
            self.assertEqual(client.get(path, headers=member).content, original)
            sheet = load_workbook(BytesIO(client.get("/api/expenses/export", headers=captain).content))["报销明细"]
            self.assertEqual([cell.value for cell in sheet[2][16:25]], [
                "记事本；黑色中性笔", "；3.00", 203.4, None, before["seller_tax_id"],
                "10；20", "120.00；60.00", 181, 22.4,
            ])

    def test_expense_old_review_cannot_approve_revised_amount(self):
        with self.client() as client:
            captain = self.captain(client)
            self.sync_directory(client, captain).raise_for_status()
            member = self.auth(client, "ou_456")
            claim = self.expense(client, member).json()
            path = "/api/expenses/" + claim["id"]
            client.post(path, headers=captain, json={"action": "reject", "reason": "修改金额"}).raise_for_status()
            with closing(sqlite3.connect(self.db)) as db:
                db.execute("UPDATE expense_notices SET next_attempt=0")
                db.commit()
            revised = client.post(path + "/revise", headers=member, data={
                "title": "采购", "group": "算法组", "cents": "20340", "version": 2,
            }).json()
            stale = client.post(path, headers=captain, json={"action": "approve", "version": 1})
            self.assertEqual(stale.status_code, 409)
            self.assertEqual(claim["version"], 1)
            self.assertEqual(revised["version"], 3)
            self.assertEqual(client.get(path + "/invoice?version=1", headers=captain).status_code, 409)
            self.assertEqual(client.put(path + "/invoice", headers=member,
                                        json={"version": 1, "number": "123"}).status_code, 409)
            with closing(sqlite3.connect(self.db)) as db:
                self.assertIsNone(db.execute("SELECT next_attempt FROM expense_notices").fetchone()[0])
            changed = client.put(path + "/invoice", headers=member, json={"version": 3, "number": "456"}).json()
            self.assertEqual(client.post(path, headers=captain, json={"action": "approve", "version": 3}).status_code, 409)
            client.post(path, headers=captain, json={"action": "approve", "version": changed["version"]}).raise_for_status()

    def test_expense_upgrade_preserves_legacy_evidence_and_version_on_restart(self):
        with self.client() as client:
            captain = self.captain(client)
            self.sync_directory(client, captain).raise_for_status()
            claim = self.expense(client, captain).json()
            path = "/api/expenses/" + claim["id"] + "/invoice"
            original = client.get(path, headers=captain).content
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("ALTER TABLE expenses DROP COLUMN version")
            db.execute("ALTER TABLE expenses DROP COLUMN purchase_cents")
            db.execute("ALTER TABLE expenses DROP COLUMN payment_cents")
            db.execute("ALTER TABLE expenses DROP COLUMN purchase")
            db.execute("DROP TABLE invoice_records")
            db.commit()
        with self.client() as client:
            old = client.get("/api/expenses", headers=captain).json()[0]
            self.assertEqual(old["version"], 1)
            self.assertIsNone(old["purchase_cents"])
            self.assertIsNone(old["payment_cents"])
            self.assertFalse(old["purchase"])
            self.assertTrue(old["invoice"])
            self.assertIsNone(old["invoice_fields"])
            client.put(path, headers=captain, json={"version": 1, "number": "00000001"}).raise_for_status()
        with self.client() as client:
            self.assertEqual(client.get(path + "?version=2", headers=captain).content, original)
            self.assertEqual(client.get("/api/expenses", headers=captain).json()[0]["version"], 2)

    def test_invoice_rows_without_tax_rate_keep_amount_before_tax(self):
        from app.modules.invoices import parse_invoice_text

        lines = parse_invoice_text("""*服务*运费 15.00 0.90
*服务*设计费 100.00 100.00 6.00
*五金*螺栓 M6x30 个 5 10.00 50.00""")["items"]
        self.assertEqual([line["amount"] for line in lines], ["15.00", "100.00", "50.00"])
        self.assertIsNone(lines[0]["unit_price"])
        self.assertEqual(lines[2]["quantity"], "5")

    def test_invoice_empty_buyer_id_and_tax_free_line(self):
        from app.modules.invoices import parse_invoice_text

        fields = parse_invoice_text("""名称：个人 名称：销售公司
统一社会信用代码/纳税人识别号： 统一社会信用代码/纳税人识别号： 91330782MAKFPQ67X3
*五金*螺栓 M6x30 个 2 25.00 50.00 免税 ***
*服务*运费 15.00 免税 ***""")
        self.assertIsNone(fields["buyer_tax_id"])
        self.assertEqual(fields["seller_tax_id"], "91330782MAKFPQ67X3")
        self.assertEqual(fields["items"][0]["amount"], "50.00")
        self.assertEqual(fields["items"][1]["amount"], "15.00")

    def test_invoice_abnormal_amount_does_not_break_submission(self):
        with self.client() as client:
            captain = self.captain(client)
            self.sync_directory(client, captain).raise_for_status()
            text = "*服务*运输费 1 " + "9" * 50 + ".00 6% 1.00\n（小写）¥" + "9" * 50 + ".00"
            with patch("app.modules.invoices.extract_text", return_value=text):
                response = self.expense(client, captain)
            self.assertEqual(response.status_code, 201)
            self.assertIsNone(response.json()["invoice_fields"]["total_cents"])

    def test_preview_and_correct_invoice_before_submission(self):
        with self.client() as client:
            captain = self.captain(client)
            self.sync_directory(client, captain).raise_for_status()
            member = self.auth(client, "ou_456")
            files = {"invoice": ("test.pdf", self.invoice_pdf(), "application/pdf")}
            with patch("app.modules.invoices.extract_text", return_value=self.legacy_invoice_text):
                preview = client.post("/api/expenses/invoice-preview", headers=member, files=files)
                self.assertEqual(preview.status_code, 200)
                self.assertEqual(preview.json()["total_cents"], 20340)
                self.assertEqual(client.get("/api/expenses", headers=captain).json(), [])
                bad = self.expense(client, member, invoice_edit='{"total":"bad"}')
                self.assertEqual(bad.status_code, 422)
                created = self.expense(client, member, invoice_edit='{"buyer_name":"修正抬头"}')
            self.assertEqual(created.status_code, 201)
            fields = created.json()["invoice_fields"]
            self.assertEqual(fields["buyer_name"], "修正抬头")
            self.assertEqual(fields["source"], "manual")
            self.assertEqual(fields["items"], preview.json()["items"])
            self.assertEqual(len(client.get("/api/expenses", headers=captain).json()), 1)

    def test_pending_expense_edit_by_applicant_and_finance(self):
        with self.client() as client:
            captain = self.captain(client)
            self.sync_directory(client, captain).raise_for_status()
            member = self.auth(client, "ou_456")
            claim = self.expense(client, member).json()
            path = "/api/expenses/" + claim["id"]
            data = {"title": "补充用途", "group": "导航组", "cents": "12300", "version": "1"}
            foreign = self.expense(client, captain).json()
            self.assertEqual(client.put("/api/expenses/" + foreign["id"], headers=member, data=data).status_code, 404)
            original = client.get(path + "/invoice", headers=member).content
            edited = client.put(path, headers=member, data={**data, "invoice_edit": '{"number":"10002222"}'})
            self.assertEqual(edited.status_code, 200)
            self.assertEqual(edited.json()["invoice_fields"]["number"], "10002222")
            self.assertEqual(edited.json()["group"], "导航组")
            self.assertEqual(client.get(path + "/invoice", headers=captain).content, original)
            self.assertEqual(client.put(path, headers=captain, data=data).status_code, 409)
            self.assertEqual(client.delete(path + "?version=2", headers=member).status_code, 409)
            with patch("app.modules.invoices.extract_text", return_value=self.invoice_text):
                result = client.put(path, headers=captain, data={**data, "version": 2, "cents": 4520},
                                    files={"invoice": ("new.pdf", original, "application/pdf")})
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.json()["status"], "pending")
            self.assertEqual(result.json()["applicant_id"], claim["applicant_id"])
            self.assertEqual(result.json()["invoice_fields"]["total_cents"], 4520)
            self.assertEqual(result.json()["cents"], 4520)
            self.assertEqual(client.post(path, headers=captain, json={"action": "approve", "version": 2}).status_code, 409)
            client.post(path, headers=captain, json={"action": "approve", "version": 3}).raise_for_status()
            for actor in [member, captain]:
                self.assertEqual(client.put(path, headers=actor, data={**data, "version": 4}).status_code, 409)
            self.assertEqual(client.delete(path + "?version=4", headers=member).status_code, 409)
            self.assertEqual(client.delete(path + "?version=4", headers=captain).status_code, 404)

    def test_rejected_edits_keep_reason_and_only_applicant_can_delete(self):
        with self.client() as client:
            captain = self.captain(client)
            self.sync_directory(client, captain).raise_for_status()
            member = self.auth(client, "ou_456")
            claim = self.expense(client, member).json()
            path = "/api/expenses/" + claim["id"]
            for version in (1, 3):
                client.post(path, headers=captain, json={
                    "action": "reject", "reason": "补充用途", "version": version,
                }).raise_for_status()
                if version == 1:
                    client.post(path + "/revise", headers=member, data={
                        "title": "用途", "group": "算法组", "cents": 1200, "version": 2,
                    }).raise_for_status()
            for version, actor in [(4, captain), (5, member)]:
                edited = client.put(path, headers=actor, data={
                    "title": "测试用途", "group": "导航组", "cents": 1500, "version": version,
                })
                self.assertEqual(edited.status_code, 200)
                self.assertEqual(edited.json()["status"], "rejected")
                self.assertEqual(edited.json()["reason"], "补充用途")
            self.assertEqual(client.delete(path + "?version=6", headers=captain).status_code, 404)
            self.assertEqual(client.delete(path + "?version=5", headers=member).status_code, 409)
            inbox = client.get("/api/inbox", headers=member).json()["items"]
            self.assertEqual(len(inbox), 2)
            client.put("/api/inbox/" + inbox[0]["id"] + "/complete?completed=true", headers=member).raise_for_status()
            self.assertEqual(client.delete(path + "?version=6", headers=member).status_code, 204)
            self.assertEqual(client.get(path + "/invoice", headers=captain).status_code, 404)
            self.assertEqual(client.get("/api/expenses", headers=member).json(), [])
            self.assertEqual(client.get("/api/inbox", headers=member).json()["items"], [])
            with closing(sqlite3.connect(self.db)) as db:
                for table in ("invoice_records", "expense_notices", "activity_logs", "notifications", "inbox_states"):
                    self.assertEqual(db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0)
                self.assertIsNone(db.execute("PRAGMA foreign_key_check").fetchone())

    def test_recognize_legacy_invoice_preserves_original_and_manual_edits(self):
        with self.client() as client:
            captain = self.captain(client)
            self.sync_directory(client, captain).raise_for_status()
            member = self.auth(client, "ou_456")
            claim = self.expense(client, member).json()
            path = "/api/expenses/" + claim["id"]
            with closing(sqlite3.connect(self.db)) as db:
                db.execute("DELETE FROM invoice_records")
                db.commit()
            with patch("app.modules.invoices.extract_text", return_value=self.invoice_text):
                result = client.post(path + "/recognize?version=1", headers=member)
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.json()["invoice_fields"]["total_cents"], 4520)
            self.assertEqual(client.get(path + "/invoice", headers=member).content, self.invoice_pdf())
            client.put(path + "/invoice", headers=member, json={"version": 2, "number": "123"}).raise_for_status()
            self.assertEqual(client.post(path + "/recognize?version=3", headers=captain).status_code, 409)

    def test_rejected_expense_can_be_revised_by_applicant(self):
        from io import BytesIO
        from PIL import Image

        image = BytesIO()
        Image.new("RGB", (32, 32), "white").save(image, "JPEG")
        jpeg = image.getvalue()
        with self.client() as client:
            captain = self.captain(client)
            self.sync_directory(client, captain).raise_for_status()
            member = self.auth(client, "ou_456")
            created = self.expense(client, member)
            key = created.json()["id"]
            original = client.get(f"/api/expenses/{key}/invoice", headers=member).content
            revise = {"title": "补齐发票后的采购", "group": "算法组", "cents": "20000"}
            path = f"/api/expenses/{key}/revise"
            # 重提只用于申请人本人已被驳回的单据。
            self.assertEqual(client.post(path, headers=member, data=revise).status_code, 409)
            client.post(f"/api/expenses/{key}", headers=captain,
                        json={"action": "reject", "reason": "金额与发票不符"}).raise_for_status()
            self.assertEqual(client.post(path, headers=captain, data=revise).status_code, 404)
            self.assertEqual(client.post(f"/api/expenses/{uuid4()}/revise", headers=member,
                                         data=revise).status_code, 404)
            for invalid in ({"title": "  "}, {"title": "a" * 121}, {"group": "陌生组"},
                            {"cents": "0"}, {"cents": "1.5"}):
                with self.subTest(invalid=invalid):
                    self.assertEqual(client.post(path, headers=member,
                                                 data={**revise, **invalid}).status_code, 422)

            self.assertEqual(client.get("/api/inbox", headers=member).json()["items"][0]["action"], "报销已驳回")
            with patch("app.modules.invoices.extract_text", return_value=self.invoice_text):
                revised = client.post(path, headers=member, data={**revise, "title": " 补齐发票后的采购 "},
                                      files={"invoice": ("new.pdf", self.invoice_pdf(), "application/pdf"),
                                             "payment": ("new.jpg", jpeg, "image/jpeg")})
            self.assertEqual(revised.status_code, 200)
            body = revised.json()
            self.assertEqual(body["status"], "pending")
            self.assertEqual(body["title"], "补齐发票后的采购")
            self.assertEqual(body["cents"], 20000)
            self.assertIsNone(body["reason"])
            self.assertIsNone(body["reviewer"])
            self.assertIsNone(body["reviewed_at"])
            self.assertTrue(body["payment"])
            # 重新上传的发票会重新识别，没上传的发票保留原件。
            self.assertTrue(body["invoice"])
            self.assertEqual(body["invoice_fields"]["number"], "24312000000123456789")
            # 驳回记录仍留在收件箱，财务可以重新审核。
            self.assertEqual(client.get("/api/inbox", headers=member).json()["items"][0]["action"], "报销已驳回")
            approved = client.post(f"/api/expenses/{key}", headers=captain, json={"action": "approve"})
            self.assertEqual(approved.status_code, 200)
            self.assertEqual(approved.json()["status"], "approved")

        with self.client() as client:
            client.headers.update(self.auth(client, "ou_456"))
            self.assertEqual(client.get(f"/api/expenses/{key}/invoice").status_code, 200)
            self.assertTrue(original.startswith(b"%PDF"))

    def test_revise_keeps_original_evidence_when_nothing_is_uploaded(self):
        with self.client() as client:
            captain = self.captain(client)
            self.sync_directory(client, captain).raise_for_status()
            member = self.auth(client, "ou_456")
            created = self.expense(client, member)
            key = created.json()["id"]
            original = client.get(f"/api/expenses/{key}/invoice", headers=member).content
            client.post(f"/api/expenses/{key}", headers=captain,
                        json={"action": "reject", "reason": "请补充用途说明"}).raise_for_status()
            revised = client.post(f"/api/expenses/{key}/revise", headers=member,
                                  data={"title": "补充说明后的采购", "group": "算法组", "cents": "12345"})
            self.assertEqual(revised.status_code, 200)
            self.assertEqual(client.get(f"/api/expenses/{key}/invoice", headers=member).content, original)
            self.assertEqual(revised.json()["invoice_fields"]["source"], "none")
            self.assertFalse(revised.json()["payment"])

    def test_applicant_can_only_edit_invoice_before_approval(self):
        with self.client() as client:
            captain = self.captain(client)
            self.sync_directory(client, captain).raise_for_status()
            member = self.auth(client, "ou_456")
            key = self.expense(client, member).json()["id"]
            path = f"/api/expenses/{key}/invoice"
            edit = {"number": "12345678", "issued_on": "2024-03-15", "buyer_name": "哈尔滨工业大学",
                    "seller_name": "鑫达五金商店", "item_name": "螺栓", "unit_price": "0.80", "total": "45.20"}
            # 待审核时可以自己补填，财务也可以修正。
            self.assertEqual(client.put(path, headers=member, json=edit).status_code, 200)
            self.assertEqual(client.put(path, headers=captain, json=edit).status_code, 200)
            client.post(f"/api/expenses/{key}", headers=captain, json={"action": "approve"}).raise_for_status()
            # 审核通过后申请人不能再改，财务仍可修正。
            self.assertEqual(client.put(path, headers=member,
                                        json={**edit, "number": "99999999"}).status_code, 409)
            self.assertEqual(client.put(path, headers=captain,
                                        json={**edit, "number": "88888888"}).status_code, 200)
            client.post(f"/api/expenses/{key}", headers=captain, json={"action": "pay"}).raise_for_status()
            self.assertEqual(client.put(path, headers=member, json=edit).status_code, 409)
            self.assertEqual(client.get("/api/expenses", headers=member).json()[0]
                             ["invoice_fields"]["number"], "88888888")

            # 已驳回的单据在修改重提之前也能先补填发票信息。
            rejected = self.expense(client, member, id=str(uuid4())).json()["id"]
            client.post(f"/api/expenses/{rejected}", headers=captain,
                        json={"action": "reject", "reason": "补充发票信息"}).raise_for_status()
            filled = client.put(f"/api/expenses/{rejected}/invoice", headers=member, json=edit)
            self.assertEqual(filled.status_code, 200)
            self.assertEqual(filled.json()["status"], "rejected")
            self.assertEqual(filled.json()["invoice_fields"]["number"], "12345678")

    detached_invoice_text = """电子发票（普通发票） 发票号码： 26332000008181031351
开票日期： 2026年09月22日
名称： 惠州学院 名称： 义乌市穗野贸易有限公司
统一社会信用代码/纳税人识别号： 12440000456659188Y 统一社会信用代码/纳税人识别号： 91330782MAKFPQ67X3
项目名称 规格型号 单 位 数 量 单 价 金 额 税率/征收率 税 额
*计算机配套产品*鼠标 个 1 33.564356435644 33.56 1% 0.34
合 计 ¥ 33.56 ¥ 0.34
价税合计（大写） 叁拾叁圆玖角整 （小写） ¥ 33.90
开票人： 邹文娟"""

    def test_invoice_fields_parse_detached_label_layout(self):
        from app.modules.invoices import parse_invoice_text

        # 数电票把标签和数值分开绘制，重建行之后标签和数值在同一行。
        self.assertEqual(parse_invoice_text(self.detached_invoice_text), {
            "number": "26332000008181031351", "issued_on": "2026-09-22",
            "buyer_name": "惠州学院", "buyer_tax_id": "12440000456659188Y",
            "seller_name": "义乌市穗野贸易有限公司", "seller_tax_id": "91330782MAKFPQ67X3",
            "items": [{"name": "鼠标", "quantity": "1", "unit_price": "33.56", "amount": "33.56"}],
            "amount_cents": 3356, "tax_cents": 34, "total_cents": 3390,
        })

    def test_page_lines_rebuilds_rows_from_coordinates(self):
        from app.modules.invoices import page_lines

        class Page:
            def extract_text(self, visitor_text=None):
                if visitor_text is None:
                    return "发票号码：\n26332000008181031351"
                chunks = (("26332000008181031351", 481.9, 357.3), ("发票号码：", 438.0, 357.1),
                          ("销", 301.8, 296.2), ("名称：", 317.6, 293.3), ("义乌市穗野贸易有限公司", 340.2, 293.3),
                          ("名称：", 32.7, 293.3), ("惠州学院", 56.7, 293.3))
                for text, x, y in chunks:
                    visitor_text(text, (1, 0, 0, 1, 0, 0), (1, 0, 0, 1, x, y), None, 9)
                return ""

        self.assertEqual(page_lines(Page()), [
            "发票号码： 26332000008181031351",
            "名称： 惠州学院 名称： 义乌市穗野贸易有限公司",
        ])

    def test_invoice_extraction_reuses_plain_text_and_stops_at_limit(self):
        from unittest.mock import Mock
        from app.modules.invoices import MAX_TEXT, extract_text

        with patch("app.modules.invoices.PdfReader") as reader:
            first, second = Mock(), Mock()
            first.extract_text.return_value = "票" * (MAX_TEXT + 1)
            reader.return_value.pages = [first, second]
            self.assertEqual(extract_text(b"test"), "票" * MAX_TEXT)
            first.extract_text.assert_called_once()
            second.extract_text.assert_not_called()

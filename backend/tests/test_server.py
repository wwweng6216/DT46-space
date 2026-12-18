import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs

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

    def sync_directory(self, client, headers, *, fail=False):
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
                data = {"items": [{"open_department_id": "od_2"}], "has_more": False}
            elif path.endswith("/find_by_department"):
                items = [{"open_id": "ou_456"}] if request.url.params["department_id"] == "od_2" else []
                data = {"items": items, "has_more": False}
            else:
                self.assertTrue(path.endswith("/users/batch"))
                if fail:
                    return httpx2.Response(403, json={"code": 99991672})
                names = {"ou_123": "小明", "ou_456": "小林"}
                data = {"items": [{"open_id": uid, "name": names[uid]}
                                  for uid in request.url.params.get_list("user_ids")]}
            return httpx2.Response(200, json={"code": 0, "data": data})

        upstream = httpx2.Client(transport=httpx2.MockTransport(feishu))
        with patch("app.integrations.feishu.httpx2.Client", return_value=upstream):
            return client.post("/api/members/sync", headers=headers)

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
            self.assertEqual(client.patch(path + "/status", headers=member, json=status).status_code, 200)
            self.assertEqual(client.patch(path + "/status", headers=member, json=status).status_code, 409)
            self.assertTrue(client.get("/api/tasks", headers=captain).json()[0]["done"])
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

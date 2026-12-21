import unittest
from uuid import uuid4

import test_server


class UnifiedTests(unittest.TestCase):
    setUp = test_server.ServerTests.setUp
    client = test_server.ServerTests.client
    auth = test_server.ServerTests.auth
    login = test_server.ServerTests.login
    captain = test_server.ServerTests.captain
    sync_directory = test_server.ServerTests.sync_directory

    def test_public_cross_assignment_and_subtask(self):
        with self.client() as client:
            captain = self.captain(client)
            self.sync_directory(client, captain)
            member = self.auth(client, "ou_456")
            other = self.auth(client, "ou_other")
            sid = str(uuid4())
            data = dict(test_server.ServerTests.task, description="联调说明", assignee_id=1,
                        executor_ids=[2], subtasks=[dict(id=sid, title="核对图纸", assignee_id=2, done=False)])
            result = client.post("/api/tasks", headers=member, json=data)
            self.assertEqual(result.status_code, 201, result.text)
            self.assertEqual(client.post("/api/tasks", headers=member, json=data).status_code, 201)
            path = "/api/tasks/2/" + data["id"]
            public = client.get(path, headers=other).json()
            self.assertFalse(public["can_manage"])
            self.assertEqual(public["description"], data["description"])
            for who, scope, count in [(member, "initiated", 1), (captain, "responsible", 1),
                                      (member, "executing", 1), (other, "related", 0), (other, "team", 1)]:
                for endpoint, key in [("page", "items"), ("board", "cards")]:
                    page = client.get(f"/api/tasks/{endpoint}?scope={scope}", headers=who)
                    self.assertEqual(len(page.json()[key]), count, page.text)
            sub = path + "/subtasks/" + sid
            change = dict(version=1, done=True)
            self.assertEqual(client.patch(sub, headers=other, json=change).status_code, 403)
            result = client.patch(sub, headers=member, json=change)
            self.assertEqual(result.status_code, 200, result.text)
            self.assertTrue(result.json()["subtasks"][0]["done"])
            self.assertEqual(client.patch(sub, headers=member, json=change).status_code, 409)
            fields = dict(data, version=2, done=False, assignee_id=2)
            fields.pop("id")
            fields["subtasks"][0]["done"] = True
            edit = client.put(path, headers=captain, json=fields)
            self.assertEqual(edit.status_code, 200, edit.text)
            self.assertEqual(edit.json()["assignee_id"], 2)
            self.assertEqual(client.delete(path+"?version=3", headers=other).status_code, 404)

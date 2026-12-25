"""Safety checks for retirement; fake API only."""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs

import archive_retired_workflows as mod


class FakeApi:
    def __init__(self):
        self.workflows = {wid: {"id": wid, "name": name, "active": False}
                          for wid, name in mod.TARGETS.items()}
        self.workflows.update({wid: {"id": wid, "name": name, "active": True}
                               for wid, name in mod.PROTECTED.items()})
        self.workflows["unrelated"] = {"id": "unrelated", "name": "Unrelated", "active": False}
        self.executions = {str(i): {"id": str(i), "workflowId": wid, "status": "success",
                                    "data": {"runData": {"node": [i]}}}
                           for i, wid in enumerate(mod.TARGETS, 1)}
        self.writes = []

    def call(self, method, path):
        base, _, query = path.partition("?")
        parts = base.strip("/").split("/")
        store = self.workflows if parts[0] == "workflows" else self.executions
        if method == "GET":
            if len(parts) == 2:
                data = store.get(parts[1])
                return (200, copy.deepcopy(data)) if data is not None else (404, None)
            values = list(store.values())
            if parts[0] == "executions":
                wid = parse_qs(query)["workflowId"][0]
                values = [e for e in values if e["workflowId"] == wid]
            return 200, {"data": copy.deepcopy(values), "nextCursor": None}
        self.writes.append(path)
        store.pop(parts[1], None)
        return 204, {}


class RetirementTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "archive"
        self.api = FakeApi()

    def test_archive_before_delete_and_idempotence(self):
        expected = copy.deepcopy(self.api.executions)
        original = self.api.call

        def check(method, path):
            if method == "DELETE":
                files = list(self.root.glob("*/archive.json"))
                self.assertEqual(len(files), 1)
                self.assertEqual(files[0].stat().st_mode & 0o777, 0o600)
                data = json.loads(files[0].read_text())
                actual = {e["id"]: e for w in data["workflows"] for e in w["executions"]}
                self.assertEqual(actual, expected)
            return original(method, path)

        self.api.call = check
        path = mod.cleanup(self.api, self.root)
        self.assertTrue(path.exists())
        self.assertEqual(set(self.api.workflows), set(mod.PROTECTED) | {"unrelated"})
        self.assertEqual(len(self.api.writes), 8)
        self.assertIsNone(mod.cleanup(self.api, self.root))
        self.assertEqual(len(self.api.writes), 8)

    def test_backup_failure_blocks_every_delete(self):
        with patch.object(mod, "private_archive", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                mod.cleanup(self.api, self.root)
        self.assertFalse(self.api.writes)

    def test_missing_detail_blocks_every_delete(self):
        del self.api.executions["4"]["data"]
        with self.assertRaisesRegex(mod.CleanupError, "DATA_INVALID"):
            mod.cleanup(self.api, self.root)
        self.assertFalse(self.api.writes)

    def test_running_execution_blocks_every_delete(self):
        self.api.executions["4"]["status"] = "running"
        with self.assertRaisesRegex(mod.CleanupError, "NOT_TERMINAL"):
            mod.cleanup(self.api, self.root)
        self.assertFalse(self.api.writes)

    def test_active_target_blocks_every_delete(self):
        self.api.workflows[next(iter(mod.TARGETS))]["active"] = True
        with self.assertRaisesRegex(mod.CleanupError, "ACTIVE_MISMATCH"):
            mod.cleanup(self.api, self.root)
        self.assertFalse(self.api.writes)

    def test_wrong_target_name_blocks_every_delete(self):
        self.api.workflows[next(iter(mod.TARGETS))]["name"] = "Unrelated 2"
        with self.assertRaisesRegex(mod.CleanupError, "ACTIVE_MISMATCH"):
            mod.cleanup(self.api, self.root)
        self.assertFalse(self.api.writes)

    def test_protected_inactive_blocks_every_delete(self):
        self.api.workflows[next(iter(mod.PROTECTED))]["active"] = False
        with self.assertRaisesRegex(mod.CleanupError, "PROTECTED"):
            mod.cleanup(self.api, self.root)
        self.assertFalse(self.api.writes)


if __name__ == "__main__":
    unittest.main()

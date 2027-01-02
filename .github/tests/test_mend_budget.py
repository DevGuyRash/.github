"""Exercise the operator CLI including optimistic publication and readback."""
from contextlib import redirect_stdout, redirect_stderr
from datetime import datetime, timezone
import base64
import io
import json
import subprocess
import sys
import unittest
from unittest.mock import patch

from test_dependency_pipeline import ROOT
import mend_budget as budget


class Meter(unittest.TestCase):
    def setUp(self):
        self.current = {}
        self.writes = []
        self.args = ["mend_budget.py", "--meter", "owner/application", "--monthly-minutes", "100",
                     "--policy-repo", "owner/renovate-config"]
        self.rows = [dict(date=datetime.now(timezone.utc).strftime("%Y-%m-01"), product="Actions",
                          unitType="minutes", repositoryName="owner/application", quantity=90)]

    def api(self, command, *, input, **kwargs):
        self.assertEqual(command[:4], ["gh", "api", "--hostname", "github.com"])
        endpoint = command[4]
        if endpoint.startswith("users/owner/settings/billing/usage?"):
            if self.rows is None:
                raise subprocess.CalledProcessError(1, command)
            data = {"usageItems": self.rows}
        elif endpoint == "repos/owner/renovate-config/contents/budget.json":
            if input:
                body = json.loads(input)
                self.assertEqual(body["sha"], "a"*40)
                self.assertEqual(command[5:], ["--method", "PUT", "--input", "-"])
                self.writes.append(body)
                self.current = json.loads(base64.b64decode(body["content"]))
            data = dict(sha="a"*40, type="file", path="budget.json", encoding="base64",
                        content=base64.b64encode((json.dumps(self.current, indent=2)+"\n").encode()).decode())
        else:
            self.assertIn(endpoint, ("repos/owner/application", "repos/owner/renovate-config"))
            data = dict(private=True, full_name=endpoint[6:])
        return subprocess.CompletedProcess(command, 0, stdout=json.dumps(data))

    def invoke(self, *args, expected=0):
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(out), patch.object(sys, "argv", self.args + list(args)), \
                patch.object(subprocess, "run", side_effect=self.api):
            self.assertEqual(budget.main(), expected, out.getvalue())
        self.assertNotIn("owner/", out.getvalue())
        return out.getvalue()

    def test_threshold_preview_publish_no_churn_and_reset(self):
        self.assertIn("Preview (adaptive)", self.invoke())
        self.assertFalse(self.writes)
        self.assertIn("Verified (adaptive)", self.invoke("--publish"))
        self.assertIn("Unchanged (adaptive)", self.invoke("--publish"))
        self.assertEqual(len(self.writes), 1)
        self.assertNotIn("owner/", json.dumps(self.current))
        self.assertEqual(self.current["packageRules"][-1]["additionalBranchPrefix"], "mend/")
        self.rows[0]["quantity"] = 89
        self.rows.extend([dict(self.rows[0], repositoryName="owner/other"), dict(self.rows[0], unitType="GB")])
        self.assertIn("Verified (checked)", self.invoke("--publish"))
        self.assertNotIn("packageRules", self.current)

    def test_short_name_and_custom_threshold(self):
        self.rows[0].update(repositoryName="application", quantity=80)
        self.assertIn("Unchanged (checked)", self.invoke())
        self.assertIn("Preview (adaptive)", self.invoke("--threshold", "80"))
        self.assertFalse(self.writes)

    def test_fail_closed_without_writes(self):
        initial = self.rows[0]
        for rows in ([dict(initial, quantity=-1)], [dict(initial, date="1999-01-01")], None):
            self.rows = rows
            self.invoke("--publish", expected=1)
        self.rows = [initial]
        self.current = {"description": "Unrelated policy"}
        self.invoke("--publish", expected=1)
        self.assertFalse(self.writes)

    def test_utc_boundary(self):
        start = datetime(2028, 2, 20, tzinfo=timezone.utc)
        end = datetime(2028, 3, 1, tzinfo=timezone.utc)
        policy = budget.next_policy({}, True, start)
        self.assertIn(str(int(end.timestamp()*1000)), policy["description"])
        self.assertNotEqual(policy, budget.next_policy(policy, True, end))
        self.assertNotIn("packageRules", budget.next_policy(policy, False, end))

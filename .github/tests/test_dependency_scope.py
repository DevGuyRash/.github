"""Run the action step against a real repository and synthetic GitHub event."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ACTION = Path(__file__).resolve().parents[1] / "actions/dependency-scope"


class OptionalChecks(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.git("init", "-q")
        self.base = self.commit("compose.yaml", "Cargo.lock", "other")
        self.rules = {"compose.yaml": ["images"], "Cargo.*": ["rust"], "*.lock": ["locks"]}

    def git(self, *args):
        return subprocess.check_output(["git", *args], text=True, cwd=self.root).strip()

    def commit(self, *files):
        for name in files:
            with (self.root / name).open("a") as f:
                print("change", file=f)
        self.git("add", "--", *files)
        self.git("-c", "commit.gpgsign=false", "-c", "user.name=Fixture", "-c", "user.email=ci@example.invalid",
                 "commit", "-qm", "fixture")
        return self.git("rev-parse", "HEAD")

    def select(self, head, count=1, **overrides):
        event = self.root / "event"
        output = self.root / "output"
        output.write_text("")
        pr = dict(head=dict(repo=dict(id=8), ref="renovate/mend/test", sha=head),
                  base=dict(repo=dict(id=8), sha=self.base), user={"id":29139614, "type":"Bot"}, changed_files=count)
        event.write_text(json.dumps({"pull_request": {**pr, **overrides}}))
        step = subprocess.check_output(["yq", "-r", ".runs.steps[0].run", ACTION / "action.yml"], text=True)
        subprocess.run(["bash", "-ec", step], cwd=self.root, check=True, env=dict(
            PATH=os.environ["PATH"], GITHUB_EVENT_PATH=str(event), GITHUB_EVENT_NAME="pull_request",
            GITHUB_OUTPUT=str(output), ACTION_DIR=str(ACTION), SUITES=json.dumps(self.rules)))
        return {key:json.loads(value) for key,value in
                (line.split("=",1) for line in output.read_text().splitlines())}

    def test_select_on_merge_and_head(self):
        self.git("switch", "-qc", "candidate")
        head = self.commit("compose.yaml")
        self.assertEqual(self.select(head), {"full":False,"selected":["images"]})
        self.git("switch", "-q", "--detach", self.base)
        self.git("-c", "commit.gpgsign=false", "-c", "user.name=Fixture", "-c", "user.email=ci@example.invalid",
                 "merge", "-q", "--no-ff", "candidate", "-m", "merge")
        self.assertEqual(self.select(head)["selected"], ["images"])

    def test_unknown_or_stale_runs_everything(self):
        head = self.commit("Cargo.lock")
        self.assertEqual(self.select(head)["selected"], ["locks", "rust"])
        self.assertTrue(self.select(head, count=2)["full"])
        self.assertTrue(self.select(head, user={"type":"User","id":1})["full"])
        self.assertTrue(self.select(head, base={"repo":{"id":9}, "sha":self.base})["full"])
        new = self.commit("other")
        self.assertTrue(self.select(head)["full"])
        self.assertTrue(self.select(new,count=2)["full"])

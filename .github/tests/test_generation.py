"""Exercise real Git trees, renderer, branch mutation and the checked merger."""
from contextlib import redirect_stdout
from copy import deepcopy
import base64
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import test_repository_automerge as merge_tests
import generate_dependencies as gen

ROOT = Path(__file__).resolve().parents[2]
POLICY = {"inputs": ["package.json"], "commands": [["render.py"]], "outputs": ["version.json"]}


class API(merge_tests.CallerAPI):
    def __init__(self, base, proposal):
        super().__init__()
        self.actions = self.bot
        self.bot = dict(self.bot, login="renovate[bot]", id=gen.MEND, node_id="MDM6Qm90MjkxMzk2MTQ=")
        self.pr["user"] = self.bot
        for event in self.events:
            event["actor"] = self.bot
        self.pr["base"]["sha"] = self.base = base
        self.pr["head"]["sha"] = self.head = self.proposal = proposal
        self.files = [{"filename": "package.json", "status": "modified"}]
        self.commits[0].update(sha=proposal, parents=[{"sha": base}], author=self.bot, files=deepcopy(self.files))
        self.commits[0]["commit"]["author"].update(
            name="renovate[bot]", email="29139614+renovate[bot]@users.noreply.github.com")
        self.checks["check_runs"][0]["head_sha"] = proposal
        self.checks["check_runs"].append(dict(self.checks["check_runs"][0], name="generate / publish"))
        self.checks["total_count"] = 2
        self.config = deepcopy(POLICY)
        self.writes = []
        self.merged_tree = "8"*40

    def advance(self, sha):
        self.pr["head"]["sha"] = self.head = sha
        self.pr.update(commits=2, changed_files=2)
        self.files.append({"filename": "version.json", "status": "modified"})
        generated = deepcopy(self.commits[0])
        generated.update(sha=sha, parents=[{"sha": self.proposal}], author=self.actions, files=self.files[-1:])
        generated["commit"].update(message=gen.TITLE, tree={"sha": "8"*40})
        generated["commit"]["author"].update(
            name="github-actions[bot]", email="41898282+github-actions[bot]@users.noreply.github.com")
        self.commits.append(generated)
        for check in self.checks["check_runs"]:
            check["head_sha"] = sha

    def api(self, path, method="GET", data=None):
        if path.endswith(f"/contents/{gen.POLICY}?ref={self.base}"):
            if self.config is None:
                raise gen.ApiError(404)
            return {"type": "file", "encoding": "base64",
                    "content": base64.b64encode(json.dumps(self.config).encode()).decode()}
        if path.endswith(f"/git/ref/heads/{self.pr['head']['ref']}"):
            return {"object": {"sha": self.head}}
        for commit in self.commits:
            if path.split("?")[0].endswith("/commits/" + commit["sha"]):
                return commit
        if path == "graphql":
            self.writes.append(data["variables"]["input"])
            return {"data": {"createCommitOnBranch": {"commit": {"oid": self.commit_files(self.writes[-1])}}}}
        if path.endswith("/actions/workflows/validate.yml/dispatches"):
            self.writes.append(data)
            return {}
        result = super().api(path, method, data)
        if path.endswith("/commits/" + self.merge):
            result["commit"] = {"tree": {"sha": self.merged_tree}}
        return result


class GeneratedUpdate(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.repo = self.root / "candidate"
        self.repo.mkdir()
        before = Path.cwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, before)
        config = patch.dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull)
        config.start()
        self.addCleanup(config.stop)
        self.git("init", "-b", "stable")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "test@example.org")
        shutil.copyfile(ROOT / ".github/tests/fixtures/render_version.py", self.repo / "render.py")
        (self.repo / "version.json").write_text('{}\n')
        (self.repo / "unused.json").write_text("{}")
        (self.repo / "package.json").write_text('{"devDependencies":{}}')
        base = self.commit()
        (self.repo / "package.json").write_text('{"devDependencies":{"example":"1.2.3"}}')
        self.api = API(base, self.commit())
        self.env = dict(GITHUB_EVENT_NAME="push", GITHUB_REF="refs/heads/renovate/test",
                        GITHUB_SHA=self.api.head, GITHUB_REPOSITORY=self.api.repository,
                        GITHUB_REPOSITORY_ID="42", GITHUB_OUTPUT=str(self.root / "output"),
                        VALIDATION_WORKFLOW="validate.yml", PREVIEW="false", GH_TOKEN="fixture")
        self.api.commit_files = self.apply

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.repo, text=True, stderr=subprocess.PIPE).strip()

    def commit(self):
        self.git("add", ".")
        self.git("commit", "-m", "fixture")
        return self.git("rev-parse", "HEAD")

    def apply(self, request):
        self.assertEqual(request["expectedHeadOid"], self.api.proposal)
        self.assertEqual(request["branch"], {"repositoryNameWithOwner": "example/project", "branchName": "renovate/test"})
        self.assertEqual(request["fileChanges"]["additions"], [
            {"path": "version.json", "contents": base64.b64encode(b'{"example": "1.2.3"}\n').decode()}])
        for entry in request["fileChanges"]["additions"]:
            (self.repo / entry["path"]).write_bytes(base64.b64decode(entry["contents"]))
        self.api.advance(self.commit())
        return self.api.head

    def invoke(self, operation, expected=0):
        out = Path(self.env["GITHUB_OUTPUT"])
        out.unlink(missing_ok=True)
        with patch.object(gen, "GitHub", return_value=self.api), patch.dict(os.environ, self.env, clear=True), \
                patch.object(sys, "argv", ["generate", operation]), redirect_stdout(io.StringIO()):
            self.assertEqual(gen.main(), expected)
        if not expected:
            return out.read_text().strip().split("=", 1)[1]
        self.assertFalse(out.exists())

    def stage(self):
        self.env["GENERATED"] = self.invoke("render")
        self.assertEqual(self.invoke("publish"), "false")
        self.assertEqual(self.api.writes[1], {"ref": "renovate/test"})
        self.env.update(GITHUB_SHA=self.api.head, GITHUB_EVENT_NAME="workflow_dispatch")

    def merge(self, **overrides):
        env = dict(self.env, GITHUB_SHA=self.api.base, GITHUB_REF="refs/heads/stable",
                   GENERATION_CHECK="generate / publish", REQUIRED_CHECK="verify", DRY_RUN="false",
                   TRUSTED_BOT_ID=str(gen.MEND), GITHUB_EVENT_NAME="workflow_run")
        env.update(overrides)
        event = {"workflow_run": {"event": "workflow_dispatch", "conclusion": "success",
                                  "head_repository": {"id": 42}, "head_sha": self.api.head,
                                  "head_branch": "renovate/test"}}
        output = io.StringIO()
        with patch.dict(os.environ, env, clear=True), redirect_stdout(output):
            result = merge_tests.merger.run(self.api, event)
            self.assertEqual(result, int("merge_postcondition_unknown" in output.getvalue()))
        return output.getvalue()

    def test_publish_rebuild_verify_and_merge(self):
        self.stage()
        self.env["GENERATED"] = self.invoke("render")
        self.assertEqual(self.invoke("publish"), "true")
        self.assertEqual(len(self.api.writes), 2)
        self.assertIn("merge_verified", self.merge())
        self.assertTrue(self.api.assert_expected_merge)

    def test_verified_unchanged_outputs_keep_single_proposal(self):
        self.api.commits[0]["commit"]["tree"] = {"sha": self.api.merged_tree}
        self.assertIn("merge_verified", self.merge())

    def test_unexpected_merged_tree_never_produces_build_target(self):
        self.stage()
        self.api.merged_tree = "9"*40
        self.assertIn("merge_postcondition_unknown", self.merge())
        self.assertNotIn("merged-sha=", Path(self.env["GITHUB_OUTPUT"]).read_text())

    def test_missing_policy_is_local_to_this_candidate_and_old_branch_can_rebase(self):
        self.api.config = None
        self.assertIn("missing_generation_evidence", self.merge())
        self.api.commits[0]["parents"][0]["sha"] = "1"*40
        self.api.behind = True
        self.assertIn("would_request_rebase", self.merge(DRY_RUN="true"))

    def test_terraform_source_lock_and_runtime_version_are_input_only(self):
        config = gen.policy(json.dumps(dict(POLICY, inputs=[
            "iac/*.tf", "iac/*.terraform.lock.hcl", ".python-version"])))
        gen.check_proposal({"files": [{"status": "modified", "filename": path} for path in (
            "iac/main/versions.tf", "iac/.terraform.lock.hcl", "iac/modules/a/.terraform.lock.hcl",
            ".python-version")]}, config)
        for path in [".github/settings.tf", "iac/.git/config.tf", "iac/../other.tf",
                     "iac/evil.terraform.lock.hcl", "iac/.secrets.hcl", "/.python-version"]:
            with self.subTest(path=path), self.assertRaises(ValueError):
                gen.check_input(path, config)
        with self.assertRaises(ValueError):
            gen.policy(json.dumps(dict(POLICY, outputs=["iac/.terraform.lock.hcl"])))

    def test_workflow_permissions_and_example(self):
        def read(path):
            return json.loads(subprocess.check_output(["yq", "-o=json", ".", ROOT / ".github/workflows" / path]))
        workflow = read("generate-dependencies.yml")
        self.assertEqual(workflow["jobs"]["render"]["permissions"], {"contents": "read"})
        self.assertIs(workflow["on"]["workflow_call"]["inputs"]["dry-run"]["default"], True)
        publish = workflow["jobs"]["publish"]
        self.assertEqual(publish["needs"], "render")
        self.assertEqual(publish["permissions"], {"contents": "write", "actions": "write"})
        self.assertEqual(publish["steps"][-1]["env"]["GENERATED"], "${{ needs.render.outputs.generated }}")
        sample = (ROOT / "generation.md").read_text().split("```yaml")[1].split("```")[0]
        jobs = json.loads(subprocess.check_output(["yq", "-o=json", "."], input=sample.encode()))["jobs"]
        self.assertEqual(jobs["validate"]["if"], "needs.generate.outputs.ready == 'true'")
        self.assertTrue(jobs["generate"]["with"]["dry-run"])
        env = read("automerge-repository.yml")["jobs"]["sweep"]["steps"][-1]["env"]
        self.assertEqual(env["GENERATION_CHECK"], "${{ inputs.generation-check }}")
        for name in ("renovate.yml", "automerge.yml"):
            job = next(iter(read(name)["jobs"].values()))
            self.assertIn("vars.RENOVATE_CENTRAL_ENABLED == 'true'", job["if"])

    def test_changed_output_is_rejected_even_when_actions_signed(self):
        self.stage()
        (self.repo / "version.json").write_text("wrong")
        self.api.head = self.env["GITHUB_SHA"] = self.api.commits[-1]["sha"] = self.commit()
        self.invoke("render", 1)

    def test_merge_still_requires_generation_check_approval_and_declared_output(self):
        self.stage()
        self.api.checks["check_runs"].pop()
        self.api.checks["total_count"] = 1
        self.assertIn("required_check_missing", self.merge())
        self.api.pr["labels"].append({"name": "manual-review"})
        self.assertIn("approval_required", self.merge())
        self.api.commits[-1]["files"][0]["filename"] = "other.json"
        self.assertIn("unverified_generation", self.merge())
        self.assertFalse(self.api.pr["merged"])

    def test_merge_rechecks_inputs_even_with_green_checks(self):
        self.api.commits[0]["files"][0]["filename"] = "other.json"
        self.assertIn("unverified_generation", self.merge())
        self.api.commits[0]["files"][0]["filename"] = "package.json"
        self.stage()
        self.api.commits[0]["files"][0]["filename"] = "other.json"
        self.assertIn("unverified_generation", self.merge())
        self.assertFalse(self.api.pr["merged"])

    def test_preview_then_refuse_stale_publish(self):
        self.env["GENERATED"] = self.invoke("render")
        self.env["PREVIEW"] = "true"
        self.assertEqual(self.invoke("publish"), "false")
        self.api.head = "f" * 40
        self.env["PREVIEW"] = "false"
        self.invoke("publish", 1)
        self.assertFalse(self.api.writes)

    def test_reject_unexpected_second_author_and_incomplete_generation_history(self):
        self.stage()
        self.api.commits[1]["author"] = self.api.bot
        self.assertIn("unverified_generation", self.merge())
        self.api.commits[1]["author"] = self.api.actions
        self.api.commits[1]["parents"][0]["sha"] = "a" * 40
        self.assertIn("unverified_generation", self.merge())
        self.assertFalse(self.api.pr["merged"])

    def test_unlisted_file_written_by_real_generator_is_refused(self):
        self.api.config["outputs"] = ["unused.json"]
        self.invoke("render", 1)
        self.assertFalse(self.api.writes)

    def test_reject_script_changes_and_forged_payload(self):
        self.api.commits[0]["files"][0]["filename"] = "render.py"
        self.invoke("render", 1)
        self.api.commits[0]["files"][0]["filename"] = "package.json"
        self.env["GENERATED"] = gen.encode({"unauthorized.json": b"bad"})
        self.invoke("publish", 1)
        self.api.config["outputs"] = ["package.json"]
        self.invoke("render", 1)
        self.assertFalse(self.api.writes)

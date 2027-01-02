"""Match checked majors against opt-in, caller-owned CI evidence."""
from fnmatch import fnmatchcase
import json
import os
import re
import subprocess

from merge_dependencies import ApiError
from workflow_pins import WORKFLOW, read_workflow


class ProposalError(Exception):
    """Fixed rejection code safe for aggregate logs."""


def mapping(raw, *, lists=False):
    if not raw:
        return {}

    def unique(pairs):
        if len(dict(pairs)) != len(pairs):
            raise ValueError("duplicate coverage rule")
        return dict(pairs)

    rules = json.loads(raw, object_pairs_hook=unique)
    if not isinstance(rules, dict) or not rules:
        raise ValueError("expected nonempty coverage policy")
    for key, value in rules.items():
        names = value if lists else [value]
        if not key.strip() or not isinstance(names, list) or not names or not all(
            isinstance(name, str) and name.strip() for name in names
        ):
            raise ValueError("invalid coverage rule")
    return rules


def file_checks(rules, files):
    required = set()
    if rules:
        for file in files:
            for path in {file["filename"], file.get("previous_filename", file["filename"])}:
                names = {name for pattern, checks in rules.items() if fnmatchcase(path, pattern) for name in checks}
                if not names:
                    raise ProposalError("major_path_uncovered")
                required.update(names)
    return required


# Match only the literal version field of an existing SHA-pinned setup action.
VERSION = re.compile(rb"""( +((?:node|python|java|go)-version): (['"]?))([1-9][0-9]*(?:\.[0-9]+){0,2})\3""")
SETUP = re.compile(r"actions/setup-(node|python|java|go)@[0-9a-f]{40}")


def runtime_jobs(api, repo, path, parent, head, tests):
    """Bind every edited line to a distinct setup step followed by a declared test."""
    before = read_workflow(api, repo, path, parent)
    after = read_workflow(api, repo, path, head)
    if not WORKFLOW.fullmatch(path) or not before or len(before) != len(after):
        raise ProposalError("workflow_change")
    edits = {}
    for line, (old, new) in enumerate(zip(before, after), 1):
        if old == new:
            continue
        a, b = VERSION.fullmatch(old), VERSION.fullmatch(new)
        if not a or not b or a[1] != b[1]:
            raise ProposalError("workflow_change")
        start, end = (tuple(map(int, m[4].split(b"."))) for m in (a, b))
        if len(start) != len(end) or start >= end or (len(start) > 1 and not a[3]):
            raise ProposalError("workflow_change")
        edits[line] = b[2].decode()
    if not edits:
        raise ProposalError("workflow_change")

    # Use YAML locations so a version-like line inside a shell block cannot qualify.
    # An alias can apply a single edited line in multiple jobs.
    query = (
        'select([.. | select(anchor != "" or kind == "alias")] | length == 0) | '
        '((.jobs[].steps[]? | select(has("with")) | .with[] | select(key | test("-version$"))) |= line) | .jobs'
    )
    result = subprocess.run(
        ["yq", "--header-preprocess=false", "-o=json", query, "-"],
        input=b"\n".join(before), capture_output=True, timeout=5, env={"PATH": os.environ.get("PATH", os.defpath)},
    )
    if result.returncode or not result.stdout.strip():
        raise ProposalError("workflow_change")
    jobs = json.loads(result.stdout)
    evidence = {}
    for key, job in jobs.items():
        steps = job.get("steps", [])
        for index, step in enumerate(steps):
            action = SETUP.fullmatch(step.get("uses", ""))
            if not action:
                continue
            field = action[1] + "-version"
            line = step.get("with", {}).get(field)
            if edits.get(line) != field:
                continue
            del edits[line]
            name = job.get("name", key)
            test = tests.get(key)
            names = [s.get("name") for s in steps]
            setup = step.get("name")
            if (not test or not setup or name in evidence or "strategy" in job or "continue-on-error" in job
                    or names.count(test) != 1 or names.count(setup) != 1 or names.index(test) <= index
                    or "continue-on-error" in step or "continue-on-error" in steps[names.index(test)]
                    or "run" not in steps[names.index(test)] or any("${{" in s for s in (name, test, setup))
                    or sum(j.get("name", k) == name for k, j in jobs.items()) != 1):
                raise ProposalError("runtime_test_unmapped")
            if (action[1] == "python" and "update-environment" in step["with"]
                    and str(step["with"]["update-environment"]).lower() != "true"):
                raise ProposalError("runtime_test_unmapped")
            if any(s.get("uses", "").lower().startswith(f"actions/setup-{action[1]}@")
                   for s in steps[index + 1:names.index(test)]):
                raise ProposalError("runtime_test_unmapped")
            evidence[name] = (setup, test)
    if edits or not evidence:
        raise ProposalError("workflow_change")
    return evidence


def passed(row):
    return row.get("status") == "completed" and row.get("conclusion") == "success"


def evidence_row(api, path):
    try:
        return api.api(path)
    except ApiError as error:
        if error.status not in (403, 404):
            raise
        raise ProposalError("runtime_evidence_unavailable") from None


def verify_coverage(api, repo, pr, checks, required, runtime, workflow):
    run_id = None
    head = pr["head"]
    for name in sorted(required | runtime.keys()):
        matches = [c for c in checks["check_runs"] if c.get("name") == name and (c.get("app") or {}).get("slug") == "github-actions"]
        if len(matches) != 1:
            raise ProposalError("major_check_missing" if not matches else "major_check_ambiguous")
        if name not in runtime:
            continue
        check = matches[0]
        job = evidence_row(api, f"repos/{repo['full_name']}/actions/jobs/{int(check['id'])}")
        if run_id is None:
            run_id = int(job["run_id"])
            run = evidence_row(api, f"repos/{repo['full_name']}/actions/runs/{run_id}")
            if (run["id"] != run_id or run["path"] != f".github/workflows/{workflow}"
                    or run["event"] != "pull_request" or run["head_repository"]["id"] != repo["id"]
                    or run["head_sha"] != head["sha"] or run["head_branch"] != head["ref"] or not passed(run)
                    or not any(p["number"] == pr["number"] and p["head"]["sha"] == head["sha"]
                               and p["base"]["sha"] == pr["base"]["sha"] for p in run["pull_requests"])):
                raise ProposalError("runtime_run_unverified")
        if (job["id"] != check["id"] or job["run_id"] != run_id or job["name"] != name
                or job["head_sha"] != head["sha"] or job["run_attempt"] != run["run_attempt"] or not passed(job)):
            raise ProposalError("runtime_job_unverified")
        steps = [s for s in job["steps"] if s["name"] in runtime[name]]
        if tuple(s["name"] for s in steps) != runtime[name] or not all(map(passed, steps)):
            raise ProposalError("runtime_test_unverified")

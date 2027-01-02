"""Opt-in caller-only merger. Never check out or execute a proposed revision."""
import json
import os
from collections import Counter
from pathlib import Path
from urllib.parse import quote

from workflow_pins import pins_only
from major_coverage import ProposalError, file_checks, mapping, runtime_jobs, verify_coverage
from generate_dependencies import MEND, check_proposal, generated_commit, generated_identity, remote_policy, signed
from merge_dependencies import ApiError, GitHub, REVIEW_HOLDS, SHA, Sweep

EVIDENCE_ERRORS = (ApiError, KeyError, TypeError, AttributeError, ValueError, OSError)
LABELS = {"renovate", "automerge-candidate"}
MEND_PREFIX = "renovate/mend/"


class Caller:
    def __init__(self, repo, event, check, dry_run, bot):
        self.repo = repo
        self.branch = repo["default_branch"]
        self.dry_run = dry_run
        self.rebase_limit = int(os.environ.get("REBASE_LIMIT", "0"))
        if self.rebase_limit < 0:
            raise ValueError("invalid rebase limit")
        self.rebases = 0
        self.target = None
        self.workflow = os.getenv("WORKFLOW_PIN_CHECK", "")
        self.major_checks = mapping(os.getenv("MAJOR_CHECKS"), lists=True)
        self.runtime_tests = mapping(os.getenv("RUNTIME_TESTS"))
        self.generation = os.environ.get("GENERATION_CHECK", "")
        if self.runtime_tests and (not self.workflow or self.generation or bot["id"] != MEND):
            raise ValueError("runtime tests require the Mend workflow pin check")
        if self.generation and (bot["id"] != MEND or self.generation == check or not self.generation.strip()):
            raise ValueError("generation needs Mend and two distinct checks")
        if (repo["id"] != int(os.environ["GITHUB_REPOSITORY_ID"])
                or repo["full_name"] != os.environ["GITHUB_REPOSITORY"]
                or os.environ["GITHUB_REF"] != f"refs/heads/{self.branch}"
                or not check.strip() or type(dry_run) is not bool
                or not repo.get("allow_squash_merge")):
            raise ValueError("invalid caller")
        kind = os.environ["GITHUB_EVENT_NAME"]
        if kind == "workflow_run":
            run = event["workflow_run"]
            self.target = run["head_sha"]
            events = {"push", "workflow_dispatch"} if self.generation else {"pull_request"}
            if (run["event"] not in events or run["conclusion"] != "success"
                    or run["head_repository"]["id"] != repo["id"]
                    or not run["head_branch"].startswith("renovate/") or not SHA.fullmatch(self.target)):
                raise ValueError("invalid CI event")
        elif kind not in {"workflow_dispatch", "schedule"}:
            raise ValueError("invalid trigger")
        if (bot["type"] != "Bot" or str(bot["id"]) != os.environ["TRUSTED_BOT_ID"]
                or not bot["login"].endswith("[bot]")):
            raise ValueError("invalid automation principal")
        self.bot = bot
        login = bot["login"]
        self.policy = {
            "schema_version": 1, "trusted_renovate_identity": {
                "login": login, "id": bot["node_id"], "is_bot": True,
                "commit_name": login, "commit_email": f"{bot['id']}+{login}@users.noreply.github.com",
                "refresh_committer_name": "GitHub", "refresh_committer_email": "noreply@github.com",
                "web_flow": True,
            },
            "repositories": {repo["full_name"]: {
                "repository_id": repo["id"], "head_repository_id": repo["node_id"],
                "default_branch": self.branch,
                "required_checks": [{"app_slug": "github-actions", "name": check}],
            }},
        }

        if self.generation:
            self.policy["repositories"][repo["full_name"]]["required_checks"].append(
                {"app_slug": "github-actions", "name": self.generation})
            # Only the exact second commit validated by review_proposal is admitted.
            self.policy["trusted_renovate_identity"]["legacy_commit_authors"] = [{
                "name": "github-actions[bot]",
                "email": "41898282+github-actions[bot]@users.noreply.github.com",
            }]

    def is_bot(self, user):
        return all((user or {}).get(field) == self.bot[field] for field in ("id", "login", "type"))

    def matches(self, pr):
        branch = pr["head"]["ref"]
        return (branch.startswith("renovate/") and not branch.startswith(MEND_PREFIX)
                and self.is_bot(pr.get("user"))
                and (pr["head"].get("repo") or {}).get("id") == self.repo["id"]
                and pr["base"]["repo"]["id"] == self.repo["id"]
                and (self.target is None or pr["head"]["sha"] == self.target)
                and LABELS <= {label["name"] for label in pr["labels"]})

    @staticmethod
    def priority(pr):
        return any(label["name"] == "priority-update" for label in pr["labels"])

    def allow_rebase(self, pr):
        if self.priority(pr) or not self.rebase_limit:
            return True
        if self.target or self.rebases >= self.rebase_limit:
            return False
        self.rebases += 1
        return True

    def review_proposal(self, api, pr, commits, files, base):
        # A different workflow also uses the Actions bot. Require bot-applied
        # classification and never release an earlier review hold by label removal.
        if len(commits) != 1 and not (self.generation and len(commits) == 2):
            raise ProposalError("multiple_or_missing_commits")
        commit = commits[0]
        if (commits[-1]["sha"] != pr["head"]["sha"] or not self.is_bot(commit.get("author"))
                or not signed(commit, self.bot["id"])):
            raise ProposalError("unverified_proposal")
        if len(commits) == 2 and not generated_identity(commit, commits[1]):
            raise ProposalError("unverified_generation")
        # Permit stale signed branches to reach the rebuild path even when
        # their old base predates the generation policy.
        if self.generation and commit["parents"][0]["sha"] == base:
            try:
                repository = self.repo["full_name"]
                config = remote_policy(api, repository, base)
                proposal = api.api(f"repos/{repository}/commits/{commit['sha']}")
                if proposal["sha"] != commit["sha"]:
                    raise ValueError("proposal changed")
                check_proposal(proposal, config)
                if len(commits) == 2:
                    generated_commit(api, repository, commits[1], config)
            except ApiError as error:
                if error.status != 404:
                    raise
                raise ProposalError("missing_generation_evidence") from None
            except (ValueError, KeyError, TypeError, AttributeError):
                raise ProposalError("unverified_generation") from None
        events = api.pages(f"repos/{self.repo['full_name']}/issues/{pr['number']}/events")
        bot_labels = {e["label"]["name"] for e in events if e["event"] == "labeled" and self.is_bot(e["actor"])}
        if not LABELS <= bot_labels:
            raise ProposalError("missing_bot_labels")
        major = "checked-major" in bot_labels or any(l["name"] == "checked-major" for l in pr["labels"])
        paths = [path for f in files for path in (f["filename"], f.get("previous_filename", ""))]
        runtime = {}
        workflow_change = any(path.startswith(".github/workflows/") for path in paths)
        if workflow_change:
            if self.generation or self.bot["id"] != MEND or not self.workflow:
                raise ProposalError("workflow_change")
            parent, head = commit["parents"][0]["sha"], pr["head"]["sha"]
            repository = self.repo["full_name"]
            if not pins_only(api, repository, parent, head, files, self.workflow):
                if (not self.runtime_tests or "checked-major" not in bot_labels or len(files) != 1
                        or not any(label["name"] == "checked-major" for label in pr["labels"])
                        or files[0]["filename"] != f".github/workflows/{self.workflow}"
                        or files[0].get("status") != "modified" or "previous_filename" in files[0]):
                    raise ProposalError("workflow_change")
                runtime = runtime_jobs(api, repository, files[0]["filename"], parent, head, self.runtime_tests)
        required = file_checks(self.major_checks, files) if major else set()
        protected = not workflow_change and any(path.startswith(".github/") for path in paths)
        hold = protected or any(
            e["event"] == "labeled" and e["label"]["name"].casefold() in REVIEW_HOLDS for e in events
        )
        return hold, (required, runtime)

    def check_coverage(self, api, pr, checks, coverage):
        verify_coverage(api, self.repo, pr, checks, *coverage, self.workflow)


def run(api, event):
    name = os.environ["GITHUB_REPOSITORY"]
    repo = api.api(f"repos/{name}")
    bot_id = int(os.environ["TRUSTED_BOT_ID"])
    caller = Caller(repo, event, os.environ["REQUIRED_CHECK"], json.loads(os.environ["DRY_RUN"]),
                    api.api(f"user/{bot_id}"))
    sweep = Sweep(api, caller.policy, None, caller=caller)
    prs = api.pages(f"repos/{name}/pulls?state=open&base={quote(caller.branch, safe='')}")
    def order(pr):
        if not caller.rebase_limit:
            return (not caller.priority(pr),)
        # Give ordinary updates a turn before held proposals. A recently
        # refreshed PR moves back in the queue even when its CI keeps failing.
        held = any(label["name"].casefold() in REVIEW_HOLDS for label in pr["labels"])
        return (not caller.priority(pr), held, pr.get("updated_at", ""), pr["number"])

    prs.sort(key=order)
    ignored = 0
    delegated = 0
    for pr in prs:
        try:
            if pr["head"]["ref"].startswith(MEND_PREFIX):
                if caller.target in (None, pr["head"]["sha"]):
                    delegated += 1
                continue
            if pr["draft"] or not caller.matches(pr):
                if pr["head"]["ref"].startswith("renovate/") and caller.target in (None, pr["head"]["sha"]):
                    ignored += 1
                continue
            sweep.process(name, pr["number"], caller.branch)
        except ProposalError as error:
            sweep.record(name, pr["number"], "blocked", str(error))
        except EVIDENCE_ERRORS:
            if not sweep.merged_sha:
                raise
            # A later rebase request must never swallow a verified build target.
            print("::warning::Remaining rebase requests deferred to the next sweep.")
            break
        if sweep.records and sweep.records[-1]["reason"] == "merge_postcondition_unknown":
            break
    counts = Counter(row["reason"] for row in sweep.records)
    if delegated:
        counts["mend_managed"] = delegated
    if ignored:
        counts["ignored_proposal"] = ignored
    print(json.dumps(counts, sort_keys=True))
    if sweep.merged_sha:
        with Path(os.environ["GITHUB_OUTPUT"]).open("a") as out:
            print(f"merged-sha={sweep.merged_sha}", file=out)
    return int(any(row["reason"] == "merge_postcondition_unknown" for row in sweep.records))


def main():
    try:
        return run(GitHub(), json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text()))
    except EVIDENCE_ERRORS:
        print("::error::Unable to verify caller, GitHub permissions or merge evidence.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

"""Render in a read-only job. Only the independent publisher may update the branch."""
import base64
import fnmatch
import gzip
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from urllib.parse import quote
from zlib import error as CompressionError

from merge_dependencies import ApiError, GitHub, SHA

POLICY = ".github/renovate-generation.json"
MEND = 29139614
ACTIONS = 41898282
TITLE = "chore(deps): regenerate dependency metadata"
MAX_BYTES = 512 * 1024
DATA = {".json", ".yaml", ".yml", ".toml", ".lock", ".txt", ".properties"}


def require(condition):
    if not condition:
        raise ValueError("Unverified dependency generation evidence")


def regular_path(name):
    return (isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_./-]*", name)
            and all(part and not part.startswith(".") for part in name.split("/")))


def input_path(name):
    if not isinstance(name, str):
        return False
    parent, _, leaf = name.rpartition("/")
    if leaf in (".terraform.lock.hcl", ".python-version"):
        return not name.startswith("/") and (not parent or regular_path(parent))
    return regular_path(name)


def policy(data):
    config = json.loads(data)
    require(set(config) == {"inputs", "commands", "outputs"})
    for entries in config.values():
        require(isinstance(entries, list) and 1 <= len(entries) <= 64)
    for pattern in config["inputs"]:
        require(isinstance(pattern, str) and input_path(pattern.replace("*", "x")))
    for name in config["outputs"]:
        require(regular_path(name) and Path(name).suffix in DATA)
    require(len(set(config["outputs"])) == len(config["outputs"]))
    for command in config["commands"]:
        require(isinstance(command, list) and command and regular_path(command[0])
                and command[0].endswith(".py")
                and all(isinstance(arg, str) and re.fullmatch(r"[-A-Za-z0-9_./]+", arg) for arg in command[1:]))
    return config


def remote_policy(api, repo, base):
    item = api.api(f"repos/{repo}/contents/{POLICY}?ref={base}")
    require(item["type"] == "file" and item["encoding"] == "base64")
    return policy(base64.b64decode(item["content"].replace("\n", ""), validate=True))


def signed(commit, actor):
    return ((commit.get("author") or {}).get("id") == actor
            and (commit.get("committer") or {}).get("id") == 19864447
            and commit["commit"]["verification"]["verified"] is True
            and len(commit["parents"]) == 1)


def generated_identity(proposal, head):
    return (signed(head, ACTIONS) and head["parents"][0]["sha"] == proposal["sha"]
            and head["commit"]["message"] == TITLE)


def generated_commit(api, repo, head, config):
    detail = api.api(f"repos/{repo}/commits/{head['sha']}?per_page=100")
    files = detail["files"]
    require(detail["sha"] == head["sha"] and 0 < len(files) <= len(config["outputs"]))
    require(all(f["status"] == "modified" and f["filename"] in config["outputs"]
                and "previous_filename" not in f for f in files))


def check_input(name, config):
    require(input_path(name) and name not in config["outputs"]
            and (Path(name).suffix in DATA | {".tf"} or Path(name).name in {"Dockerfile", ".terraform.lock.hcl", ".python-version"})
            and any(fnmatch.fnmatchcase(name, pattern) for pattern in config["inputs"]))


def check_proposal(proposal, config):
    files = proposal["files"]
    require(0 < len(files) < 100)
    for item in files:
        require(item["status"] == "modified" and "previous_filename" not in item)
        check_input(item["filename"], config)


def candidate(api):
    repo, head = os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_SHA"]
    ref = os.environ["GITHUB_REF"]
    require(os.environ["GITHUB_EVENT_NAME"] in ("push", "workflow_dispatch")
            and ref.startswith("refs/heads/renovate/") and SHA.fullmatch(head))
    branch = ref.removeprefix("refs/heads/")
    prefix = f"repos/{repo}"
    repository = api.api(prefix)
    require(repository["id"] == int(os.environ["GITHUB_REPOSITORY_ID"])
            and repository["full_name"] == repo and branch != repository["default_branch"])
    base = api.api(f"{prefix}/commits/{quote(repository['default_branch'], safe='')}")["sha"]
    require(SHA.fullmatch(base) and api.api(f"{prefix}/git/ref/heads/{quote(branch)}")["object"]["sha"] == head)
    config = remote_policy(api, repo, base)
    tip = api.api(f"{prefix}/commits/{head}")
    require(tip["sha"] == head)
    proposal = tip
    if signed(tip, ACTIONS):
        proposal = api.api(f"{prefix}/commits/{tip['parents'][0]['sha']}")
        require(generated_identity(proposal, tip))
        generated_commit(api, repo, tip, config)
    require(signed(proposal, MEND) and proposal["parents"][0]["sha"] == base)
    check_proposal(proposal, config)
    return config, proposal["sha"], branch


def render(root, config, proposal, head):
    """Run only unchanged Python sources. Rebuild from the Mend tree, even on retry."""
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=root, stderr=subprocess.DEVNULL)

    require(git("rev-parse", "HEAD").decode().strip() == head and not git("status", "--porcelain"))
    # The API identifies the signed actor. Git independently checks the actual
    # proposal delta, including modes and paths not visible on a truncated page.
    for change in git("diff-tree", "-r", "--no-commit-id", "--no-renames", "--raw",
                      proposal + "^", proposal).decode().splitlines():
        meta, name = change.split("\t", 1)
        require(meta.startswith(":100644 100644 ") and meta.endswith(" M"))
        check_input(name, config)
    for line in git("ls-tree", "-rz", "HEAD").split(b"\0"):
        require(not line or line.startswith((b"100644 ", b"100755 ")))
    outputs = set(config["outputs"])
    require(not git("status", "--porcelain", "--ignored"))
    git("restore", "--source", proposal, "--", *sorted(outputs))
    for path in outputs:
        require((root / path).is_file())
    with tempfile.TemporaryDirectory() as home:
        for command in config["commands"]:
            subprocess.run([sys.executable, "-IB", *command], cwd=root,
                           env={"PATH": "/usr/bin:/bin", "HOME": home, "LANG": "C.UTF-8"},
                           check=True, timeout=90, stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    changes = {}
    for row in git("status", "--porcelain=v1", "-z", "--untracked-files=all", "--ignored").decode().split("\0"):
        if not row:
            continue
        path = row[3:]
        require(row.startswith(" M ") and path in outputs)
        file = root / path
        require(file.is_file() and not file.is_symlink() and file.resolve() == root / path
                and file.stat().st_size <= MAX_BYTES and not file.stat().st_mode & 0o111)
        changes[path] = file.read_bytes()
    require(not changes or proposal == head)
    return changes


def encode(changes):
    data = json.dumps({key: base64.b64encode(value).decode() for key, value in changes.items()}).encode()
    require(len(data) <= MAX_BYTES)
    payload = base64.b64encode(gzip.compress(data, mtime=0)).decode()
    require(len(payload) <= 120000)
    return payload


def decode(payload):
    require(0 < len(payload) <= 120000)
    with gzip.GzipFile(fileobj=io.BytesIO(base64.b64decode(payload, validate=True))) as source:
        data = source.read(MAX_BYTES + 1)
    require(len(data) <= MAX_BYTES)
    changes = json.loads(data)
    require(isinstance(changes, dict))
    return changes


MUTATION = """mutation($input:CreateCommitOnBranchInput!) {
  createCommitOnBranch(input:$input) { commit { oid } }
}"""


def publish(api, config, proposal, branch):
    changes = decode(os.environ["GENERATED"])
    if not changes:
        return True
    require(proposal == os.environ["GITHUB_SHA"] and changes.keys() <= set(config["outputs"]))
    for data in changes.values():
        base64.b64decode(data, validate=True)
    if os.environ["PREVIEW"] != "false":
        print(f"Would update {len(changes)} generated file(s).")
        return False
    repo = os.environ["GITHUB_REPOSITORY"]
    workflow = os.environ["VALIDATION_WORKFLOW"]
    require(re.fullmatch(r"[A-Za-z0-9_-]+\.ya?ml", workflow))
    args = {"branch": {"repositoryNameWithOwner": repo, "branchName": branch},
            "expectedHeadOid": proposal, "message": {"headline": TITLE},
            "fileChanges": {"additions": [{"path": path, "contents": data} for path, data in changes.items()]}}
    result = api.api("graphql", "POST", {"query": MUTATION, "variables": {"input": args}})
    require(not result.get("errors"))
    new = result["data"]["createCommitOnBranch"]["commit"]["oid"]
    require(SHA.fullmatch(new) and new != proposal)
    require(api.api(f"repos/{repo}/git/ref/heads/{quote(branch)}")["object"]["sha"] == new)
    api.api(f"repos/{repo}/actions/workflows/{workflow}/dispatches", "POST", {"ref": branch})
    print("Generated commit published. Waiting for independent validation on its head.")
    return False


def main():
    try:
        api = GitHub()
        config, proposal, branch = candidate(api)
        if sys.argv[1] == "render":
            changes = render(Path("candidate").resolve(), config, proposal, os.environ["GITHUB_SHA"])
            line = "generated=" + encode(changes)
        else:
            require(sys.argv[1] == "publish")
            line = "ready=" + str(publish(api, config, proposal, branch)).lower()
        with Path(os.environ["GITHUB_OUTPUT"]).open("a") as output:
            print(line, file=output)
    except (ApiError, CompressionError, ValueError, KeyError, TypeError, AttributeError, OSError, EOFError, subprocess.SubprocessError):
        print("::error::Dependency generation could not verify or publish the current revision.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

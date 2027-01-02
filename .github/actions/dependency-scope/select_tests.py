"""Select optional test steps from a checked-out PR. No writes to the repository."""
from fnmatch import fnmatchcase
import json
import os
from pathlib import Path
import re
import subprocess


def unique(pairs):
    if len(pairs) != len(dict(pairs)):
        raise ValueError("duplicate path rule")
    return dict(pairs)


def git(*args):
    return subprocess.check_output(["git", *args], stderr=subprocess.DEVNULL, timeout=20)


def select(rules):
    if os.environ["GITHUB_EVENT_NAME"] != "pull_request":
        return None
    pr = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())["pull_request"]
    if (pr["head"]["repo"]["id"] != pr["base"]["repo"]["id"]
            or not pr["head"]["ref"].startswith(("renovate/", "renovate-mend/"))
            or pr["user"]["type"] != "Bot" or pr["user"]["id"] not in (29139614, 41898282)):
        return None
    base, head = pr["base"]["sha"], pr["head"]["sha"]
    if not all(re.fullmatch("[0-9a-f]{40}", sha) for sha in (base, head)):
        return None
    # Validate the complete tested tree, including changes introduced by the PR merge.
    revision = git("rev-list", "--parents", "-1", "HEAD").decode().split()
    if revision[0] != head and revision[1:] != [base, head]:
        return None
    if git("merge-base", base, head).decode().strip() != base:
        return None
    records = git("diff", "--raw", "-z", "--no-renames", "--no-ext-diff", base, revision[0]).decode().split("\0")
    if len(records) != 2 * pr["changed_files"] + 1 or records[-1]:
        return None
    selected = set()
    for meta, path in zip(records[::2], records[1::2]):
        if not meta.startswith(":100644 100644 ") or not meta.endswith(" M") or path.startswith(".github/"):
            return None
        matches = {s for pat, suites in rules.items() if fnmatchcase(path, pat) for s in suites}
        if not matches:
            return None
        selected.update(matches)
    return selected or None


def main():
    rules = json.loads(os.environ["SUITES"], object_pairs_hook=unique)
    if not isinstance(rules, dict) or not rules or not all(
        pat and isinstance(names, list) and names and all(
            isinstance(n, str) and re.fullmatch(r"[a-z][a-z0-9_-]*", n) for n in names
        ) for pat, names in rules.items()
    ):
        raise ValueError("expected file patterns mapped to nonempty lists of suite names")
    try:
        selected = select(rules)
    except (OSError, KeyError, TypeError, ValueError, IndexError, AttributeError, subprocess.SubprocessError):
        selected = None
    with Path(os.environ["GITHUB_OUTPUT"]).open("a") as output:
        print("full=" + str(selected is None).lower(), file=output)
        print("selected=" + json.dumps(sorted(selected or set().union(*rules.values()))), file=output)


if __name__ == "__main__":
    main()

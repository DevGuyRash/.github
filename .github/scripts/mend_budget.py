"""Publish a time-limited, opt-in Mend development patch rule from outside Actions."""
import argparse
import base64
import calendar
from datetime import datetime, timezone
from decimal import Decimal
import json
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
MARKER = "Managed by mend_budget.py"
REPO = re.compile(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+")


def gh(path, payload=None):
    args = ["gh", "api", "--hostname", "github.com", path]
    if payload is not None:
        args += ["--method", "PUT", "--input", "-"]
    result = subprocess.run(args, input=json.dumps(payload) if payload is not None else "",
                            capture_output=True, check=True, text=True, timeout=45)
    return json.loads(result.stdout, parse_float=Decimal)


def require(ok):
    if not ok:
        raise ValueError("invalid usage or policy evidence")


def usage(report, repos, now):
    """Count raw runner minutes only in explicitly metered private repositories."""
    rows = report["usageItems"]
    require(isinstance(rows, list))
    minutes = Decimal(0)
    matched = 0
    for row in rows:
        if row["product"].casefold() != "actions" or row["unitType"].casefold() != "minutes":
            continue
        require(row["date"][:7] == now.strftime("%Y-%m"))
        if row["repositoryName"].casefold() in repos:
            value = row["quantity"]
            require(type(value) in (int, Decimal) and 0 <= value < Decimal("Infinity"))
            minutes += value
            matched += 1
    return minutes, matched


def preset(start, end):
    # This branch is evaluated by Renovate on each scan, even if the publisher stops.
    result = {"description": MARKER}
    if start is not None:
        policy = json.loads((ROOT / "mend-adaptive.json").read_text())
        result["description"] += f" from {start} until {end}"
        result["stopUpdatingLabel"] = policy["stopUpdatingLabel"]
        result["packageRules"] = policy["packageRules"]
        rule = result["packageRules"][-1]
        # Include releases leaving the shared three-day waiting period during this window.
        base = json.loads((ROOT / "renovate-config.json").read_text())
        age, = {r["minimumReleaseAge"] for r in base["packageRules"]
                if "patch" in r.get("matchUpdateTypes", []) and "minimumReleaseAge" in r}
        days = re.fullmatch(r"([0-9]+) days?", age)
        require(days)
        wait_ms = int(days[1]) * 86400000
        condition, = rule["matchJsonata"]
        rule["matchJsonata"] = [
            f"($millis() >= {start} and $millis() < {end} and $exists(releaseTimestamp) "
            f"and $toMillis(releaseTimestamp) + {wait_ms} >= {start} "
            f"and $toMillis(releaseTimestamp) <= $millis()) "
            f"and ({condition})"
        ]
    return result


def next_policy(current, high, now):
    stamp = int(now.timestamp() * 1000)
    last = calendar.monthrange(now.year, now.month)[1]
    end = int(now.replace(day=last, hour=0, minute=0, second=0, microsecond=0).timestamp() * 1000) + 86400000
    start = stamp
    if current != {} and current != preset(None, None):
        match = re.fullmatch(MARKER + r" from (\d+) until (\d+)", current["description"])
        require(match)
        old_start, old_end = map(int, match.groups())
        require(old_start <= stamp and set(current) == {"description", "stopUpdatingLabel", "packageRules"})
        if old_end == end:
            start = old_start
    return preset(start if high else None, end)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--policy-repo", required=True, help="Owner's private preset repository with budget.json")
    parser.add_argument("--meter", action="append", required=True, help="Private owner/repository, repeatable")
    parser.add_argument("--monthly-minutes", type=int, required=True, help="Your own raw runner minute target")
    parser.add_argument("--threshold", type=int, default=90, help="Percentage of target (default 90)")
    parser.add_argument("--organization", action="store_true", help="Use organization billing")
    parser.add_argument("--publish", action="store_true", help="Write changes to budget.json (default preview)")
    args = parser.parse_args()
    try:
        now = datetime.now(timezone.utc)
        require(0 < args.threshold <= 100 and args.monthly_minutes > 0)
        owner = args.policy_repo.split("/")[0]
        for name in [args.policy_repo, *args.meter]:
            require(REPO.fullmatch(name) and name.split("/")[0] == owner)
            repo = gh(f"repos/{name}")
            require(repo["private"] is True and repo["full_name"] == name)
        path = f"repos/{args.policy_repo}/contents/budget.json"
        item = gh(path)
        require(item["type"] == "file" and item["encoding"] == "base64" and item["path"] == "budget.json")
        current = json.loads(base64.b64decode(item["content"]))
        scope = "orgs" if args.organization else "users"
        report = gh(f"{scope}/{owner}/settings/billing/usage?year={now.year}&month={now.month}")
        # The report is scoped to one verified owner. Accept both repository name formats.
        names = {r.casefold() for r in args.meter}
        total, matched = usage(report, names | {r.split("/")[1] for r in names}, now)
        high = total * 100 >= args.monthly_minutes * args.threshold
        target = next_policy(current, high, now)
        state = "adaptive" if high else "checked"
        if not args.publish:
            print(f"Metered {total} of {args.monthly_minutes} runner minutes across {matched} usage rows")
        if current == target or (not high and current == {}):
            print(f"Unchanged ({state})")
        elif not args.publish:
            print(f"Preview ({state})")
        else:
            require(datetime.now(timezone.utc).month == now.month)
            content = (json.dumps(target, indent=2) + "\n").encode()
            gh(path, {"message": "chore: refresh dependency merge policy", "sha": item["sha"],
                      "content": base64.b64encode(content).decode()})
            require(base64.b64decode(gh(path)["content"]) == content)
            print(f"Verified ({state})")
        return 0
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, AttributeError, ArithmeticError):
        print("Unable to verify billing or policy. Check access and the current preset before retrying.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

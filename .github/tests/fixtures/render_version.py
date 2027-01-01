"""Render the version declared by the sample project without any credentials."""
import json
import os
from pathlib import Path

assert "GH_TOKEN" not in os.environ
assert "GITHUB_OUTPUT" not in os.environ
data = json.loads(Path("package.json").read_text())
Path("version.json").write_text(json.dumps(data["devDependencies"], sort_keys=True) + "\n")

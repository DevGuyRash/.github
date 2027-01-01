# Generate metadata with hosted Renovate

Use this optional workflow when a dependency update must also change tracked metadata. Ordinary repositories only need the [hosted preset](README.md#hosted-renovate-on-mend) and their existing CI. The legacy Actions controller still supports its independently reviewed, hash-checked hooks.

## Declare the contract

Add `.github/renovate-generation.json` on the default branch. For example, a repository that derives a version manifest from package.json can use the following configuration.

```json
{
  "inputs": ["package.json"],
  "commands": [["scripts/render.py"]],
  "outputs": ["version.json"]
}
```

Each command is a Python file followed by literal arguments. The runner uses isolated Python with bytecode writing disabled, PyYAML 6.0.5, a temporary home and a minimal environment. Use deterministic scripts and reviewed imports available in the checkout. Give no secrets to this workflow. The scripts run in a separate job with read-only repository access. The runner has network access and is suitable for trusted project code only.

Declare existing regular files. Input patterns use Python fnmatch with case-sensitive matching, including slashes. Only modifications to JSON, YAML, TOML, lock, text, properties, Dockerfile, Terraform source (`.tf`), `.terraform.lock.hcl` and `.python-version` inputs qualify. Only the last two exact filenames can begin with a dot, and only as inputs. Outputs are exact data file paths. Other hidden components, symlinks, submodules, added files, executable changes, undeclared writes and changes to generator code are excluded. The branch must start with a single GitHub-verified Renovate commit on the current default branch. Keep this lane for repositories with compatible content. A proposal outside the declared inputs needs a manual merge or a reviewed contract change. A tracked symlink or submodule anywhere in the tree disables this lane.

## Validate the exact commit

Save the following caller as `.github/workflows/validate.yml`. Replace both the library reference and the example validator with your reviewed revision and real validation command. Use a dedicated workflow when normal CI also builds other branches. Avoid overlapping or skipped jobs on dependency heads. GitHub can leave pull request jobs awaiting approval after a built-in token modifies a PR. This example uses push for Mend and explicit dispatch for the generated commit.

```yaml
name: Validate dependencies
on:
  push:
    branches: ['renovate/**']
  workflow_dispatch:
permissions: {}
jobs:
  generate:
    uses: DevGuyRash/.github/.github/workflows/generate-dependencies.yml@FULL_COMMIT_SHA
    permissions:
      contents: write
      actions: write
    with:
      validation-workflow: validate.yml
      dry-run: true
  validate:
    needs: generate
    if: needs.generate.outputs.ready == 'true'
    runs-on: ubuntu-24.04
    permissions:
      contents: read
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7
        with:
          persist-credentials: false
      - run: python3 -IB scripts/validate.py
```

Start with the merger disabled. Inspect the preview and verify the expected number of outputs. Set the generator's `dry-run` to false, then request a fresh Mend proposal or use the rebase label to bring the branch onto that new base. The publisher rechecks the bot, current branch tip, default branch and declared paths without checking out PR code. It uses a GitHub-signed compare-and-swap commit and dispatches the same workflow on the branch. The second pass restores the original bot inputs, regenerates the outputs and requires byte equality with the generated head. A proposal needing no generation goes directly to validation. Keep the validation job dependent on the ready flag.

Use the [checked merger](README.md#optional-checked-merges-for-external-repositories) with `trusted-bot-id: '29139614'`, `generation-check: generate / publish` and `required-check: validate`. Use the actual displayed job names. In the caller's workflow_run condition accept successful same-repository `push` and `workflow_dispatch` runs on Renovate branches for this workflow. Keep the scheduled and manual sweep. Verify preview results before enabling merges. Major, migration and explicit review holds still apply to the final revision.

If a race cancels generation, re-run the original validation run on the current branch or ask Mend to rebase with the rebase label. If dispatch fails after publication, dispatch the validation workflow on that branch only if the new head has no checks. Multiple runs with the same check name can prevent a merge. A changed output on this second pass is an error. The publisher never appends a third commit. An unexpected path, oversized payload (512 KiB encoded JSON or 120,000 characters after compression and transport encoding), missing checks, or a different writer prevents automated completion. Fix the contract on the default branch and request a fresh proposal.

# Update timing and CI cost

Start with [hosted Renovate](README.md#hosted-renovate-on-mend). One line in `renovate.json` selects a profile and includes the shared Checked policy. Existing presets keep their previous timing until a caller opts in.

```json
{"extends":["github>DevGuyRash/.github:balanced"]}
```

| Preset | Routine patches and digests | Minor updates | npm and Composer development updates |
| --- | --- | --- | --- |
| `immediate` | Every scan | Every scan | Every scan |
| `balanced` | Daily | Monday and Thursday | Monday |
| `economical` | Monday and Thursday | Monday | Monday |
| `minimal` | Monday | Monday | Monday |

Scheduled windows run from midnight through 05:59 UTC. Set `timezone` to a local IANA zone if needed. These windows gate proposals. Mend controls scan frequency. Existing age checks, PR limits, maintainer holds and base-branch requirements still apply. The daily and weekly rules cover patches, minors, digest updates and digest pins. Lockfile maintenance retains its own schedule. The shared limit of three new PRs per hour can push work into a later window. Majors and replacements keep their own policy. Recognized security fixes bypass the batch window. The preset adds `priority-update` to eligible security PRs so the checked merger can refresh them even when the routine rebase allowance is exhausted.

## Keep selected updates fast

Add a rule in the same file. Use `matchPackageNames` for one image or `matchFileNames` for all images in one stack. Use separate rules for independent exceptions. Put project rules after the preset.

```json
{
  "extends": ["github>DevGuyRash/.github:balanced"],
  "packageRules": [
    {
      "matchDatasources": ["docker"],
      "matchFileNames": ["services/interactive/compose.yaml"],
      "addLabels": ["priority-update"]
    }
  ]
}
```

Renovate checks these dependencies at the next available scan without a batching window, puts them first among ordinary proposals and removes automatic grouping. Immutable digest changes already have no release-age delay. To waive the three-day wait for a specific versioned package, add `minimumReleaseAge: null` to that rule only after accepting the loss of that waiting period. Priority changes neither a mutable release's age gate nor the required tests. Keep intentionally coupled upgrades together with an explicit local group rule. GitHub labels applied by hand can affect the checked sweep order but cannot change the Renovate schedule.

## Batching and rebases

The scheduled profiles group routine Compose and Dockerfile changes within a manifest by update type. They also group ordinary npm, Composer, Cargo, pip requirements, PEP 621 and Poetry patches and minors per manifest. Existing explicit groups take precedence. Shared npm and Composer development patch groups still span workspaces. Different update types, projects with extra review labels, and packages with known breaking changes should stay separate. Renovate normalizes branch names. Give paths that differ only by punctuation or case explicit, distinct group slugs. Keep custom schedules in distinct groups. If dependencies in one file need independent rollbacks, give them separate local groups or set `groupName` and `groupSlug` to `null` for those packages.

By default the checked merger keeps its previous rebase behavior. To limit repeated CI runs, add `rebase-limit: 1` under `with` in the [checked merge caller](README.md#optional-checked-merges-for-external-repositories). Start with `dry-run: true`. Zero means unlimited. Scheduled and manual sweeps consider priority PRs first, then least recently updated routine proposals, then review holds when a limit is set. A limited sweep requests at most that many new routine rebases. `priority-update` bypasses this limit. Pending rebase labels do not consume the allowance. Deferred branches need a later sweep, so keep a scheduled retry. With a limit, CI events can still merge their own current head but leave ordinary refreshes to scheduled or manual sweeps. Prefer daily recovery. The cap controls the checked merger's requests. It cannot limit manual rebases, platform requirements or Mend's own retries.

## Optional Mend delegation

Choose timing and [merge ownership](merge-modes.md) independently. Put timing first in `extends`, followed by `mend-majors`, `mend-adaptive` or `mend-native` as appropriate. For Native or Adaptive, existing delegated PRs can update outside their creation window so Mend can recheck them after CI. Do not combine direct delegation with generation or requirements that only the checked merger enforces.

The following example opts into Adaptive plus extra delegation for specific packages. It allows stable numeric Docker patches or npm and Composer development minors only for exact versions marked by configuration. Never mark a dependency that needs a migration, a coupled group, mandatory post-processing or custom approval. Prefer Checked for infrastructure. Install the current merger with reserved branch support first. Check the final merged configuration and test in a disposable repo before enabling direct merges.

```json
{
  "extends": ["github>DevGuyRash/.github:balanced", "github>DevGuyRash/.github:mend-extra"],
  "packageRules": [
    {
      "matchPackageNames": ["example/tool"],
      "groupName": null,
      "groupSlug": null,
      "addLabels": ["delegate-to-mend"]
    }
  ]
}
```

`mend-extra` keeps the standard Adaptive development patch rules. Extra delegation excludes digests, majors, breaking updates, priority updates and extra review labels. Mend's status decision can accept skipped or neutral checks. Enforce the tests you require in GitHub. A missing check must never be the only protection against a bad upgrade. Mend can trigger downstream builds on push, so measure total usage.

## Select optional test steps

Use the action inside an existing PR job on Linux after a full checkout. Always run mandatory checks. Map file patterns to optional suites and run each affected suite in steps of the same job. Keep all required jobs present. Replace `FULL_COMMIT_SHA` with the reviewed library revision.

```yaml
steps:
  - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7
    with:
      fetch-depth: 0
      persist-credentials: false
  - id: scope
    uses: DevGuyRash/.github/.github/actions/dependency-scope@FULL_COMMIT_SHA
    with:
      suites: '{"services/*/compose.yaml":["images"],"Cargo.*":["rust"]}'
  - run: make verify
  - if: steps.scope.outputs.full != 'false' || contains(fromJSON(steps.scope.outputs.selected), 'images')
    run: make test-images
  - if: steps.scope.outputs.full != 'false' || contains(fromJSON(steps.scope.outputs.selected), 'rust')
    run: make test-rust
```

Paths use case-sensitive Python fnmatch, where wildcards include slashes. Overlapping rules select the union. Missing history, a stale base, unknown paths, unsupported events, non-bot PRs, workflow changes, renames, additions and deletions select the full suite. Invalid configuration fails the step. Test selection is a path optimization, not an approval decision. Include all consumers of shared files in the mapping. To roll back, run all steps, restore your previous preset and recheck existing PRs before switching merge ownership.

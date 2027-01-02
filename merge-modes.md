# Merge modes for hosted Renovate

Install [Mend hosted Renovate](README.md#hosted-renovate-on-mend) once. Use one of these presets in the repository's `renovate.json`. Each preset already extends the shared policy.

| Mode | Preset suffix | Development patches meeting the rule | Other updates |
| --- | --- | --- | --- |
| Checked (default) | `mend-checked` or existing `mend` | Checked workflow | Checked workflow |
| Native | `mend-native` | Mend | Maintainer |
| Adaptive | `mend-adaptive` | Mend | Checked workflow |

Checked and Adaptive need the [checked merge caller](README.md#optional-checked-merges-for-external-repositories) for checked merges. Without it those updates wait for a maintainer. The existing `mend-majors` is Checked with the separate major opt-in. Native needs no merge caller. All three depend on CI. Mend's direct merge operation uses no GitHub runner. [GitHub charges the caller](https://docs.github.com/en/actions/reference/workflows-and-actions/reusing-workflow-configurations#how-reusable-workflows-use-runners) for billable CI, checked sweeps and builds. Adaptive skips the sweep job for hosted patch completion events. Scheduled sweeps still run. A Mend App merge can trigger push workflows that a temporary GitHub token merge usually suppresses. Include subsequent builds and releases when comparing costs.

## When a green PR merges

The proposal schedule controls when Renovate opens routine PRs. The usual three-day release age check for version updates happens before the PR opens. In Checked mode the caller listens for the named CI workflow to [complete successfully](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#workflow_run). The merge job can merge the exact tested head immediately, even outside the proposal window. Runner queues add latency. If another required result is pending, a completion event is missed or the base advances, the [recovery sweep](cadence.md#batching-and-rebases) can revisit it. Each sweep merges at most one PR. Keep a daily fallback when waiting a week would be unacceptable. A stale PR may need a rebase and fresh CI. A hold still needs its required approval.

For a delegated PR, [Renovate evaluates automerge](https://docs.renovatebot.com/key-concepts/automerge/) on a later run. The checked merger skips it. Neither path promises a fixed delay. If a PR stalls, check its branch prefix, the latest head's checks, the merge workflow result and the dependency dashboard before requesting another build.

## Major upgrades and retries

Keep the direct upgrade when CI covers the destination. [Separate multiple majors](https://docs.renovatebot.com/configuration-options/#separatemultiplemajor) can open several alternatives at once, including obsolete intermediate versions. When a migration needs an intermediate step, choose a supported release, constrain just that package with a temporary [allowedVersions](https://docs.renovatebot.com/configuration-options/#allowedversions) rule and remove the constraint after validating the migration. Use a separate rule for update-type filters. Keep the existing approval and coverage checks on each step.

The checked merger retries transient GitHub reads twice at most. A recovery sweep reassesses the latest evidence. It never reruns a failed job on the same head or blindly resends a merge request. A stale branch can still receive a rebase and new CI even if the previous revision failed. Use the rebase limit to bound these requests. For an actual runner interruption, verify the cause, current head and base before rerunning a failed job once. Fix test failures on a new revision. The [comparison in issue 12](https://github.com/DevGuyRash/.github/issues/12) records the tradeoffs.

## Before opting in

Choose Checked if you need generated files, the hard holds `do-not-merge` or `contract-failing`, historical review holds, mandatory exact checks that GitHub cannot enforce, or a verified `merged-sha` build trigger. [Renovate-managed merging](https://docs.renovatebot.com/key-concepts/automerge/) uses Renovate's status decision. The pinned Renovate engine can accept neutral or skipped jobs and cannot tell that an expected job never appeared when other checks passed. Require an always-running test through branch protection where available and ensure it fails on missing coverage. If you cannot enforce the checks you need, stay Checked. Running out of compute cannot make an untested revision safe.

Native and Adaptive enable direct PR merging by Mend as soon as the preset is live. A checked caller's `dry-run` has no effect on Mend. Test in a disposable repository first. Before switching modes, finish existing proposals, reconcile manual holds and stop any previous merger. In Adaptive upgrade the merger to a revision supporting the reserved prefix **before** enabling the preset. Keep existing project rules and avoid overriding branch naming, grouping, automerge, test or label settings for delegated updates.

```json
{"extends": ["github>DevGuyRash/.github:mend-adaptive"]}
```

Only stable, nonzero-major, exact-version development patches in npm or Composer are candidates for Mend. Additional project classifications and known breaking updates stay out. Keep sensitive packages out explicitly with a final package rule setting `automerge: false` and `addLabels: ["manual-review"]`. Direct merging uses PRs, branch freshness, release age and external test results. In Native ensure CI runs on `renovate-mend/**`. In Adaptive use `renovate/**` including `renovate/mend/**`. The latter prefix reserves branches for Mend. Scheduled scans report these branches as `mend_managed`. Do not change the branch template, prefixes or grouping after importing a preset. Hashed or strict names, multi-base configurations and custom dependency groups are excluded from delegation. Using only `automerge: false` may leave a patch on a reserved manual branch. The label `do-not-merge` requests that Renovate stop updates, with exceptions such as an explicit rebase. For a binding hold disable that package's automerge in configuration and use repository protections. Never assume a custom checked label by itself controls Mend.

## Optional budget fallback

This option is for Checked projects whose routine development patches qualify for Native handling. It selects new releases only. A controller outside GitHub Actions reads a [monthly usage report](https://docs.github.com/en/rest/billing/usage#get-billing-usage-report-for-a-user) and publishes a time-limited preset to a private GitHub repository you control. It never transfers a checked PR or writes a merge. Keep the existing checked caller and its schedule. Projects already using Adaptive delegate these updates all month and need no controller.

1. In a private policy repository with restricted write access, commit `budget.json` containing `{}`. Use a dedicated repository with no build triggers. Give the owner-side GitHub CLI session access to its contents and billing reports, and give Mend read access to the preset. Use the [organization report](https://docs.github.com/en/rest/billing/usage#get-billing-usage-report-for-an-organization) with `--organization` for an organization. Never grant billing access to consumer workflows.
2. Add the budget preset after the shared preset in each participating repository. Replace `OWNER` with the account name. Only enroll projects that accept Mend's merge semantics for these updates.

```json
{"extends": ["github>DevGuyRash/.github:mend-checked", "github>OWNER/renovate-config:budget"]}
```

3. Run the controller from a trusted checkout of this library on an independent machine with Python 3 and authenticated `gh`. Repeat `--meter` for each private repository whose usage should contribute. Preview first.

```sh
python3 .github/scripts/mend_budget.py --policy-repo OWNER/renovate-config --meter OWNER/project --monthly-minutes 2000 --threshold 90
```

4. Add `--publish` to write and verify the policy only when it changes. Run that command periodically with your own scheduler, including after month boundaries. The controller does not install a scheduler. Use one publisher per policy repository. A caller repository's temporary token cannot read personal billing reports.

The target counts raw Actions runner minutes across the selected private repositories. It is a user-defined trigger. [GitHub's actual allowance](https://docs.github.com/en/billing/concepts/product-billing/github-actions) can use different runner prices, other products and other repositories. Reports can lag, and paid overages may still be available. Choose a threshold with headroom. Workflows blocked by billing cannot run this controller. Required CI that cannot run must wait.

At or above the threshold, the published rule considers only releases timestamped from activation through the end of the current UTC month. Releases from the preceding waiting period can also qualify as they clear the shared three-day release age gate. Older updates remain Checked. The rule expires at the next UTC month even if the controller stops. Renovate evaluates it on its next scan. Returning below threshold removes the rule. A changed branch prefix may make Renovate replace stale branches and request fresh CI. Recheck open PRs after a change because replacement PRs can lose old labels. A missing report or failed write leaves the last published policy in effect until expiry. Check access, inspect `budget.json` and rerun the preview. If the preset becomes inaccessible, remove its reference from enrolled consumers to restore scanning. To turn it off, stop the publisher, restore `{}` and verify the next Mend scan. Keep the checked workflow's reserved-branch guard while older PRs drain.

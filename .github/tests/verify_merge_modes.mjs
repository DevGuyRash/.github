// Use the pinned Renovate engine, replacing only remote GitHub and Git operations.
import assert from "node:assert/strict";
import { readFileSync, realpathSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { pathToFileURL } from "node:url";

const dist = dirname(realpathSync(process.argv[2]));
const load = path => import(pathToFileURL(resolve(dist, path)));
const { getConfig } = await load("config/defaults.js");
const { mergeChildConfig } = await load("config/utils.js");
const { setPlatformApi } = await load("modules/platform/index.js");
const { default: platforms } = await load("modules/platform/api.js");
const { platformScmImpls } = await load("modules/platform/scm.js");
const { flattenUpdates } = await load("workers/repository/updates/flatten.js");
const { prepareLabels } = await load("workers/repository/update/pr/labels.js");
const { checkAutoMerge } = await load("workers/repository/update/pr/automerge.js");
let status = "green";
let merges = 0;
platforms.set("fixture", {
  labelCharLimit: () => 50,
  getBranchStatus: async (branch, internal) => {
    assert.equal(internal, false);
    return status;
  },
  mergePr: async () => { merges++; return true; },
});
platformScmImpls.set("fixture", class {
  async isBranchModified() { return false; }
  async isBranchConflicted() { return false; }
  async deleteBranch() {}
});
setPlatformApi("fixture");

function preset(name) {
  const {extends: parents = [], ...config} = JSON.parse(readFileSync(new URL("../../" + name + ".json", import.meta.url)));
  let result = {};
  for (const parent of parents) {
    if (parent.startsWith("./")) result = mergeChildConfig(result, preset(parent.slice(2)));
  }
  return mergeChildConfig(result, config);
}

async function update(mode, overrides = {}, extra = []) {
  const config = mergeChildConfig(getConfig(), preset(mode));
  config.semanticCommits = "disabled";
  config.labels = ["renovate"];
  config.packageRules.push(...extra);
  const { manager = "npm", depType = "devDependencies", ...change } = overrides;
  const composer = manager === "composer";
  const [result] = await flattenUpdates(config, {
    [manager]: [{
      packageFile: composer ? "composer.json" : "package.json",
      deps: [{
        depName: "example", currentValue: "4.1.4", depType, versioning: "semver",
        datasource: composer ? "packagist" : "npm",
        updates: [{ updateType: "patch", newValue: "4.1.5", newVersion: "4.1.5", ...change }],
      }],
    }],
  });
  return result;
}

for (const mode of ["mend", "mend-checked", "mend-majors", "mend-adaptive", "mend-native"]) {
  const hosted = ["mend-adaptive", "mend-native"].includes(mode);
  for (const dep of [{}, { manager: "composer", depType: "require-dev" }]) {
    const result = await update(mode, dep);
    assert.equal(result.automerge, hosted, mode + " " + result.branchName);
    assert.ok(prepareLabels(result).includes("renovate"));
    if (hosted) {
      assert.match(result.branchName, /^renovate(?:-mend)?\/mend\//);
      assert.ok(result.branchName.endsWith("-development-patches"), result.branchName);
      assert.equal(result.ignoreTests, false);
      assert.equal(result.platformAutomerge, false);
      assert.equal(result.automergeType, "pr");
      for (status of ["yellow", "red", "green"]) {
        const prev = merges;
        const decision = await checkAutoMerge({number: 1}, result);
        assert.equal(decision.automerged, status === "green");
        assert.equal(merges, prev + Number(status === "green"));
      }
    }
  }
  for (const change of [{depType:"dependencies"}, {updateType:"major"}, {updateType:"minor"},
    {updateType:"replacement"}, {isBreaking:true}, {isVulnerabilityAlert:true}, {newValue:"4.1.5-beta.1"}]) {
    assert.equal((await update(mode, change)).automerge, false, JSON.stringify(change));
  }
  for (const unsupported of [{branchNameStrict: true}, {hashedBranchLength: 32},
    {hasBaseBranches: true, branchPrefix: "renovate/main-"}, {branchName:"custom"},
    {additionalBranchPrefix:"web-"}, {groupName:"Prisma"}]) {
    assert.equal((await update(mode, unsupported)).automerge, false, JSON.stringify(unsupported));
  }
  const held = await update(mode, {}, [{matchDepNames:["example"], addLabels:["manual-review"]}]);
  assert.equal(held.automerge, false, "review hold on " + mode);
  assert.ok(!held.branchName.includes("/mend/"), "review hold on " + held.branchName);
  assert.ok(prepareLabels(held).includes("manual-review"));
}

const releaseTimestamp = new Date(Date.now() - 5 * 86400000).toISOString();
for (const [i, path] of process.argv.slice(3).entries()) {
  const {packageRules} = JSON.parse(readFileSync(path));
  for (const [change, eligible] of [[{releaseTimestamp}, i === 0 || i === 4], [{}, false],
    [{releaseTimestamp, updateType:"major"}, false], [{releaseTimestamp, depType:"dependencies"}, false]]) {
    const result = await update("mend-checked", change, packageRules);
    assert.equal(result.automerge, eligible);
    assert.equal(result.branchName.startsWith("renovate/mend/"), eligible);
  }
}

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
  const config = [mode].flat().reduce((c, name) => mergeChildConfig(c, preset(name)), getConfig());
  config.semanticCommits = "disabled";
  config.labels = ["renovate"];
  config.packageRules.push(...extra);
  const { manager = "npm", depType = "devDependencies", ...change } = overrides;
  const composer = manager === "composer";
  const docker = manager.startsWith("docker");
  const {packageFile = docker ? "stack/compose.yaml" : composer ? "composer.json" : "package.json",
         depName = "example", currentValue = "4.1.4"} = change;
  const [result] = await flattenUpdates(config, {
    [manager]: [{
      packageFile,
      deps: [{
        depName, packageName: depName, currentValue, depType, versioning: "semver",
        datasource: docker ? "docker" : composer ? "packagist" : "npm",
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

const { isScheduledNow } = await load("workers/repository/update/branch/schedule.js");
const actualNow = Date.now;
const image = {manager: "docker-compose", depType: "service"};
const fast = [{matchFileNames:["stack/**"], addLabels:["priority-update"]}];
const week = ["immediate","balanced","economical","minimal"];
for (const [index, mode] of week.entries()) {
  const first = await update(mode, image);
  const other = await update(mode, {...image, depName:"other"});
  assert.equal(first.branchName === other.branchName, index > 0, mode);
  const digest = await update(mode, {...image, updateType:"digest", currentValue:"latest", newValue:"latest"});
  const minor = await update(mode, {...image, updateType:"minor"});
  const dev = await update(mode);
  for (const candidate of [minor, digest, await update(mode, {...image,packageFile:"other/compose.yaml"}),
    await update(mode, {...image,updateType:"major",newMajor:5})]) {
    if (index) assert.notEqual(first.branchName, candidate.branchName);
  }
  const priority = await update(mode, image, fast);
  assert.equal(priority.groupName, null);
  assert.equal(priority.prPriority, 100);
  assert.equal(priority.updateNotScheduled, true);
  assert.equal(priority.minimumReleaseAge, "3 days");
  assert.equal((await update(mode, {...image,updateType:"digest"}, fast)).minimumReleaseAge, null);
  const urgent = await update(mode, {...image, isVulnerabilityAlert:true});
  assert.ok(prepareLabels(urgent).includes("priority-update"));
  assert.ok(!prepareLabels(first).includes("priority-update"));
  const held = await update(mode, image, [{matchDepNames:["example"],addLabels:["manual-review"]}]);
  assert.ok(prepareLabels(held).includes("manual-review"));
  if (index) assert.notEqual(first.branchName, held.branchName);
  const custom = await update(mode, image, [{matchDepNames:["example"],groupName:"paired-release"}]);
  assert.equal(custom.groupName, "paired-release");
  const days = [];
  for (let day = 0; day < 7; day++) {
    Date.now = () => Date.UTC(2027,0,4+day,2);
    for (const config of [priority, urgent]) assert.ok(isScheduledNow(config,"schedule"));
    for (const [i,config] of [first,digest,minor,dev].entries()) {
      if (isScheduledNow(config,"schedule")) days[i]=(days[i]||0)+1;
    }
    Date.now = () => Date.UTC(2027,0,4+day,17);
    assert.equal(isScheduledNow(first,"schedule"), !index, mode + JSON.stringify(first.schedule));
    assert.ok(isScheduledNow(priority,"schedule"));
  }
  assert.deepEqual(days, [[7,7,7,7],[7,7,2,1],[2,2,1,1],[1,1,1,1]][index], mode);
}
Date.now = actualNow;
const adaptive = await update(["minimal", "mend-adaptive"]);
assert.ok(adaptive.automerge && adaptive.updateNotScheduled);
assert.deepEqual(adaptive.schedule, ["* 0-5 * * 1"]);
const allow = [{matchPackageNames:["example"], addLabels:["delegate-to-mend"], groupName:null,groupSlug:null}];
for (const mode of ["mend-extra", ["balanced","mend-extra"]]) {
  for (const dep of [image, {updateType:"minor"}]) {
    const approved = await update(mode, dep, allow);
    assert.equal(approved.automerge, true, JSON.stringify([mode,dep,approved.addLabels,approved.groupName,approved.groupSlug,approved.branchName]));
    assert.ok(approved.branchName.startsWith("renovate/mend/"));
    for (const labels of [["manual-review"],["priority-update"],["database"]]) {
      assert.equal((await update(mode,dep,[...allow,{matchDepNames:["example"],addLabels:labels}])).automerge,false);
    }
  }
  assert.equal((await update(mode,image)).automerge,false);
  for (const delta of [{updateType:"digest"}, {updateType:"major"}, {currentValue:"0.1.0"}, {isVulnerabilityAlert:true}]) {
    assert.equal((await update(mode,{...image,...delta},allow)).automerge,false);
  }
}

// Exercise complete branch assembly including the built-in grouping rules.
const { resolveConfigPresets } = await load("config/presets/index.js");
const { branchifyUpgrades } = await load("workers/repository/updates/branchify.js");
const { config: builtins } = await resolveConfigPresets({
  extends: JSON.parse(readFileSync(new URL("../../renovate-config.json", import.meta.url))).extends,
});
async function assemble(modes, manager, files, rules = []) {
  const config = modes.reduce((base, mode) => mergeChildConfig(base, preset(mode)),
    mergeChildConfig(getConfig(), builtins));
  config.semanticCommits = "disabled";
  config.errors = [];
  config.warnings = [];
  config.packageRules.push(...rules);
  const {branches} = await branchifyUpgrades(config, {[manager]: files});
  return branches;
}
function dependency(name, depType, updateType, datasource) {
  return {
    depName:name, packageName:name, depType, datasource, versioning:"semver", currentValue:"1.0.0",
    updates:[{updateType, newValue:"1.1.0",newVersion:"1.1.0",newMajor:1}],
  };
}
for (const type of ["patch","minor","digest","pinDigest"]) {
  const stacks = ["one/app/compose.yaml","oneapp/compose.yaml"].map(packageFile => ({
    packageFile, deps: ["image1","image2"].map(n => dependency(n, "service",type,"docker")),
  }));
  const batches = await assemble(["balanced"], "docker-compose", stacks);
  assert.equal(batches.length, 2, JSON.stringify(batches.map(b=>b.branchName)));
  for (const batch of batches) {
    assert.equal(batch.upgrades.length, 2);
    assert.equal(new Set(batch.upgrades.map(u=>u.packageFile)).size, 1);
  }
}
for (const [app, dev] of [["a","z"],["z","a"]]) {
  const groups = await assemble(["balanced"], "npm", [{packageFile:"package.json",deps:[
    dependency(app,"dependencies","minor","npm"),dependency(dev,"devDependencies","minor","npm")]}]);
  assert.equal(groups.length,2);
  for (const g of groups) assert.deepEqual(g.schedule,[g.depName === app ? "* 0-5 * * 1,4" : "* 0-5 * * 1"]);
}
for (const mode of ["mend-adaptive","mend-majors"]) {
  const groups = await assemble(["balanced",mode], "github-actions", [{packageFile:".github/workflows/ci.yml",
    deps:["a/pkg","z/pkg"].map(n => dependency(n,"action","patch","github-tags"))}],
    [{matchPackageNames:["z/pkg"],addLabels:["priority-update"]}]);
  assert.equal(groups.length,2);
  assert.equal(groups.find(g=>g.depName==="z/pkg").prPriority,100);
}

const guarded = await assemble(["balanced"],"npm",[{packageFile:"package.json",
  deps:["normal","held"].map(n=>dependency(n,"dependencies","patch","npm"))}],
  [{matchPackageNames:["held"],dependencyDashboardApproval:true}]);
assert.equal(guarded.length,2);
assert.equal(guarded.find(g=>g.depName==="normal").dependencyDashboardApproval,false);

// Apply Renovate's actual alert rules after local holds, as the GitHub platform does.
const { detectVulnerabilityAlerts } = await load("workers/repository/init/vulnerability.js");
platforms.get("fixture").getVulnerabilityAlerts = async () => [{
  security_vulnerability: {
    package: {ecosystem:"npm",name:"example"}, first_patched_version:{identifier:"4.1.5"}, severity:"high",
  },
  security_advisory: {identifiers:[],summary:"Test alert",severity:"high",references:[],ghsa_id:"test"},
}];
for (const profile of ["mend-majors","mend-adaptive"]) {
  const modes = ["balanced", profile];
  const config = modes.reduce((base, name) => mergeChildConfig(base, preset(name)), getConfig());
  const alerts = await detectVulnerabilityAlerts({...config, packageRules:[]});
  assert.equal(alerts.packageRules.length,1);
  const security = await update(modes, {currentVersion:"4.1.4"}, [
    {matchPackageNames:["example"],addLabels:["manual-review"]}, ...alerts.packageRules,
  ]);
  const labels = prepareLabels(security);
  for (const label of ["automerge-candidate","manual-review","priority-update"]) assert.ok(labels.includes(label), label);
  assert.equal(security.automerge,false);
  assert.equal(security.groupName,null);
  assert.ok(isScheduledNow(security,"schedule"));
}

// Cargo can attach a workspace's replacement crate index to every dependency.
const { applyPackageRules } = await load("util/package-rules/index.js");
const registryUrls = ["sparse+https://index.crates.io:443/"];
for (const [manager, datasource] of [["cargo","git-refs"], ["cargo","crate"], ["custom.regex","git-refs"]]) {
  const dep = await applyPackageRules({
    manager, datasource, registryUrls, depName:"example", packageRules:preset("balanced").packageRules,
  });
  assert.deepEqual(dep.registryUrls, manager === "cargo" && datasource === "git-refs" ? [] : registryUrls);
}

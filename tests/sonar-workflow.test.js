const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const test = require("node:test");

const workflow = readFileSync(
  join(__dirname, "..", ".github", "workflows", "sonar.yml"),
  "utf8",
);
const dependabotWorkflow = readFileSync(
  join(__dirname, "..", ".github", "workflows", "dependabot-auto-merge.yml"),
  "utf8",
);
const dependabotConfig = readFileSync(
  join(__dirname, "..", ".github", "dependabot.yml"),
  "utf8",
);

/**
 * @param {string} contents
 * @param {string} name
 * @returns {string}
 */
function workflowStepFrom(contents, name) {
  const marker = `      - name: ${name}\n`;
  const start = contents.indexOf(marker);
  assert.notEqual(start, -1, `missing workflow step: ${name}`);
  const next = contents.indexOf("\n      - name:", start + marker.length);
  return contents.slice(start, next === -1 ? contents.length : next);
}

/**
 * @param {string} name
 * @returns {string}
 */
function workflowStep(name) {
  return workflowStepFrom(workflow, name);
}

/**
 * @param {string} ecosystem
 * @returns {string}
 */
function dependabotUpdate(ecosystem) {
  const header = `  - package-ecosystem: "${ecosystem}"`;
  const start = dependabotConfig.indexOf(header);
  assert.notEqual(start, -1, `missing Dependabot update block: ${ecosystem}`);
  const next = dependabotConfig.indexOf(
    "\n  - package-ecosystem:",
    start + header.length,
  );
  return dependabotConfig.slice(start, next === -1 ? undefined : next);
}

test("gates the Sonar job before granting OIDC to a trusted run", () => {
  const sonarJob = workflow.slice(
    workflow.indexOf("  sonar:\n"),
    workflow.indexOf("    steps:\n"),
  );

  assert.match(workflow, /^permissions: \{\}$/m);
  assert.match(
    sonarJob.replace(/\s+/g, " "),
    /if: >- \$\{\{ github\.event_name != 'pull_request' \|\| \(github\.event\.pull_request\.user\.login != 'dependabot\[bot\]' && github\.event\.pull_request\.head\.repo\.full_name == github\.repository\) \}\}/,
  );
  assert.match(
    sonarJob,
    /permissions:\n      contents: read\n      id-token: write #[^\n]+\n/,
  );
  assert.match(sonarJob, /environment: sonar/);
  assert.doesNotMatch(
    workflow,
    /pull_request_target:|github\.actor|\.head\.repo\.fork/,
  );
});

test("passes only the short-lived Sonar OIDC token to the quality gate", () => {
  const checkout = workflowStep("Check out full history");
  const auth = workflowStep("Authenticate to SonarQube Cloud with OIDC");
  const scan = workflowStep("Scan and wait for the quality gate");

  assert.ok(workflow.indexOf(checkout) < workflow.indexOf(auth));
  assert.ok(workflow.indexOf(auth) < workflow.indexOf(scan));
  assert.match(checkout, /persist-credentials: false/);
  assert.match(auth, /SonarSource\/sonarqube-auth-action@[a-f0-9]{40}\b/);
  assert.match(auth, /project-key: nfma_agent-skills/);
  assert.match(auth, /export-env: false/);
  assert.match(
    scan,
    /SONAR_TOKEN: \$\{\{ steps\.sonar-auth\.outputs\.sonar-token \}\}/,
  );
  assert.match(scan, /-Dsonar\.qualitygate\.wait=true/);
  assert.doesNotMatch(workflow, /secrets\.SONAR_TOKEN|continue-on-error:/);
});

test("scopes Dependabot auto-merge to same-repository bot pull requests", () => {
  assert.match(dependabotWorkflow, /pull_request:/);
  assert.match(
    dependabotWorkflow,
    /github\.event\.pull_request\.user\.login == 'dependabot\[bot\]'/,
  );
  assert.match(
    dependabotWorkflow,
    /github\.event\.pull_request\.head\.repo\.full_name == github\.repository/,
  );
  assert.match(
    dependabotWorkflow,
    /github\.event\.pull_request\.draft == false/,
  );
  assert.doesNotMatch(dependabotWorkflow, /pull_request_target:/);
  assert.doesNotMatch(dependabotWorkflow, /actions\/checkout|secrets\./);
});

test("grants only merge permissions and forces squash auto-merge", () => {
  assert.match(dependabotWorkflow, /permissions: \{\}/);
  const writePermissions = dependabotWorkflow
    .split("\n")
    .map((line) => line.split(" #", 1)[0] ?? "")
    .filter((line) => line.endsWith(": write"));
  assert.deepEqual(writePermissions, [
    "      contents: write",
    "      pull-requests: write",
  ]);
  assert.match(
    dependabotWorkflow,
    /gh pr merge --repo "\$GH_REPO" --auto --squash "\$PR_NUMBER"/,
  );
  assert.doesNotMatch(dependabotWorkflow, /--merge\b|--rebase\b/);
});

test("auto-merges only patch and minor source-dependency updates", () => {
  const metadata = workflowStepFrom(
    dependabotWorkflow,
    "Inspect Dependabot update",
  );
  const merge = workflowStepFrom(
    dependabotWorkflow,
    "Enable squash auto-merge",
  );
  const manual = workflowStepFrom(
    dependabotWorkflow,
    "Explain manual review requirement",
  );

  assert.match(
    metadata,
    /dependabot\/fetch-metadata@25dd0e34f4fe68f24cc83900b1fe3fe149efef98 # v3\.1\.0/,
  );
  assert.match(merge, /package-ecosystem == 'npm_and_yarn'/);
  assert.doesNotMatch(merge, /package-ecosystem == 'npm'/);
  assert.match(merge, /package-ecosystem == 'uv'/);
  assert.doesNotMatch(merge, /package-ecosystem == 'gitsubmodule'/);
  assert.doesNotMatch(merge, /package-ecosystem == 'submodules'/);
  assert.doesNotMatch(merge, /package-ecosystem == 'github_actions'/);
  assert.match(merge, /update-type == 'version-update:semver-patch'/);
  assert.match(merge, /update-type == 'version-update:semver-minor'/);
  assert.doesNotMatch(merge, /version-update:semver-major/);
  assert.match(manual, /package-ecosystem != 'npm_and_yarn'/);
  assert.doesNotMatch(manual, /package-ecosystem != 'npm'/);
  assert.match(manual, /package-ecosystem != 'uv'/);
  assert.doesNotMatch(manual, /package-ecosystem != 'gitsubmodule'/);
  assert.doesNotMatch(manual, /package-ecosystem != 'submodules'/);
  assert.match(manual, /update-type != 'version-update:semver-patch'/);
  assert.match(manual, /update-type != 'version-update:semver-minor'/);
  assert.doesNotMatch(manual, /gh pr merge/);
});

test("holds the primary TypeScript compiler below version 7", () => {
  const npm = dependabotUpdate("npm");
  const ignoreStart = npm.indexOf("\n    ignore:\n");
  const groupsStart = npm.indexOf("\n    groups:\n", ignoreStart);
  assert.notEqual(ignoreStart, -1, "npm updates must define an ignore policy");
  assert.notEqual(groupsStart, -1, "npm ignore policy must precede groups");
  const ignore = npm.slice(ignoreStart, groupsStart);
  const lines = ignore.split("\n").map((line) => line.trim());
  const dependency = lines.indexOf('- dependency-name: "typescript"');
  const nextDependency = lines.findIndex(
    (line, index) =>
      index > dependency && line.startsWith("- dependency-name:"),
  );

  assert.notEqual(dependency, -1, "TypeScript ignore rule must exist");
  assert.deepEqual(
    lines.slice(dependency, nextDependency === -1 ? undefined : nextDependency),
    ['- dependency-name: "typescript"', "versions:", '- "7.x"'],
  );
  assert.doesNotMatch(dependabotUpdate("uv"), /dependency-name: "typescript"/);
  assert.doesNotMatch(
    dependabotUpdate("github-actions"),
    /dependency-name: "typescript"/,
  );
});

import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const { MARKER, REQUIRED_CHECKS, evaluate, run } = require("../.github/scripts/merge-gate.js");

const SHA = "a".repeat(40);
const REPO = "o/r";

const pr = (over = {}) => ({
  state: "open", draft: false, labels: [], changed_files: 1, mergeable: true,
  base: { ref: "main" }, head: { sha: SHA, repo: { full_name: REPO } }, ...over,
});
const checks = () => REQUIRED_CHECKS.map(([slug, name]) => (
  { app: { slug }, name, status: "completed", conclusion: "success" }
));
const copilot = (over = {}) => ({
  id: 1, user: { login: "copilot-pull-request-reviewer[bot]" }, commit_id: SHA,
  state: "COMMENTED", body: "Reviewed 1 file.", ...over,
});
const file = (filename, over = {}) => ({ filename, status: "modified", changes: 1, patch: "+x = 1", ...over });
const input = (over = {}) => ({
  pr: pr(), repoFullName: REPO, defaultBranch: "main", files: [file("lca/market.py")],
  checkRuns: checks(), reviews: [copilot()], copilotComments: 0, unresolvedThreads: 0, ...over,
});
const action = (over) => evaluate(input(over)).action;

test("merges only when every signal is present and green", () => {
  assert.equal(action(), "merge");
});

test("no Copilot review, or one for an older commit, never merges", () => {
  assert.equal(action({ reviews: [] }), "waiting");
  assert.equal(action({ reviews: [copilot({ commit_id: "b".repeat(40) })] }), "waiting");
});

test("a missing or unfinished check waits, a non-success check blocks", () => {
  for (let i = 0; i < REQUIRED_CHECKS.length; i += 1) {
    assert.equal(action({ checkRuns: checks().filter((_, j) => j !== i) }), "waiting");
    for (const conclusion of ["failure", "skipped", "neutral", "cancelled"]) {
      const runs = checks();
      runs[i].conclusion = conclusion;
      assert.equal(action({ checkRuns: runs }), "blocked");
    }
    const pending = checks();
    pending[i].status = "in_progress";
    assert.equal(action({ checkRuns: pending }), "waiting");
  }
});

test("a same-named check from another app does not count", () => {
  const runs = checks().map((r) => ({ ...r, app: { slug: "someone-else" } }));
  assert.equal(action({ checkRuns: runs }), "waiting");
});

test("Copilot findings, errors, open threads and requested changes block", () => {
  assert.equal(action({ copilotComments: 1 }), "blocked");
  assert.equal(action({ unresolvedThreads: 1 }), "blocked");
  assert.equal(action({ reviews: [copilot({ body: "Copilot was unable to review this PR." })] }), "blocked");
  const human = { id: 2, user: { login: "dev" }, state: "CHANGES_REQUESTED" };
  assert.equal(action({ reviews: [copilot(), human] }), "blocked");
});

test("money-handling code and CI config are left to a person", () => {
  for (const name of ["lca/execution.py", "lca/trader.py", "lca/risk.py", "lca/config.py",
    "lca/store.py", "lca/api.py", "pyproject.toml", ".github/workflows/ci.yml"]) {
    assert.equal(action({ files: [file(name)] }), "manual", name);
  }
  const renamed = file("lca/old_risk.py", { status: "renamed", previous_filename: "lca/risk.py" });
  assert.equal(action({ files: [renamed] }), "manual");
  assert.equal(action({ pr: pr({ changed_files: 2 }) }), "manual");
  assert.equal(action({ files: [file("lca/market.py", { patch: undefined })] }), "manual");
});

test("static audit and merge conflicts block", () => {
  assert.equal(action({ files: [file(".env")] }), "blocked");
  assert.equal(action({ files: [file("lca/live.py", { patch: "+ctx = ssl.CERT_NONE" })] }), "blocked");
  assert.equal(action({ files: [file("lca/web/a.js", { patch: "+el.innerHTML = x" })] }), "blocked");
  assert.equal(action({ pr: pr({ mergeable: false }) }), "blocked");
  assert.equal(action({ pr: pr({ mergeable: null }) }), "waiting");
});

test("drafts, forks, other base branches and labelled PRs are skipped", () => {
  for (const over of [
    { draft: true },
    { head: { sha: SHA, repo: { full_name: "fork/r" } } },
    { base: { ref: "feat/x" } },
    { labels: [{ name: "no-auto-merge" }] },
  ]) {
    assert.equal(action({ pr: pr(over) }), "skip");
  }
});

async function runWith(reviews) {
  const merged = [];
  const comments = [];
  const errors = [];
  const rest = {
    pulls: {
      list: () => [{ number: 5 }],
      get: async () => ({ data: pr() }),
      listFiles: () => [file("lca/market.py")],
      listReviews: () => reviews,
      listReviewComments: () => [],
      merge: async (a) => merged.push(a),
    },
    checks: { listForRef: () => checks() },
    issues: {
      // A marker planted by another user must not be reused.
      listComments: () => [{ id: 1, user: { login: "dev" }, body: MARKER }],
      createComment: async (a) => comments.push(a),
    },
  };
  const github = {
    rest,
    paginate: async (fn, p) => fn(p),
    graphql: async () => ({ repository: { pullRequest: { reviewThreads: { nodes: [], pageInfo: {} } } } }),
  };
  const context = { repo: { owner: "o", repo: "r" }, payload: { repository: { default_branch: "main" } } };
  await run({ github, context, core: { info() {}, setFailed: (m) => errors.push(m) } });
  assert.deepEqual(errors, []);
  return { merged, comments };
}

test("run() merges the reviewed commit, and does nothing without a review", async () => {
  const ok = await runWith([copilot()]);
  assert.equal(ok.merged[0].sha, SHA);
  assert.equal(ok.comments.length, 1);
  const none = await runWith([]);
  assert.equal(none.merged.length, 0);
  assert.match(none.comments[0].body, /Chưa có Copilot review/);
});

test("the privileged workflow cannot be changed by a PR", () => {
  const yml = fs.readFileSync(".github/workflows/merge-gate.yml", "utf8");
  assert.doesNotMatch(yml, /^\s*pull_request(_review|_target)?:/m);
  assert.doesNotMatch(yml, /head\.(sha|ref)/);
});

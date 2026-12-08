import assert from "node:assert/strict";
import { createRequire } from "node:module";
import test from "node:test";

const require = createRequire(import.meta.url);
const { evaluateForAutoMerge } = require("../.github/scripts/coderabbit-review");

const ALL_GREEN_CHECKS = [
  { app: { slug: "github-actions" }, name: "test (ubuntu-latest, 3.12)", status: "completed", conclusion: "success" },
  { app: { slug: "github-actions" }, name: "test (macos-latest, 3.12)", status: "completed", conclusion: "success" },
  { app: { slug: "github-actions" }, name: "test (windows-latest, 3.12)", status: "completed", conclusion: "success" },
  { app: { slug: "github-actions" }, name: "codeql (python)", status: "completed", conclusion: "success" },
  { app: { slug: "github-actions" }, name: "codeql (javascript-typescript)", status: "completed", conclusion: "success" },
  { app: { slug: "github-actions" }, name: "dependency-review", status: "completed", conclusion: "success" },
  { app: { slug: "github-advanced-security" }, name: "CodeQL", status: "completed", conclusion: "success" },
  { app: { slug: "coderabbitai" }, name: "CodeRabbit", status: "completed", conclusion: "success" },
];

function baseInput(overrides = {}) {
  return {
    pr: {
      state: "open",
      draft: false,
      mergeable: true,
      labels: [],
      base: { ref: "main" },
      head: { sha: "abc1234", repo: { full_name: "long-lt/LocalCryptoAnalyst" } },
    },
    repoFullName: "long-lt/LocalCryptoAnalyst",
    defaultBranch: "main",
    files: [{ filename: "lca/technicals.py", status: "modified", patch: "+x = 1" }],
    checkRuns: ALL_GREEN_CHECKS,
    reviews: [{ id: 10, user: { login: "coderabbitai[bot]" }, commit_id: "abc1234", state: "APPROVED", body: "LGTM" }],
    reviewerComments: 0,
    unresolvedThreads: 0,
    ...overrides,
  };
}

test("auto-merges when all checks pass and CodeRabbit reports zero issues", () => {
  const res = evaluateForAutoMerge(baseInput());
  assert.equal(res.decision, "merge");
});

test("blocks auto-merge when CodeRabbit requests changes or leaves unresolved threads", () => {
  const res1 = evaluateForAutoMerge(baseInput({
    reviews: [{ id: 11, user: { login: "coderabbitai[bot]" }, commit_id: "abc1234", state: "CHANGES_REQUESTED", body: "Fix bug" }],
  }));
  assert.equal(res1.decision, "blocked");

  const res2 = evaluateForAutoMerge(baseInput({ unresolvedThreads: 1 }));
  assert.equal(res2.decision, "blocked");

  const res3 = evaluateForAutoMerge(baseInput({ reviewerComments: 1 }));
  assert.equal(res3.decision, "blocked");
});

test("waits when CodeRabbit has not reviewed current head commit yet", () => {
  const res = evaluateForAutoMerge(baseInput({
    reviews: [{ id: 9, user: { login: "coderabbitai[bot]" }, commit_id: "old0000", state: "APPROVED", body: "LGTM" }],
  }));
  assert.equal(res.decision, "waiting");
});

test("skips draft PRs, forks, and no-auto-merge label", () => {
  assert.equal(evaluateForAutoMerge(baseInput({
    pr: { ...baseInput().pr, draft: true },
  })).decision, "skip");

  assert.equal(evaluateForAutoMerge(baseInput({
    pr: { ...baseInput().pr, labels: [{ name: "no-auto-merge" }] },
  })).decision, "skip");
});

test("requires manual review for protected files, truncated patches, and waits on COMMENTED", () => {
  assert.equal(evaluateForAutoMerge(baseInput({
    files: [{ filename: "lca/execution.py", status: "modified", patch: "+x = 1" }],
  })).decision, "manual");

  assert.equal(evaluateForAutoMerge(baseInput({
    files: [{ filename: "lca/technicals.py", status: "modified", changes: 500 }],
  })).decision, "manual");

  assert.equal(evaluateForAutoMerge(baseInput({
    reviews: [{ id: 12, user: { login: "coderabbitai[bot]" }, commit_id: "abc1234", state: "COMMENTED", body: "Looks fine" }],
  })).decision, "waiting");
});

import test from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const {
  MARKER,
  evaluateCopilotGate,
  runCopilotMergeGate,
} = require("../.github/scripts/copilot-merge-gate.js");

const OWNER = "long-lt";
const REPO = "LocalCryptoAnalyst";
const HEAD_SHA = "abc1234567890abcdef1234567890abcdef12345";

function makePr(overrides = {}) {
  return {
    number: 42,
    state: "open",
    merged: false,
    draft: false,
    mergeable: true,
    mergeable_state: "clean",
    labels: [],
    head: {
      sha: HEAD_SHA,
      repo: { full_name: `${OWNER}/${REPO}` },
    },
    ...overrides,
  };
}

function makeReview(overrides = {}) {
  return {
    id: 1001,
    user: { login: "copilot-pull-request-reviewer[bot]" },
    state: "COMMENTED",
    commit_id: HEAD_SHA,
    submitted_at: "2026-12-05T01:20:00Z",
    body: "Copilot reviewed 3 files and generated no comments.",
    ...overrides,
  };
}

function makeHarness({
  pr = makePr(),
  reviews = [makeReview()],
  inlineComments = [],
  threads = [],
  checkRuns = [{ name: "test (ubuntu-latest, 3.12)", status: "completed", conclusion: "success" }],
  issueComments = [],
  openPrs = [],
  eventName = "pull_request_review",
  payload = null,
} = {}) {
  const createdComments = [];
  const updatedComments = [];
  const mergedCalls = [];
  const logs = [];

  const paginate = async (fn, params, mapFn) => {
    const res = await fn(params);
    if (typeof mapFn === "function") return mapFn(res);
    return Array.isArray(res) ? res : (res?.data ?? []);
  };

  const github = {
    paginate,
    graphql: async () => ({
      repository: {
        pullRequest: {
          reviewThreads: {
            pageInfo: { hasNextPage: false, endCursor: null },
            nodes: threads,
          },
        },
      },
    }),
    rest: {
      pulls: {
        get: async () => ({ data: pr }),
        list: async () => openPrs,
        listReviews: async () => reviews,
        listReviewCommentsForReview: async () => inlineComments,
        merge: async (args) => {
          mergedCalls.push(args);
          return { data: { merged: true } };
        },
      },
      checks: {
        listForRef: async () => ({ data: { check_runs: checkRuns } }),
      },
      issues: {
        listComments: async () => issueComments,
        createComment: async (args) => {
          createdComments.push(args);
          return { data: { id: 9001 } };
        },
        updateComment: async (args) => {
          updatedComments.push(args);
          return { data: { id: args.comment_id } };
        },
      },
    },
  };

  const context = {
    eventName,
    repo: { owner: OWNER, repo: REPO },
    payload: payload ?? { pull_request: { number: pr.number } },
  };
  const core = { info: (msg) => logs.push(msg) };
  return { github, context, core, createdComments, updatedComments, mergedCalls, logs };
}

test("1. Clean Copilot COMMENTED review + passing CI auto-merges with squash", async () => {
  const h = makeHarness({
    issueComments: [{ id: 55, body: `${MARKER}\n⏳ đang chờ CI` }],
  });
  const res = await runCopilotMergeGate(h);
  assert.equal(res.action, "merged");
  assert.equal(res.shouldMerge, true);
  assert.equal(h.updatedComments.length, 1);
  assert.equal(h.createdComments.length, 0);
  assert.match(h.updatedComments[0].body, /tự động merge PR/);
  assert.deepEqual(h.mergedCalls, [{
    owner: OWNER,
    repo: REPO,
    pull_number: 42,
    sha: HEAD_SHA,
    merge_method: "squash",
  }]);
});

test("2. Copilot APPROVED review + passing CI creates sticky comment and auto-merges", async () => {
  const h = makeHarness({
    reviews: [makeReview({ state: "APPROVED" })],
  });
  const res = await runCopilotMergeGate(h);
  assert.equal(res.action, "merged");
  assert.equal(h.createdComments.length, 1);
  assert.equal(h.mergedCalls.length, 1);
});

test("3. Copilot COMMENTED with inline comments posts warning and blocks merge", async () => {
  const h = makeHarness({
    inlineComments: [{ id: 1, body: "Possible null pointer" }, { id: 2, body: "Missing lock" }],
  });
  const res = await runCopilotMergeGate(h);
  assert.equal(res.action, "comment_issues");
  assert.equal(res.shouldMerge, false);
  assert.equal(h.mergedCalls.length, 0);
  assert.equal(h.createdComments.length, 1);
  assert.match(h.createdComments[0].body, /2.*inline comment mới/);
});

test("4. Unresolved Copilot thread from earlier round still blocks merge", async () => {
  const h = makeHarness({
    inlineComments: [],
    threads: [
      { isResolved: false, comments: { nodes: [{ author: { login: "copilot-pull-request-reviewer" } }] } },
      { isResolved: false, comments: { nodes: [{ author: { login: "human-dev" } }] } },
    ],
  });
  const res = await runCopilotMergeGate(h);
  assert.equal(res.action, "comment_issues");
  assert.equal(h.mergedCalls.length, 0);
  assert.match(h.createdComments[0].body, /1.*review thread của Copilot chưa được resolve/);
});

test("5. Copilot CHANGES_REQUESTED blocks merge and comments", async () => {
  const h = makeHarness({
    reviews: [makeReview({ state: "CHANGES_REQUESTED" })],
  });
  const res = await runCopilotMergeGate(h);
  assert.equal(res.action, "comment_issues");
  assert.equal(h.mergedCalls.length, 0);
  assert.match(h.createdComments[0].body, /CHANGES_REQUESTED/);
});

test("6. Copilot unable-to-review error body warns and refuses merge", async () => {
  const h = makeHarness({
    reviews: [makeReview({ body: "Copilot is unable to review this pull request because the diff is too large." })],
  });
  const res = await runCopilotMergeGate(h);
  assert.equal(res.action, "copilot_error");
  assert.equal(h.mergedCalls.length, 0);
  assert.match(h.createdComments[0].body, /không thể hoàn tất review/);
});

test("7. Clean Copilot review while CI is still running posts waiting status and does not merge", async () => {
  const h = makeHarness({
    checkRuns: [
      { name: "test (ubuntu-latest, 3.12)", status: "in_progress", conclusion: null },
      { name: "copilot-merge-gate", status: "in_progress", conclusion: null },
    ],
  });
  const res = await runCopilotMergeGate(h);
  assert.equal(res.action, "wait_ci");
  assert.equal(h.mergedCalls.length, 0);
  assert.match(h.createdComments[0].body, /đang chờ các CI checks hoàn tất/);
});

test("8. Clean Copilot review with failing CI posts failure status and blocks merge", async () => {
  const h = makeHarness({
    eventName: "workflow_run",
    payload: { workflow_run: { event: "pull_request", head_sha: HEAD_SHA, pull_requests: [] } },
    openPrs: [makePr()],
    checkRuns: [
      { name: "test (ubuntu-latest, 3.12)", status: "completed", conclusion: "success" },
      { name: "test (windows-latest, 3.12)", status: "completed", conclusion: "failure" },
    ],
  });
  const res = await runCopilotMergeGate(h);
  assert.equal(res.action, "ci_failed");
  assert.equal(h.mergedCalls.length, 0);
  assert.match(h.createdComments[0].body, /CI check thất bại.*windows-latest/);
});

test("9. Fork PR, draft PR, and no-auto-merge label are skipped safely without merging", async () => {
  for (const overrides of [
    { head: { sha: HEAD_SHA, repo: { full_name: "external-user/LocalCryptoAnalyst" } } },
    { draft: true },
    { labels: [{ name: "no-auto-merge" }] },
  ]) {
    const h = makeHarness({ pr: makePr(overrides) });
    const res = await runCopilotMergeGate(h);
    assert.equal(res.action, "skip");
    assert.equal(res.shouldMerge, false);
    assert.equal(h.mergedCalls.length, 0);
  }

  const direct = evaluateCopilotGate({
    pr: makePr({ mergeable: false, mergeable_state: "dirty" }),
    owner: OWNER,
    repo: REPO,
    copilotReviewsForHead: [makeReview()],
    checkRuns: [{ name: "CI", status: "completed", conclusion: "success" }],
  });
  assert.equal(direct.action, "conflict");
  assert.equal(direct.shouldMerge, false);
});

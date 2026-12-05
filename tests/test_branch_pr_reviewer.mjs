import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const {
  MARKER_PREFIX,
  markerForSha,
  hasReviewedShaComment,
  auditDiffLines,
  inspectCopilotReview,
  applyBranchPrReviewDecision,
} = require("../.github/scripts/branch-pr-reviewer.js");

const OWNER = "long-lt";
const REPO = "LocalCryptoAnalyst";
const HEAD_SHA = "def9876543210abcdef9876543210abcdef98765";

function makePr(overrides = {}) {
  return {
    number: 15,
    state: "open",
    merged: false,
    draft: false,
    mergeable: true,
    mergeable_state: "clean",
    labels: [],
    base: { ref: "feat/exchange-reconciliation" },
    head: {
      sha: HEAD_SHA,
      repo: { full_name: `${OWNER}/${REPO}` },
    },
    ...overrides,
  };
}

function makeReport(overrides = {}) {
  return {
    ok: true,
    changedFilesCount: 2,
    findings: [],
    checks: {
      pyCompile: { ok: true, output: "ok" },
      jsCheck: { ok: true, output: "ok" },
      pytest: { ok: true, output: "117 passed" },
      nodeTests: { ok: true, output: "10 passed" },
    },
    ...overrides,
  };
}

function makeHarness({
  pr = makePr(),
  report = makeReport(),
  copilotReview = null,
  unresolvedCopilotThreads = 0,
  nativeGates = {},
  issueComments = [],
} = {}) {
  const createdComments = [];
  const updatedComments = [];
  const mergedCalls = [];
  const logs = [];

  const github = {
    paginate: async (fn, params) => fn(params),
    rest: {
      issues: {
        listComments: async () => issueComments,
        createComment: async (args) => {
          createdComments.push(args);
          return { data: { id: 301 } };
        },
        updateComment: async (args) => {
          updatedComments.push(args);
          return { data: { id: args.comment_id } };
        },
      },
      pulls: {
        merge: async (args) => {
          mergedCalls.push(args);
          return { data: { merged: true } };
        },
      },
    },
  };

  const context = { repo: { owner: OWNER, repo: REPO } };
  const core = { info: (msg) => logs.push(msg) };
  return {
    github,
    context,
    core,
    pr,
    report,
    copilotReview,
    unresolvedCopilotThreads,
    nativeGates,
    createdComments,
    updatedComments,
    mergedCalls,
    logs,
  };
}

test("1. Clean diff and passing checks comment and squash-merge on any PR base branch", async () => {
  const h = makeHarness();
  const res = await applyBranchPrReviewDecision(h);
  assert.equal(res.action, "merged");
  assert.equal(res.merged, true);
  assert.equal(h.createdComments.length, 1);
  assert.ok(h.createdComments[0].body.includes(markerForSha(HEAD_SHA)));
  assert.deepEqual(h.mergedCalls, [{
    owner: OWNER,
    repo: REPO,
    pull_number: 15,
    sha: HEAD_SHA,
    merge_method: "squash",
  }]);
});

test("2. TLS verify=False and ssl.CERT_NONE in lca/ are caught with file and line and block merge", async () => {
  const diff = [
    "diff --git a/lca/live.py b/lca/live.py",
    "@@ -20,0 +21,2 @@",
    "+ctx.verify_mode = ssl.CERT_NONE",
    "+client = httpx.AsyncClient(verify=False)",
  ].join("\n");
  const findings = auditDiffLines(diff, ["lca/live.py"]);
  assert.equal(findings.length, 2);
  assert.equal(findings[0].file, "lca/live.py");
  assert.equal(findings[0].line, 21);
  assert.equal(findings[1].line, 22);

  const h = makeHarness({ report: makeReport({ ok: false, findings }) });
  const res = await applyBranchPrReviewDecision(h);
  assert.equal(res.action, "blocked");
  assert.equal(res.merged, false);
  assert.equal(h.mergedCalls.length, 0);
  assert.match(h.createdComments[0].body, /lca\/live\.py:21/);
});

test("3. Unsafe .innerHTML assignment in lca/web/ is blocked", async () => {
  const diff = [
    "diff --git a/lca/web/market.js b/lca/web/market.js",
    "@@ -40,0 +41,1 @@",
    "+row.innerHTML = '<span>' + sym + '</span>';",
  ].join("\n");
  const findings = auditDiffLines(diff, ["lca/web/market.js"]);
  assert.equal(findings.length, 1);
  assert.equal(findings[0].rule, "dom-xss-innerhtml");

  const h = makeHarness({ report: makeReport({ ok: false, findings }) });
  const res = await applyBranchPrReviewDecision(h);
  assert.equal(res.action, "blocked");
  assert.equal(h.mergedCalls.length, 0);
});

test("4. Hardcoded tokens, .env, and sqlite database commits are blocked", async () => {
  const fakeTok = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1L2";
  const diff = [
    "diff --git a/lca/config.py b/lca/config.py",
    "@@ -10,0 +11,1 @@",
    `+TOKEN = "${fakeTok}"`,
  ].join("\n");
  const findings = auditDiffLines(diff, ["lca/config.py", ".env", "data/analyst.sqlite3", ".env.example"]);
  const rules = findings.map((f) => f.rule);
  assert.ok(rules.includes("github-classic-token"));
  assert.ok(rules.includes("sensitive-env-file"));
  assert.ok(rules.includes("sensitive-binary-or-key"));
  assert.equal(findings.filter((f) => f.file === ".env.example").length, 0);

  const h = makeHarness({ report: makeReport({ ok: false, findings }) });
  const res = await applyBranchPrReviewDecision(h);
  assert.equal(res.action, "blocked");
  assert.equal(h.mergedCalls.length, 0);
});

test("5. Failing pytest or JS check blocks merge and updates existing sticky comment", async () => {
  const h = makeHarness({
    issueComments: [{ id: 88, body: `${MARKER_PREFIX} sha:oldsha -->\n✅ OK` }],
    report: makeReport({
      ok: false,
      checks: {
        pyCompile: { ok: true, output: "ok" },
        jsCheck: { ok: false, output: "lca/web/market.js: SyntaxError" },
        pytest: { ok: false, output: "1 failed, 116 passed" },
        nodeTests: { ok: true, output: "ok" },
      },
    }),
  });
  const res = await applyBranchPrReviewDecision(h);
  assert.equal(res.action, "blocked");
  assert.equal(h.mergedCalls.length, 0);
  assert.equal(h.updatedComments.length, 1);
  assert.equal(h.createdComments.length, 0);
  assert.match(h.updatedComments[0].body, /JS syntax check lỗi/);
  assert.match(h.updatedComments[0].body, /pytest thất bại/);
});

test("6. Unresolved Copilot review threads block merge even when local checks pass", async () => {
  const h = makeHarness({ unresolvedCopilotThreads: 2 });
  const res = await applyBranchPrReviewDecision(h);
  assert.equal(res.action, "blocked");
  assert.equal(h.mergedCalls.length, 0);
  assert.match(h.createdComments[0].body, /2.*Copilot chưa được resolve/);
});

test("7. Schedule dedup helper and fork/draft/no-auto-merge/conflict guards behave safely", async () => {
  assert.equal(
    hasReviewedShaComment([{ body: `${markerForSha(HEAD_SHA)}\n❌ blocked` }], HEAD_SHA),
    true,
  );
  assert.equal(
    hasReviewedShaComment([{ body: `${markerForSha("other123")}\n❌ blocked` }], HEAD_SHA),
    false,
  );

  for (const overrides of [
    { head: { sha: HEAD_SHA, repo: { full_name: "someone/LocalCryptoAnalyst" } } },
    { draft: true },
    { labels: [{ name: "no-auto-merge" }] },
  ]) {
    const h = makeHarness({ pr: makePr(overrides) });
    const res = await applyBranchPrReviewDecision(h);
    assert.equal(res.action, "skip");
    assert.equal(h.mergedCalls.length, 0);
  }

  const conflictHarness = makeHarness({
    pr: makePr({ mergeable: false, mergeable_state: "dirty" }),
  });
  const conflictRes = await applyBranchPrReviewDecision(conflictHarness);
  assert.equal(conflictRes.action, "blocked");
  assert.match(conflictHarness.createdComments[0].body, /xung đột merge/);
});

test("8. Failing GitHub CodeQL or Dependency Review blocks merge cleanly", async () => {
  const codeqlFail = makeHarness({
    nativeGates: { codeql: "failure", dependencyReview: "success" },
  });
  const res1 = await applyBranchPrReviewDecision(codeqlFail);
  assert.equal(res1.action, "blocked");
  assert.equal(codeqlFail.mergedCalls.length, 0);
  assert.match(codeqlFail.createdComments[0].body, /GitHub CodeQL \(Python\/JS\).*failure/);

  const depFail = makeHarness({
    nativeGates: { codeql: "success", dependencyReview: "failure" },
  });
  const res2 = await applyBranchPrReviewDecision(depFail);
  assert.equal(res2.action, "blocked");
  assert.equal(depFail.mergedCalls.length, 0);
  assert.match(depFail.createdComments[0].body, /GitHub Dependency Review.*failure/);
});

test("9. inspectCopilotReview & Copilot findings gate block issues and merge when clean", async () => {
  const inspected = await inspectCopilotReview({
    github: {
      paginate: async (fn, params) => fn(params),
      rest: {
        pulls: {
          listReviews: async () => ([
            {
              id: 501,
              user: { login: "copilot-pull-request-reviewer[bot]" },
              commit_id: HEAD_SHA,
              state: "COMMENTED",
              submitted_at: "2026-12-05T02:00:00Z",
              body: "Copilot reviewed 2 files.",
            },
          ]),
          listReviewCommentsForReview: async () => ([{ id: 1, body: "Fix null handling" }]),
        },
      },
    },
    owner: OWNER,
    repo: REPO,
    pullNumber: 15,
    headSha: HEAD_SHA,
  });
  assert.deepEqual(inspected, { reviewed: true, state: "COMMENTED", inlineCount: 1, hasErrorBody: false });

  const blocked = makeHarness({ copilotReview: inspected });
  const blockedRes = await applyBranchPrReviewDecision(blocked);
  assert.equal(blockedRes.action, "blocked");
  assert.equal(blocked.mergedCalls.length, 0);
  assert.match(blocked.createdComments[0].body, /1.*inline comment/);

  const clean = makeHarness({
    copilotReview: { reviewed: true, state: "COMMENTED", inlineCount: 0, hasErrorBody: false },
    nativeGates: { codeql: "success", dependencyReview: "success" },
  });
  const cleanRes = await applyBranchPrReviewDecision(clean);
  assert.equal(cleanRes.action, "merged");
  assert.equal(clean.mergedCalls.length, 1);
  assert.match(clean.createdComments[0].body, /GitHub CodeQL.*Pass/);
  assert.match(clean.createdComments[0].body, /GitHub Dependency Review.*Pass/);
  assert.match(clean.createdComments[0].body, /GitHub Copilot Review: \*\*OK \(0 vấn đề\)\*\*/);
});

test("10. Workflow uses zero external AI secrets and integrates native GitHub CodeQL + Dependency Review", () => {
  const yml = fs.readFileSync(
    path.resolve(process.cwd(), ".github/workflows/branch-pr-review-merge.yml"),
    "utf8",
  );
  for (const secretName of ["GEMINI_API_KEY", "OPENAI_API_KEY", "OPENROUTER_API_KEY", "AI_API_KEY", "models.github.ai"]) {
    assert.equal(yml.includes(secretName), false, `Workflow không được tham chiếu ${secretName}`);
  }
  assert.match(yml, /github\/codeql-action\/init@v3/);
  assert.match(yml, /github\/codeql-action\/analyze@v3/);
  assert.match(yml, /actions\/dependency-review-action@v4/);
  assert.match(yml, /pull_request_review:/);
});

import test from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const {
  MARKER_PREFIX,
  markerForSha,
  hasReviewedShaComment,
  auditDiffLines,
  parseAiReviewResponse,
  resolveAiProvider,
  runAiDiffReview,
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
      nodeTests: { ok: true, output: "9 passed" },
    },
    ...overrides,
  };
}

function makeHarness({ pr = makePr(), report = makeReport(), unresolvedCopilotThreads = 0, issueComments = [] } = {}) {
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
    unresolvedCopilotThreads,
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

test("8. parseAiReviewResponse parses JSON, strips fences, downgrades APPROVE with high/medium issue", () => {
  const ok = parseAiReviewResponse('```json\n{"verdict":"APPROVE","summary":"Sạch","issues":[]}\n```');
  assert.equal(ok.verdict, "APPROVE");
  assert.deepEqual(ok.issues, []);

  const downgraded = parseAiReviewResponse(JSON.stringify({
    verdict: "APPROVE",
    summary: "Có 1 lỗi vừa",
    issues: [{ file: "lca/trader.py", line: 42, severity: "high", comment: "Thiếu lock" }],
  }));
  assert.equal(downgraded.verdict, "CHANGES_REQUESTED");
  assert.equal(downgraded.issues.length, 1);
  assert.equal(downgraded.issues[0].line, 42);

  assert.throws(() => parseAiReviewResponse("not-json"));
  assert.throws(() => parseAiReviewResponse('{"verdict":"MAYBE"}'));
});

test("9. resolveAiProvider & runAiDiffReview handle missing keys, Gemini fallback, OpenAI & 403 fail-closed", async () => {
  assert.equal(resolveAiProvider({}), null);
  assert.equal(
    resolveAiProvider({ GEMINI_API_KEY: "g1", OPENAI_API_KEY: "o1" }).provider,
    "gemini",
  );
  assert.equal(
    resolveAiProvider({ OPENAI_API_KEY: "o1", OPENROUTER_API_KEY: "r1" }).provider,
    "openai",
  );
  assert.equal(
    resolveAiProvider({ OPENROUTER_API_KEY: "r1" }).provider,
    "openrouter",
  );
  assert.equal(
    resolveAiProvider({ AI_API_KEY: "c1", AI_API_BASE_URL: "https://llm.local/v1/chat/completions" }).provider,
    "custom",
  );

  const cwd = process.cwd();
  const skipped = await runAiDiffReview({ cwd, baseRef: "HEAD", env: {}, requireAi: false });
  assert.equal(skipped.ok, true);
  assert.equal(skipped.skipped, true);
  assert.equal(skipped.verdict, "SKIPPED");

  const requiredMissing = await runAiDiffReview({ cwd, baseRef: "HEAD", env: {}, requireAi: true });
  assert.equal(requiredMissing.ok, false);
  assert.equal(requiredMissing.verdict, "ERROR");

  // Gemini provider: fallback from 404 gemini-2.5-flash to gemini-2.0-flash
  const geminiUrls = [];
  const geminiRes = await runAiDiffReview({
    cwd,
    baseRef: "HEAD~1",
    env: { GEMINI_API_KEY: "gem_test_key" },
    prTitle: "Test Gemini AI Review",
    headRef: "feat/ai-pr-review-merge",
    fetchImpl: async (url, init) => {
      assert.equal(init.headers["x-goog-api-key"], "gem_test_key");
      geminiUrls.push(url);
      if (geminiUrls.length === 1) {
        return { ok: false, status: 404, text: async () => "model not found" };
      }
      return {
        ok: true,
        status: 200,
        json: async () => ({
          candidates: [{
            content: { parts: [{ text: JSON.stringify({ verdict: "APPROVE", summary: "Code an toàn", issues: [] }) }] },
          }],
        }),
      };
    },
  });
  assert.equal(geminiRes.ok, true);
  assert.equal(geminiRes.provider, "gemini");
  assert.equal(geminiRes.model, "gemini-2.0-flash");
  assert.equal(geminiRes.verdict, "APPROVE");
  assert.equal(geminiUrls.length, 2);

  // OpenAI fail-closed on HTTP 403
  const forbidden = await runAiDiffReview({
    cwd,
    baseRef: "HEAD~1",
    env: { OPENAI_API_KEY: "oa_test_key" },
    fetchImpl: async () => ({ ok: false, status: 403, text: async () => "invalid api key" }),
  });
  assert.equal(forbidden.ok, false);
  assert.equal(forbidden.provider, "openai");
  assert.equal(forbidden.verdict, "ERROR");
  assert.match(forbidden.error, /HTTP 403/);
});

test("10. applyBranchPrReviewDecision handles SKIPPED, CHANGES_REQUESTED, ERROR, and APPROVE", async () => {
  const skippedHarness = makeHarness({
    report: makeReport({
      ok: true,
      aiReview: { ok: true, skipped: true, verdict: "SKIPPED", provider: null, model: null, summary: "Chưa bật secret AI", issues: [] },
    }),
  });
  const skippedRes = await applyBranchPrReviewDecision(skippedHarness);
  assert.equal(skippedRes.action, "merged");
  assert.equal(skippedHarness.mergedCalls.length, 1);
  assert.match(skippedHarness.createdComments[0].body, /AI Code Review: \*\*Chưa bật\*\*/);

  const errHarness = makeHarness({
    report: makeReport({
      ok: false,
      aiReview: { ok: false, skipped: false, verdict: "ERROR", provider: "openai", model: "gpt-4.1-mini", summary: "API fail", error: "HTTP 500", issues: [] },
    }),
  });
  const errRes = await applyBranchPrReviewDecision(errHarness);
  assert.equal(errRes.action, "blocked");
  assert.equal(errHarness.mergedCalls.length, 0);
  assert.match(errHarness.createdComments[0].body, /AI Code Review lỗi \(HTTP 500\)/);

  const reqHarness = makeHarness({
    report: makeReport({
      ok: false,
      aiReview: {
        ok: true,
        skipped: false,
        verdict: "CHANGES_REQUESTED",
        provider: "gemini",
        model: "gemini-2.5-flash",
        summary: "Phát hiện race condition",
        issues: [{ file: "lca/trader.py", line: 99, severity: "high", comment: "Cần _exec_lock" }],
      },
    }),
  });
  const reqRes = await applyBranchPrReviewDecision(reqHarness);
  assert.equal(reqRes.action, "blocked");
  assert.equal(reqHarness.mergedCalls.length, 0);
  assert.match(reqHarness.createdComments[0].body, /\[AI high\].*lca\/trader\.py:99/);

  const okHarness = makeHarness({
    report: makeReport({
      ok: true,
      aiReview: { ok: true, skipped: false, verdict: "APPROVE", provider: "gemini", model: "gemini-2.5-flash", summary: "Logic chuẩn xác", issues: [] },
    }),
  });
  const okRes = await applyBranchPrReviewDecision(okHarness);
  assert.equal(okRes.action, "merged");
  assert.equal(okHarness.mergedCalls.length, 1);
  assert.match(okHarness.createdComments[0].body, /AI Code Review \(`gemini\/gemini-2\.5-flash`\): \*\*APPROVE\*\*/);
});

"use strict";

const MARKER = "<!-- copilot-auto-merge-gate -->";
const COPILOT_LOGINS = new Set([
  "copilot-pull-request-reviewer[bot]",
  "copilot-pull-request-reviewer",
]);
const OWN_CHECK_PATTERN = /copilot.*(merge|review)\s*gate|request copilot review/i;
const ERROR_BODY_PATTERN = /unable to review|could not review|failed to review|exceeded.*limit|too large to review/i;
const CLEAN_CONCLUSIONS = new Set(["success", "neutral", "skipped"]);

function isCopilotLogin(login) {
  return typeof login === "string" && COPILOT_LOGINS.has(login.trim().toLowerCase());
}

function shortSha(sha) {
  return typeof sha === "string" && sha.length >= 7 ? sha.slice(0, 7) : sha || "HEAD";
}

function pickLatestReview(reviews) {
  if (!Array.isArray(reviews) || reviews.length === 0) return null;
  return [...reviews].sort((a, b) => {
    const tA = Date.parse(a?.submitted_at || "") || 0;
    const tB = Date.parse(b?.submitted_at || "") || 0;
    if (tA !== tB) return tA - tB;
    return Number(a?.id || 0) - Number(b?.id || 0);
  }).at(-1);
}

function evaluateCopilotGate({
  pr,
  owner,
  repo,
  copilotReviewsForHead,
  inlineCount = 0,
  unresolvedThreads = 0,
  checkRuns = [],
}) {
  if (!pr || pr.state !== "open" || pr.merged) {
    return { action: "skip", shouldMerge: false, comment: null, reason: "PR không còn mở hoặc đã merge." };
  }
  if (pr.draft) {
    return { action: "skip", shouldMerge: false, comment: null, reason: "PR đang ở trạng thái Draft." };
  }
  const headRepoFullName = pr.head?.repo?.full_name;
  if (!headRepoFullName || headRepoFullName !== `${owner}/${repo}`) {
    return { action: "skip", shouldMerge: false, comment: null, reason: "Bỏ qua auto-merge đối với PR từ fork bên ngoài." };
  }
  if ((pr.labels || []).some((l) => l && String(l.name).toLowerCase() === "no-auto-merge")) {
    return { action: "skip", shouldMerge: false, comment: null, reason: "PR có nhãn no-auto-merge." };
  }

  const latestReview = pickLatestReview(copilotReviewsForHead);
  if (!latestReview) {
    return { action: "wait_copilot", shouldMerge: false, comment: null, reason: "Chưa có review của Copilot cho commit hiện tại." };
  }

  const shaLabel = shortSha(pr.head?.sha);
  const body = String(latestReview.body || "");

  if (ERROR_BODY_PATTERN.test(body)) {
    return {
      action: "copilot_error",
      shouldMerge: false,
      comment: [
        MARKER,
        `⚠️ **Copilot Review Gate (\`${shaLabel}\`)**: Copilot không thể hoàn tất review cho commit này.`,
        "Tạm dừng tự động merge để tránh bỏ sót lỗi. Vui lòng kiểm tra thủ công hoặc đẩy commit mới để review lại.",
      ].join("\n\n"),
    };
  }

  if (latestReview.state === "CHANGES_REQUESTED" || inlineCount > 0 || unresolvedThreads > 0) {
    const details = [];
    if (latestReview.state === "CHANGES_REQUESTED") details.push("trạng thái `CHANGES_REQUESTED`");
    if (inlineCount > 0) details.push(`**${inlineCount}** inline comment mới`);
    if (unresolvedThreads > 0) details.push(`**${unresolvedThreads}** review thread của Copilot chưa được resolve`);
    return {
      action: "comment_issues",
      shouldMerge: false,
      comment: [
        MARKER,
        `💬 **Copilot Review phát hiện vấn đề ở commit \`${shaLabel}\`** (${details.join(", ")}).`,
        "Không tự động merge. Vui lòng xem và xử lý các góp ý của Copilot, resolve các thread liên quan hoặc đẩy commit mới để hệ thống review và kiểm tra lại.",
      ].join("\n\n"),
    };
  }

  const otherChecks = (Array.isArray(checkRuns) ? checkRuns : []).filter(
    (c) => c && !OWN_CHECK_PATTERN.test(String(c.name || "")),
  );
  if (otherChecks.length === 0 || otherChecks.some((c) => c.status !== "completed")) {
    return {
      action: "wait_ci",
      shouldMerge: false,
      comment: `${MARKER}\n⏳ **Copilot Review OK** (0 vấn đề) cho commit \`${shaLabel}\` — đang chờ các CI checks hoàn tất để tự động merge.`,
    };
  }

  const failed = otherChecks.filter((c) => !CLEAN_CONCLUSIONS.has(String(c.conclusion || "").toLowerCase()));
  if (failed.length > 0) {
    const names = failed.map((c) => `\`${c.name}\` (${c.conclusion || "failed"})`).join(", ");
    return {
      action: "ci_failed",
      shouldMerge: false,
      comment: `${MARKER}\n❌ **Copilot Review OK** cho commit \`${shaLabel}\`, nhưng CI check thất bại (${names}) — tạm dừng tự động merge.`,
    };
  }

  if (pr.mergeable === false || pr.mergeable_state === "dirty") {
    return {
      action: "conflict",
      shouldMerge: false,
      comment: `${MARKER}\n⚠️ **Copilot Review OK & CI pass** cho commit \`${shaLabel}\`, nhưng PR đang có xung đột (merge conflict) — vui lòng rebase/xử lý trước khi merge.`,
    };
  }

  return {
    action: "merged",
    shouldMerge: true,
    comment: `${MARKER}\n✅ **Copilot Review OK** (0 vấn đề) & tất cả CI checks đã pass cho commit \`${shaLabel}\` — đang tự động merge PR (\`squash\`).`,
  };
}

async function resolvePrNumber({ github, context, owner, repo, prNumberOverride }) {
  if (context.payload?.pull_request?.number) {
    return Number(context.payload.pull_request.number);
  }
  if (context.eventName === "workflow_run") {
    const run = context.payload?.workflow_run;
    const listed = run?.pull_requests?.[0]?.number;
    if (listed) return Number(listed);
    if (run?.head_sha) {
      const openPrs = await github.paginate(github.rest.pulls.list, {
        owner,
        repo,
        state: "open",
        per_page: 100,
      });
      const matched = openPrs.find((p) => p.head?.sha === run.head_sha);
      if (matched) return Number(matched.number);
    }
    return null;
  }
  if (prNumberOverride !== undefined && prNumberOverride !== null && String(prNumberOverride).trim() !== "") {
    const parsed = Number(String(prNumberOverride).trim());
    return Number.isInteger(parsed) && parsed > 0 ? parsed : null;
  }
  return null;
}

async function countUnresolvedCopilotThreads({ github, owner, repo, pullNumber }) {
  const query = `
    query($owner: String!, $repo: String!, $number: Int!, $after: String) {
      repository(owner: $owner, name: $repo) {
        pullRequest(number: $number) {
          reviewThreads(first: 100, after: $after) {
            pageInfo { hasNextPage endCursor }
            nodes {
              isResolved
              comments(first: 1) {
                nodes { author { login } }
              }
            }
          }
        }
      }
    }
  `;
  let unresolved = 0;
  let after = null;
  while (true) {
    const data = await github.graphql(query, { owner, repo, number: pullNumber, after });
    const threads = data?.repository?.pullRequest?.reviewThreads;
    if (!threads) break;
    for (const thread of threads.nodes || []) {
      const authorLogin = thread?.comments?.nodes?.[0]?.author?.login;
      if (!thread?.isResolved && isCopilotLogin(authorLogin)) {
        unresolved += 1;
      }
    }
    if (!threads.pageInfo?.hasNextPage || !threads.pageInfo?.endCursor) break;
    after = threads.pageInfo.endCursor;
  }
  return unresolved;
}

async function upsertStickyComment({ github, owner, repo, pullNumber, body }) {
  const comments = await github.paginate(github.rest.issues.listComments, {
    owner,
    repo,
    issue_number: pullNumber,
    per_page: 100,
  });
  const existing = comments.find((c) => typeof c?.body === "string" && c.body.includes(MARKER));
  if (existing) {
    if (existing.body === body) return existing.id;
    await github.rest.issues.updateComment({
      owner,
      repo,
      comment_id: existing.id,
      body,
    });
    return existing.id;
  }
  const created = await github.rest.issues.createComment({
    owner,
    repo,
    issue_number: pullNumber,
    body,
  });
  return created?.data?.id ?? null;
}

async function runCopilotMergeGate({ github, context, core, prNumberOverride }) {
  const { owner, repo } = context.repo;
  const pullNumber = await resolvePrNumber({ github, context, owner, repo, prNumberOverride });
  if (!pullNumber) {
    core.info("Không xác định được số PR phù hợp để chạy Copilot Merge Gate.");
    return { action: "skip", shouldMerge: false, reason: "Missing PR number" };
  }

  const { data: pr } = await github.rest.pulls.get({
    owner,
    repo,
    pull_number: pullNumber,
  });

  if (
    !pr ||
    pr.state !== "open" ||
    pr.merged ||
    pr.draft ||
    !pr.head?.repo?.full_name ||
    pr.head.repo.full_name !== `${owner}/${repo}` ||
    (pr.labels || []).some((l) => l && String(l.name).toLowerCase() === "no-auto-merge")
  ) {
    const early = evaluateCopilotGate({ pr, owner, repo, copilotReviewsForHead: [] });
    core.info(`Bỏ qua PR #${pullNumber}: ${early.reason}`);
    return early;
  }

  const allReviews = await github.paginate(github.rest.pulls.listReviews, {
    owner,
    repo,
    pull_number: pullNumber,
    per_page: 100,
  });
  const copilotReviewsForHead = allReviews.filter(
    (r) => isCopilotLogin(r?.user?.login) && r?.commit_id === pr.head.sha,
  );
  const latestReview = pickLatestReview(copilotReviewsForHead);

  if (!latestReview) {
    core.info(`PR #${pullNumber} (${shortSha(pr.head.sha)}): chưa có review từ Copilot.`);
    return { action: "wait_copilot", shouldMerge: false };
  }

  const inlineComments = await github.paginate(github.rest.pulls.listReviewCommentsForReview, {
    owner,
    repo,
    pull_number: pullNumber,
    review_id: latestReview.id,
    per_page: 100,
  });
  const unresolvedThreads = await countUnresolvedCopilotThreads({ github, owner, repo, pullNumber });
  const checkRuns = await github.paginate(
    github.rest.checks.listForRef,
    { owner, repo, ref: pr.head.sha, per_page: 100 },
    (res) => (res?.data?.check_runs ? res.data.check_runs : []),
  );

  const decision = evaluateCopilotGate({
    pr,
    owner,
    repo,
    copilotReviewsForHead,
    inlineCount: inlineComments.length,
    unresolvedThreads,
    checkRuns,
  });

  if (decision.comment) {
    await upsertStickyComment({ github, owner, repo, pullNumber, body: decision.comment });
  }

  if (decision.shouldMerge) {
    await github.rest.pulls.merge({
      owner,
      repo,
      pull_number: pullNumber,
      sha: pr.head.sha,
      merge_method: "squash",
    });
    core.info(`Đã tự động squash-merge PR #${pullNumber} tại commit ${shortSha(pr.head.sha)}.`);
  } else {
    core.info(`PR #${pullNumber} (${shortSha(pr.head.sha)}): kết quả gate = ${decision.action}.`);
  }

  return decision;
}

module.exports = {
  MARKER,
  isCopilotLogin,
  evaluateCopilotGate,
  resolvePrNumber,
  runCopilotMergeGate,
};

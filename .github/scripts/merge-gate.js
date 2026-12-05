"use strict";

// Decides whether a PR may be squash-merged. It only reads the GitHub API and
// never executes anything from the PR. Every missing signal means "do not merge".

const MARKER = "<!-- merge-gate -->";
const BOT_LOGIN = "github-actions[bot]";
const REVIEWER_LOGIN = "coderabbitai[bot]";
// Findings CodeRabbit reports in the review body instead of as a thread.
const BODY_FINDINGS = /Actionable comments posted:\**\s*[1-9]|Outside diff range comments/i;

const REQUIRED_CHECKS = [
  ["github-actions", "test (ubuntu-latest, 3.12)"],
  ["github-actions", "test (macos-latest, 3.12)"],
  ["github-actions", "test (windows-latest, 3.12)"],
  ["github-actions", "codeql (python)"],
  ["github-actions", "codeql (javascript-typescript)"],
  ["github-actions", "dependency-review"],
  // The alert result. The analyze jobs above succeed even when alerts are found.
  ["github-advanced-security", "CodeQL"],
  // The AI review. Skipped or rate-limited reviews are not "success".
  // Needs `reviews.review_progress: true` in .coderabbit.yaml.
  ["coderabbitai", "CodeRabbit"],
];

// A PR touching any of these is merged by a person.
const PROTECTED = [
  /^\.github\//,
  /^\.coderabbit\.ya?ml$/,
  /^lca\/(execution|trader|risk|config|store|api|monitor|binance|user_stream)\.py$/,
  /^pyproject\.toml$/,
];

const SECRETS = [
  /\bgh[po]_[A-Za-z0-9]{20,}\b/,
  /\bgithub_pat_[A-Za-z0-9_]{20,}\b/,
  /\bsk-[A-Za-z0-9]{20,}\b/,
  /\bAKIA[0-9A-Z]{16}\b/,
  /-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----/,
];

function auditFiles(files) {
  const findings = [];
  for (const file of files) {
    if (file.status === "removed") continue;
    const name = file.filename;
    const base = name.split("/").pop();
    if ((base === ".env" || base.startsWith(".env.")) && base !== ".env.example") {
      findings.push(`\`${name}\`: file \`.env\` không được commit`);
    }
    if (/\.(sqlite3|sqlite|db|pem|key)$/i.test(base) || name.startsWith("data/live_logs/")) {
      findings.push(`\`${name}\`: database, khóa hoặc log thô không được commit`);
    }
    for (const line of String(file.patch || "").split("\n")) {
      if (!line.startsWith("+")) continue;
      if (SECRETS.some((re) => re.test(line))) findings.push(`\`${name}\`: nghi có token/secret bị hardcode`);
      if (name.startsWith("lca/") && /\bverify\s*=\s*False\b|ssl\.CERT_NONE/.test(line)) {
        findings.push(`\`${name}\`: tắt xác thực TLS`);
      }
      if (name.startsWith("lca/web/") && /\.innerHTML\s*=/.test(line)) {
        findings.push(`\`${name}\`: gán \`innerHTML\``);
      }
    }
  }
  return [...new Set(findings)];
}

function evaluate({ pr, repoFullName, defaultBranch, files, checkRuns, reviews, reviewerComments, unresolvedThreads }) {
  if (pr.state !== "open" || pr.draft || pr.head?.repo?.full_name !== repoFullName) return { action: "skip" };
  if (pr.base.ref !== defaultBranch) return { action: "skip" };
  if (pr.labels.some((l) => l.name.toLowerCase() === "no-auto-merge")) return { action: "skip" };

  const blocked = [];
  const waiting = [];
  const manual = [];

  for (const [app, name] of REQUIRED_CHECKS) {
    const runs = checkRuns.filter((r) => r.app?.slug === app && r.name === name);
    if (runs.length === 0 || runs.some((r) => r.status !== "completed")) waiting.push(`Chờ check \`${name}\``);
    else if (runs.some((r) => r.conclusion !== "success")) blocked.push(`Check \`${name}\` không đạt`);
  }

  const currentReview = reviews
    .filter((r) => r.user?.login === REVIEWER_LOGIN && r.commit_id === pr.head.sha)
    .sort((a, b) => b.id - a.id)[0];
  if (currentReview?.state !== "APPROVED") waiting.push("Chờ CodeRabbit approve đúng commit hiện tại");

  const bodyFindings = reviews.some(
    (r) => r.user?.login === REVIEWER_LOGIN && r.commit_id === pr.head.sha && BODY_FINDINGS.test(r.body || ""),
  );
  if (bodyFindings || reviewerComments > 0) blocked.push("CodeRabbit có nhận xét trên commit này");
  if (unresolvedThreads > 0) blocked.push(`Còn ${unresolvedThreads} review thread chưa resolve`);

  // Latest approve / request-changes verdict of each person.
  const verdicts = new Map();
  for (const r of [...reviews].sort((a, b) => a.id - b.id)) {
    if (["APPROVED", "CHANGES_REQUESTED", "DISMISSED"].includes(r.state)) verdicts.set(r.user?.login, r.state);
  }
  if ([...verdicts.values()].includes("CHANGES_REQUESTED")) blocked.push("Có người yêu cầu sửa");

  blocked.push(...auditFiles(files));
  if (pr.mergeable === false) blocked.push("Xung đột merge");
  else if (pr.mergeable !== true) waiting.push("GitHub chưa tính xong trạng thái merge");

  const touched = files.flatMap((f) => [f.filename, f.previous_filename]).filter(Boolean);
  const sensitive = [...new Set(touched.filter((n) => PROTECTED.some((re) => re.test(n))))];
  if (sensitive.length) manual.push(`Đụng vùng nhạy cảm: ${sensitive.map((n) => `\`${n}\``).join(", ")}`);
  if (files.length !== pr.changed_files) manual.push("Không đọc được đủ danh sách file");
  if (files.some((f) => f.patch === undefined && f.changes > 0)) manual.push("Có file quá lớn, không quét được diff");

  let action = "merge";
  if (blocked.length) action = "blocked";
  else if (waiting.length) action = "waiting";
  else if (manual.length) action = "manual";
  return { action, reasons: [...blocked, ...waiting, ...manual] };
}

function commentBody(sha, { action, reasons }) {
  const title = {
    merge: "✅ Đạt mọi điều kiện, đang squash-merge.",
    blocked: "❌ Bị chặn.",
    waiting: "⏳ Đang chờ.",
    manual: "👤 Check và CodeRabbit đã đạt. PR này cần người review và tự bấm merge.",
  }[action];
  return [MARKER, `**Merge Gate** · commit \`${sha.slice(0, 7)}\``, title, ...reasons.map((r) => `- ${r}`)].join("\n");
}

async function countUnresolvedThreads(github, owner, repo, number) {
  const query = `query($owner:String!,$repo:String!,$number:Int!,$after:String){
    repository(owner:$owner,name:$repo){pullRequest(number:$number){
      reviewThreads(first:100,after:$after){pageInfo{hasNextPage endCursor} nodes{isResolved}}}}}`;
  let count = 0;
  let after = null;
  do {
    const data = await github.graphql(query, { owner, repo, number, after });
    const threads = data.repository.pullRequest.reviewThreads;
    count += threads.nodes.filter((t) => !t.isResolved).length;
    after = threads.pageInfo.hasNextPage ? threads.pageInfo.endCursor : null;
  } while (after);
  return count;
}

async function gatePullRequest({ github, context, core, number }) {
  const { owner, repo } = context.repo;
  const params = { owner, repo, pull_number: number, per_page: 100 };
  const { data: pr } = await github.rest.pulls.get({ owner, repo, pull_number: number });
  const defaultBranch = context.payload.repository.default_branch;
  const base = { pr, repoFullName: `${owner}/${repo}`, defaultBranch };
  // Cheap exit for drafts, forks, labels and other base branches.
  if (evaluate({ ...base, files: [], checkRuns: [], reviews: [] }).action === "skip") return;

  const files = await github.paginate(github.rest.pulls.listFiles, params);
  const reviews = await github.paginate(github.rest.pulls.listReviews, params);
  const checkRuns = await github.paginate(github.rest.checks.listForRef, {
    owner, repo, ref: pr.head.sha, per_page: 100,
  });
  const comments = await github.paginate(github.rest.pulls.listReviewComments, params);
  const reviewerComments = comments.filter(
    (c) => c.user?.login === REVIEWER_LOGIN && c.original_commit_id === pr.head.sha && !c.in_reply_to_id,
  ).length;
  const unresolvedThreads = await countUnresolvedThreads(github, owner, repo, number);

  const decision = evaluate({ ...base, files, checkRuns, reviews, reviewerComments, unresolvedThreads });
  core.info(`PR #${number}: ${decision.action} ${decision.reasons.join("; ")}`);

  const body = commentBody(pr.head.sha, decision);
  const existing = (await github.paginate(github.rest.issues.listComments, { owner, repo, issue_number: number, per_page: 100 }))
    .find((c) => c.user?.login === BOT_LOGIN && c.body?.startsWith(MARKER));
  if (!existing) await github.rest.issues.createComment({ owner, repo, issue_number: number, body });
  else if (existing.body !== body) await github.rest.issues.updateComment({ owner, repo, comment_id: existing.id, body });

  if (decision.action === "merge") {
    // `sha` makes GitHub refuse the merge if the branch moved after this review.
    await github.rest.pulls.merge({ owner, repo, pull_number: number, sha: pr.head.sha, merge_method: "squash" });
  }
}

async function run({ github, context, core }) {
  const open = await github.paginate(github.rest.pulls.list, { ...context.repo, state: "open", per_page: 100 });
  for (const { number } of open) {
    try {
      await gatePullRequest({ github, context, core, number });
    } catch (err) {
      core.setFailed(`PR #${number}: ${err.message}`);
    }
  }
}

module.exports = { MARKER, REQUIRED_CHECKS, evaluate, run };

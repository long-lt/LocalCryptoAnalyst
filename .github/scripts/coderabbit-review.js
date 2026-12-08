"use strict";

const REVIEWER_LOGIN = "coderabbitai[bot]";
const BODY_FINDINGS = /Actionable comments posted:\**\s*[1-9]|Outside diff range comments|Actionable comments[\s\S]{0,400}(?:Critical|Major|Minor)/i;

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
  for (const file of files || []) {
    if (file.status === "removed") continue;
    const name = file.filename || "";
    const base = name.split("/").pop() || "";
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

const REQUIRED_CHECKS = [
  ["github-actions", "test (ubuntu-latest, 3.12)"],
  ["github-actions", "test (macos-latest, 3.12)"],
  ["github-actions", "test (windows-latest, 3.12)"],
  ["github-actions", "codeql (python)"],
  ["github-actions", "codeql (javascript-typescript)"],
  ["github-actions", "dependency-review"],
  ["github-advanced-security", "CodeQL"],
  ["coderabbitai", "CodeRabbit"],
];

function evaluateForAutoMerge({
  pr,
  repoFullName,
  defaultBranch,
  files,
  checkRuns,
  reviews,
  reviewerComments,
  unresolvedThreads,
}) {
  if (pr.state !== "open" || pr.draft) return { decision: "skip", reasons: ["PR đóng hoặc đang Draft"] };
  if (pr.head?.repo?.full_name !== repoFullName) return { decision: "skip", reasons: ["Không tự động merge PR từ fork ngoài"] };
  if (pr.base?.ref !== defaultBranch) return { decision: "skip", reasons: [`Base branch là ${pr.base?.ref}, không phải ${defaultBranch}`] };
  if ((pr.labels || []).some((l) => String(l.name || "").toLowerCase() === "no-auto-merge")) {
    return { decision: "skip", reasons: ["PR có nhãn no-auto-merge"] };
  }

  const blocked = [];
  const waiting = [];
  const manual = [];

  for (const [app, name] of REQUIRED_CHECKS) {
    const runs = (checkRuns || []).filter((r) => r.app?.slug === app && r.name === name);
    if (runs.length === 0 || runs.some((r) => r.status !== "completed")) {
      waiting.push(`Chờ check \`${name}\``);
    } else if (runs.some((r) => r.conclusion !== "success")) {
      blocked.push(`Check \`${name}\` thất bại`);
    }
  }

  const sha = pr.head.sha;
  const crReviewsOnHead = (reviews || [])
    .filter((r) => r.user?.login === REVIEWER_LOGIN && r.commit_id === sha)
    .sort((a, b) => b.id - a.id);

  const latestCr = crReviewsOnHead[0];
  if (!latestCr) {
    waiting.push("Chờ CodeRabbit hoàn tất review commit hiện tại");
  } else if (latestCr.state === "CHANGES_REQUESTED") {
    blocked.push("CodeRabbit yêu cầu chỉnh sửa (CHANGES_REQUESTED)");
  } else if (latestCr.state !== "APPROVED") {
    waiting.push("Chờ CodeRabbit APPROVED trên commit hiện tại");
  }

  const hasBodyFindings = crReviewsOnHead.some((r) => BODY_FINDINGS.test(r.body || ""));
  if (hasBodyFindings || reviewerComments > 0) {
    blocked.push("CodeRabbit phát hiện vấn đề trên commit hiện tại");
  }
  if (unresolvedThreads > 0) {
    blocked.push(`Còn ${unresolvedThreads} review thread chưa resolve`);
  }

  // Respect latest human/bot CHANGES_REQUESTED verdict unless superseded or dismissed.
  const verdicts = new Map();
  for (const r of [...(reviews || [])].sort((a, b) => a.id - b.id)) {
    if (["APPROVED", "CHANGES_REQUESTED", "DISMISSED"].includes(r.state)) {
      verdicts.set(r.user?.login, r.state);
    }
  }
  if ([...verdicts.values()].includes("CHANGES_REQUESTED")) {
    blocked.push("Còn đánh giá CHANGES_REQUESTED chưa được xử lý");
  }

  const fileList = files || [];
  blocked.push(...auditFiles(fileList));

  if (typeof pr.changed_files === "number" && fileList.length !== pr.changed_files) {
    manual.push("Không đọc đủ danh sách file thay đổi — cần kiểm tra thủ công");
  }
  if (fileList.some((f) => f.patch === undefined && (f.changes || 0) > 0)) {
    manual.push("Có file diff quá lớn không thể quét tự động — cần kiểm tra thủ công");
  }
  const touched = fileList.flatMap((f) => [f.filename, f.previous_filename]).filter(Boolean);
  const sensitive = [...new Set(touched.filter((n) => PROTECTED.some((re) => re.test(n))))];
  if (sensitive.length) {
    manual.push(`Đụng vùng nhạy cảm cần merge thủ công: ${sensitive.map((n) => `\`${n}\``).join(", ")}`);
  }

  if (pr.mergeable === false) blocked.push("PR đang có xung đột merge (CONFLICTING)");
  else if (pr.mergeable !== true) waiting.push("GitHub đang tính trạng thái mergeable");

  if (blocked.length) return { decision: "blocked", reasons: blocked };
  if (waiting.length) return { decision: "waiting", reasons: waiting };
  if (manual.length) return { decision: "manual", reasons: manual };
  return { decision: "merge", reasons: ["0 vấn đề từ CodeRabbit (APPROVED) · tất cả CI & Security checks đều xanh"] };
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

async function inspectPr(github, owner, repo, defaultBranch, number) {
  const params = { owner, repo, pull_number: number, per_page: 100 };
  const { data: pr } = await github.rest.pulls.get({ owner, repo, pull_number: number });
  const files = await github.paginate(github.rest.pulls.listFiles, params);
  const reviews = await github.paginate(github.rest.pulls.listReviews, params);
  const checkRuns = await github.paginate(github.rest.checks.listForRef, {
    owner,
    repo,
    ref: pr.head.sha,
    per_page: 100,
  });
  const comments = await github.paginate(github.rest.pulls.listReviewComments, params);
  const reviewerComments = comments.filter(
    (c) => c.user?.login === REVIEWER_LOGIN && c.original_commit_id === pr.head.sha && !c.in_reply_to_id,
  ).length;
  const unresolvedThreads = await countUnresolvedThreads(github, owner, repo, number);

  const verdict = evaluateForAutoMerge({
    pr,
    repoFullName: `${owner}/${repo}`,
    defaultBranch,
    files,
    checkRuns,
    reviews,
    reviewerComments,
    unresolvedThreads,
  });
  return { pr, verdict, unresolvedThreads, reviewerComments, reviews };
}

async function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function run({ github, context, core }) {
  const { owner, repo } = context.repo;
  const defaultBranch = context.payload.repository?.default_branch || "main";
  const inputs = context.payload.inputs || {};
  const mode = String(inputs.mode || (context.eventName === "workflow_dispatch" ? "review" : "check_only"));
  const autoMerge = String(inputs.auto_merge ?? "true").toLowerCase() !== "false";
  const rawPr = String(inputs.pr_number || "").trim();

  let prNumbers = [];
  if (rawPr) {
    const parsed = Number.parseInt(rawPr, 10);
    if (!Number.isInteger(parsed) || parsed <= 0) {
      throw new Error(`Số PR không hợp lệ: ${rawPr}`);
    }
    prNumbers = [parsed];
  } else {
    const openPrs = await github.paginate(github.rest.pulls.list, {
      owner,
      repo,
      state: "open",
      base: defaultBranch,
      per_page: 100,
    });
    prNumbers = openPrs.filter((p) => !p.draft).map((p) => p.number);
  }

  const rows = [];
  for (const number of prNumbers) {
    let snapshot = await inspectPr(github, owner, repo, defaultBranch, number);
    const { pr } = snapshot;

    if ((mode === "review" || mode === "full_review") && pr.state === "open" && !pr.draft) {
      const prevMaxCrId = (snapshot.reviews || [])
        .filter((r) => r.user?.login === REVIEWER_LOGIN)
        .reduce((max, r) => Math.max(max, Number(r.id) || 0), 0);
      const cmd = mode === "full_review" ? "@coderabbitai full review" : "@coderabbitai review";
      core.info(`Triggering "${cmd}" on PR #${number} (${pr.head.sha.slice(0, 7)})`);
      await github.rest.issues.createComment({ owner, repo, issue_number: number, body: cmd });

      // Wait up to 8 minutes for a NEW CodeRabbit review after our trigger comment.
      for (let attempt = 0; attempt < 16; attempt += 1) {
        await sleep(30_000);
        snapshot = await inspectPr(github, owner, repo, defaultBranch, number);
        const hasNewCrReview = (snapshot.reviews || []).some(
          (r) => r.user?.login === REVIEWER_LOGIN && (Number(r.id) || 0) > prevMaxCrId && r.commit_id === snapshot.pr.head.sha,
        );
        if (hasNewCrReview && snapshot.verdict.decision !== "waiting") break;
      }
    }

    let finalState = snapshot.verdict.decision.toUpperCase();
    let note = snapshot.verdict.reasons.join("; ");

    if (snapshot.verdict.decision === "merge" && autoMerge) {
      try {
        await github.rest.pulls.merge({
          owner,
          repo,
          pull_number: number,
          sha: snapshot.pr.head.sha,
          merge_method: "squash",
        });
        finalState = "MERGED";
        note = "Đã tự động squash-merge (0 vấn đề từ CodeRabbit & CI xanh)";
        core.info(`Auto-merged PR #${number}`);
      } catch (err) {
        finalState = "MERGE_FAILED";
        note = `Không thể auto-merge: ${err.message}`;
        core.warning(`PR #${number}: ${note}`);
      }
    } else if (snapshot.verdict.decision === "merge" && !autoMerge) {
      finalState = "READY";
      note = "Đạt đủ điều kiện merge (auto_merge đang tắt)";
    }

    rows.push({
      number,
      sha: snapshot.pr.head.sha.slice(0, 7),
      state: finalState,
      note,
    });
  }

  const summaryLines = [
    "## CodeRabbit Review & Auto-Merge Summary",
    "",
    `- **Mode:** \`${mode}\` · **Auto-Merge:** \`${autoMerge}\``,
    "",
    "| PR | Commit | Trạng thái | Chi tiết |",
    "|---|---|---|---|",
    ...(rows.length
      ? rows.map((r) => `| #${r.number} | \`${r.sha}\` | **${r.state}** | ${r.note} |`)
      : ["| — | — | SKIP | Không có PR mở nào phù hợp |"]),
  ];
  await core.summary.addRaw(summaryLines.join("\n")).write();
}

module.exports = { evaluateForAutoMerge, run };

"use strict";

const { execFileSync } = require("node:child_process");
const fs = require("node:fs");
const path = require("node:path");

const MARKER_PREFIX = "<!-- branch-pr-review-merge";
const COPILOT_LOGINS = new Set([
  "copilot-pull-request-reviewer[bot]",
  "copilot-pull-request-reviewer",
]);

const SECRET_PATTERNS = [
  { rule: "github-classic-token", re: /\bgh[po]_[A-Za-z0-9]{20,}\b/ },
  { rule: "github-fine-grained-token", re: /\bgithub_pat_[A-Za-z0-9_]{20,}\b/ },
  { rule: "api-secret-key", re: /\bsk-[A-Za-z0-9]{20,}\b/ },
  { rule: "aws-access-key", re: /\bAKIA[0-9A-Z]{16}\b/ },
  { rule: "private-key-header", re: /-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----/ },
];

const SECRET_ALLOWLIST_FILES = new Set([
  ".github/scripts/branch-pr-reviewer.js",
  "tests/test_branch_pr_reviewer.mjs",
]);

function markerForSha(sha) {
  return `${MARKER_PREFIX} sha:${sha || "HEAD"} -->`;
}

function shortSha(sha) {
  return typeof sha === "string" && sha.length >= 7 ? sha.slice(0, 7) : sha || "HEAD";
}

function isCopilotLogin(login) {
  return typeof login === "string" && COPILOT_LOGINS.has(login.trim().toLowerCase());
}

function hasReviewedShaComment(comments, sha) {
  if (!Array.isArray(comments) || !sha) return false;
  const target = markerForSha(sha);
  return comments.some((c) => typeof c?.body === "string" && c.body.includes(target));
}

function isSensitiveFile(filePath) {
  const norm = String(filePath || "").replace(/\\/g, "/");
  const base = path.posix.basename(norm);
  if ((base === ".env" || base.startsWith(".env.")) && base !== ".env.example") {
    return { rule: "sensitive-env-file", message: "Không được commit file `.env` chứa bí mật lên Git." };
  }
  if (/\.(sqlite3|sqlite|db|pem|key)$/i.test(base)) {
    return { rule: "sensitive-binary-or-key", message: "Không được commit file database/khóa (`.sqlite3`/`.db`/`.pem`/`.key`)." };
  }
  if (norm.startsWith("data/live_logs/")) {
    return { rule: "live-log-artifact", message: "Không được commit dữ liệu log thô trong `data/live_logs/`." };
  }
  return null;
}

function auditDiffLines(diffText, changedFiles = []) {
  const findings = [];
  for (const file of changedFiles) {
    const issue = isSensitiveFile(file);
    if (issue) {
      findings.push({ severity: "high", file, line: null, rule: issue.rule, message: issue.message });
    }
  }

  let currentFile = "";
  let currentLine = 0;

  for (const rawLine of String(diffText || "").split(/\r?\n/)) {
    if (rawLine.startsWith("diff --git ")) {
      const match = /^diff --git a\/.+ b\/(.+)$/.exec(rawLine);
      currentFile = match ? match[1].trim() : "";
      currentLine = 0;
      continue;
    }
    if (rawLine.startsWith("@@ ")) {
      const hunk = /\+(\d+)(?:,\d+)?/.exec(rawLine);
      currentLine = hunk ? Number(hunk[1]) - 1 : 0;
      continue;
    }
    if (!rawLine.startsWith("+") || rawLine.startsWith("+++ ")) {
      continue;
    }

    currentLine += 1;
    const content = rawLine.slice(1);

    if (!SECRET_ALLOWLIST_FILES.has(currentFile)) {
      for (const pat of SECRET_PATTERNS) {
        if (pat.re.test(content)) {
          findings.push({
            severity: "high",
            file: currentFile,
            line: currentLine,
            rule: pat.rule,
            message: "Phát hiện chuỗi nghi ngờ là token / secret / private key bị hardcode.",
          });
          break;
        }
      }
    }

    if (currentFile.startsWith("lca/")) {
      if (/\bverify\s*=\s*False\b|ssl\.CERT_NONE/.test(content)) {
        findings.push({
          severity: "high",
          file: currentFile,
          line: currentLine,
          rule: "tls-verify-disabled",
          message: "Không được tắt xác thực chứng chỉ TLS (`verify=False` hoặc `ssl.CERT_NONE`) trong `lca/`.",
        });
      }
      if (currentFile === "lca/config.py" && /live_trading_armed\s*:\s*bool\s*=\s*True\b/.test(content)) {
        findings.push({
          severity: "high",
          file: currentFile,
          line: currentLine,
          rule: "fail-open-live-arm",
          message: "`live_trading_armed` phải giữ mặc định fail-closed là `False`.",
        });
      }
      if (currentFile.startsWith("lca/web/") && currentFile.endsWith(".js") && /\.innerHTML\s*=/.test(content)) {
        findings.push({
          severity: "high",
          file: currentFile,
          line: currentLine,
          rule: "dom-xss-innerhtml",
          message: "Tránh gán `.innerHTML =` trong frontend (`lca/web/`); hãy dùng `textContent` hoặc DOM helpers.",
        });
      }
    }
  }

  return findings;
}

function runCommandSafe(cmd, args, cwd, extraEnv = {}) {
  try {
    const out = execFileSync(cmd, args, {
      cwd,
      encoding: "utf8",
      stdio: ["ignore", "pipe", "pipe"],
      env: { ...process.env, ...extraEnv },
      maxBuffer: 10 * 1024 * 1024,
    });
    return { ok: true, output: String(out || "").trim() };
  } catch (err) {
    const combined = [err.stdout, err.stderr, err.message].filter(Boolean).join("\n").trim();
    const tail = combined.split(/\r?\n/).slice(-15).join("\n");
    return { ok: false, output: tail };
  }
}

function listFilesByExt(dir, ext) {
  if (!fs.existsSync(dir)) return [];
  return fs.readdirSync(dir)
    .filter((f) => f.endsWith(ext))
    .map((f) => path.join(path.relative(process.cwd(), dir) || ".", f));
}

function runLocalReviewChecks({ cwd, baseRef, pythonBin = "python" }) {
  const diffFilesRes = runCommandSafe("git", ["diff", "--name-only", `${baseRef}...HEAD`], cwd);
  const changedFiles = diffFilesRes.ok && diffFilesRes.output
    ? diffFilesRes.output.split(/\r?\n/).map((s) => s.trim()).filter(Boolean)
    : [];

  const diffTextRes = runCommandSafe("git", ["diff", "-U0", `${baseRef}...HEAD`], cwd);
  const findings = auditDiffLines(diffTextRes.ok ? diffTextRes.output : "", changedFiles);

  const existingPy = changedFiles.filter((f) => f.endsWith(".py") && fs.existsSync(path.join(cwd, f)));
  const pyCompile = existingPy.length
    ? runCommandSafe(pythonBin, ["-m", "py_compile", ...existingPy], cwd)
    : { ok: true, output: "Không có file Python thay đổi." };

  const webDir = path.join(cwd, "lca", "web");
  const webJsFiles = fs.existsSync(webDir)
    ? fs.readdirSync(webDir).filter((f) => f.endsWith(".js")).map((f) => path.join("lca", "web", f))
    : [];
  const changedJs = changedFiles.filter((f) => /\.(js|mjs)$/.test(f) && fs.existsSync(path.join(cwd, f)));
  const allJs = [...new Set([...webJsFiles, ...changedJs])];
  let jsCheck = { ok: true, output: `Đã kiểm tra ${allJs.length} file JS.` };
  for (const jsFile of allJs) {
    const res = runCommandSafe("node", ["--check", jsFile], cwd);
    if (!res.ok) {
      jsCheck = { ok: false, output: `${jsFile}: ${res.output}` };
      break;
    }
  }

  const pytest = fs.existsSync(path.join(cwd, "tests"))
    ? runCommandSafe(pythonBin, ["-m", "pytest", "-q"], cwd, { PYTHONPATH: cwd })
    : { ok: true, output: "Không có thư mục tests/." };

  const testsDir = path.join(cwd, "tests");
  const mjsFiles = fs.existsSync(testsDir)
    ? fs.readdirSync(testsDir).filter((f) => f.endsWith(".mjs")).map((f) => path.join("tests", f))
    : [];
  const nodeTests = mjsFiles.length
    ? runCommandSafe("node", ["--test", ...mjsFiles], cwd)
    : { ok: true, output: "Không có file tests/*.mjs." };

  const ok = findings.length === 0 && pyCompile.ok && jsCheck.ok && pytest.ok && nodeTests.ok;
  return {
    ok,
    changedFilesCount: changedFiles.length,
    findings,
    checks: { pyCompile, jsCheck, pytest, nodeTests },
  };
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
      const login = thread?.comments?.nodes?.[0]?.author?.login;
      if (!thread?.isResolved && isCopilotLogin(login)) {
        unresolved += 1;
      }
    }
    if (!threads.pageInfo?.hasNextPage || !threads.pageInfo?.endCursor) break;
    after = threads.pageInfo.endCursor;
  }
  return unresolved;
}

async function upsertBranchReviewComment({ github, owner, repo, pullNumber, body }) {
  const comments = await github.paginate(github.rest.issues.listComments, {
    owner,
    repo,
    issue_number: pullNumber,
    per_page: 100,
  });
  const existing = comments.find((c) => typeof c?.body === "string" && c.body.includes(MARKER_PREFIX));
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

function buildDecisionPayload({ pr, owner, repo, report, unresolvedCopilotThreads = 0 }) {
  if (!pr || pr.state !== "open" || pr.merged) {
    return { action: "skip", merged: false, comment: null, reason: "PR không còn mở hoặc đã merge." };
  }
  if (pr.draft) {
    return { action: "skip", merged: false, comment: null, reason: "PR đang ở trạng thái Draft." };
  }
  if (!pr.head?.repo?.full_name || pr.head.repo.full_name !== `${owner}/${repo}`) {
    return { action: "skip", merged: false, comment: null, reason: "Bỏ qua PR từ fork bên ngoài." };
  }
  if ((pr.labels || []).some((l) => l && String(l.name).toLowerCase() === "no-auto-merge")) {
    return { action: "skip", merged: false, comment: null, reason: "PR có nhãn no-auto-merge." };
  }

  const sha = pr.head?.sha || "";
  const shaLabel = shortSha(sha);
  const marker = markerForSha(sha);
  const blockers = [];

  for (const f of report?.findings || []) {
    const loc = f.line ? `\`${f.file}:${f.line}\`` : `\`${f.file}\``;
    blockers.push(`- **[${f.rule}]** ${loc}: ${f.message}`);
  }
  if (report?.checks?.pyCompile && !report.checks.pyCompile.ok) {
    blockers.push(`- **py_compile lỗi:**\n\`\`\`\n${report.checks.pyCompile.output}\n\`\`\``);
  }
  if (report?.checks?.jsCheck && !report.checks.jsCheck.ok) {
    blockers.push(`- **JS syntax check lỗi:**\n\`\`\`\n${report.checks.jsCheck.output}\n\`\`\``);
  }
  if (report?.checks?.pytest && !report.checks.pytest.ok) {
    blockers.push(`- **pytest thất bại:**\n\`\`\`\n${report.checks.pytest.output}\n\`\`\``);
  }
  if (report?.checks?.nodeTests && !report.checks.nodeTests.ok) {
    blockers.push(`- **node --test thất bại:**\n\`\`\`\n${report.checks.nodeTests.output}\n\`\`\``);
  }
  if (unresolvedCopilotThreads > 0) {
    blockers.push(`- Còn **${unresolvedCopilotThreads}** review thread của Copilot chưa được resolve.`);
  }
  if (pr.mergeable === false || pr.mergeable_state === "dirty") {
    blockers.push(`- PR đang có xung đột merge (conflict) vào nhánh \`${pr.base?.ref || "target"}\`.`);
  }

  if (blockers.length > 0) {
    return {
      action: "blocked",
      merged: false,
      comment: [
        marker,
        `❌ **Branch PR Auto Review (\`${shaLabel}\` → \`${pr.base?.ref || "target"}\`) phát hiện vấn đề — tạm dừng merge:**`,
        blockers.join("\n"),
        "Vui lòng sửa các mục trên và push commit mới để Action tự động review & merge lại.",
      ].join("\n\n"),
    };
  }

  return {
    action: "merged",
    merged: true,
    comment: [
      marker,
      `✅ **Branch PR Auto Review OK** cho commit \`${shaLabel}\` → \`${pr.base?.ref || "target"}\` (${report?.changedFilesCount ?? 0} file thay đổi):`,
      "- Static security & safety diff review: **0 vấn đề**",
      "- `py_compile`, `node --check`, `pytest` & `node --test`: **Pass**",
      "- Copilot review threads & mergeability: **Sạch**",
      "Đang tự động squash-merge PR.",
    ].join("\n"),
  };
}

async function applyBranchPrReviewDecision({ github, context, core, pr, report, unresolvedCopilotThreads = 0 }) {
  const { owner, repo } = context.repo;
  const decision = buildDecisionPayload({ pr, owner, repo, report, unresolvedCopilotThreads });
  if (decision.action === "skip") {
    core.info(`Bỏ qua PR #${pr?.number}: ${decision.reason}`);
    return decision;
  }

  if (decision.comment) {
    await upsertBranchReviewComment({
      github,
      owner,
      repo,
      pullNumber: pr.number,
      body: decision.comment,
    });
  }

  if (decision.action === "merged") {
    try {
      await github.rest.pulls.merge({
        owner,
        repo,
        pull_number: pr.number,
        sha: pr.head.sha,
        merge_method: "squash",
      });
      core.info(`Đã tự động squash-merge PR #${pr.number} vào ${pr.base?.ref}.`);
    } catch (err) {
      core.info(`Không thể merge ngay PR #${pr.number} (${err.status || "error"}): ${err.message}`);
      return { action: "merge_deferred", merged: false, error: err.message, comment: decision.comment };
    }
  } else {
    core.info(`PR #${pr.number} chưa đủ điều kiện merge (${decision.action}).`);
  }

  return decision;
}

function parseCliArgs(argv) {
  const args = {};
  for (let i = 0; i < argv.length; i += 1) {
    if (argv[i] === "--base" && argv[i + 1]) {
      args.base = argv[i + 1];
      i += 1;
    } else if (argv[i] === "--out" && argv[i + 1]) {
      args.out = argv[i + 1];
      i += 1;
    } else if (argv[i] === "--python" && argv[i + 1]) {
      args.python = argv[i + 1];
      i += 1;
    }
  }
  return args;
}

if (require.main === module) {
  const cli = parseCliArgs(process.argv.slice(2));
  const report = runLocalReviewChecks({
    cwd: process.cwd(),
    baseRef: cli.base || "origin/main",
    pythonBin: cli.python || "python",
  });
  const json = JSON.stringify(report, null, 2);
  if (cli.out) {
    fs.writeFileSync(cli.out, json, "utf8");
  } else {
    process.stdout.write(`${json}\n`);
  }
}

module.exports = {
  MARKER_PREFIX,
  markerForSha,
  isCopilotLogin,
  hasReviewedShaComment,
  auditDiffLines,
  runLocalReviewChecks,
  countUnresolvedCopilotThreads,
  buildDecisionPayload,
  applyBranchPrReviewDecision,
};

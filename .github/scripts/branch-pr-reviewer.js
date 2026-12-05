"use strict";

const { execFileSync } = require("node:child_process");
const fs = require("node:fs");
const path = require("node:path");

const MARKER_PREFIX = "<!-- branch-pr-review-merge";
const MAX_AI_DIFF_CHARS = 36_000;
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

function parseAiReviewResponse(rawContent) {
  const cleaned = String(rawContent || "")
    .trim()
    .replace(/^```(?:json)?\s*/i, "")
    .replace(/\s*```$/, "")
    .trim();
  const parsed = JSON.parse(cleaned);
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
    throw new Error("AI review JSON phải là object.");
  }
  let verdict = String(parsed.verdict || "").trim().toUpperCase();
  if (verdict !== "APPROVE" && verdict !== "CHANGES_REQUESTED") {
    throw new Error(`Giá trị verdict không hợp lệ: ${verdict || "(trống)"}`);
  }
  const issues = (Array.isArray(parsed.issues) ? parsed.issues : [])
    .map((item) => {
      if (!item || typeof item !== "object") return null;
      const comment = String(item.comment || "").trim();
      if (!comment) return null;
      const rawSev = String(item.severity || "medium").trim().toLowerCase();
      const severity = rawSev === "high" || rawSev === "medium" || rawSev === "low" ? rawSev : "medium";
      const lineNum = Number(item.line);
      return {
        file: String(item.file || "unknown").trim() || "unknown",
        line: Number.isInteger(lineNum) && lineNum > 0 ? lineNum : null,
        severity,
        comment,
      };
    })
    .filter(Boolean);

  if (verdict === "APPROVE" && issues.some((i) => i.severity === "high" || i.severity === "medium")) {
    verdict = "CHANGES_REQUESTED";
  }
  const summary = String(parsed.summary || "").trim()
    || (verdict === "APPROVE" ? "Thay đổi rõ ràng, không phát hiện lỗi logic hoặc rủi ro an toàn." : "Phát hiện vấn đề cần chỉnh sửa trước khi merge.");
  return { verdict, summary, issues };
}

function buildAiPrompt({ prTitle, baseRef, headRef, diffStat, diffText, changedFiles }) {
  let truncatedDiff = String(diffText || "");
  let note = "";
  if (truncatedDiff.length > MAX_AI_DIFF_CHARS) {
    truncatedDiff = truncatedDiff.slice(0, MAX_AI_DIFF_CHARS);
    note = `\n\n[Lưu ý: diff đã được cắt bớt ở ${MAX_AI_DIFF_CHARS} ký tự; hãy đánh giá trên phần diff hiển thị và diff --stat.]`;
  }
  const system = [
    "Bạn là Senior Code Reviewer cho dự án LocalCryptoAnalyst (Bot giao dịch Binance USD-M Futures bằng Python FastAPI/SQLite + Vanilla JS + GitHub Actions).",
    "Nhiệm vụ: Review diff PR để tìm lỗi logic thực sự, lỗ hổng bảo mật, race condition, vi phạm fail-closed (live_trading_armed=false, STOP_MARKET rollback, Kill Switch, TLS verify), mock data giả trong lca/, hoặc lỗi XSS.",
    "KHÔNG bắt lỗi format/style nhỏ nhặt khi code đã đúng và an toàn.",
    "Trả lời DUY NHẤT bằng JSON hợp lệ đúng schema:",
    '{"verdict":"APPROVE"|"CHANGES_REQUESTED","summary":"Tóm tắt ngắn gọn bằng tiếng Việt","issues":[{"file":"path","line":1,"severity":"high"|"medium"|"low","comment":"Mô tả lỗi cụ thể và cách sửa bằng tiếng Việt"}]}',
    "Nếu PR an toàn và không có lỗi medium/high, trả về verdict \"APPROVE\" và issues: [].",
  ].join("\n");

  const user = [
    `PR Title: ${prTitle || "(không tiêu đề)"}`,
    `Branch: ${headRef || "HEAD"} -> ${baseRef || "base"}`,
    `Changed files (${changedFiles.length}): ${changedFiles.join(", ") || "(none)"}`,
    "",
    "Diff stat:",
    diffStat || "(empty)",
    "",
    "Unified diff:",
    truncatedDiff || "(empty)",
    note,
  ].join("\n");

  return [
    { role: "system", content: system },
    { role: "user", content: user },
  ];
}

function resolveAiProvider(env = process.env, overrides = {}) {
  const safeEnv = env || {};
  const model = String(overrides.model || safeEnv.AI_REVIEW_MODEL || "").trim();

  const geminiKey = String(overrides.geminiApiKey || safeEnv.GEMINI_API_KEY || "").trim();
  if (geminiKey) {
    return {
      provider: "gemini",
      apiKey: geminiKey,
      models: [...new Set([model, "gemini-2.5-flash", "gemini-2.0-flash"].filter(Boolean))],
    };
  }

  const openaiKey = String(overrides.openaiApiKey || safeEnv.OPENAI_API_KEY || "").trim();
  if (openaiKey) {
    return {
      provider: "openai",
      apiKey: openaiKey,
      endpoint: "https://api.openai.com/v1/chat/completions",
      models: [...new Set([model, "gpt-4.1-mini", "gpt-4o-mini"].filter(Boolean))],
    };
  }

  const openrouterKey = String(overrides.openrouterApiKey || safeEnv.OPENROUTER_API_KEY || "").trim();
  if (openrouterKey) {
    return {
      provider: "openrouter",
      apiKey: openrouterKey,
      endpoint: "https://openrouter.ai/api/v1/chat/completions",
      models: [...new Set([model, "openai/gpt-4.1-mini", "openai/gpt-4o-mini"].filter(Boolean))],
    };
  }

  const customKey = String(overrides.customApiKey || safeEnv.AI_API_KEY || "").trim();
  const customEndpoint = String(overrides.endpoint || safeEnv.AI_API_BASE_URL || "").trim();
  if (customKey && customEndpoint) {
    return {
      provider: "custom",
      apiKey: customKey,
      endpoint: customEndpoint,
      models: [...new Set([model, "gpt-4o-mini"].filter(Boolean))],
    };
  }

  return null;
}

async function runAiDiffReview({
  cwd,
  baseRef,
  prTitle = "",
  headRef = "",
  env = process.env,
  requireAi = false,
  model = "",
  endpoint = "",
  fetchImpl = globalThis.fetch,
  ...keyOverrides
}) {
  const providerConfig = resolveAiProvider(env, { model, endpoint, ...keyOverrides });
  if (!providerConfig) {
    if (requireAi) {
      return {
        ok: false,
        skipped: false,
        verdict: "ERROR",
        provider: null,
        model: null,
        summary: "REQUIRE_AI_REVIEW=true nhưng chưa cấu hình GEMINI_API_KEY / OPENAI_API_KEY / OPENROUTER_API_KEY.",
        issues: [],
        error: "Missing AI API key",
      };
    }
    return {
      ok: true,
      skipped: true,
      verdict: "SKIPPED",
      provider: null,
      model: null,
      summary: "Chưa cấu hình secret AI (thêm `GEMINI_API_KEY`, `OPENAI_API_KEY` hoặc `OPENROUTER_API_KEY` trong Settings → Secrets → Actions để bật AI review).",
      issues: [],
    };
  }
  if (typeof fetchImpl !== "function") {
    return {
      ok: false,
      skipped: false,
      verdict: "ERROR",
      provider: providerConfig.provider,
      model: null,
      summary: "Môi trường Node hiện tại không hỗ trợ fetch cho AI review.",
      issues: [],
      error: "Missing fetch",
    };
  }

  const filesRes = runCommandSafe("git", ["diff", "--name-only", `${baseRef}...HEAD`], cwd);
  const changedFiles = filesRes.ok && filesRes.output
    ? filesRes.output.split(/\r?\n/).map((s) => s.trim()).filter(Boolean)
    : [];
  const statRes = runCommandSafe("git", ["diff", "--stat", `${baseRef}...HEAD`], cwd);
  const diffRes = runCommandSafe(
    "git",
    ["diff", "-U3", `${baseRef}...HEAD`, "--", ".", ":!*.lock", ":!*package-lock.json"],
    cwd,
  );
  const diffStat = statRes.ok ? statRes.output : "";
  const diffText = diffRes.ok ? diffRes.output : "";

  if (!diffStat && !diffText && changedFiles.length === 0) {
    return {
      ok: true,
      skipped: false,
      verdict: "APPROVE",
      provider: providerConfig.provider,
      model: "none",
      summary: "Không có thay đổi mã nguồn nào trong diff.",
      issues: [],
    };
  }

  const messages = buildAiPrompt({ prTitle, baseRef, headRef, diffStat, diffText, changedFiles });
  let lastError = "Unknown error";

  for (const candidateModel of providerConfig.models) {
    try {
      let response;
      if (providerConfig.provider === "gemini") {
        const url = `https://generativelanguage.googleapis.com/v1beta/models/${encodeURIComponent(candidateModel)}:generateContent`;
        response = await fetchImpl(url, {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "x-goog-api-key": providerConfig.apiKey,
          },
          body: JSON.stringify({
            systemInstruction: { parts: [{ text: messages[0].content }] },
            contents: [{ role: "user", parts: [{ text: messages[1].content }] }],
            generationConfig: {
              temperature: 0.1,
              maxOutputTokens: 1200,
              responseMimeType: "application/json",
            },
          }),
        });
      } else {
        response = await fetchImpl(providerConfig.endpoint, {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            Authorization: `Bearer ${providerConfig.apiKey}`,
          },
          body: JSON.stringify({
            model: candidateModel,
            messages,
            temperature: 0.1,
            max_tokens: 1200,
            response_format: { type: "json_object" },
          }),
        });
      }

      if (!response.ok) {
        const errBody = await response.text().catch(() => "");
        lastError = `HTTP ${response.status} (${providerConfig.provider}/${candidateModel}): ${errBody.slice(0, 220)}`;
        if (response.status === 400 || response.status === 404 || response.status === 429) {
          continue;
        }
        break;
      }

      const data = await response.json();
      const rawContent = providerConfig.provider === "gemini"
        ? (data?.candidates?.[0]?.content?.parts || []).map((p) => p?.text || "").join("")
        : data?.choices?.[0]?.message?.content;
      const parsed = parseAiReviewResponse(rawContent);
      return {
        ok: true,
        skipped: false,
        provider: providerConfig.provider,
        model: candidateModel,
        ...parsed,
      };
    } catch (err) {
      lastError = `${providerConfig.provider}/${candidateModel}: ${err.message}`;
    }
  }

  return {
    ok: false,
    skipped: false,
    verdict: "ERROR",
    provider: providerConfig.provider,
    model: providerConfig.models[0] || null,
    summary: "Không thể hoàn tất AI Code Review.",
    issues: [],
    error: lastError,
  };
}

async function runFullReviewChecks({
  cwd,
  baseRef,
  pythonBin = "python",
  enableAiReview = false,
  requireAi = false,
  prTitle = "",
  headRef = "",
  env = process.env,
  endpoint = "",
  model = "",
  fetchImpl = globalThis.fetch,
}) {
  const report = runLocalReviewChecks({ cwd, baseRef, pythonBin });
  if (enableAiReview) {
    const aiReview = await runAiDiffReview({
      cwd,
      baseRef,
      prTitle,
      headRef,
      env,
      requireAi,
      endpoint,
      model,
      fetchImpl,
    });
    report.aiReview = aiReview;
    report.ok = report.ok && Boolean(aiReview.ok && (aiReview.verdict === "APPROVE" || aiReview.verdict === "SKIPPED"));
  }
  return report;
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
  if (report?.aiReview) {
    if (!report.aiReview.ok) {
      blockers.push(`- **AI Code Review lỗi (${report.aiReview.error || "API error"}):** ${report.aiReview.summary}`);
    } else if (!report.aiReview.skipped && report.aiReview.verdict !== "APPROVE") {
      const label = [report.aiReview.provider, report.aiReview.model].filter(Boolean).join("/") || "AI";
      blockers.push(`- **AI Code Review (\`${label}\`) yêu cầu chỉnh sửa:** ${report.aiReview.summary}`);
      for (const issue of report.aiReview.issues || []) {
        const loc = issue.line ? `\`${issue.file}:${issue.line}\`` : `\`${issue.file}\``;
        blockers.push(`  - **[AI ${issue.severity}]** ${loc}: ${issue.comment}`);
      }
    }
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

  const lines = [
    marker,
    `✅ **Branch PR Auto Review OK** cho commit \`${shaLabel}\` → \`${pr.base?.ref || "target"}\` (${report?.changedFilesCount ?? 0} file thay đổi):`,
    "- Static security & safety diff review: **0 vấn đề**",
    "- `py_compile`, `node --check`, `pytest` & `node --test`: **Pass**",
  ];
  if (report?.aiReview) {
    if (report.aiReview.skipped) {
      lines.push(`- AI Code Review: **Chưa bật** — ${report.aiReview.summary}`);
    } else {
      const label = [report.aiReview.provider, report.aiReview.model].filter(Boolean).join("/") || "AI";
      lines.push(`- AI Code Review (\`${label}\`): **APPROVE** — ${report.aiReview.summary}`);
    }
  }
  lines.push("- Copilot review threads & mergeability: **Sạch**");
  lines.push("Đang tự động squash-merge PR.");

  return {
    action: "merged",
    merged: true,
    comment: lines.join("\n"),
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
    } else if (argv[i] === "--ai") {
      args.ai = true;
    } else if (argv[i] === "--title" && argv[i + 1]) {
      args.title = argv[i + 1];
      i += 1;
    } else if (argv[i] === "--head" && argv[i + 1]) {
      args.head = argv[i + 1];
      i += 1;
    } else if (argv[i] === "--model" && argv[i + 1]) {
      args.model = argv[i + 1];
      i += 1;
    } else if (argv[i] === "--require-ai") {
      args.requireAi = true;
    }
  }
  return args;
}

if (require.main === module) {
  const cli = parseCliArgs(process.argv.slice(2));
  (async () => {
    const report = await runFullReviewChecks({
      cwd: process.cwd(),
      baseRef: cli.base || "origin/main",
      pythonBin: cli.python || "python",
      enableAiReview: Boolean(cli.ai),
      requireAi: Boolean(cli.requireAi || process.env.REQUIRE_AI_REVIEW === "true"),
      prTitle: cli.title || "",
      headRef: cli.head || "",
      env: process.env,
      model: cli.model || process.env.AI_REVIEW_MODEL || "",
    });
    const json = JSON.stringify(report, null, 2);
    if (cli.out) {
      fs.writeFileSync(cli.out, json, "utf8");
    } else {
      process.stdout.write(`${json}\n`);
    }
  })().catch((err) => {
    process.stderr.write(`${err?.stack || err}\n`);
    process.exit(1);
  });
}

module.exports = {
  MARKER_PREFIX,
  markerForSha,
  isCopilotLogin,
  hasReviewedShaComment,
  auditDiffLines,
  parseAiReviewResponse,
  buildAiPrompt,
  resolveAiProvider,
  runAiDiffReview,
  runLocalReviewChecks,
  runFullReviewChecks,
  countUnresolvedCopilotThreads,
  buildDecisionPayload,
  applyBranchPrReviewDecision,
};

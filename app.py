#!/usr/bin/env python3
"""Snowglobe Repo Doctor — a personal agent on a Fly.io Sprite.

Audits a GitHub repo through the Sprites GitHub connector (the token never
enters the Sprite) and turns the findings into a fix-it report. Falls back
to the public GitHub API when the connector is not set up yet, so the demo
always produces a report. Stdlib only.
"""
import html
import json
import os
import re
import urllib.error
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

PORT = int(os.environ.get("PORT", "8080"))
GATEWAYS = ["http://sprite.internal/v1/gateway", "https://api.sprites.dev/v1/gateway"]
SECRET_PATTERNS = [
    (r"AKIA[0-9A-Z]{16}", "AWS access key id"),
    (r"gh[pousr]_[A-Za-z0-9_]{30,}", "GitHub token"),
    (r"sk-[A-Za-z0-9]{32,}", "OpenAI-style secret key"),
    (r"-----BEGIN (RSA |EC |OPENSSH )?PRIVATE KEY-----", "private key block"),
    (r"xox[baprs]-[A-Za-z0-9-]{10,}", "Slack token"),
]
LAST_REPORT = {"md": "", "repo": ""}


def http_json(url, method="GET", body=None, timeout=25):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Accept": "application/json",
        "Content-Type": "application/json",
        "User-Agent": "snowglobe-repo-doctor",
    })
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


def discover_connectors():
    """Ask the Sprites gateway which connectors this Sprite may use."""
    for base in GATEWAYS:
        try:
            data = http_json(base + "/list", timeout=6)
        except Exception:
            continue
        found = {}
        for conn in data.get("connections", []):
            provider = (conn.get("provider") or "").lower()
            if provider and conn.get("gateway_base_url"):
                found[provider] = conn["gateway_base_url"].rstrip("/")
        if found:
            return found
    return {}


def github_get(path, connectors):
    """GitHub API via connector gateway when available, else public API."""
    if "github" in connectors:
        return http_json(connectors["github"] + path), "Sprites GitHub connector"
    return http_json("https://api.github.com" + path), "public GitHub API (connector not set up yet)"


def audit(repo):
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo or ""):
        raise ValueError("Use owner/repo format, e.g. himunali/Repo-agentic-exorcist")
    connectors = discover_connectors()
    meta, source = github_get(f"/repos/{repo}", connectors)
    branch = meta.get("default_branch", "main")
    tree, _ = github_get(f"/repos/{repo}/git/trees/{branch}?recursive=1", connectors)
    paths = [t["path"] for t in tree.get("tree", []) if t.get("type") == "blob"]
    lower = [p.lower() for p in paths]

    findings = []  # (severity, title, detail)
    def add(sev, title, detail):
        findings.append({"severity": sev, "title": title, "detail": detail})

    readme = next((p for p in paths if p.lower().startswith("readme")), None)
    if not readme:
        add("high", "No README", "Visitors land with zero context. Add a README with what/why/how-to-run.")
    elif meta.get("size", 0) and len(paths) > 50:
        add("low", "README exists", f"{readme} present in a {len(paths)}-file repo — keep it current.")
    if not any(p.startswith(("license", "licence", "copying")) for p in lower):
        add("medium", "No license file", "Without a license, nobody may legally reuse the code.")
    if not any(re.search(r"(^|/)(tests?|spec|__tests__)/|(_test|\.test|\.spec)\.", p) for p in lower):
        add("high", "No tests found", "No test files detected. Even 3 smoke tests beat none.")
    if not any(p.startswith(".github/workflows/") for p in lower):
        add("medium", "No CI workflow", "No .github/workflows — nothing runs checks on push.")
    if any(p == ".env" or p.endswith("/.env") for p in lower):
        add("critical", ".env committed", "A real .env file is in the repo. Rotate everything in it, then gitignore it.")
    dep_files = [p for p in paths if os.path.basename(p) in
                 ("package.json", "requirements.txt", "pyproject.toml", "go.mod", "Cargo.toml", "Gemfile")]
    if dep_files and not any(os.path.basename(p) in
                             ("package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock", "Cargo.lock", "go.sum")
                             for p in paths):
        add("medium", "Dependencies without a lockfile", f"{', '.join(dep_files)} present but no lockfile — builds are not reproducible.")
    pushed = meta.get("pushed_at")
    if pushed:
        days = (datetime.now(timezone.utc) - datetime.fromisoformat(pushed.replace("Z", "+00:00"))).days
        if days > 180:
            add("low", "Stale repo", f"Last push {days} days ago. Archive it or give it a heartbeat commit.")
    if meta.get("open_issues_count", 0) > 20:
        add("low", "Issue pile-up", f"{meta['open_issues_count']} open issues/PRs — triage the oldest ten.")

    # Scan a few small text files for committed secrets (paths only in report).
    scanned = 0
    for p in paths:
        if scanned >= 12:
            break
        if not re.search(r"\.(py|js|ts|json|ya?ml|toml|env|txt|md|cfg|ini)$", p.lower()):
            continue
        try:
            blob, _ = github_get(f"/repos/{repo}/contents/{p}", connectors)
            import base64
            text = base64.b64decode(blob.get("content", "")).decode("utf-8", "replace")
        except Exception:
            continue
        scanned += 1
        for pattern, label in SECRET_PATTERNS:
            if re.search(pattern, text):
                add("critical", f"Possible {label} committed", f"Pattern matched in {p}. Rotate it now; history keeps copies.")

    weights = {"critical": 30, "high": 18, "medium": 10, "low": 4}
    score = max(0, 100 - sum(weights[f["severity"]] for f in findings))
    report = {
        "repo": repo, "score": score, "source": source,
        "connectors": sorted(connectors.keys()),
        "files": len(paths), "stars": meta.get("stargazers_count", 0),
        "language": meta.get("language"), "findings": findings,
        "summary": llm_summary(repo, score, findings, connectors),
    }
    LAST_REPORT["md"] = to_markdown(report)
    LAST_REPORT["repo"] = repo
    return report


def llm_summary(repo, score, findings, connectors):
    """Deterministic fix-it summary (LLM connector optional)."""
    fallback = (f"{repo} scores {score}/100. "
                + ("Top fix: " + findings[0]["title"] + " — " + findings[0]["detail"]
                   if findings else "No findings — this snowglobe is sparkling."))
    base = connectors.get("openrouter")
    if not base:
        return fallback
    prompt = (f"You are a repo doctor. Repo {repo} scored {score}/100 with findings: "
              + json.dumps(findings) + ". Write a friendly 3-sentence fix-it summary, most urgent first.")
    for suffix in ("/chat/completions", "/api/v1/chat/completions"):
        try:
            data = http_json(base + suffix, method="POST", timeout=30, body={
                "model": "openrouter/free",
                "messages": [{"role": "user", "content": prompt}],
            })
            text = data["choices"][0]["message"]["content"].strip()
            if text:
                return text
        except Exception:
            continue
    return fallback + " (free model unavailable; deterministic summary)"


def to_markdown(r):
    lines = [f"# 🎄 Snowglobe Repo Doctor — {r['repo']}", "",
             f"**Score: {r['score']}/100** · {r['files']} files · ⭐ {r['stars']} · {r['language'] or 'n/a'}",
             f"Data source: {r['source']} · Connectors used: {', '.join(r['connectors']) or 'none yet'}", "",
             r["summary"], "", "## Findings", ""]
    for f in r["findings"]:
        lines.append(f"- **[{f['severity']}] {f['title']}** — {f['detail']}")
    if not r["findings"]:
        lines.append("- None. Sparkling.")
    return "\n".join(lines) + "\n"


PAGE = """<!doctype html><html><head><meta charset="utf-8">
<title>🎄 Snowglobe Repo Doctor</title><style>
body{font-family:Comic Sans MS,cursive;background:repeating-linear-gradient(45deg,#7a0c0c 0 60px,#0c5a1e 60px 120px,#7a0c0c 120px 180px);color:#fff;margin:0;padding:24px}
.card{max-width:760px;margin:auto;background:#fff8dc;color:#222;border:8px dashed gold;border-radius:24px;padding:28px;box-shadow:0 0 40px #000}
h1{text-align:center;color:#b3001b;text-shadow:2px 2px #7fdb7f}
input{width:70%;padding:12px;font-size:18px;border:3px solid #0c5a1e;border-radius:12px}
button{padding:12px 20px;font-size:18px;background:#b3001b;color:#fff;border:3px solid gold;border-radius:12px;cursor:pointer}
.sev-critical{color:#b3001b}.sev-high{color:#e65100}.sev-medium{color:#8d6e00}.sev-low{color:#2e7d32}
.blink{animation:b 1s steps(2) infinite}@keyframes b{50%{opacity:.25}}
</style></head><body><div class="card">
<h1>🎄🧦 Snowglobe Repo Doctor 🧦🎄</h1>
<p style="text-align:center">A personal agent living on a <b>Fly.io Sprite</b>, auditing GitHub repos through the
<b>Sprites GitHub connector</b> — the token never enters the Sprite.
Sweater: intentionally ugly. <span class="blink">✨</span></p>
<form method="get" action="/"><input name="repo" placeholder="owner/repo" value="__REPO__">
<button>Shake the snowglobe ❄️</button></form>
__RESULT__
</div></body></html>"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send_body(self, body, ctype="text/html; charset=utf-8", code=200):
        data = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if u.path == "/healthz":
            return self.send_body('{"ok":true}', "application/json")
        if u.path == "/report.md":
            repo_q = (q.get("repo") or [""])[0].strip()
            if repo_q and repo_q != LAST_REPORT["repo"]:
                try:
                    audit(repo_q)
                except Exception as e:
                    return self.send_body(f"# Audit failed\n\n{e}\n", "text/markdown; charset=utf-8", 400)
            return self.send_body(LAST_REPORT["md"] or "Run an audit first.\n", "text/markdown; charset=utf-8")
        repo = (q.get("repo") or [""])[0].strip()
        result = ""
        if repo:
            try:
                r = audit(repo)
                items = "".join(
                    f'<li class="sev-{f["severity"]}"><b>[{f["severity"]}] {html.escape(f["title"])}</b>'
                    f' — {html.escape(f["detail"])}</li>' for f in r["findings"]) or "<li>No findings. Sparkling ✨</li>"
                result = (f"<h2>{html.escape(r['repo'])} — {r['score']}/100</h2>"
                          f"<p>{html.escape(r['summary'])}</p><ul>{items}</ul>"
                          f"<p><small>Source: {html.escape(r['source'])} · connectors: "
                          f"{html.escape(', '.join(r['connectors']) or 'none yet')} · "
                          f"<a href='/report.md'>markdown report</a></small></p>")
            except Exception as e:
                result = f"<p>🎅 Oops: {html.escape(str(e))}</p>"
        self.send_body(PAGE.replace("__REPO__", html.escape(repo)).replace("__RESULT__", result))


if __name__ == "__main__":
    print(f"Snowglobe Repo Doctor on :{PORT}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()

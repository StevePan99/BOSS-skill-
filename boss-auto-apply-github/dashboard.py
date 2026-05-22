import csv
import json
import subprocess
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse


ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"


def _read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default
    except Exception as exc:
        return {"error": str(exc)}


def _tail_jsonl(path: Path, limit: int = 30) -> list[dict]:
    if not path.exists():
        return []
    rows = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()[-limit:]
        for line in lines:
            try:
                rows.append(json.loads(line))
            except Exception:
                rows.append({"raw": line[:300]})
    except Exception as exc:
        rows.append({"error": str(exc)})
    return rows


def _job_stats() -> dict:
    path = DATA / "jobs_log.csv"
    stats = {"total": 0, "success": 0, "skipped": 0, "failed": 0, "recent": []}
    if not path.exists():
        return stats
    try:
        with path.open("r", encoding="utf-8", newline="") as handle:
            rows = list(csv.DictReader(handle))
        for row in rows:
            stats["total"] += 1
            status = row.get("状态", "")
            if status in stats:
                stats[status] += 1
        stats["recent"] = rows[-20:][::-1]
    except Exception as exc:
        stats["error"] = str(exc)
    return stats


def snapshot() -> dict:
    conversations = _read_json(DATA / "chat_states.json", {})
    return {
        "status": _read_json(DATA / "apply_status.json", {}),
        "jobs": _job_stats(),
        "chat_state": _read_json(DATA / "chat_state.json", {}),
        "conversations": conversations,
        "todos": _conversation_todos(conversations),
        "ai_calls": _tail_jsonl(DATA / "ai_calls.jsonl"),
        "interviews": _read_json(DATA / "interviews.json", []),
        "lock": _lock_status(),
    }


def _lock_status() -> dict:
    try:
        import run_lock
        return run_lock.status()
    except Exception as exc:
        return {"error": str(exc)}


def _conversation_todos(conversations) -> list[dict]:
    todos = []
    if not isinstance(conversations, dict):
        return todos
    for key, row in conversations.items():
        extra = row.get("extra") or {}
        last_hr = row.get("last_hr_text") or ""
        my_last = row.get("my_last_reply") or ""
        stage = row.get("stage") or ""
        if stage == "dead":
            continue
        needs_reply = bool(last_hr and row.get("last_hr_ts", "") >= row.get("my_last_ts", ""))
        resume_status = extra.get("resume_status", "")
        if needs_reply or not resume_status:
            todos.append({
                "key": key,
                "company": row.get("company", ""),
                "hr_name": row.get("hr_name", ""),
                "job_title": row.get("job_title", ""),
                "stage": stage,
                "last_intent": row.get("last_intent", ""),
                "last_hr_text": last_hr,
                "my_last_reply": my_last,
                "resume_status": resume_status,
                "updated_at": row.get("updated_at", ""),
                "needs_reply": needs_reply,
            })
    return sorted(todos, key=lambda x: x.get("updated_at", ""), reverse=True)[:30]


def _run_bat(name: str) -> tuple[int, str]:
    path = ROOT / name
    if not path.exists():
        return 404, f"missing {name}"
    try:
        subprocess.Popen(
            ["cmd.exe", "/c", str(path)],
            cwd=str(ROOT),
            creationflags=subprocess.CREATE_NEW_CONSOLE if hasattr(subprocess, "CREATE_NEW_CONSOLE") else 0,
        )
        return 200, f"started {name}"
    except Exception as exc:
        return 500, str(exc)


HTML = """<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>BOSS Auto Apply Dashboard</title>
  <style>
    body { font-family: Arial, "Microsoft YaHei", sans-serif; margin: 0; background: #f6f7f9; color: #1f2933; }
    header { padding: 18px 24px; background: #111827; color: white; }
    main { padding: 20px 24px; max-width: 1280px; margin: 0 auto; }
    .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 12px; }
    .card { background: white; border: 1px solid #dde3ea; border-radius: 8px; padding: 14px; }
    .num { font-size: 28px; font-weight: 700; }
    table { width: 100%; border-collapse: collapse; font-size: 13px; }
    th, td { border-bottom: 1px solid #e5e7eb; padding: 8px; text-align: left; vertical-align: top; }
    pre { white-space: pre-wrap; word-break: break-word; background: #0f172a; color: #dbeafe; padding: 12px; border-radius: 6px; max-height: 340px; overflow: auto; }
    .muted { color: #64748b; font-size: 12px; }
  </style>
</head>
<body>
<header><h2>BOSS Auto Apply Dashboard</h2><div class="muted">本地控制面板，每 10 秒自动刷新</div></header>
<main>
  <section class="card">
    <button onclick="action('/api/start')">开始 start.bat</button>
    <button onclick="action('/api/stop')">停止 stop_apply.bat</button>
    <span id="actionResult" class="muted"></span>
  </section>
  <section class="grid" id="cards"></section>
  <section class="card"><h3>当前状态</h3><pre id="status"></pre></section>
  <section class="card"><h3>HR 待办队列</h3><div id="todos"></div></section>
  <section class="card"><h3>最近投递</h3><div id="jobs"></div></section>
  <section class="card"><h3>最近 AI 调用</h3><pre id="ai"></pre></section>
</main>
<script>
async function action(path) {
  const res = await fetch(path, { method: 'POST' });
  document.getElementById('actionResult').textContent = await res.text();
  refresh();
}
async function refresh() {
  const data = await fetch('/api/snapshot').then(r => r.json());
  const jobs = data.jobs || {};
  const lock = data.lock || {};
  document.getElementById('cards').innerHTML = [
    ['总记录', jobs.total || 0], ['成功', jobs.success || 0],
    ['跳过', jobs.skipped || 0], ['失败', jobs.failed || 0],
    ['AI调用', (data.ai_calls || []).length], ['面试', (data.interviews || []).length],
    ['运行锁', lock.locked ? (lock.alive ? '运行中' : '陈旧') : '未运行'],
    ['HR待办', (data.todos || []).length]
  ].map(([k,v]) => `<div class="card"><div class="muted">${k}</div><div class="num">${v}</div></div>`).join('');
  document.getElementById('status').textContent = JSON.stringify(data.status || {}, null, 2);
  const todoRows = (data.todos || []).map(r => `<tr><td>${r.needs_reply ? '待回复' : '待确认'}</td><td>${r.company||''}</td><td>${r.hr_name||''}</td><td>${r.job_title||''}</td><td>${r.last_intent||''}</td><td>${r.resume_status||''}</td><td>${r.last_hr_text||''}</td></tr>`).join('');
  document.getElementById('todos').innerHTML = `<table><thead><tr><th>状态</th><th>公司</th><th>HR</th><th>岗位</th><th>意图</th><th>简历</th><th>HR消息</th></tr></thead><tbody>${todoRows}</tbody></table>`;
  const rows = (jobs.recent || []).map(r => `<tr><td>${r['时间']||''}</td><td>${r['公司']||''}</td><td>${r['职位']||''}</td><td>${r['状态']||''}</td><td>${r['备注']||''}</td></tr>`).join('');
  document.getElementById('jobs').innerHTML = `<table><thead><tr><th>时间</th><th>公司</th><th>职位</th><th>状态</th><th>备注</th></tr></thead><tbody>${rows}</tbody></table>`;
  document.getElementById('ai').textContent = JSON.stringify(data.ai_calls || [], null, 2);
}
refresh(); setInterval(refresh, 10000);
</script>
</body></html>"""


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        path = urlparse(self.path).path
        if path == "/api/start":
            code, msg = _run_bat("start.bat")
        elif path == "/api/stop":
            code, msg = _run_bat("stop_apply.bat")
        else:
            code, msg = 404, "not found"
        body = msg.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/api/snapshot":
            body = json.dumps(snapshot(), ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        body = HTML.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        return


def main():
    host = "127.0.0.1"
    port = int(__import__("os").environ.get("BOSS_DASHBOARD_PORT", "8765") or "8765")
    server = ThreadingHTTPServer((host, port), Handler)
    print(f"Dashboard: http://{host}:{port}")
    server.serve_forever()


if __name__ == "__main__":
    main()

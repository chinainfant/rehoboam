"""
Rehoboam (local edition) — a self-correcting NL2SQL oracle, NO EvoMap at all.

Two-shot, fully local (shared pieces live in server_common.py):
  POST /api/ask    {question}  -> answer from SCHEMA only (a fresh newcomer)
  POST /api/retry  {question}  -> answer from SCHEMA + 新手教材书 (local glossary),
                                  triggered when the user clicks "不对"

Nothing is published or fetched from any network service.

Run:
    python local_server.py        # then open http://localhost:8091
"""
from __future__ import annotations

import os
import json

import server_common as sc

PORT = int(os.environ.get("REHOBOAM_LOCAL_PORT", "8091"))


def answer(question, use_textbook, model=None, history=None):
    notes, used = sc.glossary_notes(question, whole_book_fallback=True) if use_textbook else ([], [])
    res = sc.run_react(question, notes, used, model, history)
    res["textbook_used"] = res.get("used", [])     # local.html reads textbook_used
    return res


class Handler(sc.BaseHandler):
    HTML = "local.html"

    def do_GET(self):
        if self.path.split("?")[0] == "/auto_chats.json":
            file = sc.HERE / "auto_chats.json"
            if file.exists():
                try:
                    data = json.loads(file.read_text(encoding="utf-8"))
                    chats = data.get("local", []) if isinstance(data, dict) else data
                    self._send(200, chats)
                except (OSError, json.JSONDecodeError) as exc:
                    self._send(500, {"error": f"读取自动会话失败：{exc}"})
            else:
                self._send(404, {"error": "no auto_chats.json"})
            return
        super().do_GET()

    def handle_post(self, path, req):
        q = req.get("question", "").strip()
        mdl, hist, cid = req.get("model"), req.get("history") or [], req.get("chat_id")
        if path in ("/api/ask", "/api/retry"):
            use_tb = path == "/api/retry"
            res = answer(q, use_tb, mdl, hist)
            sc.log_qa({"chat_id": cid, "mode": "local_textbook" if use_tb else "local_cold",
                       "model": res.get("model"), "question": q, "sql": res.get("sql"),
                       "ok": res.get("ok"), "rows": len(res.get("rows") or []),
                       "attempts": res.get("attempts"), "textbook_used": res.get("textbook_used"),
                       "tokens": res.get("tokens", {})})
            self._send(200, res)
        else:
            self._send(404, {"error": "not found"})


def main():
    sc.serve(Handler, PORT, [
        f"Rehoboam (本地版) 已启动 → http://localhost:{PORT}",
        f"  数据库: {sc.DB}",
        f"  新手教材书: {len(sc.GLOSSARY)} 条口径   |   EvoMap: 不连接",
        f"  问答日志: {sc.LOG_PATH}   |   历史累计 token: {sc.TOTALS['total']}",
    ])


if __name__ == "__main__":
    main()

"""
Shared building blocks for the Rehoboam servers (local / evolve / newborn).

EvoMap-agnostic on purpose — local_server.py must stay fully offline, so nothing
here imports evomap_client. The EvoMap-specific pieces live in evolve_server.py.

Provides: setup (DB/SCHEMA/GLOSSARY/models), Q&A logging with cumulative tokens,
sqlite exec, glossary lookup, the ReAct answer loop, and a BaseHandler that each
server subclasses (override HTML + handle_post).
"""
from __future__ import annotations

import re
import sys
import json
import sqlite3
import datetime
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent          # rehoboam/ (自包含：所有依赖都在本目录)
sys.path.insert(0, str(HERE))
from config import load_env                     # noqa: E402
load_env(HERE / ".env")
import nl2sql_core as core                      # noqa: E402

DB = str(HERE / "westworld.db")
SCHEMA = core.bare_schema(HERE / "schema.sql")
GLOSSARY = json.loads((HERE / "glossary.json").read_text(encoding="utf-8"))  # 新人手册
ALLOWED_MODELS = ["Qwen/Qwen3.6-27B", "deepseek-ai/DeepSeek-V4-Pro"]


def pick_model(name):
    return name if name in ALLOWED_MODELS else ALLOWED_MODELS[0]


# ------------------------------------------------------------- Q&A logging
LOG_PATH = HERE / "chat_log.jsonl"
_loglock = threading.Lock()


def _load_totals():
    t = {"prompt": 0, "completion": 0, "total": 0}
    if LOG_PATH.exists():
        for line in LOG_PATH.read_text(encoding="utf-8").splitlines():
            try:
                e = json.loads(line)
            except json.JSONDecodeError:
                continue
            for k in t:
                t[k] += e.get("tokens", {}).get(k, 0)
    return t


TOTALS = _load_totals()   # all-time totals, restored from the log on startup


def log_qa(entry):
    with _loglock:
        for k in TOTALS:
            TOTALS[k] += entry.get("tokens", {}).get(k, 0)
        ordered = {"chat_id": entry.get("chat_id"),
                   "ts": datetime.datetime.now().isoformat(timespec="seconds")}
        ordered.update({k: v for k, v in entry.items() if k != "chat_id"})
        ordered["cumulative_tokens"] = dict(TOTALS)
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps(ordered, ensure_ascii=False) + "\n")
        print(f"[{ordered.get('mode')}] {ordered.get('model')} tok={ordered.get('tokens', {}).get('total', 0)} "
              f"累计={TOTALS['total']} :: chat={ordered.get('chat_id')} {ordered.get('question', '')[:24]}")


# ------------------------------------------------------------- SQL / glossary
def exec_sql(sql, limit=200):
    con = sqlite3.connect(DB)
    try:
        cur = con.execute(sql)
        cols = [d[0] for d in cur.description] if cur.description else []
        rows = [list(r) for r in cur.fetchmany(limit)]
        return cols, rows
    finally:
        con.close()


def _gnote(e):
    return f"术语「{e['term']}」的口径：{e['rule_nl']}。必须用如下 SQL 条件实现：{e['sql_fragment']}"


def glossary_notes(question, whole_book_fallback=False):
    """Match 新人手册 entries whose term appears in the question -> (notes, terms)."""
    matched = [e for e in GLOSSARY if e["term"] in question]
    if matched:
        return [_gnote(e) for e in matched], [e["term"] for e in matched]
    if whole_book_fallback:
        return [_gnote(e) for e in GLOSSARY], ["（全册）"]
    return [], []


# ------------------------------------------------------------- intent gate
_TABLES = re.findall(r"CREATE TABLE (\w+)", SCHEMA)
DOMAIN_HINT = ("这是一个『西部世界』主题乐园的运营数据库（表：" + "、".join(_TABLES) +
               "），涵盖接待员机器人、游客、游玩、剧情线、互动、故障、收入等乐园运营数据。")

INTENT_SYS = (
    "你是西部世界乐园数据库的接待 AI。判断用户的问题能不能用这个数据库回答。"
    "和乐园运营（接待员/游客/游玩/剧情/互动/故障/收入等）相关就算相关；拿不准时算相关。"
    "只有完全无关的（天气、做饭、人生哲理、写诗、闲聊、编程、新闻等）才算不相关。"
    '相关输出 {"relevant": true}；'
    '不相关输出 {"relevant": false, "joke": "<一句很搞笑、带西部世界牛仔/乐园口吻的拒绝，'
    '表达这超出了乐园数据库的能力，别太正经>"}。只输出 JSON。'
)

_DEFAULT_JOKE = ("🤠 Partner，这问题可把我问住了——我这台乐园主机只懂西部世界里的"
                 "接待员、游客和那些不太听话的机器人，别的还真管不着。")


def check_intent(question, model=None, history=None):
    """Cheap LLM classification: is the question answerable from this schema?"""
    ctx = ""
    if history:
        prev = [h.get("q") for h in history if h.get("q")]
        if prev:
            ctx = f"（这是追问，上一句问的是：{prev[-1]}）\n"
    text, usage = core.llm(INTENT_SYS, f"{DOMAIN_HINT}\n\n{ctx}用户问题：{question}",
                           tag="intent", model_name=pick_model(model))
    mj = re.search(r"\{.*\}", text, re.DOTALL)
    out = {"relevant": True}     # default relevant -> never block a real question
    if mj:
        try:
            out = json.loads(mj.group(0))
        except json.JSONDecodeError:
            pass
    out["tokens"] = usage
    return out


# ------------------------------------------------------------- ReAct answer
REACT_SYS = (
    "你是 SQLite 数据库专家，在一个西部世界乐园运营库上工作。"
    "先用一句话写出思路（以『思路：』开头），再给出一个 ```sql 代码块。"
    "如果提供了『参考口径』（来自新人手册或 EvoMap 经验网络），必须严格遵守它。"
    "如果提供了『之前的对话』，结合它理解追问与指代。只查询，不要多余解释。"
)


def _history_block(history):
    lines = []
    for h in (history or [])[-4:]:
        q = (h.get("q") or "").strip()
        sql = (h.get("sql") or "").strip()
        if not q:
            continue
        lines.append(f"用户问：{q}")
        if sql:
            lines.append(f"你当时给的 SQL：{sql}")
    return "\n".join(lines)


def _prompt(question, notes, last_sql, last_err, history):
    parts = [f"-- Schema --\n{SCHEMA}"]
    if notes:
        parts.append("-- 参考口径（必须严格遵守）--\n" + "\n---\n".join(notes))
    hb = _history_block(history)
    if hb:
        parts.append("-- 之前的对话（用于理解追问/指代）--\n" + hb)
    if last_err:
        parts.append(f"-- 上一次 SQL 执行报错，请修正 --\nSQL: {last_sql}\n错误: {last_err}")
    parts.append(f"-- 当前问题 --\n{question}")
    return "\n\n".join(parts)


def run_react(question, notes, used, model=None, history=None):
    """ReAct loop: generate SQL, execute, self-correct on errors (<=3 attempts).

    `notes`/`used` are precomputed by the caller (local = glossary only;
    evolve = glossary + EvoMap). Returns the answer dict (with summed tokens).
    """
    model = pick_model(model)
    # intent gate: off-topic questions get a funny refusal instead of SQL
    intent = check_intent(question, model, history)
    if not intent.get("relevant", True):
        return {"ok": True, "off_topic": True,
                "answer_text": intent.get("joke") or _DEFAULT_JOKE,
                "sql": "", "columns": [], "rows": [], "reasoning": "",
                "used": used, "attempts": 0, "model": model,
                "tokens": intent.get("tokens", {})}
    tok = dict(intent.get("tokens", {"prompt": 0, "completion": 0, "total": 0}))
    last_sql, last_err, reasoning = "", None, ""
    for attempt in range(3):
        text, usage = core.llm(REACT_SYS, _prompt(question, notes, last_sql, last_err, history),
                               tag="ask", model_name=model)
        for k in tok:
            tok[k] += usage.get(k, 0)
        m = re.search(r"思路：?(.*?)(?:```|$)", text, re.DOTALL)
        reasoning = (m.group(1).strip().splitlines()[0][:200] if m and m.group(1).strip() else "")
        sql = core.extract_sql(text)
        try:
            cols, rows = exec_sql(sql)
            return {"ok": True, "reasoning": reasoning, "sql": sql, "columns": cols, "rows": rows,
                    "used": used, "attempts": attempt + 1, "model": model, "tokens": tok}
        except Exception as e:        # noqa: BLE001
            last_sql, last_err = sql, str(e)
    return {"ok": False, "reasoning": reasoning, "sql": last_sql, "error": last_err,
            "used": used, "attempts": 3, "model": model, "tokens": tok}


# ------------------------------------------------------------- HTTP scaffold
class BaseHandler(BaseHTTPRequestHandler):
    HTML = "local.html"        # subclasses override

    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype + ("; charset=utf-8" if "json" in ctype or "html" in ctype else ""))
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = self.path.split("?")[0]      # ignore query string (e.g. /?autoload)
        if path == "/dashboard.html":
            self._send(200, (HERE / "dashboard.html").read_bytes(), "text/html")
            return
        if path == "/api/dashboard-data":
            file = HERE / "auto_chats.json"
            if not file.exists():
                self._send(404, {"error": "no auto_chats.json"})
                return
            try:
                self._send(200, json.loads(file.read_text(encoding="utf-8")))
            except (OSError, json.JSONDecodeError) as exc:
                self._send(500, {"error": f"读取 dashboard 数据失败：{exc}"})
            return
        if path in ("/", "/index.html", "/" + self.HTML):
            self._send(200, (HERE / self.HTML).read_bytes(), "text/html")
        elif path == "/api/models":
            self._send(200, {"models": ALLOWED_MODELS, "default": ALLOWED_MODELS[0]})
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        try:
            req = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
        except json.JSONDecodeError:
            return self._send(400, {"error": "bad json"})
        try:
            self.handle_post(self.path, req)
        except Exception as e:        # noqa: BLE001
            self._send(500, {"error": str(e)})

    def handle_post(self, path, req):   # subclasses override
        self._send(404, {"error": "not found"})


def serve(handler_cls, port, banner_lines):
    for line in banner_lines:
        print(line)
    ThreadingHTTPServer(("", port), handler_cls).serve_forever()

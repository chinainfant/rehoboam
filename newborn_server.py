"""Rehoboam 新生 Agent 版。

首答：Schema + 当前节点的 EvoMap 经验。
重试：Schema + EvoMap 经验 + 新人手册。
首答正确时不重复总结经验；重试后答对时复用 evolve_server 的经验提炼与发布。

运行：python newborn_server.py（默认 http://localhost:8093）
"""
from __future__ import annotations

import json
import os
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

import evolve_server as base


HERE = Path(__file__).resolve().parent
PORT = int(os.environ.get("REHOBOAM_NEWBORN_PORT", "8093"))

# 统一写入 evolve_server 的 chat_log.jsonl；用 newborn_* mode 区分来源。

# 前端无需增加字段；服务端按会话和问题记录当前答案来自首答还是重试。
_stages: dict[tuple[str, str], str] = {}
_stage_lock = threading.Lock()


def _key(chat_id, question):
    return str(chat_id or "anonymous"), (question or "").strip()


def _set_stage(chat_id, question, stage):
    with _stage_lock:
        _stages[_key(chat_id, question)] = stage


def _pop_stage(chat_id, question):
    with _stage_lock:
        return _stages.pop(_key(chat_id, question), None)


def _log_answer(chat_id, mode, question, result):
    base.log_qa({
        "chat_id": chat_id,
        "mode": mode,
        "model": result.get("model"),
        "question": question,
        "sql": result.get("sql"),
        "ok": result.get("ok"),
        "rows": len(result.get("rows") or []),
        "attempts": result.get("attempts"),
        "used": result.get("used"),
        "tokens": result.get("tokens", {}),
    })


class Handler(base.Handler):
    """沿用 evolve.html 和原有 API，只改变问答状态机。"""

    AUTO_MODE = "newborn"

    def handle_post(self, path, req):
        question = req.get("question", "").strip()
        model = req.get("model")
        history = req.get("history") or []
        chat_id = req.get("chat_id")

        if path == "/api/ask":
            # 新生 Agent 首答：继承 EvoMap，但不读教材。
            result = base.answer(question, use_glossary=False, use_evomap=True,
                                 model=model, history=history)
            _set_stage(chat_id, question, "inherited")
            _log_answer(chat_id, "newborn_inherited", question, result)
            self._send(200, result)

        elif path == "/api/retry":
            # 每次纠错：EvoMap + 教材 + Schema。
            result = base.answer(question, use_glossary=True, use_evomap=True,
                                 model=model, history=history)
            _set_stage(chat_id, question, "enriched")
            _log_answer(chat_id, "newborn_enriched", question, result)
            self._send(200, result)

        elif path == "/api/confirm":
            stage = _pop_stage(chat_id, question)
            if stage != "enriched":
                # 首答已正确：继承来的能力无需再次总结或发布。
                result = {
                    "has_new": False,
                    "reason": "inherited_answer_already_correct",
                    "tokens": {"prompt": 0, "completion": 0, "total": 0},
                }
                base.log_qa({
                    "chat_id": chat_id, "mode": "newborn_confirm_noop",
                    "model": base.pick_model(model), "question": question,
                    "sql": req.get("sql", ""), "ok": True, "rows": 0,
                    "attempts": 0, "used": [], "tokens": result["tokens"],
                    "has_new": False,
                })
            else:
                # 教材辅助后的正确答案可能蕴含新经验。
                result = base.novelty_check(question, req.get("sql", ""), model=model)
                base.log_qa({
                    "chat_id": chat_id, "mode": "newborn_novelty",
                    "model": base.pick_model(model), "question": question,
                    "sql": req.get("sql", ""), "ok": True, "rows": 0,
                    "attempts": 1, "used": [], "tokens": result.get("tokens", {}),
                    "has_new": result.get("has_new"),
                })
            self._send(200, result)

        elif path == "/api/publish":
            self._send(200, base.publish_experience(req.get("experience") or {}))
        else:
            # 资产列表/批量撤销等 EvoMap 管理接口沿用 evolve_server。
            super().handle_post(path, req)


def main():
    print(f"Rehoboam（新生 Agent 版）已启动 → http://localhost:{PORT}")
    print(f"  数据库: {base.DB}")
    print(f"  首答: Schema + EvoMap | 纠错: Schema + EvoMap + 新人手册({len(base.GLOSSARY)}条)")
    print(f"  EvoMap 节点: {base.CLIENT.node_id if base.CLIENT.is_registered else '(未注册)'}")
    print(f"  问答日志: {base.LOG_PATH} | 历史累计 token: {base.TOTALS['total']}")
    ThreadingHTTPServer(("", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()

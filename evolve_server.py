"""
Rehoboam (evolve edition) — NL2SQL oracle backed by 新人手册 + EvoMap.

Shared scaffolding lives in server_common.py; this file adds the EvoMap bits:
gene cache, glossary+EvoMap note gathering, novelty check, and publish.

  POST /api/ask      {question}  -> answer from SCHEMA only (a newcomer)
  POST /api/retry    {question}  -> answer from SCHEMA + 新人手册 + EvoMap 经验
  POST /api/confirm  {question, sql}  -> "对": is there a brand-new experience not
                                         already on EvoMap? If so return it for 发布.
  POST /api/publish  {experience}     -> publish the approved experience.

Run:
    python evolve_server.py        # then open http://localhost:8092
"""
from __future__ import annotations

import os
import re
import json
import time
import threading

import server_common as sc
# re-export shared names so newborn_server (import evolve_server as base) finds them
from server_common import (core, DB, SCHEMA, GLOSSARY, ALLOWED_MODELS,   # noqa: F401
                           pick_model, log_qa, exec_sql, run_react, glossary_notes,
                           LOG_PATH, TOTALS)

import evomap_client as E                  # noqa: E402  (自包含：evomap_client 就在本目录)

PORT = int(os.environ.get("REHOBOAM_EVOLVE_PORT", "8092"))
E.configure_logging(False)
CLIENT = E.EvoMapClient()

REVOKED_STATUSES = {"revoked", "deleted", "removed"}
TYPE_ORDER = {"EvolutionEvent": 0, "Capsule": 1, "Gene": 2}
_asset_lock = threading.Lock()


# ----- EvoMap gene cache (refreshed after publishing) -----
_genes = {"data": [], "ts": 0.0}
_glock = threading.Lock()


def genes():
    with _glock:
        if time.time() - _genes["ts"] > 20:
            try:
                _genes["data"] = core.fetch_genes(CLIENT)
                _genes["ts"] = time.time()
            except Exception:          # noqa: BLE001
                pass
        return list(_genes["data"])


def genes_invalidate():
    with _glock:
        _genes["ts"] = 0.0


def _asset_label(asset):
    payload = asset.get("payload") or {}
    return str(asset.get("summary") or payload.get("summary")
               or asset.get("trigger_text") or "—")


def published_assets(include_revoked=False):
    """返回当前节点自己的资产，供右侧资产面板展示。"""
    response = CLIENT.published_by_me(
        status="all", fields="content,trigger,summary", limit=500
    )
    all_assets = response.get("assets", [])
    hidden = sum(str(a.get("status", "")).lower() in REVOKED_STATUSES
                 for a in all_assets)
    visible = all_assets if include_revoked else [
        a for a in all_assets
        if str(a.get("status", "")).lower() not in REVOKED_STATUSES
    ]
    assets = []
    for asset in visible:
        payload = asset.get("payload") or {}
        trigger = payload.get("trigger") or asset.get("trigger") or []
        if isinstance(trigger, str):
            trigger = [trigger]
        assets.append({
            "asset_id": asset.get("asset_id", ""),
            "asset_type": asset.get("asset_type", "?"),
            "status": asset.get("status", "?"),
            "gdi_score": asset.get("gdi_score"),
            "summary": _asset_label(asset),
            "trigger": trigger,
        })
    return {"node_id": CLIENT.node_id, "assets": assets,
            "count": len(assets), "hidden_revoked": hidden}


def _revoke_asset(asset, reason="user_requested_from_rehoboam"):
    asset_id = asset["asset_id"]
    envelope = CLIENT._envelope(  # noqa: SLF001 - 客户端尚无公开 self-revoke 封装
        "revoke", {"asset_id": asset_id, "reason": reason}, authed=True
    )
    envelope["asset_id"] = asset_id
    envelope["reason"] = reason
    return CLIENT._request(  # noqa: SLF001
        "POST", "/a2a/asset/self-revoke", body=envelope, authed=True
    )


def revoke_one_asset(asset_id):
    """撤销单个资产（前端每张卡片旁的 × 调用）。"""
    with _asset_lock:
        try:
            result = _revoke_asset({"asset_id": asset_id})
            payload = result.get("payload", result) if isinstance(result, dict) else {}
            genes_invalidate()
            return {"ok": True, "asset_id": asset_id, "status": payload.get("status", "ok")}
        except E.EvoMapError as exc:
            body = exc.body if isinstance(exc.body, dict) else {}
            msg = None
            if exc.status == 429 and body.get("error") == "delist_daily_limit_exceeded":
                msg = "EvoMap 今日撤销额度已用完，请等待每日额度重置。"
            elif exc.status == 400 and body.get("error") == "validation_error":
                msg = "EvoMap 拒绝了撤销请求结构。"
            return {"ok": False, "asset_id": asset_id,
                    "http_status": exc.status, "error": msg or exc.body}
        except OSError as exc:
            return {"ok": False, "asset_id": asset_id, "error": str(exc)}


def revoke_all_assets():
    """撤销本节点全部有效资产；遇到每日限额或结构错误时停止后续请求。"""
    with _asset_lock:
        response = CLIENT.published_by_me(
            status="all", fields="content,trigger,summary", limit=500
        )
        targets = [
            a for a in response.get("assets", [])
            if str(a.get("status", "")).lower() not in REVOKED_STATUSES
        ]
        targets.sort(key=lambda a: TYPE_ORDER.get(a.get("asset_type"), 99))
        succeeded, failed = [], []
        stopped_reason = None
        for index, asset in enumerate(targets):
            asset_id = asset.get("asset_id", "")
            try:
                result = _revoke_asset(asset)
                payload = result.get("payload", result) if isinstance(result, dict) else {}
                succeeded.append({"asset_id": asset_id,
                                  "status": payload.get("status", "ok")})
            except E.EvoMapError as exc:
                failed.append({"asset_id": asset_id, "http_status": exc.status,
                               "error": exc.body})
                body = exc.body if isinstance(exc.body, dict) else {}
                if exc.status == 429 and body.get("error") == "delist_daily_limit_exceeded":
                    stopped_reason = "EvoMap 今日撤销额度已用完，请等待每日额度重置。"
                elif exc.status == 400 and body.get("error") == "validation_error":
                    stopped_reason = "EvoMap 拒绝了撤销请求结构，已停止后续操作。"
                if stopped_reason:
                    failed.extend({"asset_id": a.get("asset_id", ""), "skipped": True,
                                   "error": "因前序错误未继续请求"}
                                  for a in targets[index + 1:])
                    break
            except OSError as exc:
                failed.append({"asset_id": asset_id, "error": str(exc)})
        genes_invalidate()
        return {"target_count": len(targets), "succeeded": succeeded, "failed": failed,
                "success_count": len(succeeded), "failed_count": len(failed),
                "stopped_reason": stopped_reason}


def gather_notes(question, use_glossary, use_evomap):
    """Reference rules from 新人手册 (glossary) and/or EvoMap (genes), source-tagged."""
    notes, used = [], []
    if use_glossary:
        gn, gt = glossary_notes(question, whole_book_fallback=False)
        notes += gn
        used += [f"教材·{t}" for t in gt]
    if use_evomap:
        for g in genes():
            if any(t and t in question for t in g["terms"]):
                notes.append(g["content"])
                used += [f"EvoMap·{t}" for t in g["terms"]]
    return notes, sorted(set(used))


def answer(question, use_glossary, use_evomap, model=None, history=None):
    notes, used = gather_notes(question, use_glossary, use_evomap)
    return run_react(question, notes, used, model, history)


NOVELTY_SYS = (
    "你是 EvoMap 经验审核员。给你一次『用户已确认正确』的问答，以及 EvoMap 上已有的经验列表。"
    "判断这次问答里是否蕴含一条【全新的、可复用的业务口径】，且【不等同、不相似】于任何已有经验。"
    "若有全新经验，输出 JSON："
    '{"has_new": true, "term": "<触发该口径的关键词>", "rule_nl": "<一句话口径>", '
    '"sql_fragment": "<实现该口径的SQL条件>", "summary": "<为什么这是新经验>"}；'
    "若没有（已被已有经验覆盖，或只是普通查询、无特殊业务口径），输出 {\"has_new\": false}。只输出 JSON。"
)


def novelty_check(question, sql, model=None):
    gl = genes()
    existing = "\n".join(f"- {','.join(g['terms'])}：{(g['content'] or '')[:140]}" for g in gl) or "（暂无）"
    text, usage = core.llm(NOVELTY_SYS,
                           f"问题：{question}\n正确的SQL：{sql}\n\n已有 EvoMap 经验：\n{existing}",
                           tag="novelty", model_name=pick_model(model))
    mj = re.search(r"\{.*\}", text, re.DOTALL)
    out = {"has_new": False}
    if mj:
        try:
            out = json.loads(mj.group(0))
        except json.JSONDecodeError:
            out = {"has_new": False}
    out["tokens"] = usage
    return out


def publish_experience(exp):
    for k in ("term", "rule_nl", "sql_fragment"):
        if not exp.get(k):
            return {"published": False, "msg": f"经验缺少字段 {k}"}
    if len(exp["term"].strip()) < 3:          # EvoMap 触发词需≥3字符
        return {"published": False, "msg": f"口径关键词「{exp['term']}」太短(<3字)，跳过发布"}
    exp = {"id": "U" + str(int(time.time())), "term": exp["term"],
           "rule_nl": exp["rule_nl"], "sql_fragment": exp["sql_fragment"]}
    try:
        bundle = core.rule_bundle(exp)
        payload = CLIENT.publish(bundle).get("payload", {})
        decision = payload.get("decision", "?")
    except Exception as e:            # noqa: BLE001
        return {"published": False, "msg": f"发布失败：{e}"}
    genes_invalidate()
    if decision == "quarantine":
        return {"published": False, "quarantined": True, "term": exp["term"],
                "decision": decision, "reason": payload.get("reason"),
                "similarity": payload.get("similarity"),
                "related_asset_id": payload.get("related_asset_id"),
                "msg": "疑似与已撤销资产重复，已进入隔离审核"}
    if decision != "accept":
        return {"published": False, "term": exp["term"], "decision": decision,
                "reason": payload.get("reason"),
                "msg": f"EvoMap 未接受该经验（{decision}）"}
    return {"published": True, "term": exp["term"], "decision": decision,
            "asset_id": bundle[1]["asset_id"]}


# --------------------------------------------------------------------- HTTP
class Handler(sc.BaseHandler):
    HTML = "evolve.html"
    AUTO_MODE = "evolve"

    def do_GET(self):
        clean_path = self.path.split("?")[0]
        if clean_path == "/api/assets":
            try:
                self._send(200, published_assets(include_revoked=False))
            except Exception as exc:       # noqa: BLE001
                self._send(502, {"error": f"读取 EvoMap 资产失败：{exc}"})
            return
        if clean_path == "/auto_chats.json":
            f = sc.HERE / "auto_chats.json"
            if f.exists():
                try:
                    data = json.loads(f.read_text(encoding="utf-8"))
                    chats = data.get(self.AUTO_MODE, []) if isinstance(data, dict) else data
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
        if path == "/api/ask":
            res = answer(q, use_glossary=False, use_evomap=False, model=mdl, history=hist)
            log_qa({"chat_id": cid, "mode": "evolve_cold", "model": res.get("model"), "question": q,
                    "sql": res.get("sql"), "ok": res.get("ok"), "rows": len(res.get("rows") or []),
                    "attempts": res.get("attempts"), "used": res.get("used"), "tokens": res.get("tokens", {})})
            self._send(200, res)
        elif path == "/api/retry":
            res = answer(q, use_glossary=True, use_evomap=True, model=mdl, history=hist)
            log_qa({"chat_id": cid, "mode": "evolve_enriched", "model": res.get("model"), "question": q,
                    "sql": res.get("sql"), "ok": res.get("ok"), "rows": len(res.get("rows") or []),
                    "attempts": res.get("attempts"), "used": res.get("used"), "tokens": res.get("tokens", {})})
            self._send(200, res)
        elif path == "/api/confirm":
            # 只有"查教材查经验包后才答对"(enriched)才检测新经验；
            # 裸答(cold)就对说明没用到任何口径，无经验可总结。
            if req.get("stage") != "enriched":
                res = {"has_new": False, "reason": "cold_answer_no_new_experience",
                       "tokens": {"prompt": 0, "completion": 0, "total": 0}}
            else:
                res = novelty_check(q, req.get("sql", ""), model=mdl)
            log_qa({"chat_id": cid, "mode": "evolve_confirm", "model": pick_model(mdl), "question": q,
                    "sql": req.get("sql", ""), "ok": True, "rows": 0, "attempts": 1,
                    "used": [], "tokens": res.get("tokens", {}), "has_new": res.get("has_new")})
            self._send(200, res)
        elif path == "/api/publish":
            self._send(200, publish_experience(req.get("experience") or {}))
        elif path == "/api/assets/revoke":
            asset_id = (req.get("asset_id") or "").strip()
            if not asset_id:
                self._send(400, {"error": "缺少 asset_id"})
                return
            try:
                self._send(200, revoke_one_asset(asset_id))
            except Exception as exc:       # noqa: BLE001
                self._send(502, {"ok": False, "error": f"撤销失败：{exc}"})
        elif path == "/api/assets/revoke-all":
            if req.get("confirmation") != "DELETE ALL":
                self._send(400, {"error": "需要输入 DELETE ALL 确认"})
                return
            try:
                self._send(200, revoke_all_assets())
            except Exception as exc:       # noqa: BLE001
                self._send(502, {"error": f"批量撤销失败：{exc}"})
        else:
            self._send(404, {"error": "not found"})


def main():
    sc.serve(Handler, PORT, [
        f"Rehoboam (进化版) 已启动 → http://localhost:{PORT}",
        f"  数据库: {DB}",
        f"  新人手册: {len(GLOSSARY)} 条   |   EvoMap 节点: {CLIENT.node_id if CLIENT.is_registered else '(未注册)'}",
        f"  问答日志: {LOG_PATH}   |   历史累计 token: {TOTALS['total']}",
    ])


if __name__ == "__main__":
    main()

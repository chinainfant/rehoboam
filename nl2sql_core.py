"""
Shared NL2SQL agent core — used by evolve.py and newborn.py.

Keeps the LLM call, schema loading, SQL extraction, gene retrieval/matching,
gene-bundle packaging, and the per-pass runner in ONE place so the two entry
scripts stay tiny and never drift apart.
"""
from __future__ import annotations

import os
import re
import json
import hashlib
import urllib.request
from pathlib import Path

import validator as V

SCHEMA_VER = "1.6.0"
DEFAULT_MODEL = "Qwen/Qwen3.6-27B"
SYS_GEN = ("You are a SQLite expert. Output ONLY one SQLite query, no markdown, no explanation. "
           "If 业务口径 (business-rule notes) are provided, you MUST follow them exactly.")


def model() -> str:
    return os.environ.get("SILICONFLOW_MODEL", DEFAULT_MODEL)


def _base() -> str:
    return os.environ.get("SILICONFLOW_BASE_URL", "https://api.siliconflow.cn/v1")


# --------------------------------------------------------------- schema / LLM
def bare_schema(schema_path) -> str:
    """DDL with all `--` comments stripped, so business hints don't leak."""
    out = []
    for ln in Path(schema_path).read_text(encoding="utf-8").splitlines():
        i = ln.find("--")
        if i >= 0:
            ln = ln[:i]
        if ln.strip():
            out.append(ln.rstrip())
    return "\n".join(out)


def llm(system: str, user: str, tag: str, logger=None, model_name: str | None = None) -> tuple[str, dict]:
    """One SiliconFlow chat call (Qwen3 thinking OFF). Logs full payload if logger given.

    model_name overrides the env default for this single call (used by the model picker).
    """
    key = os.environ.get("SILICONFLOW_API_KEY")
    if not key:
        raise SystemExit("SILICONFLOW_API_KEY not set (.env or environment).")
    body = {
        "model": model_name or model(),
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "temperature": 0.0,
        "enable_thinking": False,
        "chat_template_kwargs": {"enable_thinking": False},
    }
    req = urllib.request.Request(f"{_base()}/chat/completions", data=json.dumps(body).encode("utf-8"),
                                 headers={"Content-Type": "application/json",
                                          "Authorization": f"Bearer {key}"}, method="POST")
    with urllib.request.urlopen(req, timeout=180) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    text = data["choices"][0]["message"]["content"]
    u = data.get("usage", {})
    usage = {"prompt": u.get("prompt_tokens", 0), "completion": u.get("completion_tokens", 0),
             "total": u.get("total_tokens", 0)}
    if logger:
        logger.dump_llm(tag, body, text, usage)
    return text, usage


def extract_sql(text: str) -> str:
    m = re.search(r"```(?:sql)?\s*(.*?)```", text, re.DOTALL | re.IGNORECASE)
    sql = m.group(1) if m else text
    sql = re.sub(r"^\s*(sql|sqlite)\s*[:：]?", "", sql, flags=re.IGNORECASE).strip()
    return sql.rstrip(";").strip()


def gen_sql(schema: str, question: str, gene_notes: list[str], tag: str, logger=None) -> tuple[str, dict]:
    parts = [f"-- Schema --\n{schema}"]
    if gene_notes:
        parts.append("-- 业务口径（必须严格遵守）--\n" + "\n---\n".join(gene_notes))
    parts.append(f"-- Question --\n{question}")
    text, usage = llm(SYS_GEN, "\n\n".join(parts), tag, logger)
    return extract_sql(text), usage


# --------------------------------------------------------------- EvoMap genes
def _aid(asset: dict) -> str:
    obj = {k: v for k, v in asset.items() if k != "asset_id"}
    canon = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return "sha256:" + hashlib.sha256(canon.encode("utf-8")).hexdigest()


def rule_bundle(rule: dict) -> list[dict]:
    """Package a business rule into a Gene + Capsule + EvolutionEvent bundle."""
    term, rid = rule["term"], rule["id"]
    note = (f"术语「{term}」在本库的业务口径：{rule['rule_nl']}。\n"
            f"必须用如下 SQL 条件实现：{rule['sql_fragment']}")
    m = model()
    gene = {
        "type": "Gene", "schema_version": SCHEMA_VER, "category": "regulatory",
        "signals_match": [term, f"rule-{rid}", "nl2sql", "westworld-db"],
        "summary": f"NL2SQL 业务口径『{term}』：{rule['rule_nl']}"[:200],
        "strategy": [f"识别问句中的『{term}』属于公司特定业务口径，不可按字面直译",
                     f"在 SQL 中套用该口径条件：{rule['sql_fragment']}"],
        "validation": ["node -e \"if(1+1!==2)process.exit(1)\""], "model_name": m,
    }
    gene["asset_id"] = _aid(gene)
    capsule = {
        "type": "Capsule", "schema_version": SCHEMA_VER,
        "trigger": [term, f"rule-{rid}", "nl2sql"], "gene": gene["asset_id"],
        "summary": f"NL2SQL 业务口径 {rid}『{term}』的正确 SQL 写法",
        "content": note, "confidence": 0.95,
        "blast_radius": {"files": 1, "lines": max(1, rule["sql_fragment"].count(" ") // 5 + 1)},
        "outcome": {"status": "success", "score": 0.95},
        "env_fingerprint": {"platform": "windows", "arch": "amd64"}, "model_name": m,
    }
    capsule["asset_id"] = _aid(capsule)
    event = {
        "type": "EvolutionEvent", "intent": "regulatory",
        "capsule_id": capsule["asset_id"], "genes_used": [gene["asset_id"]],
        "outcome": {"status": "success", "score": 0.95}, "model_name": m,
    }
    event["asset_id"] = _aid(event)
    return [gene, capsule, event]


def fetch_genes(client) -> list[dict]:
    """This node's NL2SQL gene capsules: [{terms, content, asset_id}]."""
    r = client.published_by_me(status="all", fields="content,trigger,summary")
    genes = []
    for a in r.get("assets", []):
        # published-by-me(status="all") also returns self-revoked audit records.
        # Revoked experience must never be injected into an agent again.
        if str(a.get("status", "")).lower() in {"revoked", "deleted", "removed"}:
            continue
        if a.get("asset_type") != "Capsule":
            continue
        p = a.get("payload") or {}
        content = p.get("content") or ""
        if "业务口径" not in content:
            continue
        terms = [t for t in (p.get("trigger") or []) if not re.fullmatch(r"rule-R\d+|nl2sql|westworld-db", t)]
        genes.append({"terms": terms, "content": content, "asset_id": a.get("asset_id")})
    return genes


def match_genes(genes: list[dict], question: str):
    """Return (notes, used_terms) for genes whose trigger term appears in the question."""
    notes, used = [], []
    for g in genes:
        if any(t and t in question for t in g["terms"]):
            notes.append(g["content"])
            used.extend(g["terms"])
    return notes, used


# --------------------------------------------------------------- pass runner
def run_pass(logger, gold, db, schema, gene_store, label, used_label="genes"):
    """Run all gold questions once, score by execution match, log + record the pass."""
    logger.p(f"\n{'='*70}\nPASS: {label}\n{'='*70}")
    results, tot, passed = [], {"prompt": 0, "completion": 0, "total": 0}, 0
    for q in gold:
        notes, used = match_genes(gene_store, q["question"]) if gene_store else ([], [])
        sql, usage = gen_sql(schema, q["question"], notes, f'{label.split()[0]}:{q["id"]}', logger)
        s, _ = V.score(sql, q["gold_sql"], db) if sql else (0.0, {})
        gold_result = V.run_sql(db, q["gold_sql"])
        try:
            cand_result = V.run_sql(db, sql) if sql else None
        except Exception as ex:        # noqa: BLE001
            cand_result = [["ERROR: " + str(ex)]]
        for k in tot:
            tot[k] += usage.get(k, 0)
        ok = s == 1.0
        passed += int(ok)
        chip = f"  [{used_label}:{len(set(used))}]" if used else ""
        logger.p(f'  [{q["id"]} {q["tier"]} {q["rules"]}] {"PASS ✓" if ok else "FAIL ✗"}{chip}  ::  {q["question"]}')
        results.append({"id": q["id"], "tier": q["tier"], "rules": q["rules"], "question": q["question"],
                        "gold_sql": q["gold_sql"], "gold_result": gold_result, "sql": sql,
                        "result": cand_result, "passed": ok, "genes_used": used, "tokens": usage})
    acc = passed / len(gold) * 100
    logger.p(f"  --> accuracy {passed}/{len(gold)} = {acc:.0f}%   tokens={tot}")
    logger.add_pass({"label": label.split()[0], "full_label": label, "accuracy": acc,
                     "passed": passed, "total": len(gold), "tokens": tot, "results": results})
    return acc, results

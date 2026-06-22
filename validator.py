"""
Validator — judge NL2SQL by EXECUTION RESULT, not SQL text.

score(candidate_sql, gold_sql, db_path) -> (0.0|1.0, detail)
  - executes both SQLs against the SQLite DB
  - compares result sets (order-insensitive, unless gold has ORDER BY)
  - a candidate that errors (bad column/syntax) scores 0 and returns the error
    (so the agent can reflect on it)

This is the fitness function that makes "evolution" an objective, climbing number.
"""
from __future__ import annotations

import sqlite3
from collections import Counter
from pathlib import Path
from typing import Any


def run_sql(db_path: str, sql: str) -> list[tuple]:
    con = sqlite3.connect(db_path)
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


def _norm(v: Any) -> Any:
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, float):
        return int(v) if v.is_integer() else round(v, 6)
    if isinstance(v, str):
        return v.strip()
    return v


def _norm_row(row: tuple) -> tuple:
    return tuple(_norm(x) for x in row)


def results_match(cand: list[tuple], gold: list[tuple], gold_sql: str) -> bool:
    c = [_norm_row(r) for r in cand]
    g = [_norm_row(r) for r in gold]
    if "order by" in gold_sql.lower():
        return c == g                      # ordered comparison for ranked queries
    return Counter(c) == Counter(g)        # order-insensitive multiset comparison


def score(candidate_sql: str, gold_sql: str, db_path: str) -> tuple[float, dict]:
    try:
        cand = run_sql(db_path, candidate_sql)
    except Exception as e:                  # noqa: BLE001 — any SQL error -> 0
        return 0.0, {"ok": False, "error": f"{type(e).__name__}: {e}"}
    gold = run_sql(db_path, gold_sql)
    ok = results_match(cand, gold, gold_sql)
    return (1.0 if ok else 0.0), {"ok": ok, "cand_rows": len(cand), "gold_rows": len(gold)}


if __name__ == "__main__":
    import sys
    db = str(Path(__file__).resolve().parent / "westworld.db")
    if len(sys.argv) >= 3:
        s, d = score(sys.argv[1], sys.argv[2], db)
        print(f"score={s}  detail={d}")
    else:
        print('usage: python validator.py "<candidate_sql>" "<gold_sql>"')

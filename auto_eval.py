"""自动驱动 local/evolve/newborn 服务执行 5 道 gold 题（每题最多两轮）。

用法：
    python auto_eval.py --mode evolve
    python auto_eval.py --mode local
    python auto_eval.py --mode newborn

服务未运行时自动启动。每轮自动执行 SQL 并与 gold 结果集比较；答错会自动
调用 /api/retry。evolve/newborn 在增强轮答对并发现新经验时会真实发布到 EvoMap。
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
os.system("")
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import validator as V          # noqa: E402

DB = str(HERE / "westworld.db")
GOLD = json.loads((HERE / "gold.json").read_text(encoding="utf-8"))
G, R, D, B, X = "\033[32m", "\033[31m", "\033[2m", "\033[1m", "\033[0m"

MODES = {
    "local": {"server": "local_server.py", "base": "http://localhost:8091",
              "first": "Schema 裸答", "retry": "查教材", "confirm": False},
    "evolve": {"server": "evolve_server.py", "base": "http://localhost:8092",
               "first": "Schema 裸答", "retry": "查教材+经验包", "confirm": True},
    "newborn": {"server": "newborn_server.py", "base": "http://localhost:8093",
                "first": "Schema+继承经验包", "retry": "查教材+经验包", "confirm": True},
}


def post(base, path, body):
    req = urllib.request.Request(base + path, data=json.dumps(body).encode("utf-8"),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=180) as response:
        return json.loads(response.read().decode("utf-8"))


def server_up(base):
    try:
        urllib.request.urlopen(base + "/api/models", timeout=3)
        return True
    except (urllib.error.URLError, OSError):
        return False


def correct(sql, gold_sql):
    if not sql:
        return False
    try:
        score, _ = V.score(sql, gold_sql, DB)
        return score == 1.0
    except Exception:          # noqa: BLE001
        return False


def confirm_and_maybe_publish(base, question, sql, chat_id, stage):
    """模拟点击“对”，发现新经验时直接真实发布。"""
    conf = post(base, "/api/confirm", {"question": question, "sql": sql,
                                        "chat_id": chat_id, "stage": stage})
    if not conf.get("has_new"):
        return "点「对」；无新经验", False
    exp = {"term": conf.get("term"), "rule_nl": conf.get("rule_nl"),
           "sql_fragment": conf.get("sql_fragment")}
    pub = post(base, "/api/publish", {"experience": exp})
    if pub.get("published"):
        return (f"点「对」；发现新经验「{conf.get('term')}」-> "
                f"已真实发布到 EvoMap（{pub.get('decision')}）"), True
    if pub.get("quarantined"):
        similarity = pub.get("similarity")
        sim_text = f"，相似度 {similarity * 100:.2f}%" if isinstance(similarity, (int, float)) else ""
        related = f"，关联资产 {pub.get('related_asset_id')}" if pub.get("related_asset_id") else ""
        return (f"点「对」；发现新经验「{conf.get('term')}」-> "
                f"疑似与已撤销资产重复，已进入隔离审核{sim_text}{related}"), False
    return f"点「对」；发现新经验「{conf.get('term')}」-> 发布失败：{pub.get('msg')}", False


def accept_answer(cfg, base, question, sql, chat_id, stage):
    if not cfg["confirm"]:
        return "点「对」；local 模式无需确认或发布", False
    return confirm_and_maybe_publish(base, question, sql, chat_id, stage)


def verdict(ok):
    return "✓ 与标准答案一致" if ok else "✗ 与标准答案不一致"


def start_server(mode, cfg, base):
    if server_up(base):
        print(f"{D}检测到服务已运行，直接使用：{base}{X}")
        return None
    server = cfg["server"]
    print(f"{D}服务未运行，正在启动 {server} …{X}")
    proc = subprocess.Popen([sys.executable, str(HERE / server)], cwd=str(HERE))
    for _ in range(30):
        if server_up(base):
            return proc
        if proc.poll() is not None:
            break
        time.sleep(1)
    if proc.poll() is None:
        proc.terminate()
    sys.exit(f"启动 {mode} 服务（{server}）失败。")


def save_auto_chats(mode, chats):
    """只覆盖当前模式的自动会话，保留另外两个模式的历史。"""
    path = HERE / "auto_chats.json"
    try:
        existing = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except (OSError, json.JSONDecodeError):
        existing = {}
    if isinstance(existing, dict):
        data = existing
    elif isinstance(existing, list):
        # 兼容旧版顶层数组；新版会话自带 mode，最早期数据默认归入 evolve。
        legacy_mode = next((c.get("mode") for c in existing
                            if isinstance(c, dict) and c.get("mode") in MODES), "evolve")
        data = {legacy_mode: existing}
    else:
        data = {}
    for name in MODES:
        if not isinstance(data.get(name), list):
            data[name] = []
    data[mode] = chats
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(path)
    # dashboard.html 可直接双击打开；本地 file:// 页面不能 fetch JSON，改由脚本注入。
    js_path = HERE / "auto_chats_data.js"
    js_temp = js_path.with_suffix(js_path.suffix + ".tmp")
    js_temp.write_text(
        "window.REHOBOAM_AUTO_CHATS = " + json.dumps(data, ensure_ascii=False) + ";\n",
        encoding="utf-8",
    )
    js_temp.replace(js_path)


def main():
    ap = argparse.ArgumentParser(description="自动评测 Rehoboam 三种模式")
    ap.add_argument("--mode", choices=MODES, default="evolve", help="默认 evolve")
    ap.add_argument("--base", help="覆盖该模式的默认服务地址")
    args = ap.parse_args()
    mode, cfg = args.mode, MODES[args.mode]
    base = (args.base or cfg["base"]).rstrip("/")
    gold_cases = GOLD[:5]
    if len(gold_cases) < 5:
        sys.exit(f"gold.json 只有 {len(gold_cases)} 道题，至少需要 5 道。")

    proc = start_server(mode, cfg, base)
    print(f"\n{B}自动评测 [{mode}] 5 道 gold（每题最多两轮）-> {base}{X}")
    if cfg["confirm"]:
        print(f"{R}注意：增强轮答对并发现新经验时，将真实发布到 EvoMap。{X}")
    print()

    run_id = int(time.time())
    chats, first_ok, final_ok, published = [], 0, 0, 0
    for i, gold in enumerate(gold_cases):
        question, gold_sql = gold["question"], gold["gold_sql"]
        chat_id = run_id * 100 + i
        chat = {"id": chat_id, "title": question[:22], "mode": mode,
                "msgs": [{"role": "u", "text": question}]}
        print(f"{B}窗口 {i + 1} · {question}{X}")

        first = post(base, "/api/ask", {"question": question, "chat_id": chat_id})
        ok1 = correct(first.get("sql"), gold_sql)
        first_ok += int(ok1)
        first["kind"], first["auto_verdict"] = "cold", verdict(ok1)
        print(f"  {cfg['first']} -> {G+'对'+X if ok1 else R+'不对'+X}  rows={first.get('rows')}")
        if ok1:
            feedback, did_publish = accept_answer(cfg, base, question, first.get("sql"), chat_id, "cold")
            first["auto_feedback"] = feedback
            published += int(did_publish)
            print(f"  {feedback}")
            chat["msgs"].append({"role": "a", "data": first, "q": question})
            final_ok += 1
        else:
            first["auto_feedback"] = f"点「不对，{cfg['retry']}」"
            chat["msgs"].append({"role": "a", "data": first, "q": question})
            second = post(base, "/api/retry", {"question": question, "chat_id": chat_id})
            ok2 = correct(second.get("sql"), gold_sql)
            second["kind"] = "textbook" if mode == "local" else "enriched"
            second["auto_verdict"] = verdict(ok2)
            print(f"  {cfg['retry']} -> {G+'对'+X if ok2 else R+'不对'+X}  rows={second.get('rows')}")
            if ok2:
                feedback, did_publish = accept_answer(cfg, base, question, second.get("sql"), chat_id, "enriched")
                second["auto_feedback"] = feedback
                published += int(did_publish)
                print(f"  {feedback}")
                final_ok += 1
            else:
                second["auto_feedback"] = "还是不对 -> 停止（最多两轮）"
            chat["msgs"].append({"role": "a", "data": second, "q": question})
        chats.append(chat)
        print()

    save_auto_chats(mode, chats)
    print(f"{B}{'=' * 60}{X}")
    print(f"模式 {mode} | 首轮正确 {first_ok}/5 -> 两轮后正确 {final_ok}/5")
    if cfg["confirm"]:
        print(f"本次真实发布经验 {published} 条")
    print("过程已写入 chat_log.jsonl；对话已写入 auto_chats.json")
    print(f"浏览器查看历史：{base}/?autoload")
    print("=" * 60)

    if proc is not None:
        print(f"\n{D}服务仍在运行（由本脚本启动），Ctrl+C 结束。{X}")
        try:
            proc.wait()
        except KeyboardInterrupt:
            proc.terminate()


if __name__ == "__main__":
    main()

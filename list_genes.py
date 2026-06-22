"""
List every asset this node has published on EvoMap (account-local view).

Uses /a2a/assets/published-by-me — node-scoped, so it shows ONLY your own
assets, never anyone else's. Use it to audit what you've published and to
confirm nothing has been promoted to the global pool (status != promoted).

Run:
    python list_genes.py
    python list_genes.py --include-revoked   # 包含已撤销的审计历史
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from config import load_env        # noqa: E402
load_env(HERE / ".env")            # 让 EVOMAP_NODE_ID/SECRET 从 .env 注入环境
import evomap_client as E          # noqa: E402

GLOBAL = {"promoted"}  # statuses that mean "visible to the whole network"
REVOKED = {"revoked", "deleted", "removed"}


def label(a: dict) -> str:
    p = a.get("payload") or {}
    return (a.get("summary") or p.get("summary") or a.get("trigger_text")
            or (",".join(p.get("trigger", [])) if p.get("trigger") else "") or "—")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="查看当前节点发布的 EvoMap 资产。")
    parser.add_argument(
        "--include-revoked",
        action="store_true",
        help="同时显示 revoked/deleted/removed 审计历史",
    )
    return parser.parse_args()


def main():
    args = parse_args()
    E.configure_logging(False)
    c = E.EvoMapClient()
    if not c.is_registered:
        sys.exit("No EvoMap node credentials found.")
    r = c.published_by_me(status="all", fields="content,trigger,summary", limit=500)
    all_assets = r.get("assets", [])
    revoked_count = sum(str(a.get("status", "")).lower() in REVOKED for a in all_assets)
    assets = all_assets if args.include_revoked else [
        a for a in all_assets if str(a.get("status", "")).lower() not in REVOKED
    ]
    print(f"\n节点 {c.node_id} 当前显示 {len(assets)} 个资产", end="")
    if not args.include_revoked and revoked_count:
        print(f"（另隐藏已撤销历史 {revoked_count} 个）：\n")
    else:
        print("：\n")
    print(f"{'#':>2}  {'类型':<14} {'状态':<11} {'GDI':>5}  {'asset_id':<22} 摘要")
    print("-" * 100)
    counts, promoted = {}, []
    for i, a in enumerate(assets, 1):
        t = a.get("asset_type", "?")
        st = a.get("status", "?")
        counts[t] = counts.get(t, 0) + 1
        if st in GLOBAL:
            promoted.append(a.get("asset_id"))
        gdi = a.get("gdi_score")
        gdi = f"{gdi:.1f}" if isinstance(gdi, (int, float)) else "-"
        aid = (a.get("asset_id") or "")[:22]
        print(f"{i:>2}  {t:<14} {st:<11} {gdi:>5}  {aid:<22} {label(a)[:46]}")

    print("-" * 100)
    print("按类型：", ", ".join(f"{k} {v}" for k, v in counts.items()) or "(无)")
    if args.include_revoked and revoked_count:
        print(
            f"\n✓ {revoked_count} 个 revoked 资产仅作为审计历史保留，"
            "不会继续发布、检索或复用。"
        )
    if promoted:
        print(f"\n⚠ 有 {len(promoted)} 个资产已 promoted（= 全球可见、别人能搜/fetch）：")
        for aid in promoted:
            print("   ", aid)
    else:
        print("\n✓ 没有任何资产是 promoted，当前没有全球公开资产。")


if __name__ == "__main__":
    main()

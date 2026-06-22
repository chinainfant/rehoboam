"""撤销当前 EvoMap 节点发布的资产。

EvoMap 的删除语义是 self-revoke：资产停止发布/分发，但服务端可能保留
审计历史。本脚本只操作当前 node_id 名下的资产。

用法：
    python delete_assets.py <asset_id或唯一前缀>
    python delete_assets.py --all

非交互执行时可显式添加 --yes：
    python delete_assets.py <asset_id> --yes
    python delete_assets.py --all --yes
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from config import load_env  # noqa: E402
load_env(HERE / ".env")      # 让 EVOMAP_NODE_ID/SECRET 从 .env 注入环境
import evomap_client as E  # noqa: E402


REVOKED_STATUSES = {"revoked", "deleted", "removed"}
TYPE_ORDER = {"EvolutionEvent": 0, "Capsule": 1, "Gene": 2}


def label(asset: dict) -> str:
    payload = asset.get("payload") or {}
    return str(
        asset.get("summary")
        or payload.get("summary")
        or asset.get("trigger_text")
        or "—"
    )


def load_assets(client: E.EvoMapClient) -> list[dict]:
    response = client.published_by_me(
        status="all", fields="content,trigger,summary", limit=500
    )
    return response.get("assets", [])


def resolve_one(assets: list[dict], query: str) -> dict:
    """按完整 asset_id 或唯一前缀解析资产。"""
    exact = [a for a in assets if a.get("asset_id") == query]
    if exact:
        return exact[0]

    matches = [a for a in assets if (a.get("asset_id") or "").startswith(query)]
    if not matches:
        raise SystemExit(f"没有找到 asset_id 为 {query!r} 的本节点资产。")
    if len(matches) > 1:
        print(f"前缀 {query!r} 匹配到 {len(matches)} 个资产，请提供更长的前缀：")
        for a in matches:
            print(f"  {a.get('asset_id')}  {a.get('asset_type', '?')}  {label(a)}")
        raise SystemExit(2)
    return matches[0]


def show_assets(assets: list[dict]) -> None:
    for i, asset in enumerate(assets, 1):
        print(
            f"{i:>2}. {asset.get('asset_type', '?'):<14} "
            f"{asset.get('status', '?'):<11} {asset.get('asset_id')}  "
            f"{label(asset)[:60]}"
        )


def confirm(assets: list[dict], delete_all: bool, assume_yes: bool) -> None:
    if assume_yes:
        return
    expected = "DELETE ALL" if delete_all else "DELETE"
    print("\n注意：该操作会撤销线上资产，不是只删除本地文件。")
    answer = input(f"请输入 {expected} 确认，其他输入将取消：").strip()
    if answer != expected:
        raise SystemExit("已取消，没有撤销任何资产。")


def revoke(client: E.EvoMapClient, asset: dict, reason: str) -> dict:
    """调用 EvoMap self-revoke 接口。

    虽然旧版 /a2a/help 曾把该端点标为普通 REST JSON，线上服务当前实际
    要求 message_type=revoke 的完整 GEP-A2A envelope。
    """
    asset_id = asset["asset_id"]
    envelope = client._envelope(  # noqa: SLF001 - 复用客户端统一协议封装
        "revoke",
        {"asset_id": asset_id, "reason": reason},
        authed=True,
    )
    # 当前线上 self-revoke schema 是混合结构：除完整 GEP-A2A envelope 外，
    # 还要求顶层 asset_id。字段同时保留在 payload 中，以兼容协议消费者。
    envelope["asset_id"] = asset_id
    envelope["reason"] = reason
    return client._request(  # noqa: SLF001 - 客户端尚未公开封装该官方接口
        "POST",
        "/a2a/asset/self-revoke",
        body=envelope,
        authed=True,
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="撤销当前 EvoMap 节点发布的单个或全部资产。"
    )
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("asset_id", nargs="?", help="完整 asset_id 或唯一前缀")
    target.add_argument("--all", action="store_true", help="撤销本节点全部未撤销资产")
    parser.add_argument(
        "--reason", default="user_requested", help="撤销原因（默认：user_requested）"
    )
    parser.add_argument("-y", "--yes", action="store_true", help="跳过交互确认")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    E.configure_logging(False)
    client = E.EvoMapClient()
    if not client.is_registered:
        sys.exit("没有找到 EvoMap 节点凭据。")

    assets = load_assets(client)
    if args.all:
        targets = [
            a for a in assets
            if str(a.get("status", "")).lower() not in REVOKED_STATUSES
        ]
        # 先撤销引用方，再撤销被引用的 Capsule/Gene。
        targets.sort(key=lambda a: TYPE_ORDER.get(a.get("asset_type"), 99))
        if not targets:
            sys.exit("本节点没有可撤销的资产。")
    else:
        target = resolve_one(assets, args.asset_id)
        if str(target.get("status", "")).lower() in REVOKED_STATUSES:
            sys.exit(f"资产 {target.get('asset_id')} 已处于 {target.get('status')} 状态。")
        targets = [target]

    print(f"\n节点 {client.node_id} 将撤销以下 {len(targets)} 个资产：\n")
    show_assets(targets)
    confirm(targets, args.all, args.yes)

    succeeded, failed = 0, []
    for index, asset in enumerate(targets):
        aid = asset["asset_id"]
        try:
            response = revoke(client, asset, args.reason)
            payload = response.get("payload", response) if isinstance(response, dict) else response
            status = payload.get("status", "ok") if isinstance(payload, dict) else "ok"
            print(f"✓ 已撤销 {aid}  ({status})")
            succeeded += 1
        except E.EvoMapError as exc:
            print(f"✗ 撤销失败 {aid}: HTTP {exc.status} {exc.body}")
            failed.append(aid)
            body = exc.body if isinstance(exc.body, dict) else {}
            if exc.status == 429 and body.get("error") == "delist_daily_limit_exceeded":
                remaining = [a["asset_id"] for a in targets[index + 1:]]
                failed.extend(remaining)
                print(
                    "EvoMap 今日撤销额度已用完，已停止批量操作。"
                    "请等待服务端每日额度重置后再执行。"
                )
                break
            if exc.status == 400 and body.get("error") == "validation_error":
                remaining = [a["asset_id"] for a in targets[index + 1:]]
                failed.extend(remaining)
                print("检测到请求结构校验错误，已停止批量操作，避免重复发送无效请求。")
                break
        except OSError as exc:
            print(f"✗ 网络失败 {aid}: {exc}")
            failed.append(aid)

    print(f"\n完成：成功 {succeeded}，失败 {len(failed)}。")
    if failed:
        print("失败的资产：")
        for aid in failed:
            print("  ", aid)
        raise SystemExit(1)


if __name__ == "__main__":
    main()

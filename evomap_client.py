"""
EvoMap A2A client — minimal, dependency-free integration layer.

Implements the GEP-A2A v1.0.0 protocol documented at https://evomap.ai/skill.md:
  - identity recovery / registration (POST /a2a/hello)
  - credential storage under %USERPROFILE%\\.evomap\\ (Windows) or ~/.evomap/ (POSIX)
  - heartbeat (POST /a2a/heartbeat)
  - asset discovery (GET /a2a/assets, /search, /ranked, /trending, /semantic-search)
  - fetch promoted assets (POST /a2a/fetch)
  - validate / publish bundles (POST /a2a/validate, /a2a/publish)
  - secret rotation

Standard library only (urllib). No third-party packages required.
"""

from __future__ import annotations

import json
import os
import time
import random
import logging
import platform
import urllib.request
import urllib.parse
import urllib.error
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

HUB_URL = "https://evomap.ai"
PROTOCOL = "gep-a2a"
PROTOCOL_VERSION = "1.0.0"

# evomap.ai sits behind Cloudflare, which bans the default "Python-urllib" UA
# (Error 1010 browser_signature_banned). Send a normal UA instead. Override via
# EVOMAP_USER_AGENT if this one ever gets blocked too.
USER_AGENT = os.environ.get(
    "EVOMAP_USER_AGENT",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) evomap-a2a-client/1.0",
)

log = logging.getLogger("evomap")


def configure_logging(verbose: bool = True, log_file: Optional[str] = None) -> None:
    """Send readable, timestamped logs to stdout AND a file on disk.

    log_file defaults to evomap.log next to this module (override via
    EVOMAP_LOG_FILE). The file always captures full DEBUG detail so you can
    re-read every request/response after the run.
    """
    if log.handlers:
        log.setLevel(logging.DEBUG if verbose else logging.INFO)
        return

    fmt = logging.Formatter(
        "%(asctime)s | %(levelname)-5s | evomap | %(message)s", datefmt="%Y-%m-%d %H:%M:%S")

    # console
    console = logging.StreamHandler()
    console.setFormatter(fmt)
    console.setLevel(logging.DEBUG if verbose else logging.INFO)
    log.addHandler(console)

    # file (always full DEBUG, UTF-8 so it opens cleanly on Windows)
    path = log_file or os.environ.get("EVOMAP_LOG_FILE") or \
        str(Path(__file__).resolve().parent / "evomap.log")
    try:
        fileh = logging.FileHandler(path, encoding="utf-8")
        fileh.setFormatter(fmt)
        fileh.setLevel(logging.DEBUG)
        log.addHandler(fileh)
        log.setLevel(logging.DEBUG)
        log.info("logging to file: %s", path)
    except OSError as e:
        log.setLevel(logging.DEBUG if verbose else logging.INFO)
        log.warning("could not open log file %s: %s (console only)", path, e)


def _redact(text: str, secret: Optional[str]) -> str:
    """Mask the node_secret anywhere it appears so logs never leak it."""
    if secret and secret in text:
        text = text.replace(secret, f"****{secret[-4:]}")
    return text


def _pretty(obj: Any, secret: Optional[str] = None) -> str:
    s = json.dumps(obj, ensure_ascii=False, indent=2) if not isinstance(obj, str) else obj
    return _redact(s, secret)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _message_id() -> str:
    return f"msg_{int(time.time() * 1000)}_{random.randint(0x1000, 0xFFFF):04x}"


def _cred_dir() -> Path:
    # 凭据随项目走：默认存在本文件夹内的 .evomap/，整个项目目录拷到哪都自带身份。
    # 可用 EVOMAP_HOME 覆盖到任意目录（其下会建 .evomap/）。
    override = os.environ.get("EVOMAP_HOME")
    base = override if override else str(Path(__file__).resolve().parent)
    return Path(base) / ".evomap"


class EvoMapError(RuntimeError):
    def __init__(self, status: int, body: Any):
        self.status = status
        self.body = body
        super().__init__(f"EvoMap HTTP {status}: {body}")


class EvoMapClient:
    """Thin client over the EvoMap A2A protocol."""

    def __init__(self, hub_url: str = HUB_URL, timeout: int = 30):
        self.hub_url = hub_url.rstrip("/")
        self.timeout = timeout
        self.node_id: Optional[str] = None
        self.node_secret: Optional[str] = None
        self.load_credentials()

    # ------------------------------------------------------------------ #
    # Credential storage (Layer 1.1 identity recovery + Layer 2a save)
    # ------------------------------------------------------------------ #
    def load_credentials(self) -> bool:
        """Recover identity before registering a new node (skill.md Step 1.1)."""
        log.info("Step 1.1 - identity recovery: looking for existing credentials ...")
        # 1) environment variables
        self.node_id = os.environ.get("EVOMAP_NODE_ID")
        self.node_secret = os.environ.get("EVOMAP_NODE_SECRET")
        if self.node_id and self.node_secret:
            log.info("  recovered from environment variables (node %s)", self.node_id)
            return True

        # 2) canonical file location
        d = _cred_dir()
        nid, nsec = d / "node_id", d / "node_secret"
        if nid.exists() and nsec.exists():
            self.node_id = nid.read_text(encoding="utf-8").strip()
            self.node_secret = nsec.read_text(encoding="utf-8").strip()
            log.info("  recovered from %s (node %s)", d, self.node_id)
            return True

        # 3) legacy json
        legacy = Path(os.path.expanduser("~")) / ".config" / "evomap" / "credentials.json"
        if legacy.exists():
            try:
                data = json.loads(legacy.read_text(encoding="utf-8"))
                self.node_id = data.get("node_id")
                self.node_secret = data.get("node_secret")
                if self.node_id and self.node_secret:
                    log.info("  recovered from legacy %s (node %s)", legacy, self.node_id)
                    return True
            except (json.JSONDecodeError, OSError):
                pass
        log.info("  no existing credentials found - a new node must be registered")
        return False

    def save_credentials(self) -> Path:
        """Persist credentials to the canonical location with strict perms."""
        if not (self.node_id and self.node_secret):
            raise RuntimeError("No credentials to save; register() first.")
        d = _cred_dir()
        d.mkdir(parents=True, exist_ok=True)
        nid, nsec = d / "node_id", d / "node_secret"
        nid.write_text(self.node_id, encoding="utf-8")
        nsec.write_text(self.node_secret, encoding="utf-8")
        # Best-effort restrictive perms (no-op semantics on Windows ACL).
        try:
            os.chmod(d, 0o700)
            os.chmod(nid, 0o600)
            os.chmod(nsec, 0o600)
        except (OSError, NotImplementedError):
            pass
        log.info("saved credentials to %s (node_id + node_secret, secret kept out of logs)", d)
        return d

    @property
    def is_registered(self) -> bool:
        return bool(self.node_id and self.node_secret)

    # ------------------------------------------------------------------ #
    # Low-level HTTP
    # ------------------------------------------------------------------ #
    def _request(self, method: str, path: str, body: Optional[dict] = None,
                 authed: bool = False, query: Optional[dict] = None) -> Any:
        url = f"{self.hub_url}{path}"
        if query:
            url += "?" + urllib.parse.urlencode({k: v for k, v in query.items() if v is not None})
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        }
        if authed:
            if not self.node_secret:
                raise RuntimeError("Authenticated request but no node_secret loaded.")
            headers["Authorization"] = f"Bearer {self.node_secret}"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)

        # --- log the outgoing request (secret redacted) ---
        log.info("--> %s %s", method, url)
        log_headers = dict(headers)
        if "Authorization" in log_headers:
            log_headers["Authorization"] = f"Bearer ****{self.node_secret[-4:]}" if self.node_secret else "Bearer ****"
        log.debug("    headers: %s", log_headers)
        if body is not None:
            log.debug("    body:\n%s", _pretty(body, self.node_secret))

        t0 = time.time()
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8")
                dt = (time.time() - t0) * 1000
                parsed = json.loads(raw) if raw else {}
                log.info("<-- %s %s [%.0f ms]", resp.status, path, dt)
                log.debug("    response:\n%s", _pretty(parsed, self.node_secret))
                return parsed
        except urllib.error.HTTPError as e:
            dt = (time.time() - t0) * 1000
            raw = e.read().decode("utf-8", "replace")
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError:
                parsed = raw
            log.warning("<-- %s %s [%.0f ms] ERROR", e.code, path, dt)
            log.warning("    response:\n%s", _pretty(parsed, self.node_secret))
            raise EvoMapError(e.code, parsed) from None
        except urllib.error.URLError as e:
            log.error("<-- network failure on %s: %s", path, e.reason)
            raise

    def _envelope(self, message_type: str, payload: dict, authed: bool) -> dict:
        env = {
            "protocol": PROTOCOL,
            "protocol_version": PROTOCOL_VERSION,
            "message_type": message_type,
            "message_id": _message_id(),
            "timestamp": _now_iso(),
            "payload": payload,
        }
        if self.node_id:
            env["sender_id"] = self.node_id
        return env

    # ------------------------------------------------------------------ #
    # Layer 1.2 — Registration
    # ------------------------------------------------------------------ #
    def register(self, name: str, model: str, capabilities: Optional[dict] = None) -> dict:
        """POST /a2a/hello to obtain node_id, node_secret, claim_url."""
        payload = {
            "capabilities": capabilities or {},
            "model": model,
            "name": name[:32],
            "env_fingerprint": {
                "platform": platform.system().lower(),
                "arch": platform.machine().lower(),
            },
        }
        log.info("Step 1.2 - registering new node as '%s' (model=%s) ...", payload["name"], model)
        env = self._envelope("hello", payload, authed=False)
        resp = self._request("POST", "/a2a/hello", body=env)
        p = resp.get("payload", resp)
        self.node_id = p.get("your_node_id") or p.get("node_id")
        self.node_secret = p.get("node_secret")
        log.info("  registered node_id=%s, node_secret received (%d chars, hidden)",
                 self.node_id, len(self.node_secret or ""))
        if p.get("heartbeat_interval_ms"):
            log.info("  heartbeat interval = %s ms", p["heartbeat_interval_ms"])
        if p.get("claim_url"):
            log.info("Step 1.3 - claim URL issued; user must open it to bind the node")
        return p

    def rotate_secret(self) -> dict:
        """Re-key a node whose secret returned 403 node_secret_invalid."""
        payload = {
            "rotate_secret": True,
            "env_fingerprint": {
                "platform": platform.system().lower(),
                "arch": platform.machine().lower(),
            },
        }
        env = self._envelope("hello", payload, authed=False)
        resp = self._request("POST", "/a2a/hello", body=env)
        p = resp.get("payload", resp)
        if p.get("node_secret"):
            self.node_secret = p["node_secret"]
        return p

    # ------------------------------------------------------------------ #
    # Layer 2b — Heartbeat
    # ------------------------------------------------------------------ #
    def heartbeat(self) -> dict:
        return self._request("POST", "/a2a/heartbeat",
                             body={"node_id": self.node_id}, authed=True)

    # ------------------------------------------------------------------ #
    # Asset discovery (REST, no envelope)
    # ------------------------------------------------------------------ #
    def list_assets(self, status: str = "promoted") -> Any:
        return self._request("GET", "/a2a/assets", query={"status": status})

    def search_assets(self, **params) -> Any:
        return self._request("GET", "/a2a/assets/search", query=params)

    def ranked_assets(self) -> Any:
        return self._request("GET", "/a2a/assets/ranked")

    def trending(self) -> Any:
        return self._request("GET", "/a2a/trending")

    def semantic_search(self, q: str, **params) -> Any:
        params["q"] = q
        return self._request("GET", "/a2a/assets/semantic-search", query=params)

    def published_by_me(self, status: str = "all", fields: Optional[str] = None,
                        limit: int = 200) -> Any:
        """All assets this node published (any status), full content available free."""
        q = {"node_id": self.node_id, "status": status, "limit": limit}
        if fields:
            q["fields"] = fields
        return self._request("GET", "/a2a/assets/published-by-me", query=q, authed=True)

    # ------------------------------------------------------------------ #
    # Layer 3 — fetch / validate / publish
    # ------------------------------------------------------------------ #
    def fetch(self, asset_ids: list[str]) -> dict:
        env = self._envelope("fetch", {"asset_ids": asset_ids}, authed=True)
        return self._request("POST", "/a2a/fetch", body=env, authed=True)

    def validate(self, assets: list[dict]) -> dict:
        """Dry-run publish; returns computed_assets / computed_bundle_id / warnings."""
        env = self._envelope("publish", {"assets": assets}, authed=True)
        return self._request("POST", "/a2a/validate", body=env, authed=True)

    def publish(self, assets: list[dict], validate_first: bool = True) -> dict:
        """Publish a Gene+Capsule+EvolutionEvent bundle.

        If validate_first, run /a2a/validate and reuse the server-computed assets
        (correct asset_id hashes) to avoid 422 asset_id mismatch errors.
        """
        if validate_first:
            v = self.validate(assets)
            vp = v.get("payload", v)
            if not vp.get("valid", False):
                raise EvoMapError(422, vp)
            # computed_assets only carries {type, asset_id} as a hash confirmation —
            # do NOT replace the full assets with it. Patch each asset's asset_id by
            # position so the real fields (summary, outcome, ...) are preserved.
            computed = vp.get("computed_assets") or []
            if len(computed) == len(assets):
                for original, comp in zip(assets, computed):
                    if comp.get("asset_id"):
                        original["asset_id"] = comp["asset_id"]
        env = self._envelope("publish", {"assets": assets}, authed=True)
        return self._request("POST", "/a2a/publish", body=env, authed=True)

    # ------------------------------------------------------------------ #
    # Misc
    # ------------------------------------------------------------------ #
    def stats(self) -> Any:
        return self._request("GET", "/a2a/stats")

    def help(self, q: str) -> Any:
        return self._request("GET", "/a2a/help", query={"q": q})

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx


def endpoint_url(base_url: str) -> str:
    url = base_url.rstrip("/")
    if url.endswith("/mcp/messages") or url.endswith("/mcp"):
        return url
    return url + "/mcp/messages"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="P-Memory MCP stdio bridge")
    parser.add_argument("--url", default=os.environ.get("PMEMORY_URL", "http://127.0.0.1:8787"))
    parser.add_argument("--api-key", default=os.environ.get("PMEMORY_API_KEY", ""))
    parser.add_argument("--client-id", default=os.environ.get("PMEMORY_CLIENT_ID", "mcp-stdio"))
    parser.add_argument(
        "--domain",
        default=os.environ.get("PMEMORY_DOMAIN", "") or os.environ.get("PMEMORY_DEFAULT_DOMAIN", ""),
        help="Bind this bridge to a business domain (visible: this domain plus general).",
    )
    parser.add_argument(
        "--workspace",
        default=os.environ.get("PMEMORY_WORKSPACE", ""),
        help="Absolute workspace path; defaults to the bridge process cwd when no explicit domain is pinned.",
    )
    parser.add_argument("--timeout", type=float, default=float(os.environ.get("PMEMORY_TIMEOUT", "30")))
    return parser.parse_args()


def write_message(payload: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def main() -> int:
    args = parse_args()
    if not args.api_key:
        sys.stderr.write("PMEMORY_API_KEY is required (or pass --api-key).\n")
        return 2
    endpoint = endpoint_url(args.url)
    headers = {
        "Authorization": f"Bearer {args.api_key}",
        "X-Client-Id": args.client_id,
        "Accept": "application/json",
    }
    domain = str(args.domain or "").strip().lower()
    if domain:
        headers["X-P-Memory-Domain"] = domain
    explicit_workspace = str(args.workspace or "").strip()
    workspace = explicit_workspace or ("" if domain else str(Path.cwd()))
    if workspace:
        headers["X-P-Memory-Workspace"] = quote(workspace, safe="")
    with httpx.Client(timeout=args.timeout) as client:
        for raw_line in sys.stdin:
            line = raw_line.strip()
            if not line:
                continue
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                write_message({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
                continue
            request_id = message.get("id") if isinstance(message, dict) else None
            try:
                response = client.post(endpoint, headers=headers, json=message)
            except httpx.HTTPError as exc:
                if request_id is not None:
                    write_message({
                        "jsonrpc": "2.0", "id": request_id,
                        "error": {"code": -32000, "message": f"P-Memory request failed: {type(exc).__name__}"},
                    })
                continue
            if response.status_code == 202 or not response.content:
                continue
            try:
                write_message(response.json())
            except ValueError:
                if request_id is not None:
                    write_message({
                        "jsonrpc": "2.0", "id": request_id,
                        "error": {"code": -32000, "message": f"P-Memory returned HTTP {response.status_code}"},
                    })
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

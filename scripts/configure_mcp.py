#!/usr/bin/env python3
"""Generate gitignored project-level MCP configs (.mcp.json and .agents/mcp_config.json)
and optionally merge into Antigravity global ~/.gemini/config/mcp_config.json."""

from __future__ import annotations

import argparse
import datetime
import json
import shlex
import shutil
import sys
from pathlib import Path


def parse_env_file(path: Path) -> dict[str, str]:
    """Parse simple shell KEY=VALUE env files (supporting optional 'export ' and inline comments)."""
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for lineno, raw_line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export ") :].lstrip()
        key, raw_val = line.split("=", 1)
        key = key.strip()
        raw_val = raw_val.strip()
        try:
            tokens = shlex.split(raw_val, comments=True, posix=True)
            val = tokens[0] if tokens else ""
        except ValueError:
            # Fallback if unclosed quote or unusual shell expression
            val = raw_val.strip("\"'")
            print(f"[WARN] {path.name}:{lineno}: could not cleanly parse value for {key}; using raw string", file=sys.stderr)
        values[key] = val
    return values


def resolve_repo_path(repo_root: Path, raw: str) -> Path:
    p = Path(raw).expanduser()
    return p if p.is_absolute() else (repo_root / p).resolve()


def build_server_entry(repo_root: Path, cfg: dict[str, str]) -> dict[str, object]:
    venv_dir = resolve_repo_path(repo_root, cfg.get("MCP_VENV_DIR", ".local/mcp-venv"))
    mcp_bin = venv_dir / "bin" / "freecad-mcp"
    if not mcp_bin.is_file():
        print(f"[WARN] MCP server binary not found yet at {mcp_bin} (run: make install-mcp)", file=sys.stderr)

    env: dict[str, str] = {
        "FREECAD_MODE": cfg.get("FREECAD_MODE", "socket"),
        "FREECAD_SOCKET_HOST": cfg.get("FREECAD_SOCKET_HOST", "localhost"),
        "FREECAD_SOCKET_PORT": cfg.get("FREECAD_SOCKET_PORT", "9876"),
        "FREECAD_XMLRPC_PORT": cfg.get("FREECAD_XMLRPC_PORT", "9875"),
        "FREECAD_TIMEOUT_MS": cfg.get("FREECAD_TIMEOUT_MS", "60000"),
    }
    if cfg.get("FREECAD_ALLOW_UNSAFE_CODE", "false").lower() == "true":
        env["FREECAD_ALLOW_UNSAFE_CODE"] = "true"
    if cfg.get("FREECAD_ALLOW_UNREVIEWED_FILE_OPERATIONS", "false").lower() == "true":
        env["FREECAD_ALLOW_UNREVIEWED_FILE_OPERATIONS"] = "true"

    return {
        "command": str(mcp_bin),
        "args": [],
        "env": env,
    }


def merge_json_mcp_file(target: Path, server_name: str, entry: dict[str, object], backup: bool) -> None:
    data: dict[str, object] = {}
    if target.exists():
        raw_text = target.read_text(encoding="utf-8").strip()
        if raw_text:
            try:
                parsed = json.loads(raw_text)
            except json.JSONDecodeError as exc:
                raise SystemExit(f"[ERR ] Existing JSON file {target} is malformed: {exc}") from exc
            if not isinstance(parsed, dict):
                raise SystemExit(f"[ERR ] Existing JSON file {target} must have a JSON object at top level")
            data = parsed
        if backup:
            ts = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
            bak = target.with_suffix(f"{target.suffix}.bak.{ts}")
            shutil.copy2(target, bak)
            print(f"[INFO] Backed up existing config to {bak}")

    servers = data.get("mcpServers")
    if not isinstance(servers, dict):
        servers = {}
        data["mcpServers"] = servers

    servers[server_name] = entry
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    print(f"[ OK ] Updated {target} with MCP server '{server_name}'")


def main() -> int:
    parser = argparse.ArgumentParser(description="Configure FreeCAD Robust MCP client JSON files.")
    parser.add_argument(
        "--server-name",
        default="freecad",
        help="Key name under mcpServers (default: freecad)",
    )
    parser.add_argument(
        "--antigravity",
        action="store_true",
        help="Also merge into ~/.gemini/config/mcp_config.json (creates a timestamped backup first)",
    )
    parser.add_argument(
        "--no-project",
        action="store_true",
        help="Skip writing project-level .mcp.json and .agents/mcp_config.json",
    )
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parent.parent
    cfg = parse_env_file(repo_root / "config.env.example")
    cfg.update(parse_env_file(repo_root / "config.env"))

    entry = build_server_entry(repo_root, cfg)
    ag_entry = {**entry, "disabled": False}
    env_cfg = entry["env"]
    assert isinstance(env_cfg, dict)
    print(
        "[INFO] MCP security flags: "
        f"allow_unsafe_code={env_cfg.get('FREECAD_ALLOW_UNSAFE_CODE', 'false')}, "
        f"allow_unreviewed_file_operations={env_cfg.get('FREECAD_ALLOW_UNREVIEWED_FILE_OPERATIONS', 'false')}"
    )

    if not args.no_project:
        merge_json_mcp_file(repo_root / ".mcp.json", args.server_name, entry, backup=False)
        merge_json_mcp_file(
            repo_root / ".agents" / "mcp_config.json",
            args.server_name,
            ag_entry,
            backup=False,
        )

    if args.antigravity:
        ag_config = Path.home() / ".gemini" / "config" / "mcp_config.json"
        merge_json_mcp_file(ag_config, args.server_name, ag_entry, backup=True)

    return 0


if __name__ == "__main__":
    sys.exit(main())

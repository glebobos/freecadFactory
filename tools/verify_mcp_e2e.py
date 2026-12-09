#!/usr/bin/env python3
"""End-to-end verification: boots a temporary headless FreeCAD bridge if none is running,
connects the paired MCP server over stdio, lists tools, and invokes get_freecad_version + get_connection_status."""

from __future__ import annotations

from collections import deque
import json
import os
import select
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any


def wait_for_port(proc: subprocess.Popen[str], port: int, timeout: float = 20.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return False
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.3)
            if sock.connect_ex(("127.0.0.1", port)) == 0:
                return True
        time.sleep(0.25)
    return False


def stop_process_group(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is None:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait(timeout=5)


def main() -> int:
    repo_root = Path(__file__).resolve().parent.parent
    mcp_json = repo_root / ".mcp.json"
    if not mcp_json.exists():
        print(f"[ERR ] Missing {mcp_json}. Run: make configure", file=sys.stderr)
        return 1

    cfg = json.loads(mcp_json.read_text(encoding="utf-8"))["mcpServers"]["freecad"]
    port = int(cfg.get("env", {}).get("FREECAD_SOCKET_PORT", "9876"))

    # Check if bridge is already listening; if not, start a temporary headless bridge
    already_running = False
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.3)
        already_running = sock.connect_ex(("127.0.0.1", port)) == 0

    bridge: subprocess.Popen[str] | None = None
    mcp: subprocess.Popen[str] | None = None
    stderr_tail: deque[str] = deque(maxlen=40)

    try:
        if already_running:
            print(f"[INFO] Using already-running FreeCAD bridge on 127.0.0.1:{port}")
        else:
            bridge = subprocess.Popen(
                [str(repo_root / "scripts" / "launch_freecad.sh"), "--headless-bridge"],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                start_new_session=True,
            )
            if not wait_for_port(bridge, port):
                stop_process_group(bridge)
                out = bridge.stdout.read() if bridge.stdout else ""
                print(f"[ERR ] Headless bridge failed to listen on 127.0.0.1:{port}:\n{out}", file=sys.stderr)
                return 1
            print(f"[ OK ] Temporary headless bridge listening on 127.0.0.1:{port}")

        env = os.environ.copy()
        env.update(cfg.get("env", {}))
        mcp = subprocess.Popen(
            [cfg["command"], *cfg.get("args", [])],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        assert mcp.stdin is not None and mcp.stdout is not None and mcp.stderr is not None

        def drain_stderr() -> None:
            assert mcp is not None and mcp.stderr is not None
            try:
                for line in mcp.stderr:
                    stderr_tail.append(line.rstrip("\n"))
            except ValueError:
                pass

        threading.Thread(target=drain_stderr, daemon=True).start()

        def send(payload: dict[str, Any]) -> None:
            assert mcp is not None and mcp.stdin is not None
            mcp.stdin.write(json.dumps(payload) + "\n")
            mcp.stdin.flush()

        def recv(expected_id: int, timeout: float = 15.0) -> dict[str, Any]:
            assert mcp is not None and mcp.stdout is not None
            deadline = time.monotonic() + timeout
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(
                        f"Timed out waiting for MCP response id={expected_id}. Stderr:\n" + "\n".join(stderr_tail)
                    )
                ready, _, _ = select.select([mcp.stdout], [], [], remaining)
                if not ready:
                    continue
                line = mcp.stdout.readline()
                if not line:
                    raise RuntimeError("MCP stdout closed early. Stderr:\n" + "\n".join(stderr_tail))
                line = line.strip()
                if not line:
                    continue
                obj = json.loads(line)
                if obj.get("id") == expected_id:
                    if "error" in obj:
                        raise RuntimeError(f"MCP JSON-RPC error: {obj['error']}")
                    return obj

        def call_tool(req_id: int, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
            send({"jsonrpc": "2.0", "id": req_id, "method": "tools/call", "params": {"name": name, "arguments": arguments}})
            res = recv(req_id)["result"]
            if res.get("isError"):
                raise RuntimeError(f"Tool '{name}' returned error: {res}")
            return res.get("structuredContent", res)

        send(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "freecad-e2e-check", "version": "1.0"},
                },
            }
        )
        init_res = recv(1)
        info = init_res["result"]["serverInfo"]
        server_title = info.get("title") or info.get("name", "freecad-mcp")
        print(f"[ OK ] MCP initialize: {server_title} v{info['version']}")

        send({"jsonrpc": "2.0", "method": "notifications/initialized"})

        send({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        tools = recv(2)["result"]["tools"]
        print(f"[ OK ] MCP tools/list: {len(tools)} tools exposed")

        ver = call_tool(3, "get_freecad_version", {})
        print(f"[ OK ] FreeCAD version via bridge: {ver['version']} (build {ver['build_date']})")

        st = call_tool(4, "get_connection_status", {})
        assert st["connected"] is True, f"Bridge not connected: {st}"
        print(
            f"[ OK ] Bridge connected: mode={st['mode']}, gui_available={st['gui_available']}, ping={st['last_ping_ms']:.2f}ms"
        )
        return 0
    finally:
        if mcp is not None:
            if mcp.poll() is None:
                mcp.terminate()
                try:
                    mcp.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    mcp.kill()
                    mcp.wait(timeout=5)
            for stream in (mcp.stdin, mcp.stdout, mcp.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except OSError:
                        pass
        if bridge is not None:
            stop_process_group(bridge)
            if bridge.stdout is not None:
                try:
                    bridge.stdout.close()
                except OSError:
                    pass


if __name__ == "__main__":
    sys.exit(main())

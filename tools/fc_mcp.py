#!/usr/bin/env python3
"""Reusable stdlib-only helper for driving freecad-robust-mcp typed tools over stdio.

Usage from the repository root:
    from tools.fc_mcp import FreeCADMCP, list_edges
"""

from __future__ import annotations

import base64
from collections import deque
import json
import os
import select
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

DEFAULT_REPO_ROOT = Path(__file__).resolve().parent.parent


class FreeCADMCP:
    """Thin JSON-RPC client for the paired local freecad-robust-mcp stdio server."""

    def __init__(
        self,
        repo_root: Path = DEFAULT_REPO_ROOT,
        server_name: str = "freecad",
        timeout: float = 60.0,
    ) -> None:
        self.repo_root = Path(repo_root)
        self.timeout = timeout
        self._stderr_tail: deque[str] = deque(maxlen=50)
        cfg = json.loads((self.repo_root / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"][server_name]
        env = {**os.environ, **cfg.get("env", {})}
        self.proc = subprocess.Popen(
            [cfg["command"], *cfg.get("args", [])],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        # Continuously drain stderr on a daemon thread so verbose server logs never deadlock the 64 KiB pipe
        self._stderr_thread = threading.Thread(target=self._drain_stderr, daemon=True)
        self._stderr_thread.start()
        self._id = 0
        try:
            self._rpc(
                "initialize",
                {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "freecad-cad-batch", "version": "1.0"},
                },
            )
            assert self.proc.stdin is not None
            self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
            self.proc.stdin.flush()
        except Exception:
            self.close()
            raise

    def _drain_stderr(self) -> None:
        if self.proc.stderr is None:
            return
        try:
            for line in self.proc.stderr:
                self._stderr_tail.append(line.rstrip("\n"))
        except ValueError:
            pass

    def _stderr_summary(self) -> str:
        return "\n".join(self._stderr_tail)

    def _rpc(self, method: str, params: dict[str, Any], timeout: float | None = None) -> dict[str, Any]:
        self._id += 1
        req_id = self._id
        assert self.proc.stdin is not None and self.proc.stdout is not None
        self.proc.stdin.write(
            json.dumps({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params}) + "\n"
        )
        self.proc.stdin.flush()

        effective_timeout = self.timeout if timeout is None else timeout
        deadline = time.monotonic() + effective_timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(
                    f"Timed out after {effective_timeout:.1f}s waiting for MCP '{method}' (id={req_id}). "
                    f"Stderr tail:\n{self._stderr_summary()}"
                )
            ready, _, _ = select.select([self.proc.stdout], [], [], remaining)
            if not ready:
                continue
            line = self.proc.stdout.readline()
            if not line:
                raise RuntimeError(f"MCP server closed unexpectedly:\n{self._stderr_summary()}")
            if not line.strip():
                continue
            msg = json.loads(line)
            if msg.get("id") == req_id:
                if "error" in msg:
                    raise RuntimeError(f"MCP error: {msg['error']}")
                return msg["result"]

    def call(self, tool: str, args: dict[str, Any] | None = None, timeout: float | None = None) -> dict[str, Any]:
        """Invoke a typed freecad-robust-mcp tool and return structuredContent."""
        res = self._rpc("tools/call", {"name": tool, "arguments": args or {}}, timeout=timeout)
        if res.get("isError"):
            raise RuntimeError(f"Tool '{tool}' failed: {res}")
        return res.get("structuredContent", res)

    def close_sketch_loop(self, sketch_name: str, segment_count: int, doc_name: str | None = None) -> None:
        """Add Coincident constraints closing a loop of segment_count consecutive sketch segments."""
        for i in range(segment_count):
            args: dict[str, Any] = {
                "sketch_name": sketch_name,
                "geometry1": i,
                "point1": 2,
                "geometry2": (i + 1) % segment_count,
                "point2": 1,
            }
            if doc_name is not None:
                args["doc_name"] = doc_name
            self.call("constrain_coincident", args)

    def offset_sketch(
        self,
        sketch_name: str,
        position: list[float],
        rotation: list[float] | None = None,
        doc_name: str | None = None,
    ) -> dict[str, Any]:
        """Deactivate FlatFace MapMode before set_placement so offset XY/off-XY sketches stick."""
        edit_args: dict[str, Any] = {
            "object_name": sketch_name,
            "properties": {"MapMode": "Deactivated"},
        }
        place_args: dict[str, Any] = {
            "object_name": sketch_name,
            "position": position,
        }
        if rotation is not None:
            place_args["rotation"] = rotation
        if doc_name is not None:
            edit_args["doc_name"] = doc_name
            place_args["doc_name"] = doc_name
        self.call("edit_object", edit_args)
        return self.call("set_placement", place_args)

    def save_screenshot(
        self,
        out_path: str | Path,
        view_angle: str = "Isometric",
        width: int = 1200,
        height: int = 800,
        doc_name: str | None = None,
    ) -> Path:
        """Capture a FreeCAD GUI viewport screenshot to a PNG file."""
        args: dict[str, Any] = {"view_angle": view_angle, "width": width, "height": height}
        if doc_name is not None:
            args["doc_name"] = doc_name
        shot = self.call("get_screenshot", args)
        dest = Path(out_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(base64.b64decode(shot["data"]))
        return dest

    def close(self) -> None:
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)
        for stream in (self.proc.stdin, self.proc.stdout, self.proc.stderr):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass

    def __enter__(self) -> FreeCADMCP:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


def list_edges(
    fcstd_path: str | Path,
    object_name: str,
    repo_root: Path = DEFAULT_REPO_ROOT,
) -> list[dict[str, Any]]:
    """Read-only B-rep edge inspection via ./.local/bin/freecadcmd for selective fillet/chamfer."""
    freecadcmd = Path(repo_root) / ".local" / "bin" / "freecadcmd"
    if not freecadcmd.is_file():
        raise FileNotFoundError(f"FreeCADCmd wrapper not found at {freecadcmd}. Run: make install-freecad")

    marker = "FC_EDGES_JSON="
    probe = (
        "import json, FreeCAD\n"
        f"doc = FreeCAD.openDocument({str(Path(fcstd_path).resolve())!r})\n"
        f"obj = doc.getObject({object_name!r})\n"
        "if obj is None:\n"
        f"    raise ValueError('Object not found: ' + {object_name!r})\n"
        "edges = []\n"
        "for i, e in enumerate(obj.Shape.Edges, 1):\n"
        "    bb = e.BoundBox\n"
        "    edges.append({\n"
        "        'name': f'Edge{i}',\n"
        "        'type': type(e.Curve).__name__,\n"
        "        'length': round(float(e.Length), 4),\n"
        "        'xmin': round(float(bb.XMin), 4), 'xmax': round(float(bb.XMax), 4),\n"
        "        'ymin': round(float(bb.YMin), 4), 'ymax': round(float(bb.YMax), 4),\n"
        "        'zmin': round(float(bb.ZMin), 4), 'zmax': round(float(bb.ZMax), 4),\n"
        "    })\n"
        f"print({marker!r} + json.dumps(edges))\n"
    )
    proc = subprocess.run(
        [str(freecadcmd), "-c", probe],
        capture_output=True,
        text=True,
        check=False,
    )
    for line in proc.stdout.splitlines():
        if line.startswith(marker):
            return json.loads(line[len(marker) :])
    raise RuntimeError(f"list_edges failed (rc={proc.returncode}): {proc.stdout}\n{proc.stderr}")

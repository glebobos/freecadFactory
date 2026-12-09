# freecadFactory

Automated **FreeCAD 26.3** + **`freecad-robust-mcp` (v0.8.0)** CAD factory for **WSL2 (Ubuntu 24.04 + WSLg)** — install, configure, launch, verify, and drive parametric FreeCAD modeling from AI coding agents (Antigravity, Claude Code, Cursor, Codex) over the Model Context Protocol (MCP).

## Prerequisites

- **WSL2** with **WSLg** (tested on Ubuntu 24.04; GUI requires active `DISPLAY` or `WAYLAND_DISPLAY`, headless mode works without WSLg)
- CLI tools: `make`, `curl`, `unzip`, `python3` (3.10+), and [`uv`](https://docs.astral.sh/uv/getting-started/installation/)
  ```bash
  sudo apt-get update && sudo apt-get install -y make curl unzip python3
  curl -LsSf https://astral.sh/uv/install.sh | sh
  ```
- ARM64 WSL2 users can set `FREECAD_APPIMAGE_ARCH="aarch64"` (and update `FREECAD_APPIMAGE_SHA256`) in `config.env`.

## Architecture

- **FreeCAD Runtime (`.local/freecad/`, gitignored):** Official Linux AppImage verified by SHA-256 and extracted via `--appimage-extract` (requires **no `sudo`** and **no `libfuse2`**). Exposes relocatable wrappers `.local/bin/freecad` (GUI) and `.local/bin/freecadcmd` (headless CLI).
- **MCP Server (`.local/mcp-venv/`, gitignored):** Isolated Python 3.12 virtualenv managed by `uv` containing `freecad-robust-mcp==0.8.0`.
- **Generated MCP Configs (gitignored):** `make configure` generates project-level `.mcp.json` (Claude Code / Cursor) and `.agents/mcp_config.json` (Antigravity workspace). Run `make configure-antigravity` to also merge `freecad` into global `~/.gemini/config/mcp_config.json` (with a timestamped backup).
- **Agent Guidelines & Helper:** [AGENTS.md](./AGENTS.md) documents local binaries, FreeCAD 26.3 + MCP gotchas (`MapMode`, `Part::Fillet`, verification checklist), and batching typed MCP calls via the stdlib-only [tools/fc_mcp.py](./tools/fc_mcp.py) helper.

> **Files created outside the repository:** While binaries and virtualenvs stay inside `.local/`, `make install` also writes:
> - Symlinks in `~/.local/bin/` (`freecad`, `freecadcmd`, `freecad-robust-mcp`) when `SYMLINK_USER_LOCAL_BIN="true"`
> - The matching `freecad-mcp-workbench-0.8.0` into FreeCAD's XDG `Mod/` directory (e.g. `~/.local/share/FreeCAD/v26-3/Mod/`)
> - Loopback pairing credential at `~/.freecad-robust-mcp/bridge-credential.json` (`mode 600`)
> - Opt-in global Antigravity config at `~/.gemini/config/mcp_config.json` (only when running `make configure-antigravity`)

## Quick Start

```bash
git clone https://github.com/glebobos/freecadFactory.git
cd freecadFactory

# 1. Full install (FreeCAD 26.3 + freecad-robust-mcp 0.8.0 + workbench + pairing + .mcp.json + doctor)
make install

# 2. (Optional, for Antigravity global MCP access across sessions)
make configure-antigravity

# 3. Verify live paired MCP <-> FreeCAD bridge round-trip (auto-starts a temporary headless bridge if needed)
make test-e2e

# 4. Launch FreeCAD GUI on WSLg with Robust MCP Bridge auto-started
make launch-mcp
# (Or detached: make launch-bg, or plain GUI: make launch)
```

Or to start the bridge manually inside FreeCAD GUI:
1. Switch to the **Robust MCP Bridge** workbench.
2. Click **Start MCP Bridge** in the toolbar (or **MCP Bridge -> Start Bridge**).
3. *(Optional)* Enable auto-start under **Edit -> Preferences -> Robust MCP Bridge** so the bridge starts automatically even with plain `make launch`.

### Headless Mode (No GUI Window)

```bash
make headless-bridge
```

> Note: View/screenshot tools require GUI mode. File-modifying tools work unattended by default (`FREECAD_ALLOW_UNREVIEWED_FILE_OPERATIONS="true"` in `config.env.example`).

## Available Make Targets

| Target | Purpose |
|---|---|
| `make install` | Full install (`install-freecad` + `install-mcp` + `configure` + `doctor`) |
| `make configure` | Regenerate gitignored `.mcp.json` and `.agents/mcp_config.json` |
| `make configure-antigravity` | Also merge `freecad` into `~/.gemini/config/mcp_config.json` (creates backup) |
| `make launch-mcp` / `make launch-bg` | Launch FreeCAD GUI on WSLg with MCP bridge auto-started (foreground / detached) |
| `make launch-software-gl` | Launch GUI with Mesa software OpenGL fallback (`LIBGL_ALWAYS_SOFTWARE=1`) |
| `make headless-bridge` | Run FreeCADCmd headless with MCP bridge listening |
| `make smoke-test` | Run headless OCCT geometry + STEP/FCStd export check |
| `make test-e2e` | Run live paired MCP stdio ↔ FreeCAD bridge verification |
| `make doctor` | Run full environment, FreeCAD, workbench, pairing, and config diagnostics |
| `make clean-downloads` | Delete cached installer archives in `FREECAD_INSTALL_ROOT/downloads` |

> **Moving or renaming your checkout:** Re-run `make install` (and `make configure-antigravity` if used) to refresh `~/.local/bin/*` symlinks, recreate the Python venv if its shebang path changed, and update generated MCP config paths.

## Configuration Overrides & Security

Copy `config.env.example` to `config.env` (gitignored) to customize versions, ports, WSLg graphics flags, or security policies:

```bash
cp config.env.example config.env
# Edit config.env, then re-run:
make configure
```

### Security Flags (`config.env`)
- **`FREECAD_ALLOW_UNSAFE_CODE="false"` (default):** Hides arbitrary code execution tools (`execute_python`, `safe_execute`, `run_macro`, `create_macro`). Set to `"true"` only if you explicitly want arbitrary Python execution.
- **`FREECAD_ALLOW_UNREVIEWED_FILE_OPERATIONS="true"` (default):** Bypasses local FreeCAD Qt confirmation dialogs for typed file tools (document open/save, STEP/STL/3MF/OBJ/IGES import/export, spreadsheet CSV import/export, part library reads, and CAM post-processing) so AI-driven CAD automation does not block on GUI popups.
  > **Security note:** Upstream `freecad-robust-mcp` defaults this to `"false"` (fail-closed). If you also run `make configure-antigravity`, this setting applies to the global `freecad` MCP server entry in `~/.gemini/config/mcp_config.json`. Set `FREECAD_ALLOW_UNREVIEWED_FILE_OPERATIONS="false"` in `config.env` and re-run `make configure` (and `make configure-antigravity` if used) to require interactive GUI confirmation before every file operation.

## WSLg Troubleshooting

- **3D viewport black or flickering:** Launch with Mesa software OpenGL fallback:
  ```bash
  make launch-software-gl
  ```
  Or persist `FREECAD_SOFTWARE_GL="1"` in `config.env`.
- **Try native Wayland:** `./scripts/launch_freecad.sh --wayland`
- **Re-run health check:** `make doctor`

## License & Third-Party Software

- This repository's automation scripts, configuration templates, and helpers are licensed under the **MIT License** — see [LICENSE](./LICENSE).
- `make install` downloads and installs third-party upstream software under their own licenses (not redistributed in this repository):
  - **FreeCAD** — [LGPL-2.1-or-later](https://github.com/FreeCAD/FreeCAD/blob/main/LICENSE)
  - **`freecad-robust-mcp` / Robust MCP Bridge** — [Apache-2.0](https://github.com/spkane/freecad-addon-robust-mcp-server/blob/main/LICENSE)

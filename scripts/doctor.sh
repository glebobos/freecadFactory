#!/usr/bin/env bash
# End-to-end health check for freecadFactory (FreeCAD 26.3 on WSL2 + Robust MCP Server).

set -euo pipefail
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/common.sh"

FAILURES=0

pass() { log_ok "$*"; }
warn() { log_warn "$*"; }
fail() { log_err "$*"; FAILURES=$((FAILURES + 1)); }

echo "============================================================"
echo " freecadFactory — FreeCAD on WSL2 + Robust MCP Doctor"
echo "============================================================"

# 0. Base toolchain checks
if command -v python3 >/dev/null 2>&1; then
  pass "Python 3 available: $(python3 --version 2>&1)"
else
  fail "python3 not found on PATH."
fi

# 1. WSL2 & WSLg checks
if grep -qi microsoft /proc/version 2>/dev/null; then
  pass "Running on WSL2 kernel: $(uname -r)"
else
  warn "Not running on a Microsoft WSL kernel (proceeding anyway)."
fi

if [[ -n "${DISPLAY:-}" || -n "${WAYLAND_DISPLAY:-}" ]]; then
  pass "WSLg display environment active (DISPLAY=${DISPLAY:-unset}, WAYLAND_DISPLAY=${WAYLAND_DISPLAY:-unset})"
else
  warn "No DISPLAY or WAYLAND_DISPLAY detected — GUI mode will not render until WSLg is active."
fi

# 2. FreeCAD installation checks
if [[ -x "$(freecad_apprun)" ]]; then
  pass "FreeCAD AppRun found: $(readlink -f "$(freecad_apprun)")"
else
  fail "FreeCAD AppRun missing at $(freecad_apprun). Run: make install-freecad"
fi

if [[ -x "${LOCAL_BIN_DIR}/freecadcmd" ]]; then
  FC_VER="$("${LOCAL_BIN_DIR}/freecadcmd" --version 2>&1 | head -n 1 || true)"
  pass "FreeCADCmd CLI: ${FC_VER}"
else
  fail "FreeCADCmd wrapper missing at ${LOCAL_BIN_DIR}/freecadcmd"
fi

# 3. Profile & Workbench checks
MOD_DIR=""
if MOD_DIR="$(freecad_get_mod_dir 2>/dev/null)"; then
  pass "Resolved FreeCAD Mod directory: ${MOD_DIR}"
  WB_DIR="${MOD_DIR}/freecad-mcp-workbench-${MCP_WORKBENCH_VERSION}"
  if [[ -f "${WB_DIR}/package.xml" && -d "${WB_DIR}/freecad/RobustMCPBridge" ]]; then
    pass "Robust MCP Bridge workbench ${MCP_WORKBENCH_VERSION} installed in ${WB_DIR}"
  else
    fail "Robust MCP Bridge workbench ${MCP_WORKBENCH_VERSION} not found in ${MOD_DIR}. Run: make install-mcp"
  fi
else
  fail "Could not query FreeCAD.getUserAppDataDir() via FreeCADCmd."
fi

# 4. Headless CAD smoke test
if [[ -f "${REPO_ROOT}/tools/smoke_test_headless.py" && -x "${LOCAL_BIN_DIR}/freecadcmd" ]]; then
  mkdir -p "${LOCAL_LOG_DIR}"
  SMOKE_LOG="${LOCAL_LOG_DIR}/smoke_test.log"
  if "${LOCAL_BIN_DIR}/freecadcmd" "${REPO_ROOT}/tools/smoke_test_headless.py" >"${SMOKE_LOG}" 2>&1; then
    SMOKE_LINE="$(grep 'SMOKE_TEST_OK' "${SMOKE_LOG}" | tail -n 1 || true)"
    if [[ -n "${SMOKE_LINE}" ]]; then
      pass "Headless OCCT smoke test passed: ${SMOKE_LINE}"
    else
      fail "Headless OCCT smoke test exited 0 but did not emit SMOKE_TEST_OK (see ${SMOKE_LOG})"
    fi
  else
    fail "Headless OCCT smoke test failed (see ${SMOKE_LOG})"
    tail -n 20 "${SMOKE_LOG}" >&2 || true
  fi
fi

# 5. MCP Server CLI & Pairing checks
MCP_BIN="${MCP_VENV_DIR}/bin/freecad-mcp"
if [[ -x "${MCP_BIN}" ]]; then
  if MCP_VER="$("${MCP_BIN}" --version 2>&1 | head -n 1)"; then
    pass "MCP Server binary ready: ${MCP_VER} (${MCP_BIN})"
  else
    fail "MCP Server binary at ${MCP_BIN} failed to execute (relocated venv?). Run: make install-mcp"
  fi
else
  fail "MCP Server binary missing at ${MCP_BIN}. Run: make install-mcp"
fi

CRED_FILE="${HOME}/.freecad-robust-mcp/bridge-credential.json"
if [[ -f "${CRED_FILE}" ]]; then
  PERM="$(stat -c '%a' "${CRED_FILE}")"
  if [[ "${PERM}" != "600" ]]; then
    warn "Bridge pairing credential permissions are ${PERM} (recommended 600): ${CRED_FILE}"
  else
    pass "Bridge pairing credential present: ${CRED_FILE} (mode ${PERM})"
  fi
else
  fail "Bridge pairing credential missing at ${CRED_FILE}. Run: ${MCP_BIN} --pair-bridge"
fi

# 6. Project .mcp.json check (including command executability)
if [[ -f "${REPO_ROOT}/.mcp.json" ]]; then
  if python3 - "${REPO_ROOT}/.mcp.json" <<'PYEOF'
import json, os, sys
cfg = json.load(open(sys.argv[1], encoding="utf-8"))
entry = cfg.get("mcpServers", {}).get("freecad")
assert isinstance(entry, dict), "missing mcpServers.freecad"
cmd = entry.get("command", "")
assert cmd and os.path.isfile(cmd) and os.access(cmd, os.X_OK), f"command not executable: {cmd}"
PYEOF
  then
    pass "Project .mcp.json is valid and 'freecad' command is executable"
  else
    fail "Project .mcp.json is invalid or points to a stale/non-executable command. Run: make configure"
  fi
else
  fail "Project .mcp.json not found. Run: make configure"
fi

# 7. Live bridge listener check (informational)
FREECAD_SOCKET_PORT="${FREECAD_SOCKET_PORT}" FREECAD_XMLRPC_PORT="${FREECAD_XMLRPC_PORT}" python3 - <<'PYEOF'
import os, socket
for label, env_key in [("JSON-RPC Socket", "FREECAD_SOCKET_PORT"), ("XML-RPC", "FREECAD_XMLRPC_PORT")]:
    port = int(os.environ[env_key])
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        ok = s.connect_ex(("127.0.0.1", port)) == 0
    if ok:
        print(f"\033[1;32m[ OK ]\033[0m Bridge listener active on 127.0.0.1:{port} ({label})")
    else:
        print(f"\033[1;33m[INFO]\033[0m Bridge not currently listening on 127.0.0.1:{port} ({label}) — start FreeCAD GUI with 'make launch-mcp', or run 'make headless-bridge'")
PYEOF

echo "============================================================"
if [[ "${FAILURES}" -eq 0 ]]; then
  log_ok "All required checks passed!"
  exit 0
else
  log_err "${FAILURES} check(s) failed."
  exit 1
fi

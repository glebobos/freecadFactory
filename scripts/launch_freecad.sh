#!/usr/bin/env bash
# WSLg-aware FreeCAD 26.3 launcher (GUI, GUI+MCP bridge, software OpenGL fallback, headless CLI, headless MCP bridge).

set -euo pipefail
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/common.sh"

MODE="gui"
WITH_BRIDGE=0
BACKGROUND=0
SOFTWARE_GL="${FREECAD_SOFTWARE_GL:-0}"
QT_PLATFORM="${FREECAD_QT_PLATFORM:-xcb}"
PASS_ARGS=()

while [[ $# -gt 0 ]]; do
  case "$1" in
    --with-bridge)
      WITH_BRIDGE=1
      shift
      ;;
    --software-gl)
      SOFTWARE_GL=1
      shift
      ;;
    --wayland)
      QT_PLATFORM="wayland"
      shift
      ;;
    --xcb)
      QT_PLATFORM="xcb"
      shift
      ;;
    --background)
      BACKGROUND=1
      shift
      ;;
    --headless)
      MODE="headless"
      shift
      PASS_ARGS=("$@")
      break
      ;;
    --headless-bridge)
      MODE="headless-bridge"
      shift
      ;;
    -h|--help)
      cat <<EOF
Usage: $0 [options] [-- freecad-args...]
Options:
  --with-bridge       Launch GUI with Robust MCP Bridge auto-started (startup_bridge.py)
  --xcb               Use XWayland (QT_QPA_PLATFORM=xcb, default for WSLg OpenGL stability)
  --wayland           Use native Wayland (QT_QPA_PLATFORM=wayland)
  --software-gl       Force Mesa software rendering (LIBGL_ALWAYS_SOFTWARE=1)
  --background        Launch GUI detached in background (logs to .local/logs/freecad-gui.log)
  --headless [args]   Run FreeCADCmd in console mode with remaining arguments
  --headless-bridge   Run FreeCADCmd with Robust MCP Bridge listening in console mode (blocking_bridge.py)
EOF
      exit 0
      ;;
    --)
      shift
      PASS_ARGS+=("$@")
      break
      ;;
    *)
      PASS_ARGS+=("$1")
      shift
      ;;
  esac
done

APPRUN="$(freecad_apprun)"
if [[ ! -x "${APPRUN}" ]]; then
  log_err "FreeCAD is not installed yet. Run: make install"
  exit 1
fi

resolve_bridge_script() {
  local script_name="$1"
  local mod_dir
  mod_dir="$(freecad_get_mod_dir)"
  local candidate="${mod_dir}/freecad-mcp-workbench-${MCP_WORKBENCH_VERSION}/freecad/RobustMCPBridge/freecad_mcp_bridge/${script_name}"
  if [[ ! -f "${candidate}" ]]; then
    log_err "Bridge script not found: ${candidate}. Run: make install-mcp"
    exit 1
  fi
  printf '%s\n' "${candidate}"
}

export FREECAD_SOCKET_HOST FREECAD_SOCKET_PORT FREECAD_XMLRPC_PORT

if [[ "${MODE}" == "headless" ]]; then
  exec "${LOCAL_BIN_DIR}/freecadcmd" "${PASS_ARGS[@]}"
fi

if [[ "${MODE}" == "headless-bridge" ]]; then
  BRIDGE_SCRIPT="$(resolve_bridge_script "blocking_bridge.py")"
  log_info "Starting headless FreeCAD Robust MCP Bridge (socket:${FREECAD_SOCKET_PORT}, xmlrpc:${FREECAD_XMLRPC_PORT})..."
  exec "${LOCAL_BIN_DIR}/freecadcmd" "${BRIDGE_SCRIPT}"
fi

# GUI mode via WSLg
if [[ -z "${DISPLAY:-}" && -z "${WAYLAND_DISPLAY:-}" ]]; then
  log_warn "Neither DISPLAY nor WAYLAND_DISPLAY is set. WSLg may not be active."
fi

export QT_QPA_PLATFORM="${QT_PLATFORM}"
if [[ "${SOFTWARE_GL}" == "1" ]]; then
  export LIBGL_ALWAYS_SOFTWARE=1
  log_info "Software OpenGL rendering enabled (LIBGL_ALWAYS_SOFTWARE=1)."
fi

# Mitigate common Qt/WSLg MIT-SHM and OpenGL context issues
export QT_X11_NO_MITSHM=1

if [[ "${WITH_BRIDGE}" -eq 1 ]]; then
  STARTUP_SCRIPT="$(resolve_bridge_script "startup_bridge.py")"
  PASS_ARGS=("${STARTUP_SCRIPT}" "${PASS_ARGS[@]}")
  log_info "Auto-starting Robust MCP Bridge on GUI launch (socket:${FREECAD_SOCKET_PORT}, xmlrpc:${FREECAD_XMLRPC_PORT})..."
fi

if [[ "${BACKGROUND}" -eq 1 ]]; then
  mkdir -p "${LOCAL_LOG_DIR}"
  LOG_FILE="${LOCAL_LOG_DIR}/freecad-gui.log"
  log_info "Launching FreeCAD ${FREECAD_VERSION} GUI in background (log: ${LOG_FILE})..."
  nohup "${APPRUN}" "${PASS_ARGS[@]}" >"${LOG_FILE}" 2>&1 </dev/null &
  BG_PID=$!
  disown "${BG_PID}" 2>/dev/null || true
  log_ok "FreeCAD GUI started (PID ${BG_PID})."
else
  log_info "Launching FreeCAD ${FREECAD_VERSION} GUI (QT_QPA_PLATFORM=${QT_QPA_PLATFORM})..."
  exec "${APPRUN}" "${PASS_ARGS[@]}"
fi

#!/usr/bin/env bash
# Shared helper functions and configuration loader for FreeCAD WSL automation scripts.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

# Load defaults first, then local overrides if present
# shellcheck source=../config.env.example
source "${REPO_ROOT}/config.env.example"
if [[ -f "${REPO_ROOT}/config.env" ]]; then
  # shellcheck source=/dev/null
  source "${REPO_ROOT}/config.env"
fi

# Resolve relative paths against REPO_ROOT
resolve_repo_path() {
  local p="$1"
  if [[ "$p" = /* ]]; then
    printf '%s\n' "$p"
  else
    printf '%s/%s\n' "$REPO_ROOT" "$p"
  fi
}

FREECAD_INSTALL_ROOT="$(resolve_repo_path "${FREECAD_INSTALL_ROOT}")"
MCP_VENV_DIR="$(resolve_repo_path "${MCP_VENV_DIR}")"
LOCAL_BIN_DIR="${REPO_ROOT}/.local/bin"
LOCAL_LOG_DIR="${REPO_ROOT}/.local/logs"

# Logging helpers
_c_reset='\033[0m'
_c_blue='\033[1;34m'
_c_green='\033[1;32m'
_c_yellow='\033[1;33m'
_c_red='\033[1;31m'

log_info() { printf "${_c_blue}[INFO]${_c_reset} %s\n" "$*"; }
log_ok()   { printf "${_c_green}[ OK ]${_c_reset} %s\n" "$*"; }
log_warn() { printf "${_c_yellow}[WARN]${_c_reset} %s\n" "$*" >&2; }
log_err()  { printf "${_c_red}[ERR ]${_c_reset} %s\n" "$*" >&2; }

require_cmd() {
  local cmd="$1"
  local hint="${2:-}"
  if ! command -v "${cmd}" >/dev/null 2>&1; then
    if [[ -n "${hint}" ]]; then
      log_err "'${cmd}' is required but not found on PATH. ${hint}"
    else
      log_err "'${cmd}' is required but not found on PATH."
    fi
    return 1
  fi
}

freecad_current_dir() {
  printf '%s/current\n' "${FREECAD_INSTALL_ROOT}"
}

freecad_apprun() {
  printf '%s/AppRun\n' "$(freecad_current_dir)"
}

freecad_cmd_bin() {
  local current
  current="$(freecad_current_dir)"
  if [[ -x "${current}/usr/bin/freecadcmd" ]]; then
    printf '%s/usr/bin/freecadcmd\n' "${current}"
  elif [[ -x "${current}/usr/bin/FreeCADCmd" ]]; then
    printf '%s/usr/bin/FreeCADCmd\n' "${current}"
  else
    printf '%s/AppRun\n' "${current}"
  fi
}

# Run a short Python snippet inside the installed FreeCADCmd environment.
run_freecadcmd_py() {
  local py_code="$1"
  local apprun
  apprun="$(freecad_apprun)"
  if [[ ! -x "${apprun}" ]]; then
    log_err "FreeCAD is not installed at ${apprun}. Run: make install-freecad"
    return 1
  fi
  if [[ ! -x "${LOCAL_BIN_DIR}/freecadcmd" ]]; then
    log_err "FreeCADCmd wrapper missing at ${LOCAL_BIN_DIR}/freecadcmd. Run: make install-freecad"
    return 1
  fi
  local tmp_base="${TMPDIR:-/tmp}"
  local tmp_script tmp_err
  tmp_script="$(mktemp "${tmp_base%/}/freecad_probe_XXXXXX.py")"
  tmp_err="$(mktemp "${tmp_base%/}/freecad_probe_err_XXXXXX.log")"
  printf '%s\n' "${py_code}" > "${tmp_script}"
  # Invoke via wrapper so LD_LIBRARY_PATH/PYTHONHOME are set identically to FreeCAD
  local out
  if ! out="$("${LOCAL_BIN_DIR}/freecadcmd" "${tmp_script}" 2>"${tmp_err}")"; then
    if [[ -s "${tmp_err}" ]]; then
      log_err "FreeCADCmd probe failed:"
      tail -n 20 "${tmp_err}" >&2 || true
    fi
    rm -f "${tmp_script}" "${tmp_err}"
    return 1
  fi
  rm -f "${tmp_script}" "${tmp_err}"
  printf '%s\n' "${out}"
}

# Dynamically query FreeCAD's exact UserAppDataDir (handles CalVer XDG paths like v26-3 automatically).
freecad_get_user_app_data_dir() {
  local marker="FREECAD_USER_APP_DATA_DIR="
  local out
  out="$(run_freecadcmd_py "import FreeCAD; print('${marker}' + FreeCAD.getUserAppDataDir())")"
  local dir
  dir="$(printf '%s\n' "${out}" | awk -F"${marker}" -v m="${marker}" '$0 ~ m {print $2}' | tail -n 1)"
  if [[ -z "${dir}" ]]; then
    log_err "Failed to determine FreeCAD UserAppDataDir."
    return 1
  fi
  # Strip trailing slash for clean joins
  printf '%s\n' "${dir%/}"
}

freecad_get_mod_dir() {
  local app_dir
  app_dir="$(freecad_get_user_app_data_dir)"
  printf '%s/Mod\n' "${app_dir}"
}

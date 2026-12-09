#!/usr/bin/env bash
# Install freecad-robust-mcp (Python server + matching FreeCAD workbench + bridge pairing).

set -euo pipefail
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/common.sh"

FORCE=0
REPAIR_CREDENTIAL=0

for arg in "$@"; do
  case "$arg" in
    --force) FORCE=1 ;;
    --rotate-pairing) REPAIR_CREDENTIAL=1 ;;
    -h|--help)
      cat <<EOF
Usage: $0 [--force] [--rotate-pairing]
Installs freecad-robust-mcp==${MCP_SERVER_VERSION}, installs workbench ${MCP_WORKBENCH_VERSION} into FreeCAD's Mod directory, and pairs the bridge.
EOF
      exit 0
      ;;
    *)
      log_err "Unknown option: $arg"
      exit 1
      ;;
  esac
done

require_cmd uv "Install with: curl -LsSf https://astral.sh/uv/install.sh | sh"
require_cmd unzip "Install with: sudo apt-get install -y unzip"
require_cmd curl "Install with: sudo apt-get install -y curl"

# 1. Install MCP server in self-contained venv inside .local/mcp-venv
mkdir -p "${LOCAL_BIN_DIR}" "${FREECAD_INSTALL_ROOT}/downloads"

VENV_HEALTHY=0
if [[ "${FORCE}" -eq 0 && -x "${MCP_VENV_DIR}/bin/python" && -x "${MCP_VENV_DIR}/bin/freecad-mcp" ]]; then
  EXPECTED_SHEBANG="#!${MCP_VENV_DIR}/bin/python"
  ACTUAL_SHEBANG="$(head -n 1 "${MCP_VENV_DIR}/bin/freecad-mcp" 2>/dev/null || true)"
  if [[ "${ACTUAL_SHEBANG}" == "${EXPECTED_SHEBANG}" ]] && "${MCP_VENV_DIR}/bin/python" --version >/dev/null 2>&1; then
    VENV_HEALTHY=1
  else
    log_warn "Detected relocated/stale MCP virtualenv (shebang: ${ACTUAL_SHEBANG}); recreating ${MCP_VENV_DIR}..."
  fi
fi

if [[ "${VENV_HEALTHY}" -eq 1 ]]; then
  INSTALLED_VER="$("${MCP_VENV_DIR}/bin/freecad-mcp" --version 2>&1 || true)"
  if [[ "${INSTALLED_VER}" =~ (^|[[:space:]]|v)${MCP_SERVER_VERSION}($|[[:space:]]) ]]; then
    log_ok "freecad-robust-mcp ${MCP_SERVER_VERSION} already installed in ${MCP_VENV_DIR}"
  else
    log_info "Upgrading/pinning freecad-robust-mcp to ${MCP_SERVER_VERSION}..."
    uv pip install --python "${MCP_VENV_DIR}/bin/python" --reinstall "freecad-robust-mcp==${MCP_SERVER_VERSION}"
  fi
else
  log_info "Creating isolated venv at ${MCP_VENV_DIR} and installing freecad-robust-mcp==${MCP_SERVER_VERSION}..."
  uv venv --clear --python 3.12 "${MCP_VENV_DIR}"
  uv pip install --python "${MCP_VENV_DIR}/bin/python" "freecad-robust-mcp==${MCP_SERVER_VERSION}"
fi

# Prefer relative symlink inside .local/bin when MCP_VENV_DIR lives under .local/
if [[ "${MCP_VENV_DIR}" == "${REPO_ROOT}/.local/"* ]]; then
  REL_MCP_BIN="../${MCP_VENV_DIR#"${REPO_ROOT}/.local/"}/bin/freecad-mcp"
  ln -sfn "${REL_MCP_BIN}" "${LOCAL_BIN_DIR}/freecad-robust-mcp"
else
  ln -sfn "${MCP_VENV_DIR}/bin/freecad-mcp" "${LOCAL_BIN_DIR}/freecad-robust-mcp"
fi
if [[ "${SYMLINK_USER_LOCAL_BIN}" == "true" ]]; then
  mkdir -p "${HOME}/.local/bin"
  ln -sfn "${LOCAL_BIN_DIR}/freecad-robust-mcp" "${HOME}/.local/bin/freecad-robust-mcp"
fi
log_ok "MCP Server CLI ready: $("${MCP_VENV_DIR}/bin/freecad-mcp" --version | head -n 1)"

# 2. Discover active FreeCAD Mod directory dynamically and install matching workbench release
MOD_DIR="$(freecad_get_mod_dir)"
mkdir -p "${MOD_DIR}"
log_info "Resolved FreeCAD Mod directory: ${MOD_DIR}"

WB_ARCHIVE="freecad-mcp-workbench-${MCP_WORKBENCH_VERSION}.zip"
WB_URL="https://github.com/spkane/freecad-addon-robust-mcp-server/releases/download/robust-mcp-workbench-v${MCP_WORKBENCH_VERSION}/${WB_ARCHIVE}"
WB_TARGET_DIR="${MOD_DIR}/freecad-mcp-workbench-${MCP_WORKBENCH_VERSION}"

if [[ -f "${WB_TARGET_DIR}/package.xml" && "${FORCE}" -eq 0 ]]; then
  log_ok "Robust MCP Bridge workbench ${MCP_WORKBENCH_VERSION} already installed at ${WB_TARGET_DIR}"
else
  WB_ZIP_PATH="${FREECAD_INSTALL_ROOT}/downloads/${WB_ARCHIVE}"
  log_info "Downloading workbench ${WB_ARCHIVE}..."
  curl -fL --retry 3 --retry-delay 2 -o "${WB_ZIP_PATH}" "${WB_URL}"

  TMP_BASE="${TMPDIR:-/tmp}"
  TMP_EXTRACT="$(mktemp -d "${TMP_BASE%/}/freecad_wb_XXXXXX")"
  trap 'rm -rf "${TMP_EXTRACT}"' EXIT
  unzip -q "${WB_ZIP_PATH}" -d "${TMP_EXTRACT}"

  # Validate extracted archive BEFORE removing any previously working workbench
  STAGED_WB=""
  if [[ -f "${TMP_EXTRACT}/freecad-mcp-workbench-${MCP_WORKBENCH_VERSION}/package.xml" ]]; then
    STAGED_WB="${TMP_EXTRACT}/freecad-mcp-workbench-${MCP_WORKBENCH_VERSION}"
  elif [[ -f "${TMP_EXTRACT}/package.xml" ]]; then
    STAGED_WB="${TMP_EXTRACT}"
  else
    FOUND_PKG="$(find "${TMP_EXTRACT}" -maxdepth 3 -name package.xml -print -quit)"
    if [[ -n "${FOUND_PKG}" && -f "${FOUND_PKG}" ]]; then
      STAGED_WB="$(dirname "${FOUND_PKG}")"
    fi
  fi

  if [[ -z "${STAGED_WB}" || ! -f "${STAGED_WB}/package.xml" ]]; then
    log_err "Could not find package.xml inside ${WB_ARCHIVE}; leaving existing workbench untouched."
    exit 1
  fi

  # Clean out any older copies only after validating the new workbench
  shopt -s nullglob
  for old_wb in "${MOD_DIR}"/freecad-mcp-workbench-* "${MOD_DIR}"/RobustMCPBridge; do
    [[ -e "${old_wb}" ]] || continue
    log_warn "Removing existing workbench folder: ${old_wb}"
    rm -rf "${old_wb}"
  done
  shopt -u nullglob

  if [[ "${STAGED_WB}" == "${TMP_EXTRACT}" ]]; then
    mkdir -p "${WB_TARGET_DIR}"
    mv "${TMP_EXTRACT}"/* "${WB_TARGET_DIR}/"
  else
    mv "${STAGED_WB}" "${WB_TARGET_DIR}"
  fi

  rm -rf "${TMP_EXTRACT}" "${WB_ZIP_PATH}"
  trap - EXIT

  if [[ ! -f "${WB_TARGET_DIR}/package.xml" ]]; then
    log_err "Workbench installation failed: package.xml missing at ${WB_TARGET_DIR}."
    exit 1
  fi
  log_ok "Installed Robust MCP Bridge workbench at ${WB_TARGET_DIR}"
fi

# 3. Pair the MCP server and FreeCAD bridge (loopback credential)
CRED_FILE="${HOME}/.freecad-robust-mcp/bridge-credential.json"
if [[ "${REPAIR_CREDENTIAL}" -eq 1 && -f "${CRED_FILE}" ]]; then
  log_warn "Rotating existing bridge pairing credential..."
  rm -f "${CRED_FILE}"
fi

if [[ -f "${CRED_FILE}" ]]; then
  log_ok "Bridge pairing credential already exists at ${CRED_FILE}"
else
  log_info "Creating loopback bridge pairing credential..."
  "${MCP_VENV_DIR}/bin/freecad-mcp" --pair-bridge
  log_ok "Bridge paired successfully (${CRED_FILE})"
fi

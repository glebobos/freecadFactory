#!/usr/bin/env bash
# Download and extract the official FreeCAD AppImage (no sudo / no libfuse2 required on WSL2).

set -euo pipefail
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/common.sh"

FORCE=0
KEEP_APPIMAGE=0

for arg in "$@"; do
  case "$arg" in
    --force) FORCE=1 ;;
    --keep-appimage) KEEP_APPIMAGE=1 ;;
    -h|--help)
      cat <<EOF
Usage: $0 [--force] [--keep-appimage]
Downloads and extracts FreeCAD ${FREECAD_VERSION} (${FREECAD_APPIMAGE_ARCH}) into ${FREECAD_INSTALL_ROOT}.
EOF
      exit 0
      ;;
    *)
      log_err "Unknown option: $arg"
      exit 1
      ;;
  esac
done

APPIMAGE_NAME="FreeCAD_${FREECAD_VERSION}-Linux-${FREECAD_APPIMAGE_ARCH}.AppImage"
DOWNLOAD_URL="https://github.com/FreeCAD/FreeCAD/releases/download/${FREECAD_VERSION}/${APPIMAGE_NAME}"
DOWNLOAD_DIR="${FREECAD_INSTALL_ROOT}/downloads"
VERSION_DIR="${FREECAD_INSTALL_ROOT}/versions/${FREECAD_VERSION}"
EXTRACTED_DIR="${VERSION_DIR}/squashfs-root"
CURRENT_LINK="${FREECAD_INSTALL_ROOT}/current"

mkdir -p "${DOWNLOAD_DIR}" "${FREECAD_INSTALL_ROOT}/versions" "${LOCAL_BIN_DIR}" "${LOCAL_LOG_DIR}"

if [[ -x "${EXTRACTED_DIR}/AppRun" && "${FORCE}" -eq 0 ]]; then
  log_ok "FreeCAD ${FREECAD_VERSION} already extracted at ${EXTRACTED_DIR} (use --force to reinstall)."
else
  require_cmd curl "Install with: sudo apt-get install -y curl"
  APPIMAGE_PATH="${DOWNLOAD_DIR}/${APPIMAGE_NAME}"
  log_info "Downloading ${APPIMAGE_NAME} from GitHub Releases..."
  curl -fL --retry 3 --retry-delay 2 -C - -o "${APPIMAGE_PATH}" "${DOWNLOAD_URL}"

  EXPECTED_SHA="${FREECAD_APPIMAGE_SHA256:-}"
  if [[ -n "${EXPECTED_SHA}" ]]; then
    require_cmd sha256sum
    ACTUAL_SHA="$(sha256sum "${APPIMAGE_PATH}" | awk '{print $1}')"
    if [[ "${ACTUAL_SHA}" != "${EXPECTED_SHA}" ]]; then
      log_err "SHA-256 mismatch for ${APPIMAGE_NAME}!"
      log_err "  expected: ${EXPECTED_SHA}"
      log_err "  actual:   ${ACTUAL_SHA}"
      log_err "Removing corrupt/unexpected file ${APPIMAGE_PATH} (or update FREECAD_APPIMAGE_SHA256 in config.env if using a custom version)."
      rm -f "${APPIMAGE_PATH}"
      exit 1
    fi
    log_ok "Verified AppImage SHA-256 (${ACTUAL_SHA:0:12}...)"
  else
    log_warn "FREECAD_APPIMAGE_SHA256 is empty; skipping checksum verification for ${APPIMAGE_NAME}."
  fi

  chmod +x "${APPIMAGE_PATH}"

  log_info "Extracting AppImage (FUSE-free mode)..."
  STAGING_DIR="$(mktemp -d "${FREECAD_INSTALL_ROOT}/versions/.extract_${FREECAD_VERSION}_XXXXXX")"
  trap 'rm -rf "${STAGING_DIR}"' EXIT

  (
    cd "${STAGING_DIR}"
    "${APPIMAGE_PATH}" --appimage-extract >/dev/null
  )

  if [[ ! -x "${STAGING_DIR}/squashfs-root/AppRun" ]]; then
    log_err "Extraction failed: AppRun not found in extracted AppImage."
    exit 1
  fi

  rm -rf "${VERSION_DIR}"
  mkdir -p "${VERSION_DIR}"
  mv "${STAGING_DIR}/squashfs-root" "${EXTRACTED_DIR}"
  rm -rf "${STAGING_DIR}"
  trap - EXIT

  if [[ "${KEEP_APPIMAGE}" -eq 0 ]]; then
    log_info "Removing raw AppImage to save disk space (pass --keep-appimage to retain)..."
    rm -f "${APPIMAGE_PATH}"
  fi
  log_ok "Extracted FreeCAD ${FREECAD_VERSION} to ${EXTRACTED_DIR}"
fi

# Relative symlink so relocating/renaming the checkout keeps .local/freecad/current valid
ln -sfn "versions/${FREECAD_VERSION}/squashfs-root" "${CURRENT_LINK}"
log_ok "Updated symlink: ${CURRENT_LINK} -> versions/${FREECAD_VERSION}/squashfs-root"

# Create relocatable wrapper scripts inside .local/bin
cat > "${LOCAL_BIN_DIR}/freecad" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"
exec "${REPO_ROOT}/scripts/launch_freecad.sh" "$@"
EOF
chmod +x "${LOCAL_BIN_DIR}/freecad"

cat > "${LOCAL_BIN_DIR}/freecadcmd" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"

FREECAD_INSTALL_ROOT=".local/freecad"
# shellcheck source=/dev/null
[[ -f "${REPO_ROOT}/config.env.example" ]] && source "${REPO_ROOT}/config.env.example"
# shellcheck source=/dev/null
[[ -f "${REPO_ROOT}/config.env" ]] && source "${REPO_ROOT}/config.env"

if [[ "${FREECAD_INSTALL_ROOT}" = /* ]]; then
  APPDIR="${FREECAD_INSTALL_ROOT}/current"
else
  APPDIR="${REPO_ROOT}/${FREECAD_INSTALL_ROOT}/current"
fi

if [[ ! -d "${APPDIR}" ]]; then
  echo "FreeCAD installation not found at ${APPDIR}" >&2
  exit 1
fi

ARCH_TRIPLET="$(uname -m)-linux-gnu"
export APPDIR
export PREFIX="${APPDIR}/usr"
export LD_LIBRARY_PATH="${APPDIR}/usr/lib:${APPDIR}/usr/lib/${ARCH_TRIPLET}${LD_LIBRARY_PATH:+:${LD_LIBRARY_PATH}}"
export PATH="${APPDIR}/usr/bin:${PATH}"
export PYTHONHOME="${APPDIR}/usr"
export FONTCONFIG_FILE="${APPDIR}/etc/fonts/fonts.conf"
if [[ ! -f "${FONTCONFIG_FILE}" ]]; then
  unset FONTCONFIG_FILE
fi

if [[ -x "${APPDIR}/usr/bin/freecadcmd" ]]; then
  exec "${APPDIR}/usr/bin/freecadcmd" "$@"
elif [[ -x "${APPDIR}/usr/bin/FreeCADCmd" ]]; then
  exec "${APPDIR}/usr/bin/FreeCADCmd" "$@"
else
  exec "${APPDIR}/AppRun" -c "$@"
fi
EOF
chmod +x "${LOCAL_BIN_DIR}/freecadcmd"

if [[ "${SYMLINK_USER_LOCAL_BIN}" == "true" ]]; then
  mkdir -p "${HOME}/.local/bin"
  ln -sfn "${LOCAL_BIN_DIR}/freecad" "${HOME}/.local/bin/freecad"
  ln -sfn "${LOCAL_BIN_DIR}/freecadcmd" "${HOME}/.local/bin/freecadcmd"
  log_ok "Symlinked ~/.local/bin/freecad and ~/.local/bin/freecadcmd"
fi

log_info "Verifying FreeCADCmd version and profile path..."
"${LOCAL_BIN_DIR}/freecadcmd" --version
USER_DATA_DIR="$(freecad_get_user_app_data_dir)"
log_ok "Detected FreeCAD UserAppDataDir: ${USER_DATA_DIR}"

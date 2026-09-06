#!/usr/bin/env bash
# install.sh — docs/12-packaging-deployment.md's primary distribution
# channel: Raspberry Pi OS Lite (64-bit), one command to a running daemon.
#
#   curl -sSL https://.../install.sh | bash
#
# Not verified against real Raspberry Pi OS hardware (see PROGRESS.md) —
# written directly from spec 12 and tested for syntax/logic on Linux only.
# Idempotent: safe to re-run (e.g. after `git pull`) to pick up a new
# version — it stops the service, reinstalls into the same venv, and
# restarts it, rather than the symlink-swap update path `openrestore
# update` will own once that command exists (not built by this task).
set -euo pipefail

REPO_URL="${OPENRESTORE_REPO_URL:-https://github.com/openrestore/openrestore.git}"
INSTALL_DIR="/opt/openrestore"
DATA_DIR="/var/lib/openrestore"
CONFIG_DIR="/etc/openrestore"
CONFIG_FILE="${CONFIG_DIR}/config.yaml"
SERVICE_NAME="openrestore"
SERVICE_USER="openrestore"

log() { echo "==> $*"; }

if [ "$(id -u)" -ne 0 ]; then
  echo "install.sh must run as root (sudo)." >&2
  exit 1
fi

log "Installing system dependencies"
apt-get update -y
# python3-venv: an isolated interpreter per docs/00-overview.md's
# no-compiler constraint doesn't mean no venv, just no *compiled*
# dependency without a prebuilt wheel.
# mpv: the audio driver's supervised child process (docs/04, task 06) —
# a system binary, never a Python dependency.
# i2c-tools: `i2cdetect` for diagnosing the RTC/display (docs/09), useful
# even before that hardware is wired up by a later task.
apt-get install -y --no-install-recommends \
  python3.11 python3.11-venv python3-pip \
  mpv git i2c-tools

log "Creating the ${SERVICE_USER} system user"
if ! id "${SERVICE_USER}" >/dev/null 2>&1; then
  useradd --system --home-dir "${INSTALL_DIR}" --shell /usr/sbin/nologin \
    --groups gpio,i2c,audio "${SERVICE_USER}"
fi

log "Fetching openrestore into ${INSTALL_DIR}"
if [ -d "${INSTALL_DIR}/.git" ]; then
  git -C "${INSTALL_DIR}" fetch --tags
  git -C "${INSTALL_DIR}" checkout "${OPENRESTORE_REF:-main}"
  git -C "${INSTALL_DIR}" pull --ff-only
else
  git clone --branch "${OPENRESTORE_REF:-main}" "${REPO_URL}" "${INSTALL_DIR}"
fi

log "Building the venv and installing openrestore"
python3.11 -m venv "${INSTALL_DIR}/venv"
"${INSTALL_DIR}/venv/bin/pip" install --upgrade pip
"${INSTALL_DIR}/venv/bin/pip" install "${INSTALL_DIR}"

if command -v npm >/dev/null 2>&1; then
  log "Building the web UI (web/dist)"
  (cd "${INSTALL_DIR}/web" && npm ci && npm run build)
else
  log "npm not found — skipping the web UI build; the API still works, but nothing is served at /"
fi

log "Scaffolding ${CONFIG_DIR} and ${DATA_DIR}"
mkdir -p "${CONFIG_DIR}" "${DATA_DIR}" "${DATA_DIR}/routines" "${DATA_DIR}/curves"
if [ ! -f "${CONFIG_FILE}" ]; then
  # Every key defaults sanely (docs/11) — an empty-but-valid config.yaml is
  # exactly what makes the daemon boot straight into ONBOARDING mode.
  "${INSTALL_DIR}/venv/bin/python" -c "
from openrestore.core.config import Config, save_config
from pathlib import Path
save_config(Config(), Path('${CONFIG_FILE}'))
"
fi
cp -n "${INSTALL_DIR}/routines/"*.yaml "${DATA_DIR}/routines/" 2>/dev/null || true
cp -n "${INSTALL_DIR}/curves/"*.yaml "${DATA_DIR}/curves/" 2>/dev/null || true
chown -R "${SERVICE_USER}:${SERVICE_USER}" "${DATA_DIR}" "${CONFIG_DIR}"

log "Installing the systemd unit"
cp "${INSTALL_DIR}/deploy/openrestore.service" "/etc/systemd/system/${SERVICE_NAME}.service"
systemctl daemon-reload
systemctl enable "${SERVICE_NAME}"
systemctl restart "${SERVICE_NAME}"

log "Done. Check status with: systemctl status ${SERVICE_NAME}"
log "Browse to http://$(hostname).local:8080 to finish setup."
log "Read-only root (recommended for an always-on device) is a manual step — see deploy/README.md."

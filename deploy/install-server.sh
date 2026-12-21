#!/usr/bin/env bash
# P-Memory one-click installer for Linux.
#
# Usage:
#   curl -fsSL https://raw.githubusercontent.com/HTryone/P-Memory/main/deploy/install-server.sh | bash
#
# Optional environment variables:
#   PMEMORY_VERSION   release version, defaults to the latest release
#   PMEMORY_PREFIX    install prefix, defaults to /opt/pmemory
#   PMEMORY_PORT      listen port, defaults to 8787
#   PMEMORY_SERVICE   systemd unit name, defaults to pmemory

set -euo pipefail

REPO="HTryone/P-Memory"
PREFIX="${PMEMORY_PREFIX:-/opt/pmemory}"
PORT="${PMEMORY_PORT:-8787}"
SERVICE="${PMEMORY_SERVICE:-pmemory}"
DATA_DIR="${PREFIX}/data"
SECRET_DIR="${PREFIX}/.secrets"
BACKUP_DIR="${PREFIX}/backups"
LOG_DIR="${PREFIX}/logs"
RUN_DIR="${PREFIX}/run"
BIN_PATH="${PREFIX}/pmemory-go"

log()  { printf '[P-Memory] %s\n' "$*"; }
warn() { printf '[P-Memory] %s\n' "$*" >&2; }
die()  { printf '[P-Memory] %s\n' "$*" >&2; exit 1; }

need_root() {
  [ "$(id -u)" -eq 0 ] || die "root privileges required; run with sudo."
}

need_cmd() {
  command -v "$1" >/dev/null 2>&1 || die "missing dependency: $1"
}

detect_arch() {
  case "$(uname -m)" in
    x86_64|amd64) echo "amd64" ;;
    aarch64|arm64) echo "arm64" ;;
    *) die "unsupported CPU architecture: $(uname -m)" ;;
  esac
}

resolve_version() {
  if [ -n "${PMEMORY_VERSION:-}" ]; then
    echo "${PMEMORY_VERSION#v}"
    return
  fi
  local version
  version="$(curl -fsSL --max-time 30 "https://api.github.com/repos/${REPO}/releases/latest" \
    | grep -o '"tag_name": *"[^"]*"' | head -1 | sed 's/.*"v\{0,1\}\([^"]*\)"/\1/')"
  [ -n "$version" ] || die "cannot resolve the latest release; set PMEMORY_VERSION explicitly."
  echo "$version"
}

download_binary() {
  local version="$1" arch="$2"
  local url="https://github.com/${REPO}/releases/download/v${version}/pmemory-go-${version}-linux-${arch}"
  local tmp
  tmp="$(mktemp)"
  log "downloading ${url}"
  curl -fsSL --max-time 300 -o "$tmp" "$url" || { rm -f "$tmp"; die "download failed: ${url}"; }

  local expected
  expected="$(curl -fsSL --max-time 60 "https://github.com/${REPO}/releases/download/v${version}/checksums.txt" 2>/dev/null \
    | grep "pmemory-go-${version}-linux-${arch}" | awk '{print $1}' | head -1)"
  if [ -n "$expected" ]; then
    local actual
    actual="$(sha256sum "$tmp" | awk '{print $1}')"
    [ "$actual" = "$expected" ] || { rm -f "$tmp"; die "checksum mismatch; the download is corrupt."; }
    log "checksum verified sha256=${actual}"
  else
    warn "checksum not found; skipping verification."
  fi

  install -m 0755 "$tmp" "${BIN_PATH}"
  rm -f "$tmp"
}

write_systemd_unit() {
  cat >"/etc/systemd/system/${SERVICE}.service" <<EOF
[Unit]
Description=P-Memory long-term memory service
After=network.target

[Service]
Type=simple
WorkingDirectory=${PREFIX}
ExecStart=${BIN_PATH} --addr 127.0.0.1:${PORT}
Restart=on-failure
RestartSec=5
Environment=PMEMORY_DATA_DIR=${DATA_DIR}
NoNewPrivileges=true
PrivateTmp=true

[Install]
WantedBy=multi-user.target
EOF
  systemctl daemon-reload
  systemctl enable "${SERVICE}" >/dev/null 2>&1 || true
}

main() {
  need_root
  need_cmd curl
  need_cmd systemctl

  local arch version
  arch="$(detect_arch)"
  version="$(resolve_version)"

  log "installing P-Memory ${version} (linux/${arch}) into ${PREFIX}"

  mkdir -p "${PREFIX}" "${DATA_DIR}" "${SECRET_DIR}" "${BACKUP_DIR}" "${LOG_DIR}" "${RUN_DIR}"
  chmod 700 "${SECRET_DIR}"

  download_binary "$version" "$arch"
  write_systemd_unit

  systemctl restart "${SERVICE}"
  sleep 2

  if systemctl is-active --quiet "${SERVICE}"; then
    log "service started: systemctl status ${SERVICE}"
  else
    warn "service is not active; check: journalctl -u ${SERVICE} -n 50 --no-pager"
  fi

  if curl -fsS --max-time 10 "http://127.0.0.1:${PORT}/healthz" >/dev/null 2>&1; then
    log "health check passed: http://127.0.0.1:${PORT}/healthz"
  else
    warn "health check failed; check journalctl -u ${SERVICE}"
  fi

  cat <<EOF

Installation complete.

  prefix       ${PREFIX}
  binary       ${BIN_PATH}
  data dir     ${DATA_DIR}
  secret dir   ${SECRET_DIR} (client-keys.txt holds the local key; never share or commit it)
  backup dir   ${BACKUP_DIR}
  log dir      ${LOG_DIR}

Common commands:
  systemctl status ${SERVICE}
  systemctl restart ${SERVICE}
  journalctl -u ${SERVICE} -f
  ${BIN_PATH} service backup
  ${BIN_PATH} service status

The admin key is generated on first start. Inspect it without printing the value:
  grep '^shared-ai=' ${SECRET_DIR}/client-keys.txt | cut -c1-16
EOF
}

main "$@"

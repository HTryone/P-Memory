#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="${PMEMORY_ROOT:-/opt/pmemory}"
BIN_DIR="${PMEMORY_BIN_DIR:-/usr/local/bin}"
CONFIG_DIR="${PMEMORY_CONFIG_DIR:-/etc/pmemory}"
STATE_DIR="${PMEMORY_STATE_DIR:-/var/lib/pmemory}"
BACKUP_DIR="${PMEMORY_BACKUP_DIR:-/var/backups/pmemory}"
LOG_DIR="${PMEMORY_LOG_DIR:-/var/log/pmemory}"
SERVICE_NAME="${PMEMORY_SERVICE_NAME:-pmemory}"
VERSION="${PMEMORY_VERSION:-}"
BINARY_URL="${PMEMORY_BINARY_URL:-}"
CHECKSUM_URL="${PMEMORY_CHECKSUM_URL:-}"
LOG_FILE="${LOG_DIR}/install.log"
UNIT_FILE="/etc/systemd/system/${SERVICE_NAME}.service"

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m'

log() { printf '[%s] %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$1" >> "$LOG_FILE"; }
info() { printf "${BLUE}[INFO]${NC} %s\n" "$1"; log "INFO: $1"; }
success() { printf "${GREEN}[OK]${NC} %s\n" "$1"; log "OK: $1"; }
warn() { printf "${YELLOW}[WARN]${NC} %s\n" "$1"; log "WARN: $1"; }
error_exit() {
  printf "${RED}[ERROR]${NC} %s\n" "$1" >&2
  log "ERROR: $1"
  printf "${YELLOW}完整日志: %s${NC}\n" "$LOG_FILE" >&2
  exit 1
}

check_root() { [[ $(id -u) -eq 0 ]] || error_exit "请使用 root 运行"; }

ensure_dependencies() {
  command -v curl >/dev/null 2>&1 || command -v wget >/dev/null 2>&1 || error_exit "需要 curl 或 wget"
  command -v systemctl >/dev/null 2>&1 || error_exit "需要 systemd"
  command -v install >/dev/null 2>&1 || error_exit "需要 install"
  command -v useradd >/dev/null 2>&1 || error_exit "需要 useradd"
}

detect_arch() {
  case "$(uname -m)" in
    x86_64|amd64) printf 'amd64\n' ;;
    aarch64|arm64) printf 'arm64\n' ;;
    *) error_exit "不支持的架构: $(uname -m)" ;;
  esac
}

latest_version() {
  local json tag
  json=$(download_text "https://api.github.com/repos/HTryone/P-Memory/releases/latest") || return 1
  tag=$(printf '%s' "$json" | grep -oE '"tag_name"[[:space:]]*:[[:space:]]*"v?[^"]+"' | head -1 | sed -E 's/.*"v?([^"]+)".*/\1/')
  [[ -n $tag ]] || return 1
  printf '%s\n' "$tag"
}

download_to() {
  local url=$1 destination=$2
  if command -v curl >/dev/null 2>&1; then
    curl -fL --retry 3 --connect-timeout 15 --max-time 600 -o "$destination" "$url"
  else
    wget -q --tries=3 --timeout=600 -O "$destination" "$url"
  fi
}

download_text() {
  local url=$1
  if command -v curl >/dev/null 2>&1; then
    curl -fsSL --connect-timeout 15 --max-time 60 "$url"
  else
    wget -qO- --tries=3 --timeout=60 "$url"
  fi
}

fetch_binary() {
  local temporary=$1 arch=$2
  if [[ -z $VERSION ]]; then
    VERSION=$(latest_version) || error_exit "无法获取最新版本；可设置 PMEMORY_VERSION=x.y.z"
  fi
  VERSION=${VERSION#v}
  local file_name="pmemory-go-${VERSION}-linux-${arch}"
  if [[ -z $BINARY_URL ]]; then
    BINARY_URL="https://github.com/HTryone/P-Memory/releases/download/v${VERSION}/${file_name}"
  fi
  if [[ -z $CHECKSUM_URL ]]; then
    CHECKSUM_URL="https://github.com/HTryone/P-Memory/releases/download/v${VERSION}/checksums.txt"
  fi
  info "下载 $BINARY_URL"
  download_to "$BINARY_URL" "$temporary" || error_exit "二进制下载失败"
  local expected actual
  expected=$(download_text "$CHECKSUM_URL" 2>/dev/null | tr -d '\r' | awk -v file="$file_name" '$2 == file {print $1}' | head -1 || true)
  if [[ -n $expected ]]; then
    actual=$(sha256sum "$temporary" | awk '{print $1}')
    [[ $expected == "$actual" ]] || error_exit "SHA256 校验失败（期望 $expected，实际 $actual）"
    success "SHA256 校验通过"
  else
    warn "未获取 checksums.txt，跳过校验"
  fi
  chmod 0755 "$temporary"
}

unit_listen_addr() {
  [[ -f $UNIT_FILE ]] || return 0
  grep -oE -- '--addr [^[:space:]]+' "$UNIT_FILE" 2>/dev/null | head -1 | awk '{print $2}' || true
}

write_service() {
  local listen_addr=$1
  cat > "$UNIT_FILE" <<EOF
[Unit]
Description=P-Memory long-term memory service
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=pmemory
Group=pmemory
ExecStart=${BIN_DIR}/pmemory-go \\
  --addr ${listen_addr} \\
  --db ${STATE_DIR}/pmemory.sqlite3 \\
  --writable-db \\
  --issued-keys ${CONFIG_DIR}/issued-keys.json \\
  --credentials-key ${CONFIG_DIR}/credentials.key \\
  --data-dir ${STATE_DIR} \\
  --backup-dir ${BACKUP_DIR} \\
  --backup-key ${CONFIG_DIR}/backup.key
Restart=on-failure
RestartSec=2
StateDirectory=pmemory
ConfigurationDirectory=pmemory
LogsDirectory=pmemory
ReadWritePaths=${STATE_DIR} ${BACKUP_DIR} ${LOG_DIR}
NoNewPrivileges=true
PrivateTmp=true
PrivateDevices=true
ProtectSystem=strict
ProtectHome=true
ProtectKernelTunables=true
ProtectKernelModules=true
ProtectControlGroups=true
RestrictSUIDSGID=true
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX
LockPersonality=true

[Install]
WantedBy=multi-user.target
EOF
}

main() {
  check_root
  mkdir -p "$LOG_DIR"
  touch "$LOG_FILE"
  ensure_dependencies
  local arch
  arch=$(detect_arch)
  info "架构 linux-$arch"

  local temporary
  temporary=$(mktemp /tmp/pmemory-install.XXXXXX)
  trap 'rm -f "$temporary"' EXIT
  fetch_binary "$temporary" "$arch"

  getent group pmemory >/dev/null 2>&1 || groupadd --system pmemory
  id pmemory >/dev/null 2>&1 || useradd --system --gid pmemory --home-dir "$STATE_DIR" --shell /usr/sbin/nologin pmemory

  install -d -m 0750 -o pmemory -g pmemory "$STATE_DIR" "$BACKUP_DIR" "$LOG_DIR"
  install -d -m 0700 -o root -g pmemory "$CONFIG_DIR"
  install -m 0755 -o root -g pmemory "$temporary" "$BIN_DIR/pmemory-go"

  local listen_addr
  listen_addr=$(unit_listen_addr)
  listen_addr=${listen_addr:-${PMEMORY_ADDR:-127.0.0.1:8787}}
  write_service "$listen_addr"

  systemctl daemon-reload
  systemctl enable --now "$SERVICE_NAME"

  local port=${listen_addr##*:}
  local ready=false
  for _ in $(seq 1 40); do
    if download_text "http://127.0.0.1:${port}/healthz" >/dev/null 2>&1; then
      ready=true
      break
    fi
    sleep 0.25
  done
  [[ $ready == true ]] || error_exit "服务未就绪；执行 journalctl -u $SERVICE_NAME -n 50 排查"

  if "$BIN_DIR/pmemory-go" install-client --sync-known --provision-key \
    --url "http://127.0.0.1:${port}" \
    --key-file "$CONFIG_DIR/client-keys.txt" \
    > "$LOG_DIR/install-client.log" 2>&1; then
    success "本机 AI Key 已生成到 $CONFIG_DIR/client-keys.txt"
  else
    warn "Key 配置失败，见 $LOG_DIR/install-client.log"
  fi

  success "安装完成 service=$SERVICE_NAME version=${VERSION:-local} addr=$listen_addr state=$STATE_DIR"
}

main "$@"

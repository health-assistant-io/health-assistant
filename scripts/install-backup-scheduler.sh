#!/usr/bin/env bash
# Opt-in, NON-ROOT backup scheduler for Health Assistant (C4.7).
#
# Installs a per-user systemd timer (preferred) or a crontab entry that runs
# scripts/backup.sh nightly with the operator's existing key/destination.
# It never writes /etc, never enables the same-host compose `backup` profile,
# and refuses to run as root.
#
# Usage:
#   scripts/install-backup-scheduler.sh [--systemd|--cron] [--dry-run]
#   scripts/install-backup-scheduler.sh --uninstall
#
# Configuration (root .env or environment):
#   BACKUP_ENCRYPTION_KEY | BACKUP_AGE_RECIPIENT   (encryption — required)
#   BACKUP_DESTINATION                             (off-host target — required)
#   BACKUP_KEEP                                    (local retention count)
#
# The monitor reads the JSON marker written here. Point the app container at
# the same file with HA_BACKUP_SCHEDULER_STATE (default:
# ${XDG_STATE_HOME:-$HOME/.local/state}/neuronection/health/backup-scheduler.json).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MODE="auto"
UNINSTALL=0
DRY_RUN=0

for arg in "$@"; do
  case "$arg" in
    --systemd) MODE="systemd" ;;
    --cron) MODE="cron" ;;
    --uninstall) UNINSTALL=1 ;;
    --dry-run) DRY_RUN=1 ;;
    -h|--help) sed -n '2,/^set -euo pipefail/p' "$0" | sed '$d' | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "unknown option: $arg" >&2; exit 2 ;;
  esac
done

if [ "$(id -u)" -eq 0 ]; then
  echo "refusing to run as root: this is a per-user scheduler (systemctl --user / crontab)." >&2
  exit 2
fi

if [[ -f "$ROOT/.env" ]]; then
  while IFS='=' read -r key value; do
    [[ "$key" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] || continue
    if [[ -z "${!key:-}" ]]; then
      export "$key=$value"
    fi
  done < <(grep -E '^[A-Za-z_][A-Za-z0-9_]*=' "$ROOT/.env")
fi

STATE_FILE="${HA_BACKUP_SCHEDULER_STATE:-${XDG_STATE_HOME:-$HOME/.local/state}/neuronection/health/backup-scheduler.json}"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
LOG_FILE="${XDG_STATE_HOME:-$HOME/.local/state}/neuronection/health/backup.log"
CRON_TAG="# health-assistant-backup (C4.7)"

write_marker() {
  local installed="$1" method="$2" configured="$3"
  mkdir -p "$(dirname "$STATE_FILE")"
  python3 - "$STATE_FILE" "$installed" "$method" "$configured" "$ROOT" <<'PY'
import json, sys, datetime
path, installed, method, configured, root = sys.argv[1:6]
with open(path, "w", encoding="utf-8") as fh:
    json.dump(
        {
            "installed": installed == "true",
            "configured": configured == "true",
            "method": method,
            "root": root,
            "updated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        },
        fh,
        indent=2,
    )
    fh.write("\n")
PY
  chmod 600 "$STATE_FILE"
}

remove_cron() {
  if command -v crontab >/dev/null 2>&1; then
    (crontab -l 2>/dev/null || true) | grep -v -F "$CRON_TAG" | crontab - || true
  fi
}

if [ "$UNINSTALL" -eq 1 ]; then
  if command -v systemctl >/dev/null 2>&1; then
    systemctl --user stop health-assistant-backup.timer 2>/dev/null || true
    systemctl --user disable health-assistant-backup.timer 2>/dev/null || true
  fi
  rm -f "$UNIT_DIR/health-assistant-backup.timer" "$UNIT_DIR/health-assistant-backup.service"
  systemctl --user daemon-reload 2>/dev/null || true
  remove_cron
  uninstall_configured=true
  if [[ -z "${BACKUP_ENCRYPTION_KEY:-}" && -z "${BACKUP_AGE_RECIPIENT:-}" ]]; then
    uninstall_configured=false
  fi
  if [[ -z "${BACKUP_DESTINATION:-}" ]]; then
    uninstall_configured=false
  fi
  write_marker false "none" "$uninstall_configured"
  echo "backup scheduler removed; monitor marker at $STATE_FILE"
  exit 0
fi

CONFIGURED=true
if [[ -z "${BACKUP_ENCRYPTION_KEY:-}" && -z "${BACKUP_AGE_RECIPIENT:-}" ]]; then
  CONFIGURED=false
fi
if [[ -z "${BACKUP_DESTINATION:-}" ]]; then
  CONFIGURED=false
fi
if [[ "$CONFIGURED" != "true" ]]; then
  write_marker false "none" false
  echo "refusing: set BACKUP_ENCRYPTION_KEY (or BACKUP_AGE_RECIPIENT) and BACKUP_DESTINATION in $ROOT/.env." >&2
  echo "The monitor will report 'unconfigured' until then (marker: $STATE_FILE)." >&2
  exit 2
fi

if [ "$MODE" = "auto" ]; then
  if command -v systemctl >/dev/null 2>&1 && systemctl --user show-environment >/dev/null 2>&1; then
    MODE="systemd"
  else
    MODE="cron"
  fi
fi

if [ "$DRY_RUN" -eq 1 ]; then
  echo "mode: $MODE"
  echo "root: $ROOT"
  echo "marker: $STATE_FILE"
  exit 0
fi

if [ "$MODE" = "systemd" ]; then
  mkdir -p "$UNIT_DIR" "$(dirname "$LOG_FILE")"
  cat > "$UNIT_DIR/health-assistant-backup.service" <<EOF
[Unit]
Description=Health Assistant encrypted backup

[Service]
Type=oneshot
WorkingDirectory=$ROOT
EnvironmentFile=-$ROOT/.env
ExecStart=$ROOT/scripts/backup.sh
StandardOutput=append:$LOG_FILE
StandardError=append:$LOG_FILE
EOF
  cat > "$UNIT_DIR/health-assistant-backup.timer" <<'EOF'
[Unit]
Description=Daily Health Assistant backup

[Timer]
OnCalendar=*-*-* 03:15:00
Persistent=true
RandomizedDelaySec=900

[Install]
WantedBy=timers.target
EOF
  systemctl --user daemon-reload
  systemctl --user enable --now health-assistant-backup.timer
  if command -v loginctl >/dev/null 2>&1; then
    loginctl enable-linger "$USER" 2>/dev/null \
      || echo "warning: could not enable linger; the timer runs only while you are logged in." >&2
  fi
  write_marker true "systemd-user" true
  echo "installed systemd --user timer health-assistant-backup.timer (daily 03:15)."
else
  if ! command -v crontab >/dev/null 2>&1; then
    echo "refusing: crontab is not available and systemd --user is not usable." >&2
    exit 2
  fi
  mkdir -p "$(dirname "$LOG_FILE")"
  remove_cron
  (crontab -l 2>/dev/null || true; echo "15 3 * * * cd $ROOT && scripts/backup.sh >> $LOG_FILE 2>&1 $CRON_TAG") | crontab -
  write_marker true "crontab" true
  echo "installed crontab entry (daily 03:15): cd $ROOT && scripts/backup.sh"
fi

echo "monitor marker: $STATE_FILE"
echo "Set HA_BACKUP_SCHEDULER_STATE to this path in the app environment if it is not the default."
echo "Retention: BACKUP_KEEP=${BACKUP_KEEP:-14} (local archives only; remote copies are never pruned)."

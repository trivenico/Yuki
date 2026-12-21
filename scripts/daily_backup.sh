#!/usr/bin/env bash
# Database-aware, verified backup of Yuki's local data.
# Usage: sh scripts/daily_backup.sh [source_dir] [backup_dir]
set -eu
SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
REPO_ROOT="$(CDPATH= cd -- "$SCRIPT_DIR/.." && pwd)"
SOURCE_DIR="${1:-${YUKI_HOME:-$REPO_ROOT/YukiData}}"
BACKUP_DIR="${2:-${YUKI_BACKUP_DIR:-$REPO_ROOT/BACKUP/YukiData}}"
RETENTION_DAYS="${YUKI_BACKUP_RETENTION_DAYS:-14}"
PYTHON_BIN="${PYTHON:-python3}"
exec "$PYTHON_BIN" "$SCRIPT_DIR/backup_yuki.py" "$SOURCE_DIR" "$BACKUP_DIR" --retention-days "$RETENTION_DAYS"

#!/usr/bin/env bash
# Nightly PostgreSQL backup for the single-VM setup (until V2-30).
#
#   sudo install -m 750 deploy/backup.sh /usr/local/bin/shopflow-backup
#   crontab -e   →   30 1 * * * /usr/local/bin/shopflow-backup >> /var/log/shopflow-backup.log 2>&1
#
# Keeps BACKUP_KEEP_DAYS days of dumps in BACKUP_DIR. Copy them off the VM too
# (e.g. OCI Object Storage: `oci os object put`, or rclone); a backup on the same disk
# is gone with the disk. Restore: see docs/guides/deploy-oracle-cloud.md.
set -euo pipefail

APP_DIR="${APP_DIR:-/srv/shopflow}"
BACKUP_DIR="${BACKUP_DIR:-/srv/backups}"
BACKUP_KEEP_DAYS="${BACKUP_KEEP_DAYS:-14}"

cd "$APP_DIR"
# shellcheck disable=SC1091
set -a && . ./.env && set +a

mkdir -p "$BACKUP_DIR"
file="$BACKUP_DIR/shopflow-$(date -u +%Y-%m-%dT%H%M%SZ).dump"
tmp="$file.partial"

docker compose exec -T db pg_dump -U "${POSTGRES_USER:-shopflow}" -Fc "${POSTGRES_DB:-shopflow}" > "$tmp"
# A dump that pg_restore can't list is not a backup.
docker compose exec -T db pg_restore --list < "$tmp" > /dev/null
mv "$tmp" "$file"

find "$BACKUP_DIR" -name 'shopflow-*.dump' -mtime +"$BACKUP_KEEP_DAYS" -delete
echo "$(date -u +%FT%TZ) backup ok: $file ($(du -h "$file" | cut -f1))"

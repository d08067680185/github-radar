#!/usr/bin/env bash
# GitHub Radar 数据库备份
# 备份 PostgreSQL（含不可再生的 project_snapshots 历史），压缩 + 时间戳 + 保留策略。
#
# 用法:  ./scripts/backup_db.sh [备份目录]
# 定时:  crontab 加 -> 0 4 * * * /path/to/scripts/backup_db.sh /path/to/backups >> /var/log/ghradar-backup.log 2>&1
set -euo pipefail

# ---- 配置（可用环境变量覆盖）----
CONTAINER="${PG_CONTAINER:-gh-radar-postgres}"
DB_NAME="${POSTGRES_DB:-github_radar}"
DB_USER="${POSTGRES_USER:-radar}"
BACKUP_DIR="${1:-${BACKUP_DIR:-./backups}}"
RETENTION_DAYS="${RETENTION_DAYS:-14}"   # 超过 N 天的备份可删除
MIN_KEEP="${MIN_KEEP:-7}"                # 但无论多旧，始终保留最新的 N 份

mkdir -p "$BACKUP_DIR"
TS="$(date +%Y%m%d_%H%M%S)"
OUT="$BACKUP_DIR/ghradar_${DB_NAME}_${TS}.sql.gz"

echo "[$(date)] 开始备份 $DB_NAME ..."

# 优先用容器内 pg_dump；若无 docker 则尝试本机 pg_dump
if command -v docker >/dev/null 2>&1 && docker ps --format '{{.Names}}' | grep -q "^${CONTAINER}$"; then
  docker exec "$CONTAINER" pg_dump -U "$DB_USER" -d "$DB_NAME" --no-owner --clean --if-exists \
    | gzip > "$OUT"
else
  pg_dump -U "$DB_USER" -d "$DB_NAME" --no-owner --clean --if-exists | gzip > "$OUT"
fi

SIZE="$(du -h "$OUT" | cut -f1)"
echo "[$(date)] 备份完成: $OUT ($SIZE)"

# ---- 校验：非空、gzip 完整、确实含核心表（pg_dump 失败时 gzip 出来的也是"非空"小文件）----
if [ ! -s "$OUT" ] || ! gzip -t "$OUT" 2>/dev/null \
   || ! gunzip -c "$OUT" | grep -c "project_snapshots" >/dev/null; then
  # 2026-11-30：原来用 grep -q，找到就提前退出，gunzip 再写就收到 SIGPIPE(141)，
  # 配合 set -o pipefail 把好备份当成坏的删掉了（11-30 12:00 那份 11M 被误删）。grep -c 会读完整个流
  echo "[$(date)] ❌ 备份文件无效（空/损坏/缺 project_snapshots），删除并退出" >&2
  rm -f "$OUT"
  exit 1
fi

# ---- 保留策略：超过 N 天的删除，但最新 MIN_KEEP 份永远保留 ----
# （2026-11-29：站点暂停一个月后恢复，纯按天数删除会一次把全部旧备份清光、只剩 1 份）
# 文件名含时间戳，按名字倒序即新→旧；跳过前 MIN_KEEP 份，其余超龄的才删
ls -1 "$BACKUP_DIR"/ghradar_*.sql.gz 2>/dev/null | sort -r | tail -n +"$((MIN_KEEP + 1))" \
  | while read -r f; do
      if [ -n "$(find "$f" -mtime +"$RETENTION_DAYS" 2>/dev/null)" ]; then rm -f "$f"; fi
    done
echo "[$(date)] 已清理超过 ${RETENTION_DAYS} 天的旧备份（至少保留 ${MIN_KEEP} 份）。当前备份数: $(ls -1 "$BACKUP_DIR"/ghradar_*.sql.gz 2>/dev/null | wc -l | tr -d ' ')"

# 恢复示例（注释）:
#   gunzip -c backup.sql.gz | docker exec -i gh-radar-postgres psql -U radar -d github_radar

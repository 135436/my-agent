#!/usr/bin/env bash
# 看门狗：由 Windows 计划任务每 5 分钟调用一次，确保后端与 ngrok 隧道在线。
# 判定逻辑：
#   1) 本地后端健康 + ngrok 进程存活 + 公网域名可访问 -> 正常，直接退出；
#   2) 后端存活、ngrok 存活、公网探测失败，但本机 ngrok 隧道仍在线 -> 多半是本机到
#      ngrok 的网络波动，不重启，避免隧道反复抖动；
#   3) 其余情况（进程已死 / 隧道不在线 / 后端未启动）-> 调用 start_fixed.sh 拉起。
# 日志：tools/keepalive.log
set -u
cd "$(dirname "$0")"

PORT="${PUBLIC_PORT:-8000}"
LOG="tools/keepalive.log"
mkdir -p tools
# 日志超过 1MB 清空一次，避免无限增长
if [ -f "$LOG" ] && [ "$(wc -c < "$LOG" 2>/dev/null || echo 0)" -gt 1048576 ]; then
  : > "$LOG"
fi
log() { echo "[$(date '+%Y-%m-%d %H:%M:%S')] $*" >> "$LOG"; }

# 单实例锁：mkdir 是原子操作
LOCK="tools/.keepalive.lock"
if ! mkdir "$LOCK" 2>/dev/null; then
  exit 0
fi
trap 'rmdir "$LOCK" 2>/dev/null || true' EXIT

# 读取固定域名
DOMAIN=""
if [ -f ngrok.env ]; then
  set -a
  # shellcheck disable=SC1091
  . ./ngrok.env
  set +a
  DOMAIN="$(echo "${NGROK_DOMAIN:-}" | sed 's#^https\?://##; s#/.*$##')"
fi
if [ -z "$DOMAIN" ]; then
  log "未配置 NGROK_DOMAIN，跳过检查"
  exit 0
fi

backend_ok=0
curl -sf -m 4 "http://127.0.0.1:${PORT}/api/health" >/dev/null 2>&1 && backend_ok=1

ngrok_alive=0
ngrok_pid=""
if [ -f tools/ngrok.pid ]; then
  ngrok_pid="$(cat tools/ngrok.pid 2>/dev/null || true)"
  if [ -n "$ngrok_pid" ] && kill -0 "$ngrok_pid" 2>/dev/null; then
    ngrok_alive=1
  fi
fi

public_ok=0
curl -sf -m 12 -H "ngrok-skip-browser-warning: 1" \
  "https://${DOMAIN}/api/health" >/dev/null 2>&1 && public_ok=1

if [ "$backend_ok" = "1" ] && [ "$ngrok_alive" = "1" ] && [ "$public_ok" = "1" ]; then
  exit 0
fi

# 公网探测失败但本机隧道在线：可能只是本机到 ngrok 域名受限，不重启
if [ "$backend_ok" = "1" ] && [ "$ngrok_alive" = "1" ] && [ "$public_ok" = "0" ]; then
  if curl -sf -m 4 "http://127.0.0.1:4040/api/tunnels" 2>/dev/null | grep -q "https://${DOMAIN}"; then
    log "公网探测失败，但本机 ngrok 隧道仍在线，跳过重启（可能是本机网络波动）"
    exit 0
  fi
fi

log "检测到异常：backend_ok=${backend_ok} ngrok_alive=${ngrok_alive} public_ok=${public_ok}，执行重启"
bash start_fixed.sh >> "$LOG" 2>&1
log "重启结束（退出码 $?）"

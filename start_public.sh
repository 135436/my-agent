#!/usr/bin/env bash
# 公网一键启动：后端单端口服务 + cloudflared 临时隧道
#
# 用法：
#   bash start_public.sh            # 默认端口 8022
#   PUBLIC_PORT=9000 bash start_public.sh
#
# 说明：
# - 后端已在运行则复用，不重复拉起。
# - 隧道地址每次启动都会变（免费 quick tunnel 无固定域名），脚本会打印新地址。
# - 关闭：结束 cloudflared.exe 进程，并结束监听 $PUBLIC_PORT 的 python 进程。
set -e
cd "$(dirname "$0")"

PORT="${PUBLIC_PORT:-8022}"
# 安全：只监听回环地址，外部统一经 cloudflared 隧道访问，避免局域网直连绕过口令
export HOST="${HOST:-127.0.0.1}"
CF="./tools/cloudflared.exe"
mkdir -p tools

# 1) 后端
if curl -sf -m 2 "http://127.0.0.1:${PORT}/api/health" >/dev/null 2>&1; then
  echo "[1/2] 后端已在 ${PORT} 端口运行，直接复用"
else
  echo "[1/2] 启动后端（${PORT}）..."
  PORT="${PORT}" nohup bash start.sh > tools/backend.log 2>&1 &
  for i in $(seq 1 40); do
    if curl -sf -m 2 "http://127.0.0.1:${PORT}/api/health" >/dev/null 2>&1; then
      echo "      后端就绪"
      break
    fi
    sleep 1
  done
  if ! curl -sf -m 2 "http://127.0.0.1:${PORT}/api/health" >/dev/null 2>&1; then
    echo "      启动失败，详见 tools/backend.log"
    exit 1
  fi
fi

# 2) 隧道
if [ ! -f "$CF" ]; then
  echo "[2/2] 缺少 tools/cloudflared.exe，请先下载："
  echo "      curl -L -o tools/cloudflared.exe https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe"
  exit 1
fi

echo "[2/2] 建立公网隧道..."
: > tools/tunnel.log
# --edge-ip-version 4：强制隧道走 IPv4 连 Cloudflare 边缘。
# 本机 IPv6 出口不稳定会导致 quick tunnel 反复 "connection with edge closed" → 公网 530。
nohup "$CF" tunnel --url "http://127.0.0.1:${PORT}" --no-autoupdate --protocol http2 --edge-ip-version 4 > tools/tunnel.log 2>&1 &

URL=""
for i in $(seq 1 30); do
  URL=$(grep -oE 'https://[a-z0-9-]+\.trycloudflare\.com' tools/tunnel.log 2>/dev/null | head -1 || true)
  [ -n "$URL" ] && break
  sleep 1
done

if [ -z "$URL" ]; then
  echo "      隧道未就绪，详见 tools/tunnel.log"
  exit 1
fi

echo
echo "公网地址：${URL}"
echo "访问口令：见 deploy.env 中的 ACCESS_CODE"
echo "提示：本机需保持开机且不睡眠；关闭命令行即断线。"

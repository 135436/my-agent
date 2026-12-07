#!/usr/bin/env bash
# 固定网址启动：后端单端口 + ngrok 免费静态域名
#
# 首次使用前：
#   1) 在 ngrok.env 中填写 NGROK_DOMAIN（ngrok 后台领取的免费静态域名）
#   2) 配置 authtoken：tools/ngrok.exe config add-authtoken <你的 authtoken>
#   3) 启动：bash start_fixed.sh
#
# 特点：重启后网址不变（如 https://my-agent.ngrok-free.app）；
#       后端只监听 127.0.0.1，外部访问统一经 ngrok，避免绕过访问口令。
set -e
cd "$(dirname "$0")"

PORT="${PUBLIC_PORT:-8000}"
export HOST="${HOST:-127.0.0.1}"

# ---------- 读取本地 ngrok 配置（不进入版本库）----------
if [ -f ngrok.env ]; then
  set -a
  # shellcheck disable=SC1091
  . ./ngrok.env
  set +a
fi

DOMAIN="$(echo "${NGROK_DOMAIN:-}" | sed 's#^https\?://##; s#/.*$##')"
REGION="${NGROK_REGION:-ap}"
if [ -z "$DOMAIN" ]; then
  echo "[错误] 未配置固定域名。请编辑 ngrok.env，填入："
  echo "       NGROK_DOMAIN=你的域名.ngrok-free.app"
  exit 1
fi

# ---------- 选择一个已安装 fastapi/uvicorn 的 Python ----------
pick_python() {
  local candidates=() c
  [ -n "${PYTHON_BIN:-}" ] && candidates+=("$PYTHON_BIN")
  candidates+=("$HOME/.workbuddy/binaries/python/envs/default/Scripts/python.exe")
  for c in "$HOME"/AppData/Local/Python/pythoncore-*/python.exe; do
    [ -e "$c" ] && candidates+=("$c")
  done
  for c in python3 python; do
    c="$(command -v "$c" 2>/dev/null || true)"
    [ -n "$c" ] && candidates+=("$c")
  done
  for c in "${candidates[@]}"; do
    [ -n "$c" ] && [ -e "$c" ] || continue
    if "$c" -c "import fastapi, uvicorn" >/dev/null 2>&1; then
      if command -v cygpath >/dev/null 2>&1; then
        c="$(cygpath -u "$c" 2>/dev/null || echo "$c")"
      fi
      echo "$c"
      return 0
    fi
  done
  return 1
}

if [ -z "${PYTHON_BIN:-}" ]; then
  PYTHON_BIN="$(pick_python || true)"
  if [ -z "$PYTHON_BIN" ]; then
    echo "[错误] 找不到已安装 fastapi/uvicorn 的 Python，请设置 PYTHON_BIN 后重试。"
    exit 1
  fi
  export PYTHON_BIN
fi

# ---------- 定位 ngrok 可执行文件 ----------
NGROK_BIN=""
for cand in ./tools/ngrok.exe ./tools/ngrok "$(command -v ngrok 2>/dev/null || true)"; do
  if [ -n "$cand" ] && [ -e "$cand" ]; then NGROK_BIN="$cand"; break; fi
done
if [ -z "$NGROK_BIN" ]; then
  echo "[错误] 未找到 ngrok。请下载 Windows 版并放到 tools/ngrok.exe："
  echo "       https://ngrok.com/download"
  exit 1
fi

# ---------- 1) 启动后端 ----------
if curl -sf -m 2 "http://127.0.0.1:${PORT}/api/health" >/dev/null 2>&1; then
  echo "[1/2] 后端已在 127.0.0.1:${PORT} 运行，直接复用"
else
  echo "[1/2] 启动后端（127.0.0.1:${PORT}）..."
  PORT="$PORT" nohup bash start.sh > tools/backend.log 2>&1 &
  ok=0
  for _ in $(seq 1 40); do
    if curl -sf -m 2 "http://127.0.0.1:${PORT}/api/health" >/dev/null 2>&1; then ok=1; break; fi
    sleep 1
  done
  if [ "$ok" != "1" ]; then
    echo "      启动失败，详见 tools/backend.log"
    exit 1
  fi
  echo "      后端就绪"
fi

# ---------- 2) 启动 ngrok ----------
echo "[2/2] 启动 ngrok 固定域名：https://${DOMAIN}"
# 只结束本项目上次启动的 ngrok（记录在 tools/ngrok.pid），不要 taskkill /IM 杀掉全机 ngrok
if [ -f tools/ngrok.pid ]; then
  OLD_PID="$(cat tools/ngrok.pid 2>/dev/null || true)"
  if [ -n "$OLD_PID" ] && kill -0 "$OLD_PID" 2>/dev/null; then
    echo "      结束本项目上次的 ngrok 进程 PID=$OLD_PID"
    kill "$OLD_PID" 2>/dev/null || true
    sleep 1
  fi
  rm -f tools/ngrok.pid
fi

NGROK_ARGS=(http "$PORT" "--url=$DOMAIN" "--log=stdout")
[ -n "$REGION" ] && NGROK_ARGS+=(--region="$REGION")
: > tools/ngrok.log
nohup "$NGROK_BIN" "${NGROK_ARGS[@]}" > tools/ngrok.log 2>&1 &
NGROK_PID=$!
echo "$NGROK_PID" > tools/ngrok.pid

ok=0
for _ in $(seq 1 25); do
  if ! kill -0 "$NGROK_PID" 2>/dev/null; then
    break
  fi
  if grep -qiE "started tunnel|url=https://" tools/ngrok.log 2>/dev/null; then
    ok=1
    break
  fi
  sleep 1
done

if [ "$ok" != "1" ]; then
  echo "      ngrok 未就绪，日志如下（常见原因：未配置 authtoken / 域名被占用 / 网络不通）："
  tail -20 tools/ngrok.log 2>/dev/null || true
  exit 1
fi

echo
echo "固定网址：https://${DOMAIN}"
echo "访问口令：见 deploy.env 中的 ACCESS_CODE"
echo "提示：本机需保持开机且不睡眠；关闭本终端/进程即断线。"
echo "日志：tools/backend.log、tools/ngrok.log"

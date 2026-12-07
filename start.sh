#!/usr/bin/env bash
# 公网启动脚本：单端口同时提供 API 与前端页面。
# - 监听 0.0.0.0:$PORT（部署平台会注入 PORT）
# - 默认使用不含密钥的 models.public.yaml，并禁止回落服务端密钥
# - 访问口令等敏感变量从 deploy.env 读取（该文件不进入版本库，仅随部署上传）
set -e

cd "$(dirname "$0")"

if [ -f deploy.env ]; then
  set -a
  # shellcheck disable=SC1091
  . ./deploy.env
  set +a
fi

export MODELS_CONFIG_PATH="${MODELS_CONFIG_PATH:-config/models.public.yaml}"
export ALLOW_SERVER_KEY="${ALLOW_SERVER_KEY:-false}"

# 解释器选择：优先 PYTHON_BIN，其次 python3（Linux 沙箱），最后 python（Windows）
PY="${PYTHON_BIN:-}"
if [ -z "$PY" ]; then
  if command -v python3 >/dev/null 2>&1; then PY=python3; else PY=python; fi
fi

cd backend
# 默认只监听回环地址：公网统一经 ngrok/cloudflared 隧道，避免局域网直连绕过门禁。
# 如确实需要局域网访问，显式设置 HOST=0.0.0.0。
exec "$PY" -m uvicorn app.main:app --host "${HOST:-127.0.0.1}" --port "${PORT:-8000}"

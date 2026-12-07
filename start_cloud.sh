#!/usr/bin/env bash
# 云端启动脚本（Render / Fly / VPS 通用）：单端口同时提供 API 与前端。
# 与 start.sh 的区别：不读取 deploy.env（云平台用环境变量注入），并强制使用不含密钥的模型清单。
set -e
cd "$(dirname "$0")/backend"

export MODELS_CONFIG_PATH="${MODELS_CONFIG_PATH:-config/models.public.yaml}"
export ALLOW_SERVER_KEY="${ALLOW_SERVER_KEY:-false}"
export ALLOW_SERVER_SEARCH_KEY="${ALLOW_SERVER_SEARCH_KEY:-false}"
export PYTHONUNBUFFERED="${PYTHONUNBUFFERED:-1}"

PY="${PYTHON_BIN:-python}"
exec "$PY" -m uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8000}"

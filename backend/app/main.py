"""
【所属模块】应用入口（Entry）
【文件作用】FastAPI 应用入口：创建应用实例、注册中间件与路由、托管前端静态资源、执行启动钩子。
【核心功能】
  - 创建 FastAPI 实例，开启 CORS。
  - 注册访问门禁中间件（口令 + 限流，未配置 ACCESS_CODE 时自动放行）。
  - 启动钩子：load_config() 加载模型配置、load_from_disk() 恢复会话历史、加载来源与企业知识库。
  - 注册路由：auth / config / chat / files / sources / company。
  - 单端口托管：优先 backend/webapp，其次 frontend/build；/api/health 为健康检查。
【依赖关系】
  - 依赖：fastapi、app.auth、config.load_config、session.load_from_disk、routers.*
  - 被依赖：run.py（本地）与 start.sh（公网）通过 uvicorn 启动本应用
"""
import os
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import MutableHeaders
from starlette.middleware.gzip import GZipMiddleware

from .auth import AccessGateMiddleware
from .config import load_config
from .session import load_from_disk
from .services import source_service
from .services import file_service as file_service
from .services import company_kb_service as company_kb
from .services import policy_kb_service as policy_kb
from .routers import (
    auth as auth_router,
    config as config_router,
    chat as chat_router,
    files as files_router,
    sources as sources_router,
    company as company_router,
)

_BACKEND_DIR = Path(__file__).resolve().parent.parent
_PROJECT_DIR = _BACKEND_DIR.parent

app = FastAPI(title="多模型智能体对话平台")

# 同源部署不需要 CORS；只有显式配置 CORS_ORIGINS（逗号分隔）时才开启，
# 避免默认 allow_origins=["*"] 把 API 暴露给任意网站。
_cors_origins = [o.strip() for o in (os.environ.get("CORS_ORIGINS") or "").split(",") if o.strip()]
if _cors_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_cors_origins,
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )
app.add_middleware(AccessGateMiddleware)

# 启动钩子：加载模型配置、会话历史、权威来源配置
load_config()
load_from_disk()
source_service.load_sources()
try:
    company_kb.load_kb()  # 预加载企业名录知识库（首次稍慢，后续请求走内存缓存）
except Exception as _e:  # noqa: BLE001 - 知识库缺失/损坏不应导致整个服务起不来
    print(f"[启动告警] 企业名录知识库加载失败，已降级为空库：{_e}")
try:
    policy_kb.load_kb()  # 预加载政策清单知识库（企业问答强制结合两表）
except Exception as _e:
    print(f"[启动告警] 政策清单知识库加载失败，已降级为空库：{_e}")

# 清理超过保留期的上传目录，避免磁盘无限增长（不会删除近期文件）
try:
    _removed = file_service.cleanup_uploads()
    if _removed.get("removed"):
        print(f"[启动清理] 已删除 {_removed['removed']} 个过期上传目录")
except Exception as _e:
    print(f"[启动告警] 上传目录清理失败：{_e}")

app.include_router(auth_router.router)
app.include_router(config_router.router)
app.include_router(chat_router.router)
app.include_router(files_router.router)
app.include_router(sources_router.router)
app.include_router(company_router.router)


@app.get("/api/health")
def health():
    return {"status": "ok", "service": "llm-agent-platform"}


# 单端口托管前端：backend/webapp 为部署用的构建产物副本，frontend/build 为本地构建目录
_WEB_DIR = None
for _cand in (_BACKEND_DIR / "webapp", _PROJECT_DIR / "frontend" / "build"):
    if (_cand / "index.html").exists():
        _WEB_DIR = _cand
        break

class _StaticCacheMiddleware:
    """只作用于静态资源的缓存头中间件（不影响 /api 与 SSE 流式响应）。

    - /static/* 文件名带内容 hash，可长期缓存（immutable），重复访问几乎零延迟；
    - index.html / 其他 html 不缓存，保证发版后刷新即生效。
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")

        async def send_wrapper(message):
            if message.get("type") == "http.response.start":
                headers = MutableHeaders(scope=message)
                if path.startswith("/static/"):
                    headers.setdefault("Cache-Control", "public, max-age=31536000, immutable")
                elif path == "/" or path.endswith(".html"):
                    headers.setdefault("Cache-Control", "no-cache")
            await send(message)

        await self.app(scope, receive, send_wrapper)


if _WEB_DIR is not None:
    # 必须最后挂载：/api/* 已先注册，优先匹配
    # 仅对静态资源启用 gzip（1MB 的 JS 可压到 ~325KB），避免压缩影响 SSE 对话流
    _static_app = GZipMiddleware(
        StaticFiles(directory=str(_WEB_DIR), html=True), minimum_size=1024
    )
    app.mount("/", _StaticCacheMiddleware(_static_app), name="web")
else:

    @app.get("/")
    def root():
        return {"status": "ok", "service": "llm-agent-platform", "web": "前端未构建"}

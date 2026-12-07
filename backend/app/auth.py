"""
【所属模块】访问控制（Auth）
【文件作用】公网部署时的最简门禁：统一访问口令（HMAC 签名 Cookie）+ 高频接口限流。
【核心功能】
  - access_code()：读取环境变量 ACCESS_CODE；为空则不启用口令（本地开发默认）。
  - issue_token() / verify_token()：签发与校验带时间戳的 HMAC 令牌，防篡改、可过期。
  - AccessGateMiddleware：拦截 /api/*，未授权返回 401；对 /api/chat、上传等高频接口按 IP 限流。
【依赖关系】
  - 依赖：hashlib/hmac（标准库）、starlette 中间件
  - 被依赖：main.py 注册中间件、routers/auth.py 签发令牌
【环境变量】
  - ACCESS_CODE        访问口令；不设置则不做门禁（本地开发）
  - AUTH_SECRET        令牌签名密钥；不设置则由 ACCESS_CODE 派生（重启后令牌仍有效）
  - ADMIN_TOKEN        模型配置写接口的管理员令牌；不设置则写接口放行（本地开发）
  - RATE_LIMIT_PER_MIN 单 IP 每分钟高频接口上限；0 或不设置表示不限流
【安全说明】
  - Cookie 为 HttpOnly，页面脚本无法读取；令牌不落库、不写日志。
  - 口令比较使用 compare_digest，避免时序侧信道。
"""
import hashlib
import hmac
import ipaddress
import os
import time
from collections import defaultdict, deque
from pathlib import Path
from typing import Deque, Dict

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

COOKIE_NAME = "agent_pass"
TOKEN_TTL = 7 * 24 * 3600  # 口令有效期 7 天

# 免鉴权路径：登录、状态查询（前端据此决定是否显示登录页）、健康检查
PUBLIC_API_PATHS = {
    "/api/auth/login",
    "/api/auth/status",
    "/api/auth/logout",
    "/api/health",
}

# 需要限流的高频/高消耗接口（前缀匹配）
RATE_LIMITED_PREFIXES = (
    "/api/chat", "/api/files/upload", "/api/files/report", "/api/files/export-tables",
    "/api/company",
)

_hits: Dict[str, Deque[float]] = defaultdict(deque)
# 登录尝试独立限流：即使业务接口未开启限流，也要防止口令被暴力枚举
_login_hits: Dict[str, Deque[float]] = defaultdict(deque)

DEFAULT_LOGIN_LIMIT_PER_MIN = 10


def _load_dotenv_once() -> None:
    """尽量从 backend/.env 读取配置；缺少 python-dotenv 时静默跳过（不影响进程环境变量）。"""
    try:
        from dotenv import load_dotenv  # type: ignore

        env_file = Path(__file__).resolve().parent.parent / ".env"
        if env_file.exists():
            load_dotenv(env_file, override=False)
    except Exception:
        pass


_load_dotenv_once()


def access_code() -> str:
    return (os.environ.get("ACCESS_CODE") or "").strip()


def admin_token() -> str:
    return (os.environ.get("ADMIN_TOKEN") or "").strip()


def is_admin(request: Request) -> bool:
    """是否具备管理员权限：未配置 ADMIN_TOKEN 时放行（本地开发）。

    公网部署请务必配置 ADMIN_TOKEN；否则任何访问者都能修改模型配置。
    """
    expected = admin_token()
    if not expected:
        return True
    provided = (request.headers.get("x-admin-token") or "").strip()
    return bool(provided) and hmac.compare_digest(provided, expected)


def _secret() -> str:
    s = (os.environ.get("AUTH_SECRET") or "").strip()
    if s:
        return s
    # 未显式配置时由口令派生：同一口令重启后令牌仍有效，且不依赖随机数落盘
    return hashlib.sha256(("llm-agent-platform::" + access_code()).encode("utf-8")).hexdigest()


def issue_token() -> str:
    ts = str(int(time.time()))
    sig = hmac.new(_secret().encode("utf-8"), ts.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{ts}.{sig}"


def verify_token(token: str) -> bool:
    if not token or "." not in token:
        return False
    ts, sig = token.split(".", 1)
    expect = hmac.new(_secret().encode("utf-8"), ts.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expect):
        return False
    try:
        return int(ts) + TOKEN_TTL > time.time()
    except (TypeError, ValueError):
        return False


def is_authorized(request: Request) -> bool:
    """未配置口令时一律放行；配置后需有效 Cookie 或 X-Access-Code 头。"""
    code = access_code()
    if not code:
        return True
    if verify_token(request.cookies.get(COOKIE_NAME) or ""):
        return True
    provided = (request.headers.get("x-access-code") or "").strip()
    return bool(provided) and hmac.compare_digest(provided, code)


def _rate_limit() -> int:
    try:
        return max(0, int(os.environ.get("RATE_LIMIT_PER_MIN") or 0))
    except (TypeError, ValueError):
        return 0


def _parse_ip(text: str):
    try:
        return ipaddress.ip_address(str(text).split("%", 1)[0])
    except (TypeError, ValueError):
        return None


def _is_local_peer(host: str) -> bool:
    """直连方是否为本机回环（说明前面有本机反向代理，如 cloudflared / ngrok）。

    安全修复：不再把整个私网都视为可信代理。否则同一局域网内的用户可以直接
    访问 0.0.0.0 端口并伪造 X-Forwarded-For / cf-connecting-ip 绕过限流。
    若你确实在另一台内网机器上跑 nginx 反代，可显式设置 TRUST_PROXY_PRIVATE=1。
    """
    ip = _parse_ip(host)
    if ip is None:
        return host in ("localhost",)
    if getattr(ip, "ipv4_mapped", None) is not None:
        ip = ip.ipv4_mapped
    if ip.is_loopback:
        return True
    return ip.is_private and (os.environ.get("TRUST_PROXY_PRIVATE", "").strip().lower()
                              in ("1", "true", "yes", "on"))


def _client_ip(request: Request) -> str:
    """取客户端 IP：仅当直连方是本地/内网反代时才信任 X-Forwarded-For 首段。

    否则公网客户端可自行伪造 X-Forwarded-For 绕过限流。
    """
    direct = request.client.host if request.client else "unknown"
    if _is_local_peer(direct):
        # 反代（cloudflared / nginx）在前面时，优先用其写入的真实客户端头
        for header in ("cf-connecting-ip", "x-real-ip"):
            value = (request.headers.get(header) or "").strip()
            if _parse_ip(value) is not None:
                return value
        # X-Forwarded-For 可能是 "伪造值, ..., 真实值"，取最右侧（最近一跳代理追加）的值
        for part in reversed((request.headers.get("x-forwarded-for") or "").split(",")):
            value = part.strip()
            if _parse_ip(value) is not None:
                return value
    return direct


def _prune_hits(hits: Dict[str, Deque[float]]) -> None:
    """清理过期/空队列，并给不同 IP 的数量设置硬上限，避免限流表无限增长。"""
    now = time.time()
    for key in [k for k, v in hits.items() if not v or now - v[-1] > 120]:
        hits.pop(key, None)
    if len(hits) > 10000:
        # 极端情况下（大量不同 IP）丢弃最旧的一批 key，保证内存有界
        for key in list(hits.keys())[: len(hits) - 8000]:
            hits.pop(key, None)


def check_rate_limit(request: Request) -> bool:
    """True 表示放行；False 表示超限。"""
    limit = _rate_limit()
    if limit <= 0:
        return True
    ip = _client_ip(request)
    now = time.time()
    _prune_hits(_hits)
    q = _hits[ip]
    while q and now - q[0] > 60:
        q.popleft()
    if len(q) >= limit:
        return False
    q.append(now)
    return True


def _login_rate_limit() -> int:
    try:
        return max(0, int(os.environ.get(
            "LOGIN_RATE_LIMIT_PER_MIN", str(DEFAULT_LOGIN_LIMIT_PER_MIN)
        )))
    except (TypeError, ValueError):
        return DEFAULT_LOGIN_LIMIT_PER_MIN


def login_rate_limit_value() -> int:
    return _login_rate_limit()


def check_login_rate_limit(request: Request) -> bool:
    """登录尝试限流（True 放行 / False 超限）；默认每分钟 10 次/IP，0 表示关闭。"""
    limit = _login_rate_limit()
    if limit <= 0:
        return True
    ip = _client_ip(request)
    now = time.time()
    _prune_hits(_login_hits)
    q = _login_hits[ip]
    while q and now - q[0] > 60:
        q.popleft()
    if len(q) >= limit:
        return False
    q.append(now)
    return True


class AccessGateMiddleware(BaseHTTPMiddleware):
    """统一门禁：口令校验 + 高频接口限流。静态资源不拦截，登录页才能显示。"""

    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        # API 文档在公网部署时也可能泄露接口结构，一并纳入口令门禁
        if path in ("/docs", "/docs/oauth2-redirect", "/openapi.json", "/redoc"):
            if not is_authorized(request):
                return JSONResponse(
                    {"detail": "需要访问口令，请先输入口令登录"},
                    status_code=401,
                )
        if path.startswith("/api/"):
            if path not in PUBLIC_API_PATHS and not is_authorized(request):
                return JSONResponse(
                    {"detail": "需要访问口令，请先输入口令登录"},
                    status_code=401,
                )
            if any(path.startswith(p) for p in RATE_LIMITED_PREFIXES) and not check_rate_limit(request):
                return JSONResponse(
                    {"detail": f"请求过于频繁（每分钟最多 {_rate_limit()} 次），请稍后再试"},
                    status_code=429,
                )
        response = await call_next(request)
        # 基础安全响应头（不启用严格 CSP，避免破坏 antd/内联样式）
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        return response

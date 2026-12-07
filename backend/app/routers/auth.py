"""
【所属模块】路由层 · 访问口令（Router / Auth）
【文件作用】口令登录、状态查询、退出登录三个端点。
【核心功能】
  - GET  /api/auth/status：是否需要口令、当前请求是否已通过（前端据此显示登录页）。
  - POST /api/auth/login：校验口令，签发 HttpOnly Cookie。
  - POST /api/auth/logout：清除 Cookie。
【依赖关系】
  - 依赖：app.auth（口令、令牌签发与校验）
  - 被依赖：main.py 注册路由；前端登录页调用
"""
import hmac
import os

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel

from .. import auth

router = APIRouter(prefix="/api/auth", tags=["auth"])


class LoginBody(BaseModel):
    code: str = ""


@router.get("/status")
def status(request: Request):
    required = bool(auth.access_code())
    return {"required": required, "ok": auth.is_authorized(request)}


@router.post("/login")
def login(body: LoginBody, response: Response, request: Request):
    # 防口令暴力枚举：登录尝试单独限流（默认每分钟 10 次/IP）
    if not auth.check_login_rate_limit(request):
        raise HTTPException(
            429,
            f"登录尝试过于频繁（每分钟最多 {auth.login_rate_limit_value()} 次），请稍后再试",
        )
    code = auth.access_code()
    if not code:
        # 未配置口令时视为开放访问，避免本地开发被拦
        return {"ok": True, "required": False}
    provided = (body.code or "").strip()
    if not provided or not hmac.compare_digest(provided, code):
        raise HTTPException(401, "口令不正确")
    # 公网 HTTPS 部署应设置 COOKIE_SECURE=true；本地 HTTP 开发保持 false 才能登录
    secure = (os.environ.get("COOKIE_SECURE", "").strip().lower()
              in ("1", "true", "yes", "on"))
    response.set_cookie(
        key=auth.COOKIE_NAME,
        value=auth.issue_token(),
        max_age=auth.TOKEN_TTL,
        httponly=True,
        samesite="lax",
        secure=secure,
    )
    return {"ok": True, "required": True}


@router.post("/logout")
def logout(response: Response):
    response.delete_cookie(auth.COOKIE_NAME)
    return {"ok": True}

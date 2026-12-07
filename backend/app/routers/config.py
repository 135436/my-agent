"""
【所属模块】路由层 · 模型管理（Router / Config）
【文件作用】模型配置管理接口：运行时热更新增删改查，无需重启服务。
【核心功能】
  - GET    /api/models         列出所有模型配置（api_key 一律脱敏，仅返回 has_key）
  - GET    /api/models/{mid}   获取单个模型配置（同样脱敏）
  - POST   /api/models         新增模型配置（需管理员令牌，若已配置）
  - PUT    /api/models/{mid}   更新模型配置（需管理员令牌；api_key 留空表示沿用原值）
  - DELETE /api/models/{mid}   删除模型配置（需管理员令牌）
【依赖关系】
  - 依赖：models.ModelConfig、config.*、auth.admin_token
  - 被依赖：main.py 注册本路由
【安全说明】
  公网部署时密钥只存在于服务端，前端永远拿不到明文；修改配置需 ADMIN_TOKEN。
"""
import hmac

from fastapi import APIRouter, HTTPException, Request

from .. import auth
from ..models import ModelConfig
from ..config import list_models, get_model, upsert_model, delete_model

router = APIRouter(prefix="/api/models", tags=["models"])


def _masked(m: ModelConfig) -> dict:
    """对外输出：抹掉 api_key，只告知是否已配置。"""
    data = m.model_dump()
    data["has_key"] = bool((data.get("api_key") or "").strip())
    data["api_key"] = ""
    return data


def _require_admin(request: Request) -> None:
    """未配置 ADMIN_TOKEN 时放行（本地开发）；配置后写操作必须带 X-Admin-Token。"""
    expected = auth.admin_token()
    if not expected:
        return
    provided = (request.headers.get("x-admin-token") or "").strip()
    if not provided or not hmac.compare_digest(provided, expected):
        raise HTTPException(403, "需要管理员令牌才能修改模型配置")


@router.get("")
def list_models_api():
    return [_masked(m) for m in list_models()]


@router.get("/{mid}")
def get_model_api(mid: str):
    m = get_model(mid)
    if not m:
        raise HTTPException(404, "模型不存在")
    return _masked(m)


@router.post("")
def create_model(m: ModelConfig, request: Request):
    _require_admin(request)
    return _masked(upsert_model(m))


@router.put("/{mid}")
def update_model(mid: str, m: ModelConfig, request: Request):
    _require_admin(request)
    old = get_model(mid)
    # 表单不回显密钥：留空即沿用原密钥，避免"改个名字把 key 清空"
    if old and not (m.api_key or "").strip():
        m.api_key = old.api_key
    m.id = mid
    return _masked(upsert_model(m))


@router.delete("/{mid}")
def delete_model_api(mid: str, request: Request):
    _require_admin(request)
    if not delete_model(mid):
        raise HTTPException(404, "模型不存在")
    return {"ok": True}

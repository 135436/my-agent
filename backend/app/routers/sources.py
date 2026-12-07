"""
【所属模块】路由层 · 权威来源管理（Router / Sources）
【文件作用】提供权威来源入口的增删查改与检索偏好配置接口，供前端管理政府官网/官方发布/权威媒体。
【核心功能】
  - GET    /api/sources              列出全部来源入口（含分类统计与当前偏好）
  - POST   /api/sources              新增或更新一个来源入口（按 id upsert）
  - DELETE /api/sources/{source_id}  删除一个来源入口
  - PUT    /api/sources/settings     更新检索偏好（优先权威/权威排前/严格官方/site 查询条数）
  - POST   /api/sources/reset        恢复内置默认权威来源
  - GET    /api/sources/check?url=   检查某 URL 命中的权威来源（用于验证加权规则）
【依赖关系】services.source_service、models.SourceEntry
"""
import re
from typing import Optional

from fastapi import APIRouter, HTTPException, Request

from .. import auth
from ..models import SourceEntry
from ..services import source_service as ss

router = APIRouter(prefix="/api", tags=["sources"])


@router.get("/sources")
def get_sources(category: Optional[str] = None):
    """列出权威来源入口、分类统计与当前检索偏好。"""
    ss.load_sources_if_needed()
    return {
        "items": ss.list_sources(category),
        "settings": ss.get_settings(),
        "stats": ss.authority_stats(),
        "categories": ss.CATEGORY_LABELS,
    }


def _require_admin(request: Request) -> None:
    if not auth.is_admin(request):
        raise HTTPException(403, "修改权威来源需要管理员令牌")


@router.post("/sources")
def save_source(entry: SourceEntry, request: Request):
    """新增或更新一个权威来源入口（id 存在则更新）。需要管理员令牌。"""
    _require_admin(request)
    if not entry.id or not entry.name:
        raise HTTPException(400, "来源 id 与名称不能为空")
    domain = (entry.domain or "").strip().lower().lstrip(".")
    if not domain:
        raise HTTPException(400, "来源域名不能为空（用于 site: 定向检索与结果识别）")
    if not re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", domain):
        raise HTTPException(400, "域名格式不合法（只填域名，如 gov.cn，不要带 http:// 或路径）")
    entry.domain = domain
    saved = ss.upsert_source(entry)
    return {"status": "success", "source": saved.model_dump()}


@router.delete("/sources/{source_id}")
def remove_source(source_id: str, request: Request):
    _require_admin(request)
    if not ss.delete_source(source_id):
        raise HTTPException(404, f"来源不存在：{source_id}")
    return {"status": "success", "deleted": source_id}


@router.put("/sources/settings")
def save_settings(patch: dict, request: Request):
    """更新检索偏好。允许字段见 SourceSettings。需要管理员令牌。"""
    _require_admin(request)
    return {"status": "success", "settings": ss.update_settings(patch)}


@router.post("/sources/reset")
def reset_sources(request: Request):
    """恢复内置默认权威来源（谨慎：会覆盖用户自定义配置）。需要管理员令牌。"""
    _require_admin(request)
    ss.reset_defaults()
    return {"status": "success", "items": ss.list_sources()}


@router.get("/sources/check")
def check_url(url: str):
    """检查某 URL 命中哪个权威来源，便于验证加权与来源标注规则。"""
    return {"url": url, "domain": ss.domain_of(url), "authority": ss.match_authority(url)}

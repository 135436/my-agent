"""
【所属模块】路由层 · 企业知识库（Router / Company KB）
【文件作用】暴露本地企业知识库检索接口：输入公司名称，立即返回基本信息与政策关联列表。
【核心功能】
  - POST /api/company/lookup：按公司名检索（精确/别名/模糊），返回结构化 JSON。
  - POST /api/company/lookup-text：同上但返回可直接展示/注入模型的资料文本。
  - GET  /api/company/search：名称联想（输入部分关键字返回候选公司名）。
  - GET  /api/company/stats：知识库元信息（规模、构建时间、数据来源与局限）。
【依赖关系】
  - 依赖：models.CompanyQueryRequest、services.company_kb_service
  - 被依赖：main.py 注册本路由
"""
from fastapi import APIRouter

from ..models import (
    CompanyLookupResponse,
    CompanyLookupTextResponse,
    CompanyPolicyMatchResponse,
    CompanyQueryRequest,
)
from ..services import company_kb_service as ks
from ..services import policy_match_service as pms

router = APIRouter(prefix="/api/company", tags=["company-kb"])


@router.post("/lookup", response_model=CompanyLookupResponse)
def lookup(req: CompanyQueryRequest):
    return ks.lookup_company(req.name, limit=req.limit)


@router.post("/lookup-text", response_model=CompanyLookupTextResponse)
def lookup_text(req: CompanyQueryRequest):
    result = ks.lookup_company(req.name, limit=req.limit)
    return {
        "query": req.name,
        "status": result.get("status"),
        "text": ks.format_for_model(result),
        "matches": result.get("matches", []),
    }


@router.get("/search")
def search(keyword: str, limit: int = 20):
    return {"keyword": keyword, "names": ks.search_names(keyword, limit=limit)}


@router.get("/stats")
def stats():
    return ks.kb_stats()


@router.post("/policy-match", response_model=CompanyPolicyMatchResponse)
def policy_match(req: CompanyQueryRequest):
    """企业-政策确定性匹配：按属地/行业/门槛/证据四条规则返回 51 条政策逐条结果。"""
    return pms.match_company(req.name, limit=req.limit)

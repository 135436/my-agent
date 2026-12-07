"""
【所属模块】服务层 · 权威来源管理（Source Service）
【文件作用】维护"政府官网 / 官方发布 / 权威新闻媒体"来源入口，并提供域名识别与检索结果加权，
           提升内容查找与收集的准确性和严谨性。
【核心功能】
  1) 来源入口 CRUD：list_sources / upsert_source / delete_source，配置持久化到 config/sources.yaml。
  2) 检索偏好：get_settings / update_settings（优先权威 / 权威排前 / 严格官方 / site 查询条数）。
  3) 权威识别：domain_of(url) / match_authority(url)，判断结果 URL 是否命中权威来源域名。
  4) 结果加权：rank_results(results) 对 web_search_structured 的结果按权威来源重排并标注，
     使 government 官网 > 官方发布 > 权威媒体 > 普通来源，过滤未证实杂乱报道。
  5) authority_domains()：供智能体生成 site: 定向查询，实现"优先检索这些权威来源"。
【数据文件】config/sources.yaml
【依赖】yaml、threading、urllib.parse；被 web.py / agent.py / routers/sources.py 依赖。
"""
import os
import threading
import time
from pathlib import Path
from urllib.parse import urlparse
from typing import Optional

import yaml

from ..models import SourceEntry, SourceSettings

SOURCES_PATH = Path(__file__).resolve().parent.parent.parent / "config" / "sources.yaml"

_lock = threading.RLock()
_sources: dict[str, SourceEntry] = {}
_settings = SourceSettings()


# 默认权威来源：政府官网 / 官方发布 / 权威新闻媒体（用户可在前端增删改）
DEFAULT_SOURCES = [
    # —— 政府官网 ——
    SourceEntry(id="gov_cn", name="中国政府网", domain="gov.cn", category="government",
                homepage="https://www.gov.cn", priority=100,
                note="国务院及各级政府官方网站，政策原文与政府职能信息首选来源"),
    SourceEntry(id="ndrc", name="国家发展和改革委员会", domain="ndrc.gov.cn", category="government",
                homepage="https://www.ndrc.gov.cn", priority=96),
    SourceEntry(id="miit", name="工业和信息化部", domain="miit.gov.cn", category="government",
                homepage="https://www.miit.gov.cn", priority=96,
                note="产业、光电、制造等产业政策官方发布渠道"),
    SourceEntry(id="mof", name="财政部", domain="mof.gov.cn", category="government",
                homepage="https://www.mof.gov.cn", priority=94),
    SourceEntry(id="mofcom", name="商务部", domain="mofcom.gov.cn", category="government",
                homepage="https://www.mofcom.gov.cn", priority=93),
    SourceEntry(id="most", name="科学技术部", domain="most.gov.cn", category="government",
                homepage="https://www.most.gov.cn", priority=93),
    SourceEntry(id="stats", name="国家统计局", domain="stats.gov.cn", category="government",
                homepage="https://www.stats.gov.cn", priority=92,
                note="产值、规模等统计数据官方口径"),
    SourceEntry(id="samr", name="国家市场监督管理总局", domain="samr.gov.cn", category="government",
                homepage="https://www.samr.gov.cn", priority=90),
    # —— 官方发布 ——
    SourceEntry(id="scio", name="国务院新闻办公室", domain="scio.gov.cn", category="official_release",
                homepage="http://www.scio.gov.cn", priority=90),
    SourceEntry(id="gov_xinwen", name="中国政府网·政策发布", domain="gov.cn", category="official_release",
                homepage="https://www.gov.cn/zhengce/", priority=89,
                note="政策文件集中发布入口（与 gov.cn 同域，单列便于管理）"),
    # —— 权威新闻媒体 ——
    SourceEntry(id="xinhuanet", name="新华网", domain="news.cn", category="authority_media",
                homepage="http://www.news.cn", priority=85),
    SourceEntry(id="xinhuanet_old", name="新华网(旧域)", domain="xinhuanet.com", category="authority_media",
                homepage="http://www.xinhuanet.com", priority=85),
    SourceEntry(id="people", name="人民网", domain="people.com.cn", category="authority_media",
                homepage="http://www.people.com.cn", priority=85),
    SourceEntry(id="cctv", name="央视网", domain="cctv.com", category="authority_media",
                homepage="https://www.cctv.com", priority=84),
    SourceEntry(id="gmw", name="光明网", domain="gmw.cn", category="authority_media",
                homepage="https://www.gmw.cn", priority=82),
    SourceEntry(id="ce", name="中国经济网", domain="ce.cn", category="authority_media",
                homepage="http://www.ce.cn", priority=82),
    SourceEntry(id="chinanews", name="中国新闻网", domain="chinanews.com.cn", category="authority_media",
                homepage="https://www.chinanews.com.cn", priority=80),
    # —— 企业名录 / 行业协会（产业-企业名单类查询的重要补充来源，优先级低于政府与官方媒体）——
    SourceEntry(id="caict", name="中国信息通信研究院", domain="caict.ac.cn", category="directory",
                homepage="http://www.caict.ac.cn", priority=72,
                note="信通院产业研究与企业名录，光电/电子信息产业企业信息"),
    SourceEntry(id="csa", name="中国半导体行业协会", domain="csa.org.cn", category="directory",
                homepage="http://www.csa.org.cn", priority=70,
                note="半导体/光电子行业企业会员与产业链信息"),
    # —— 财经媒体（上市公司/龙头企业名单与经营数据）——
    SourceEntry(id="stcn", name="证券时报网", domain="stcn.com", category="finance_media",
                homepage="https://www.stcn.com", priority=68,
                note="上市公司与产业龙头名单、财报与产业链报道"),
    SourceEntry(id="cnstock", name="上海证券报", domain="cnstock.com", category="finance_media",
                homepage="https://www.cnstock.com", priority=67,
                note="上证报产业公司与上市公司信息"),
    SourceEntry(id="eastmoney", name="东方财富网", domain="eastmoney.com", category="finance_media",
                homepage="https://www.eastmoney.com", priority=60,
                note="上市公司名录、行业板块与产业链公司数据"),
]

CATEGORY_LABELS = {
    "government": "政府官网",
    "official_release": "官方发布",
    "authority_media": "权威媒体",
    "directory": "企业名录/协会",
    "finance_media": "财经媒体",
    "custom": "自定义",
}


# ---------- 持久化 ----------
def _persist() -> None:
    SOURCES_PATH.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "settings": _settings.model_dump(),
        "sources": [s.model_dump() for s in _sources.values()],
    }
    tmp = SOURCES_PATH.with_name(SOURCES_PATH.name + ".tmp")
    text = yaml.safe_dump(payload, allow_unicode=True, sort_keys=False)
    tmp.write_text(text, encoding="utf-8")
    for attempt in range(5):
        try:
            os.replace(tmp, SOURCES_PATH)
            return
        except PermissionError:
            if attempt == 4:
                SOURCES_PATH.write_text(text, encoding="utf-8")
                try:
                    tmp.unlink()
                except OSError:
                    pass
                return
            time.sleep(0.05)


def load_sources_if_needed() -> None:
    """懒加载：内存为空时从配置载入（供路由在无启动钩子场景下兜底）。"""
    if not _sources:
        load_sources()


def reset_defaults() -> None:
    """恢复内置默认权威来源与默认偏好。"""
    global _settings, _sources
    with _lock:
        _sources = {cfg.id: cfg for cfg in DEFAULT_SOURCES}
        _settings = SourceSettings()
        _persist()


def load_sources() -> None:
    """应用启动时调用一次；配置文件不存在则写入内置默认权威来源。"""
    global _settings
    with _lock:
        if SOURCES_PATH.exists():
            try:
                data = yaml.safe_load(SOURCES_PATH.read_text(encoding="utf-8")) or {}
                for item in data.get("sources", []):
                    cfg = SourceEntry(**item)
                    _sources[cfg.id] = cfg
                s = data.get("settings")
                if s:
                    _settings = SourceSettings(**s)
            except Exception:
                _sources.clear()
        if not _sources:
            for cfg in DEFAULT_SOURCES:
                _sources[cfg.id] = cfg
            _persist()


# ---------- CRUD ----------
def list_sources(category: Optional[str] = None) -> list:
    with _lock:
        items = list(_sources.values())
    if category:
        items = [s for s in items if s.category == category]
    return [s.model_dump() for s in sorted(items, key=lambda x: (-x.priority, x.name))]


def upsert_source(entry: SourceEntry) -> SourceEntry:
    with _lock:
        _sources[entry.id] = entry
        _persist()
    return entry


def delete_source(source_id: str) -> bool:
    with _lock:
        if source_id in _sources:
            del _sources[source_id]
            _persist()
            return True
        return False


def get_settings() -> dict:
    with _lock:
        return _settings.model_dump()


def update_settings(patch: dict) -> dict:
    global _settings
    with _lock:
        data = _settings.model_dump()
        data.update({k: v for k, v in (patch or {}).items() if k in data})
        # 安全边界：不允许把定向查询条数设成无限大（否则一次搜索会发起大量请求）
        try:
            data["max_site_queries"] = max(1, min(8, int(data.get("max_site_queries", 2))))
        except (TypeError, ValueError):
            data["max_site_queries"] = 2
        _settings = SourceSettings(**data)
        _persist()
        return _settings.model_dump()


# ---------- 权威识别与加权 ----------
def domain_of(url: str) -> str:
    """从 URL 提取主域名（去 www.），失败返回空串。"""
    try:
        host = (urlparse(url).hostname or "").lower()
    except Exception:
        return ""
    if host.startswith("www."):
        host = host[4:]
    return host


def _domain_match(host: str, domain: str) -> bool:
    """host 是否等于或隶属于 domain（gov.cn 可命中 news.gov.cn 等子域）。"""
    domain = (domain or "").lower().strip().lstrip(".")
    if not domain or not host:
        return False
    return host == domain or host.endswith("." + domain)


def match_authority(url: str) -> Optional[dict]:
    """判断结果 URL 是否命中权威来源；命中返回带标签信息，否则 None。
    多来源命中时取 priority 最高者（精确域优先于 gov.cn 这种宽泛域）。
    """
    host = domain_of(url)
    with _lock:
        candidates = [s for s in _sources.values() if s.enabled and _domain_match(host, s.domain)]
    if not candidates:
        return None
    # 优先更具体的域名（长度更长），再按 priority
    best = sorted(candidates, key=lambda s: (len(s.domain.split(".")), s.domain.count("."), s.priority), reverse=True)[0]
    return {
        "id": best.id,
        "name": best.name,
        "category": best.category,
        "category_label": CATEGORY_LABELS.get(best.category, best.category),
        "domain": best.domain,
        "priority": best.priority,
    }


def authority_domains(categories: Optional[list] = None, limit: int = 8) -> list:
    """返回用于 site: 定向查询的权威域名（去重、按优先级）。"""
    with _lock:
        items = [s for s in _sources.values() if s.enabled]
    if categories:
        items = [s for s in items if s.category in categories]
    seen, domains = set(), []
    for s in sorted(items, key=lambda x: -x.priority):
        d = s.domain.lower().strip().lstrip(".")
        if d and d not in seen:
            seen.add(d)
            domains.append(d)
        if len(domains) >= limit:
            break
    return domains


def rank_results(results: list) -> list:
    """对 [{title,url,snippet}] 结果按权威来源加权重排并标注。

    - 严格模式：仅保留命中权威来源的结果。
    - 权威优先模式：命中来源的结果排前，并附加 authoritative/category_label 字段。
    - 每条结果都附带 authoritative(bool)，便于前端/模型判断证据强弱。
    """
    with _lock:
        settings = _settings.model_dump()
    strict = settings.get("strict_official", False)
    prefer = settings.get("prefer_authoritative", True)
    first = settings.get("authoritative_first", True)

    enriched = []
    for r in results or []:
        item = dict(r)
        auth = match_authority(item.get("url", ""))
        if strict and not auth:
            continue
        item["authoritative"] = bool(auth)
        if auth:
            item["authority_name"] = auth["name"]
            item["authority_category"] = auth["category"]
            item["authority_label"] = auth["category_label"]
            item["priority"] = auth["priority"]
        enriched.append(item)

    if prefer and first:
        # 稳定排序：权威优先，其次按权威 priority 降序，非权威保持原相对顺序
        enriched.sort(
            key=lambda x: (
                1 if x.get("authoritative") else 0,
                x.get("priority", 0) if x.get("authoritative") else 0,
            ),
            reverse=True,
        )
    return enriched


def authority_stats() -> dict:
    """统计各类来源数量，供前端展示。"""
    with _lock:
        items = list(_sources.values())
    return {
        "total": len(items),
        "enabled": sum(1 for s in items if s.enabled),
        "by_category": {
            cat: sum(1 for s in items if s.category == cat)
            for cat in CATEGORY_LABELS
        },
    }

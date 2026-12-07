"""
【所属模块】联网工具层 · 具体实现（Tools / Web）
【文件作用】联网工具的具体实现：网页搜索（web_search）、网页正文抓取（web_fetch），
           以及平台"深度检索"能力的核心入口 search_and_read（搜索 + 自动抓取 Top 结果正文 + 去重）。
【核心功能】
  - web_search(query, top_k)：兼容原接口，返回可读文本。默认 DuckDuckGo（免密钥，lite+html 双端点容错）；
                              配置环境变量 WEB_SEARCH_PROVIDER=tavily|serpapi + WEB_SEARCH_API_KEY 后切换专业搜索。
                              【兜底链】默认国内可访问源优先（bing→baidu→sogou→so360→toutiao），
                              DuckDuckGo 垫底作为海外兜底，解决"中国大陆连不上 DuckDuckGo 导致永远返回未找到"
                              以及"等 DDG 超时拖慢检索"的问题；覆盖更多国内引擎以提高命中率。
  - web_search_structured(query, top_k)：返回结构化结果列表 [{title,url,snippet}]，供智能体去重/登记来源。
  - web_fetch(url, max_chars)：抓取网页正文，剥离脚本/样式/导航，提取主内容文本。
  - search_and_read(query, top_k, fetch_n, max_chars)：【深度检索核心】搜索 -> 抓取前 fetch_n 个结果正文 ->
    返回 (整合文本, 来源列表)。让模型能读到真实网页内容，而非仅一行摘要，是答案"变深"的关键。
【依赖关系】
  - 依赖：httpx、bs4(BeautifulSoup)、re、urllib.parse、os（读取搜索 provider 配置）
  - 被依赖：tools.__init__.execute_tool（分发）、agent.py（search_and_read 做深度检索/报告/研究）
  - 环境变量：WEB_SEARCH_PROVIDER（duckduckgo/tavily/serpapi）、WEB_SEARCH_API_KEY
  - WEB_SEARCH_FALLBACK_ORDER：覆盖兜底链顺序（默认 bing,baidu,sogou,so360,toutiao,duckduckgo）。
【可靠性说明】在中国大陆网络下，bing/baidu/sogou 兜底可返回真实结果；若所在网络/出口 IP 被搜索引擎反爬
  （返回固化页或空结果），请配置 WEB_SEARCH_PROVIDER=tavily 或 serpapi 并填入 WEB_SEARCH_API_KEY，
  走专业搜索 API（不受反爬影响，结果最稳、最贴合查询）。
【安全说明】不写死任何密钥；密钥来自环境变量，同时支持从项目根目录 .env 文件自动加载（具体见 backend/.env.example）。
"""
import ipaddress
import os
import re
import socket
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

import httpx
from bs4 import BeautifulSoup

from ..services import source_service as ss

# 支持从项目根目录 .env 文件加载密钥（启动后端时自动读取，无需每次手动设环境变量）。
# 失败时静默跳过（不影响已通过系统环境变量传入的配置）。
try:
    from dotenv import load_dotenv

    # web.py 位于 backend/app/tools/，向上三层即 backend 根目录，显式加载 backend/.env
    _backend_root = os.path.dirname(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    )
    load_dotenv(os.path.join(_backend_root, ".env"))
    load_dotenv()  # 兜底：也从当前工作目录向上查找 .env
except Exception:
    pass

# 默认使用免密钥的 DuckDuckGo；配置真实 Tavily/SerpAPI 密钥后自动切换为专业搜索
PROVIDER = os.getenv("WEB_SEARCH_PROVIDER", "duckduckgo").lower()
API_KEY = os.getenv("WEB_SEARCH_API_KEY", "")  # 不写死密钥

# 仅博查模式：设为 true 时检索只走博查，不回退 bing/baidu/sogou/so360/toutiao/duckduckgo。
# 便于对比"只用专业 API"与"免费兜底链"的召回质量；博查失败时明确报错而不静默走免费源。
ONLY_BOCHA = os.getenv("WEB_SEARCH_ONLY_BOCHA", "").strip().lower() in ("1", "true", "yes", "on")

# 兜底链顺序：默认国内可访问源优先（必应/百度/搜狗/360/头条），DuckDuckGo 垫底作为海外兜底。
# 这样在中国大陆网络下不会因等待 DDG 超时（12s）而拖慢每次检索；可用环境变量
# WEB_SEARCH_FALLBACK_ORDER 覆盖（如想优先 DDG 可设为 duckduckgo,bing,baidu,so360,toutiao）。
FALLBACK_ORDER = [
    p.strip().lower()
    for p in os.getenv("WEB_SEARCH_FALLBACK_ORDER", "bing,baidu,sogou,so360,toutiao,duckduckgo").split(",")
    if p.strip()
]
DDG_TIMEOUT = 6  # 中国大陆连不上 DDG，缩短超时，使其快速让位给国内兜底源

# ---------- 跨查询熔断 + 结果缓存（降低耗时与博查费用） ----------
_ENGINE_DOWN_UNTIL: dict[str, float] = {}
_ENGINE_COOLDOWN = max(30, int(os.getenv("SEARCH_ENGINE_COOLDOWN_SECONDS", "300")))

_SEARCH_CACHE: dict[tuple, tuple[float, list]] = {}
_SEARCH_CACHE_LOCK = threading.Lock()
_SEARCH_CACHE_TTL = max(0, int(os.getenv("SEARCH_CACHE_TTL_SECONDS", "600")))
_SEARCH_CACHE_MAX = max(20, int(os.getenv("SEARCH_CACHE_MAX_ITEMS", "200")))


def _engine_ok(name: str) -> bool:
    return time.time() >= _ENGINE_DOWN_UNTIL.get(name, 0)


def _mark_engine_down(name: str) -> None:
    _ENGINE_DOWN_UNTIL[name] = time.time() + _ENGINE_COOLDOWN


def _cache_get(key: tuple) -> list:
    if _SEARCH_CACHE_TTL <= 0:
        return []
    with _SEARCH_CACHE_LOCK:
        item = _SEARCH_CACHE.get(key)
        if not item:
            return []
        ts, results = item
        if time.time() - ts > _SEARCH_CACHE_TTL:
            _SEARCH_CACHE.pop(key, None)
            return []
        return [dict(r) for r in results]


def _cache_put(key: tuple, results: list) -> None:
    if _SEARCH_CACHE_TTL <= 0 or not results:
        return
    with _SEARCH_CACHE_LOCK:
        if len(_SEARCH_CACHE) >= _SEARCH_CACHE_MAX:
            # 简单淘汰最早的一批，避免缓存无限增长
            for old in list(_SEARCH_CACHE.keys())[: max(1, _SEARCH_CACHE_MAX // 5)]:
                _SEARCH_CACHE.pop(old, None)
        _SEARCH_CACHE[key] = (time.time(), [dict(r) for r in results])


def _soup(content) -> BeautifulSoup:
    """用原始字节解析 HTML，让 BeautifulSoup 自行识别 GBK/GB2312 等编码。"""
    return BeautifulSoup(content, "html.parser")


UA = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    )
}


def _resolve_redirect(url: str, base: str = "") -> str:
    """把搜索结果里的相对/加密跳转链接补全为绝对地址，供 web_fetch 跟随 302 还原真实页。

    - 以 // 开头的相对协议链接 -> 补 https:
    - 百度的 /link?url= 加密跳转 -> 由调用方传 base="baidu" 补 https://www.baidu.com
    - 搜狗的 /link?url= 为前端加密跳转、程序化无法还原 -> 调用方应直接过滤
    """
    if not url:
        return url
    if url.startswith("//"):
        return "https:" + url
    if url.startswith("/link?url="):
        if base == "baidu":
            return "https://www.baidu.com" + url
        if base == "sogou":
            return "https://www.sogou.com" + url
        # 无法判断来源时不拼错误域名，交由上层过滤
        return ""
    return url


def _search_one(provider: str, query: str, top_k: int) -> list:
    """按单一 provider 执行搜索并返回结构化结果；失败返回空列表。"""
    try:
        if provider == "duckduckgo":
            return _duckduckgo_structured(query, top_k)
        if provider == "bing":
            return _bing_structured(query, top_k)
        if provider == "baidu":
            return _baidu_structured(query, top_k)
        if provider == "sogou":
            return _sogou_structured(query, top_k)
        if provider == "so360":
            return _so360_structured(query, top_k)
        if provider == "toutiao":
            return _toutiao_structured(query, top_k)
    except Exception:
        return []
    return []


def _bocha_structured(query: str, top_k: int, api_key: str) -> list:
    try:
        r = httpx.post(
            "https://api.bochaai.com/v1/web-search",
            headers={"Authorization": f"Bearer {api_key}"},
            json={"query": query, "count": top_k, "summary": True, "freshness": "noLimit"},
            timeout=20,
        )
        # 关键：必须检查 HTTP 状态码。博查在 key 无效/余额不足/限流时返回 401/403/429
        # 且响应体没有 data 字段，若不检查会被静默当成“0 条结果”，误导上层回退到失效的免费源。
        if r.status_code != 200:
            err = r.json() if r.content else {}
            msg = err.get("message") or err.get("error") or r.text
            raise RuntimeError(f"博查搜索 HTTP {r.status_code}: {msg}")
        data = r.json()
        results = data.get("data", {}).get("webPages", {}).get("value", [])
        return [
            {"title": d.get("name", ""), "url": d.get("url", ""), "snippet": d.get("summary", "")}
            for d in results
        ]
    except Exception as e:
        raise RuntimeError(f"博查(Bocha)搜索调用失败: {e}")

    
def _tavily_structured(query: str, top_k: int, api_key: str) -> list:
    try:
        r = httpx.post(
            "https://api.tavily.com/search",
            json={"api_key": api_key, "query": query, "max_results": top_k, "search_depth": "advanced"},
            timeout=20,
        )
        if r.status_code != 200:
            err = r.json() if r.content else {}
            msg = err.get("detail") or err.get("error") or r.text
            raise RuntimeError(f"Tavily 搜索 HTTP {r.status_code}: {msg}")
        data = r.json()
        return [
            {"title": d.get("title", ""), "url": d.get("url", ""), "snippet": d.get("content", "")}
            for d in data.get("results", [])
        ]
    except Exception as e:
        raise RuntimeError(f"Tavily 搜索调用失败: {e}")


def _bing_structured(query: str, top_k: int = 5) -> list:
    """必应搜索（中国大陆可访问，返回真实 URL，最易解析，作为主兜底）。"""
    try:
        r = httpx.get(
            "https://www.bing.com/search", params={"q": query},
            headers=UA, timeout=10, follow_redirects=True,
        )
        if r.status_code != 200:
            return []
        soup = _soup(r.content)
        results = []
        for item in soup.select("li.b_algo")[:top_k]:
            a = item.select_one("h2 a")
            p = item.select_one("p")
            if not a:
                continue
            link = a.get("href", "")
            if not link.startswith("http"):
                continue
            results.append({
                "title": a.get_text(strip=True),
                "url": link,
                "snippet": p.get_text(strip=True) if p else "",
            })
        return results
    except Exception:
        return []


def _baidu_structured(query: str, top_k: int = 5) -> list:
    """百度搜索（中国大陆可访问；真实链接优先取结果块的 mu 属性）。

    兼容百度新旧两种结果结构：新版 div.c-container（标题在 h3，真实链接在 mu 属性）、
    旧版 div.result（标题在 h3.t）。取不到 mu 时退而使用 a.href（可能为 /link?url= 跳转，web_fetch 会跟随）。
    """
    try:
        r = httpx.get(
            "https://www.baidu.com/s", params={"wd": query},
            headers=UA, timeout=10, follow_redirects=True,
        )
        if r.status_code != 200:
            return []
        soup = _soup(r.content)
        items = soup.select("div.c-container") or soup.select("div.result")
        results = []
        for item in items[:top_k]:
            h3 = item.select_one("h3") or item.select_one("h3.t")
            if not h3:
                continue
            a = h3.find("a")
            title = h3.get_text(strip=True)
            # 真实链接优先取自 mu 属性（百度常把跳转链接编码进 a.href）
            link = (item.get("mu", "") or (a.get("href", "") if a else "")).strip()
            link = _resolve_redirect(link, base="baidu")
            if not link.startswith(("http://", "https://")):
                continue
            sn = (
                item.select_one("div.c-abstract")
                or item.select_one("span.content-right_8Zs40")
                or item.select_one("div.c-row")
                or item.select_one("div.c-span-last")
            )
            results.append({
                "title": title,
                "url": link,
                "snippet": sn.get_text(strip=True) if sn else "",
            })
            if len(results) >= top_k:
                break
        return results
    except Exception:
        return []


def _sogou_structured(query: str, top_k: int = 5) -> list:
    """搜狗搜索（中国大陆可访问；作为兜底源）。

    注意：搜狗结果链接多为 /link?url= 前端加密跳转，程序化无法还原为真实地址，
    因此这里直接跳过此类链接，只保留可访问的真实 URL，避免向模型提供死链。
    """
    try:
        r = httpx.get(
            "https://www.sogou.com/web", params={"query": query},
            headers=UA, timeout=10, follow_redirects=True,
        )
        if r.status_code != 200:
            return []
        soup = _soup(r.content)
        results = []
        for item in soup.select("div.vrwrap")[:top_k]:
            a = item.select_one("h3.vr-title a") or item.select_one("h3 a")
            if not a:
                continue
            link = a.get("href", "")
            # 搜狗 /link?url= 为前端加密跳转，无法还原 -> 跳过
            if not link or link.startswith("/link?url="):
                continue
            sn = item.select_one("div.text-layout") or item.select_one("p")
            results.append({
                "title": a.get_text(strip=True),
                "url": link,
                "snippet": sn.get_text(strip=True) if sn else "",
            })
            if len(results) >= top_k:
                break
        return results
    except Exception:
        return []


def _so360_structured(query: str, top_k: int = 5) -> list:
    """360 搜索（so.com，中国大陆可访问，结果与百度类似，作为新增兜底源）。"""
    try:
        r = httpx.get(
            "https://www.so.com/s", params={"q": query},
            headers=UA, timeout=10, follow_redirects=True,
        )
        if r.status_code != 200:
            return []
        soup = _soup(r.content)
        results = []
        for item in soup.select("div.res-list > div")[: top_k * 2]:
            a = item.select_one("h3 a") or item.select_one("a.title")
            if not a:
                continue
            link = a.get("href", "") or a.get("data-url", "")
            if link.startswith("//"):
                link = "https:" + link
            if not link.startswith("http"):
                continue
            sn = (
                item.select_one("div.res-desc")
                or item.select_one("p.res-comm-con")
                or item.select_one("div.res-comm-con")
            )
            results.append({
                "title": a.get_text(strip=True),
                "url": link,
                "snippet": sn.get_text(strip=True) if sn else "",
            })
            if len(results) >= top_k:
                break
        return results
    except Exception:
        return []


def _toutiao_structured(query: str, top_k: int = 5) -> list:
    """头条搜索（so.toutiao.com，中国大陆可访问；结果容器不稳定，作为末位兜底）。"""
    try:
        r = httpx.get(
            "https://so.toutiao.com/search", params={"keyword": query},
            headers=UA, timeout=10, follow_redirects=True,
        )
        if r.status_code != 200:
            return []
        soup = _soup(r.content)
        results = []
        for item in soup.select("div.result-content, div[class*='result']")[: top_k * 3]:
            a = item.select_one("a[href^='http']")
            if not a:
                continue
            text = a.get_text(strip=True)
            if len(text) < 6:
                continue
            results.append({
                "title": text,
                "url": a.get("href", ""),
                "snippet": "",
            })
            if len(results) >= top_k:
                break
        return results
    except Exception:
        return []


def web_search(query: str, top_k: int = 5, provider: str = None, api_key: str = None,
               bocha_key: str = None) -> str:
    """联网搜索（兼容原接口，返回可读文本）。自动按兜底链尝试多个搜索引擎。"""
    res = web_search_structured(query, top_k, provider, api_key, bocha_key=bocha_key)
    if not res:
        return "未找到相关结果。"
    return "\n\n".join(
        f"标题: {r['title']}\n链接: {r['url']}\n摘要: {r.get('snippet', '')}"
        for r in res
    )


# 黑名单：低研究价值的问答/聚合站点，默认过滤（权威来源白名单命中者优先，不受影响）
BLACKLIST = [
    "zhihu.com", "wenda.so.com", "wukong.toutiao.com",
    "baike.baidu.com", "tieba.baidu.com", "douban.com", "xiaohongshu.com",
]

# 低价值"门户首页/导航页"特征：这类页面常被 site: 宽域查询命中、域名权威但无具体正文，
# 是"结果多但大多无关"的主要来源。仅用于降权/排序，不直接删除（配合严格模式才过滤）。
_HOMEPAGE_TITLE_WORDS = (
    "首页", "门户", "欢迎访问", "欢迎来到", "门户网站", "官网", "主页",
    "概况", "简介", "省情", "市情", "政务服务网", "办事服务", "导航",
)
# 查询里的通用词（不用于相关性打分，避免"政策""产业"这种泛词让所有结果都算相关）
_STOP_TOKENS = {
    "的", "了", "和", "与", "及", "在", "是", "对", "为", "有", "等", "中", "上",
    "如何", "什么", "哪些", "多少", "最新", "相关", "情况", "问题", "分析", "报告",
    "清单", "列表", "汇总", "查询", "搜索", "关于", "进行", "以及", "一个",
}
# CJK 连续 2-4 字切分（无分词库依赖，足够用于查询/标题匹配打分）
_CJK_RE = re.compile(r"[\u4e00-\u9fff]{2,4}")


def _is_homepage_like(r: dict) -> bool:
    """是否像门户首页/导航页（域名可能权威，但几乎没有具体政策正文）。"""
    title = (r.get("title") or "").strip()
    url = (r.get("url") or "").strip()
    snippet = (r.get("snippet") or "").strip()
    if any(w in title for w in _HOMEPAGE_TITLE_WORDS) and len(title) <= 30:
        return True
    path = urlparse(url).path.rstrip("/")
    # 路径为空或仅一级短目录（如 /、/index.html、/col/col1）且摘要很短，视为首页/栏目页
    depth = len([p for p in path.split("/") if p])
    if depth <= 1 and len(snippet) < 60:
        return True
    return False


def _query_tokens(query: str) -> set:
    """从查询提取用于相关性打分的中文词片段（去停用词）。"""
    if not query:
        return set()
    tokens = set()
    # 去掉 site:xxx 这类限定符，避免把域名词当主题词
    cleaned = re.sub(r"site:[^\s]+", " ", query, flags=re.I)
    for seg in _CJK_RE.findall(cleaned):
        if seg not in _STOP_TOKENS and len(seg) >= 2:
            tokens.add(seg)
    # 拉丁词（含数字年份/文号片段）
    for seg in re.findall(r"[A-Za-z][A-Za-z0-9]{1,}", cleaned):
        tokens.add(seg.lower())
    return tokens


def _relevance_score(query: str, r: dict) -> float:
    """查询与结果的相关性打分（0~1）：标题命中权重高于摘要。

    用于把真正相关的政策正文排到门户首页之前，而不是单靠域名权威。
    """
    tokens = _query_tokens(query)
    if not tokens:
        return 0.0
    title = (r.get("title") or "").lower()
    snippet = (r.get("snippet") or "").lower()
    if not title and not snippet:
        return 0.0
    hit = 0.0
    for t in tokens:
        if t in title:
            hit += 1.0
        elif t in snippet:
            hit += 0.5
    return min(1.0, hit / len(tokens))


def _is_official_domain(url: str) -> bool:
    """URL 是否为政府/官方/权威媒体域名（复用权威来源服务）。"""
    return ss.match_authority(url) is not None


def _dedupe(results: list) -> list:
    """按 URL 去重，保留首次出现顺序。"""
    seen, out = set(), []
    for r in results or []:
        url = (r or {}).get("url", "")
        if not url or url in seen:
            continue
        seen.add(url)
        out.append(r)
    return out


# 博查单次上限：实测 count=50 返回 50 条、count=100 仍只返回 50 条，单次封顶 50。
BOCHA_MAX_COUNT = 50
# 企业/名单意图词：命中时博查追加关键词变体多次查询，扩大企业名录召回。
_BOCHA_EXPAND_KW = ("企业", "公司", "名单", "名录", "龙头", "厂商", "供应商", "制造", "集团", "上市")


def _bocha_variants(query: str) -> list:
    """为企业/名单类查询生成博查补充变体；site: 限定查询不改写（避免破坏 site 语义）。"""
    if not query or query.lower().startswith("site:"):
        return []
    if not any(k in query for k in _BOCHA_EXPAND_KW):
        return []
    base = query.strip()
    # 去掉查询中已有的意图词（不限末尾），避免"企业 名单 企业名录"这类重复拼接
    core = re.sub(r"(企业|公司|名单|名录|龙头|厂商|供应商|制造|集团|上市)", "", base)
    stem = re.sub(r"\s+", " ", core).strip() or base
    seen, out = {base}, []
    for v in (f"{stem} 企业名单", f"{stem} 企业名录", f"{stem} 生产企业"):
        if v not in seen:
            seen.add(v)
            out.append(v)
    return out[:3]


def bocha_multi(query: str, k: int, api_key: str, variants: list = None) -> list:
    """博查多关键词查询合并召回（不臆造分页 API）：主查询按实测上限取最多 50 条，
    可选 variants 逐条再查并按 URL 去重合并。博查 web-search 未公开 offset 分页，
    故用"不同关键词多次查询"扩大召回面，尤其提升企业/名单类查询的完整度。
    """
    queries = [query] + [v for v in (variants or []) if v and v != query]
    per_query = min(max(k, BOCHA_MAX_COUNT), BOCHA_MAX_COUNT)  # 单次尽量取满 50

    def _run(q):
        try:
            return _bocha_structured(q, per_query, api_key)
        except Exception as e:  # noqa: BLE001
            print(f"[警告] 博查变体查询 <{q}> 失败：{e}")
            return []

    if not queries:
        return []
    # 主查询与变体并发执行：串行 4 次 × 20s 会明显拖慢首字响应，这里并发把耗时压到约 1 次
    with ThreadPoolExecutor(max_workers=min(4, len(queries))) as ex:
        parts = list(ex.map(_run, queries))
    collected = [item for part in parts for item in part]
    return _dedupe(collected)


def web_search_structured(
    query: str, top_k: int = 30, provider: str = None, api_key: str = None,
    prefer_authoritative: bool = None, authoritative_site_bias: bool = True,
    bocha_key: str = None,
) -> list:
    """返回结构化结果列表 [{title,url,snippet,authoritative?,authority_label?}]。

    检索与排序策略（修复"结果过少 / 大多是无关门户首页"）：
      1) 多引擎"聚合"召回：免费兜底链不再"首个命中即返回"，而是累计多个引擎结果直到达到
         目标数量（避免单个引擎只返回 3~5 条或全是首页时过早停止）；
      2) site: 定向检索与常规检索都参与召回，但首页/栏目页仅降权不删除（严格模式才删），
         打破"权威门户首页因域名优先级霸榜"的问题；
      3) 综合排序 = 查询相关性(高权重) + 权威等级 + 非首页，让真正相关的政策正文排前面；
      4) 黑名单仅过滤确实低质的问答/社区；严格模式仍只保留权威来源。
    """
    provider = (provider or PROVIDER).lower()
    api_key = api_key or API_KEY
    # None = 沿用服务端配置（兼容脚本/测试）；显式空串 = 本次禁用服务端博查 Key
    bocha_key = (bocha_key if bocha_key is not None else os.getenv("BOCHA_API_KEY", "")).strip()

    ss.load_sources_if_needed()
    settings = ss.get_settings()
    if prefer_authoritative is None:
        prefer_authoritative = settings.get("prefer_authoritative", True)
    strict = settings.get("strict_official", False)

    cache_key = (
        query.strip(), int(top_k), provider, bool(api_key), bool(bocha_key),
        bool(prefer_authoritative), bool(authoritative_site_bias), bool(strict),
    )
    cached = _cache_get(cache_key)
    if cached:
        return cached

    def filter_results(results):
        if not results:
            return []
        clean_res = []
        for r in results:
            r = dict(r)
            url = _resolve_redirect(r.get("url", ""))
            r["url"] = url
            if not url.startswith(("http://", "https://")):
                continue
            official = _is_official_domain(url)
            # 严格模式：仅保留权威来源；普通模式：只过滤黑名单低质站点（权威命中者免过滤）
            if strict:
                if not official:
                    continue
            elif any(black in url for black in BLACKLIST) and not official:
                continue
            if not r.get("title") and not r.get("snippet"):
                continue  # 完全空结果没有价值
            clean_res.append(r)
        return clean_res

    order = [p for p in FALLBACK_ORDER if p in ("duckduckgo", "bing", "baidu", "sogou", "so360", "toutiao")]
    if provider in order:
        order.remove(provider)
        order.insert(0, provider)

    # 引擎熔断：某引擎本次调用内返回空（被反爬/无结果），后续查询跳过它，避免
    # site: 多域名 × 多个失效引擎串行空转（真实网络下曾因此耗时 55 秒）。
    dead_engines = set()

    def raw_search(q: str, k: int) -> list:
        """单次检索（含博查/专业 API + 免费兜底链），聚合多引擎直到达到目标数量。

        博查优先但不再"命中即返回"：博查结果先纳入 collected，随后免费兜底链继续
        补足到 k 条（避免博查单次 ~20 条封顶导致企业名单召回不足）。仅博查模式
        （ONLY_BOCHA=true）下才退化为只走博查、失败明确报错，便于单源对比。
        """
        collected = []
        if bocha_key and _engine_ok("bocha"):
            try:
                # 博查优先：单次取满 50（实测上限），企业/名单类查询再追加关键词变体多次召回。
                res = filter_results(bocha_multi(q, k, bocha_key, variants=_bocha_variants(q)))
                collected.extend(res)
            except Exception as e:
                _mark_engine_down("bocha")
                if ONLY_BOCHA:
                    # 仅博查模式：明确抛出，不静默回退（便于定位 key/额度/网络问题）
                    raise RuntimeError(f"仅博查模式下搜索失败（已停用其他引擎）：{e}")
                print(f"[警告] 博查(Bocha)搜索失败，已回退到免费搜索引擎兜底：{e}")
        if ONLY_BOCHA:
            # 仅博查模式：直接返回博查结果（未配置 key 时 collected 为空，交由上层提示）
            if not bocha_key:
                raise RuntimeError("仅博查模式已开启，但未配置博查 Key（服务端或访客自填）")
            if not _engine_ok("bocha"):
                raise RuntimeError("博查近期连续失败，已进入冷却期；请稍后重试或关闭 WEB_SEARCH_ONLY_BOCHA")
            return collected
        if provider in ("tavily", "serpapi") and api_key:
            try:
                res = filter_results(
                    _tavily_structured(q, k, api_key) if provider == "tavily"
                    else _serpapi_structured(q, k, api_key)
                )
                collected.extend(res)
            except Exception as e:
                _mark_engine_down(provider)
                print(f"[警告] 专业搜索 {provider} 调用失败：{e}")
        for p in order:
            if len(collected) >= k:
                break  # 已召回足够，停止继续请求
            if p in dead_engines or not _engine_ok(p):
                continue  # 本次或近期已熔断的引擎跳过
            try:
                res = _search_one(p, q, k)
            except Exception as e:
                print(f"[警告] 搜索引擎 {p} 调用失败，尝试下一个：{e}")
                dead_engines.add(p)
                _mark_engine_down(p)
                continue
            cleaned = filter_results(res)
            if not cleaned:
                dead_engines.add(p)  # 连续空结果：熔断，后续不再尝试
                _mark_engine_down(p)
            collected.extend(cleaned)
        return collected

    collected = []

    # 1) 权威来源定向检索：site: 限定政府/官方域名；企业/名单类查询再并入
    #    企业名录/协会与财经媒体域名，扩大企业名单召回（政策类查询保持纯官方，避免黄页污染）。
    #    注意：authority_domains 是按 priority 混合排序，政府源(90+)会挤掉企业源(60-72)，
    #    因此企业源必须单独取，保证真正进入 site: 查询。
    # 查询本身已经是 site: 定向查询时，不再叠加一层 site:，避免
    # "site:gov.cn site:miit.gov.cn ..." 这类嵌套查询造成无效请求和超时。
    if prefer_authoritative and authoritative_site_bias and not query.strip().lower().startswith("site:"):
        site_limit = max(1, int(settings.get("max_site_queries", 3)))
        domains = ss.authority_domains(
            categories=["government", "official_release"], limit=site_limit,
        )
        if any(k in query for k in _BOCHA_EXPAND_KW):
            ent_domains = ss.authority_domains(
                categories=["directory", "finance_media"], limit=min(3, site_limit),
            )
            for d in ent_domains:
                if d not in domains:
                    domains.append(d)
        def _site_search(d):
            try:
                return raw_search(f"site:{d} {query}", top_k)
            except Exception as e:  # noqa: BLE001
                print(f"[警告] 权威站点 {d} 定向检索失败：{e}")
                return []

        # 多个 site: 定向查询并发执行，避免 N 个域名串行等待
        if domains:
            with ThreadPoolExecutor(max_workers=min(4, len(domains))) as ex:
                for site_res in ex.map(_site_search, domains):
                    collected.extend(site_res)

    # 2) 常规检索补充（保证召回率）
    regular = raw_search(query, top_k)
    collected.extend(regular)

    collected = _dedupe(collected)
    if not collected:
        return []

    # 3) 权威标注 + 综合排序：相关性为主，权威为辅，首页降权
    enriched = ss.rank_results(collected)  # 标注 authoritative / authority_label / priority
    for r in enriched:
        rel = _relevance_score(query, r)
        homepage_penalty = 0.30 if _is_homepage_like(r) else 0.0
        auth_bonus = 0.25 if r.get("authoritative") else 0.0
        # 综合分：相关性(最高 0.6) + 权威(0.25) - 首页惩罚(0.30)
        r["_score"] = round(0.60 * rel + auth_bonus - homepage_penalty, 4)
    # 稳定排序：先按综合分降序；同分时权威来源优先
    enriched.sort(key=lambda x: (x["_score"], 1 if x.get("authoritative") else 0), reverse=True)
    for r in enriched:
        r.pop("_score", None)

    # 4) 严格模式下剔除首页/栏目页（普通模式保留但已排到后面）
    if strict:
        enriched = [r for r in enriched if not _is_homepage_like(r)]

    # 5) 放宽硬上限：返回至多 max(top_k, 30) 条，保证下游有足够素材（博查单次可取满 50）
    result = enriched[: max(top_k, 30)]
    _cache_put(cache_key, result)
    return result


def _extract_ddg_url(href: str) -> str:
    """从 DuckDuckGo 跳转链接解析真实 URL（lite 直接给真实地址，html 端点用 uddg= 编码）。"""
    if not href:
        return ""
    m = re.search(r"uddg=([^&]+)", href)
    if m:
        return urllib.parse.unquote(m.group(1))
    if href.startswith("http"):
        return href
    return ""


def _duckduckgo_structured(query: str, top_k: int = 5) -> list:
    """DuckDuckGo 免密钥搜索：lite 端点优先（更易抓取），html 端点兜底。返回结构化结果。"""
    results = []
    html = None
    for endpoint in ("https://lite.duckduckgo.com/lite/", "https://html.duckduckgo.com/html/"):
        try:
            resp = httpx.post(
                endpoint, data={"q": query}, headers=UA, timeout=DDG_TIMEOUT, follow_redirects=True
            )
            if resp.status_code == 200 and len(resp.content) > 500:
                html = resp.content
                break
        except Exception:
            continue
    if not html:
        return []

    soup = _soup(html)
    # 1) lite 端点：每个结果在 tr.result-row，标题在 td.result-link a，摘要在 td.result-snippet
    rows = soup.select("tr.result-row")
    if rows:
        for row in rows[:top_k]:
            a = row.select_one("td.result-link a") or row.select_one("a")
            sn = row.select_one("td.result-snippet")
            if not a:
                continue
            link = _extract_ddg_url(a.get("href", ""))
            if not link:
                continue
            results.append(
                {"title": a.get_text(strip=True), "url": link, "snippet": sn.get_text(strip=True) if sn else ""}
            )
        return results
    # 2) html 端点兜底
    for row in soup.select(".result__body")[:top_k]:
        a = row.select_one("a.result__a")
        sn = row.select_one(".result__snippet")
        if not a:
            continue
        link = _extract_ddg_url(a.get("href", ""))
        if not link:
            continue
        results.append(
            {"title": a.get_text(strip=True), "url": link, "snippet": sn.get_text(strip=True) if sn else ""}
        )
    return results


def _serpapi_structured(query: str, top_k: int, api_key: str) -> list:
    try:
        r = httpx.get(
            "https://serpapi.com/search.json",
            params={"q": query, "api_key": api_key, "num": top_k},
            timeout=20,
        )
        if r.status_code != 200:
            err = r.json() if r.content else {}
            msg = err.get("error") or r.text
            raise RuntimeError(f"SerpAPI 搜索 HTTP {r.status_code}: {msg}")
        data = r.json()
        return [
            {"title": d.get("title", ""), "url": d.get("link", ""), "snippet": d.get("snippet", "")}
            for d in data.get("organic_results", [])
        ]
    except Exception as e:
        raise RuntimeError(f"SerpAPI 搜索调用失败: {e}")


def _is_public_ip(ip_text: str) -> bool:
    """IP 是否属于可公开访问的地址（拒绝内网/环回/链路本地/保留/组播等）。"""
    try:
        ip = ipaddress.ip_address(str(ip_text).split("%", 1)[0])
    except ValueError:
        return False
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:  # ::ffff:127.0.0.1 这类 IPv4 映射地址
        return _is_public_ip(str(mapped))
    return not (
        ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast
        or ip.is_reserved or ip.is_unspecified
    )


def _assert_public_url(url: str) -> None:
    """只允许访问公网 http/https 地址，否则抛 ValueError。

    防 SSRF：模型可能被网页内容提示注入，诱导 web_fetch 去访问本机服务
    （127.0.0.1）、内网网段（10/172.16/192.168）或云元数据（169.254.169.254）。
    对域名会解析全部 A/AAAA 记录并逐一校验，任一地址为内网即拒绝。
    """
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError("仅支持 http/https 链接")
    host = parsed.hostname
    if not host:
        raise ValueError("链接缺少主机名")
    try:
        ipaddress.ip_address(host)
        candidates = [host]
    except ValueError:
        try:
            infos = socket.getaddrinfo(
                host, parsed.port or (443 if parsed.scheme == "https" else 80),
                proto=socket.IPPROTO_TCP,
            )
        except Exception as e:  # noqa: BLE001
            raise ValueError(f"无法解析域名：{host}") from e
        candidates = sorted({info[4][0] for info in infos})
    if not candidates:
        raise ValueError(f"无法解析域名：{host}")
    if not all(_is_public_ip(ip) for ip in candidates):
        raise ValueError("禁止访问内网/本机/保留地址")


_MAX_REDIRECTS = 5


def web_fetch(url: str, max_chars: int = 5000) -> str:
    """抓取网页正文：仅去除脚本/样式等无文本标签，尝试常见正文容器（含政府站常用的
    TRS_Editor / content / article 等），取最长块；若仍过短则回退到整页正文。
    解决"政府站 JS 框架页只抓到导航文字、无正文"的问题。
    安全：仅允许公网 http/https；手动跟随重定向并对每一跳重新校验，防止 302 跳内网。
    """
    max_bytes = max(512 * 1024, int(os.getenv("WEB_FETCH_MAX_BYTES", str(5 * 1024 * 1024))))
    try:
        if url.lower().endswith('.pdf'):
            return "⚠️ 该链接是 PDF 文件，请尝试寻找网页版正文。"
        url = _resolve_redirect(url)
        content = b""
        final_url = url
        with httpx.Client(headers=UA, timeout=20, follow_redirects=False) as client:
            for _ in range(_MAX_REDIRECTS + 1):
                _assert_public_url(final_url)
                with client.stream("GET", final_url) as resp:
                    if resp.status_code in (301, 302, 303, 307, 308):
                        location = resp.headers.get("location")
                        if not location:
                            return "抓取失败: 重定向缺少 Location"
                        final_url = str(httpx.URL(final_url).join(location))
                        continue
                    resp.raise_for_status()
                    ctype = (resp.headers.get("content-type") or "").lower()
                    if ctype and not any(k in ctype for k in ("text/", "html", "xml", "json")):
                        return f"⚠️ 该链接不是网页正文（Content-Type: {ctype}）"
                    chunks, total = [], 0
                    for chunk in resp.iter_bytes():
                        if not chunk:
                            continue
                        total += len(chunk)
                        if total > max_bytes:
                            break
                        chunks.append(chunk)
                    content = b"".join(chunks)
                    break
            else:
                return "抓取失败: 重定向次数过多"
        if not content:
            return "抓取失败: 无响应或响应为空"
        soup = _soup(content)
        # 1) 仅去除无正文意义的标签（保留 header/nav/footer，避免误删正文所在容器）
        for t in soup(["script", "style", "noscript", "iframe"]):
            t.decompose()
        # 2) 常见正文容器选择器（政府/新闻站 CMS 常用 TRS_Editor、content、article 等）
        candidates = []
        for sel in (
            "article", "main", '[class*="TRS_Editor"]', '[class*="content"]',
            '[id*="content"]', '[class*="article"]', '[class*="main-content"]',
            "div.pages_content", "div.content",
        ):
            node = soup.select_one(sel)
            if node:
                candidates.append(node.get_text("\n"))
        # 3) 取最长文本块；过短（如只剩导航）则回退整页正文
        best = max(candidates, key=len) if candidates else ""
        if len(best.strip()) < 200:
            best = soup.body.get_text("\n") if soup.body else soup.get_text("\n")
        text = re.sub(r"[ \t]+\n", "\n", best)
        text = re.sub(r"\n{3,}", "\n\n", text).strip()
        return text[:max_chars] if text else "页面无可提取文本。"
    except Exception as e:
        return f"抓取失败: {e}"


def search_and_read(query: str, top_k: int = 5, fetch_n: int = 10, max_chars: int = 3000,
                    provider: str = None, api_key: str = None,
                    prefer_authoritative: bool = None, max_sources: int = 30,
                    bocha_key: str = None):
    """【深度检索核心】搜索、整合来源摘要并抓取前 fetch_n 个结果正文，返回 (文本, 来源列表)。

    关键设计：摘要条目数(max_sources)与正文抓取数(fetch_n)解耦——
      - 所有结果的"标题+URL+级别+摘要"都进入资料（最多 max_sources 条），让模型看到足够多的来源；
      - 仅抓取前 fetch_n 个结果正文（省时，正文才是深读的关键）。
    旧版把二者绑死为 fetch_n=3，是"只搜到 3 条"的直接根因。
    结果已按"相关性 + 权威 + 非首页"综合排序，无关门户页排在末尾。
    """
    results = web_search_structured(
        query, top_k, provider, api_key,
        prefer_authoritative=prefer_authoritative, bocha_key=bocha_key,
    )
    if not results:
        return "未找到相关结果。", []

    lines = []
    sources = []
    seen = set()
    # 所有结果的"标题+URL+级别+摘要"都进入资料（最多 max_sources 条，防止资料爆炸），
    # 正文单独抓取前 fetch_n 个；二者解耦是提升"有效结果数"的关键。
    for r in results:
        if len(sources) >= max_sources:
            break
        url = r.get("url")
        if not url or url in seen:
            continue
        seen.add(url)
        label = r.get("authority_label") or "普通来源"
        tag = f"【{label}】" if r.get("authoritative") else ""
        source_item = {
            "title": r.get("title", ""),
            "url": url,
            "authoritative": bool(r.get("authoritative")),
            "authority_label": label,
            "authority_name": r.get("authority_name", ""),
        }
        lines.append(
            f"来源：{tag}{r.get('title', '')}\nURL: {url}\n"
            f"来源级别：{label}\n摘要：{r.get('snippet', '')}"
        )
        sources.append(source_item)

    fetch_targets = sources[: max(fetch_n, 0)]

    def _read_one(s):
        body = web_fetch(s["url"], max_chars=max_chars)
        if body and not body.startswith("抓取失败") and not body.startswith("页面无") and not body.startswith("⚠️"):
            label = s.get("authority_label") or "普通来源"
            return f"## 【{label}】{s['title']}\nURL: {s['url']}\n{body}"
        return None

    # 并发抓取正文：串行抓 12 页（每页最长 20s）会让首字等待数分钟；
    # 6 路并发通常把耗时压到原来的 1/4~1/6（ex.map 保留原顺序）。
    if fetch_targets:
        with ThreadPoolExecutor(max_workers=min(6, len(fetch_targets))) as ex:
            bodies = [b for b in ex.map(_read_one, fetch_targets) if b]
    else:
        bodies = []

    combined = "\n\n".join(lines + bodies)
    return combined, sources

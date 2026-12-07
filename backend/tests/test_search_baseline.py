# -*- coding: utf-8 -*-
"""检索逻辑回归对比：同一提示词、同一组确定性模拟结果下，对比修复前/后指标。

内嵌"旧版检索核心"的纯函数复刻（首个引擎命中即返回 + 权威纯 priority 排序 +
top_k 硬顶 8 + fetch_n=3），与当前实现的"新版"在**同一进程、同一判据**下打分，
确保对比公平、可复现，不受真实网络波动影响。

用法：python tests/test_search_baseline.py
"""
import json
import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.tools import web

QUERY = "江西 光电产业 政策 规划"
CORE = ["光电", "政策", "产业", "规划", "光伏", "led"]

# A：10 条高相关政策正文
A = [
    {"title": f"江西省光电产业政策文件 {i+1}——发展规划与扶持措施", "url": f"https://www.gov.cn/zhengce/content_{i+1}.htm",
     "snippet": f"关于推进光电产业发展的若干政策，涉及光伏、LED、新型显示，支持龙头企业与产业园建设（{i+1}）"}
    for i in range(10)
]
# B：5 条权威但低质门户首页（site: 宽域查询典型返回）
B = [
    {"title": "江西省人民政府门户网站", "url": "https://www.jiangxi.gov.cn/", "snippet": "欢迎访问江西省人民政府网站，省情简介、政务公开、办事服务"},
    {"title": "江西简介 - 江西概况", "url": "https://www.jiangxi.gov.cn/jxgl/", "snippet": "江西概况，地理位置、历史沿革、人口与经济发展总览"},
    {"title": "中国政府网", "url": "https://www.gov.cn/", "snippet": "中国政府网，国务院办公厅主办，政策发布与政务服务总入口"},
    {"title": "江西政务服务网", "url": "https://www.jxzwfww.gov.cn/", "snippet": "江西政务服务网，网上办事大厅首页"},
    {"title": "工业和信息化部首页", "url": "https://www.miit.gov.cn/", "snippet": "工业和信息化部官方网站首页，新闻动态与政策文件入口"},
]
# C：7 条无关噪声
C = [
    {"title": f"某游戏攻略与装备推荐 {i}", "url": f"https://game.example.com/p/{i}", "snippet": "游戏副本通关攻略，与产业政策无关"}
    for i in range(6)
] + [{"title": "CSDN 博客：光电二极管原理", "url": "https://blog.csdn.net/a/b", "snippet": "光电二极管技术原理科普，非江西、非政策"}]


def fake_search_one(provider, query, top_k):
    if str(query).startswith("site:"):
        return [dict(x) for x in B[: max(1, min(top_k, 5))]]
    if provider == "bing":
        return [dict(x) for x in (B[:3] + A[0:2])[:top_k]]       # 首页霸占首位
    if provider == "baidu":
        return [dict(x) for x in (A[2:7] + C[0:2])[:top_k]]
    if provider == "sogou":
        return [dict(x) for x in (A[7:10] + C[2:4])[:top_k]]
    if provider == "so360":
        return [dict(x) for x in (B[3:5] + C[4:6])[:top_k]]
    return [dict(x) for x in A[:top_k]]


def fake_fetch(url, max_chars=5000):
    if str(url).rstrip("/") in ("https://www.jiangxi.gov.cn", "https://www.gov.cn", "https://www.miit.gov.cn"):
        return "首页导航：政务公开 办事服务 省情简介（无具体政策正文）"
    return "光电产业发展规划：支持光伏、LED、新型显示产业链，培育龙头企业与产业基地。"


# ---------- 统一判据（对前后逻辑一致） ----------
def is_relevant(item) -> bool:
    text = (str(item.get("title", "")) + " " + str(item.get("snippet", ""))).lower()
    return any(k in text for k in CORE)


def is_homepage(item) -> bool:
    """独立判据：标题含门户/首页/简介/概况等，或 URL 路径为站点根/极浅。"""
    title = str(item.get("title", ""))
    url = str(item.get("url", ""))
    from urllib.parse import urlparse
    path = urlparse(url).path.strip("/")
    if any(w in title for w in ("首页", "门户", "简介", "概况", "政务服务网")):
        return True
    return len(path) <= 6


def dedupe(results):
    seen, out = set(), []
    for r in results:
        u = r.get("url", "")
        if u and u not in seen:
            seen.add(u)
            out.append(r)
    return out


def authoritative(url):
    from urllib.parse import urlparse
    host = (urlparse(url).hostname or "").lower()
    return host == "gov.cn" or host.endswith(".gov.cn") or host.endswith(".miit.gov.cn")


# ---------- 旧版核心逻辑复刻 ----------
def old_search(query, top_k=8, fetch_n=3):
    # 1) 首个引擎命中即返回（bing，含首页）
    raw = fake_search_one("bing", query, top_k)
    # 2) 权威纯 priority 排序：权威(尤其 gov.cn 首页)置顶，无相关性概念
    raw = sorted(raw, key=lambda r: (1 if authoritative(r["url"]) else 0), reverse=True)
    collected = dedupe(raw)[: max(top_k, 8)]
    top = collected[:fetch_n]  # search_and_read 只把 fetch_n 条写进资料
    n_lines = len(top)
    return {
        "single_count": len(collected),
        "single_relevant": sum(is_relevant(r) for r in collected),
        "single_top3_relevant": sum(is_relevant(r) for r in collected[:3]),
        "single_top3_homepage": sum(is_homepage(r) for r in collected[:3]),
        "dossier_sources": n_lines,
        "dossier_relevant": sum(is_relevant(r) for r in top),
    }


# ---------- 新版：调用真实实现 ----------
def new_search(query, top_k=8, fetch_n=3):
    web.ss.load_sources_if_needed()
    with mock.patch.object(web, "_search_one", side_effect=fake_search_one), \
         mock.patch.object(web, "web_fetch", side_effect=fake_fetch):
        single = web.web_search_structured(query, top_k=top_k, prefer_authoritative=True)
        text, sources = web.search_and_read(query, top_k=top_k, fetch_n=fetch_n, max_chars=2000)
    n_lines = sum(1 for ln in text.splitlines() if ln.startswith("来源："))
    return {
        "single_count": len(single),
        "single_relevant": sum(is_relevant(r) for r in single),
        "single_top3_relevant": sum(is_relevant(r) for r in single[:3]),
        "single_top3_homepage": sum(is_homepage(r) for r in single[:3]),
        "dossier_sources": len(sources),
        "dossier_relevant": sum(is_relevant(s) for s in sources),
        "dossier_lines": n_lines,
    }


def main():
    before = old_search(QUERY)
    after = new_search(QUERY)
    keys = ["single_count", "single_relevant", "single_top3_relevant", "single_top3_homepage",
            "dossier_sources", "dossier_relevant"]
    print(f"查询：{QUERY}\n")
    print(f"{'指标':<24}{'修复前':>10}{'修复后':>10}")
    print("-" * 46)
    for k in keys:
        b = before.get(k, "-")
        a = after.get(k, "-")
        print(f"{k:<24}{str(b):>10}{str(a):>10}")
    out = {"query": QUERY, "before": before, "after": after}
    p = Path(__file__).resolve().parent / "_search_compare.json"
    p.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n明细已写入", p)


if __name__ == "__main__":
    main()

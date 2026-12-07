"""
【所属模块】知识库服务 · 企业名录与政策关联（Company KB Service）
【文件作用】加载结构化企业知识库(companies_kb.json)，提供按公司名称的检索：
            精确匹配 / 别名匹配 / 模糊包含匹配，返回企业基本信息 + 政策关联列表，
            并可格式化为供模型直接使用的资料文本。
【核心功能】
  - load_kb()：懒加载并缓存知识库（单例，避免每次请求重复读取 ~6MB 文件）。
  - lookup_company(name)：按名称检索，返回 {status, query, matches:[...]}。
  - format_for_model(result)：把检索结果格式化为结构化资料文本，供对话/报告模式注入。
  - search_names(keyword)：名称联想（输入部分关键字返回候选公司名），便于前端交互。
【设计原则·严格不编造】
  - 所有返回内容均来自知识库（即源文档的抽取结果），不做任何补充生成。
  - 文档未提供/需确认的字段按知识库标注原样返回。
  - 检索未命中时明确返回"文档未提供"，绝不猜测相似公司当成结果。
【依赖关系】
  - 依赖：data/knowledge/companies_kb.json（由 scripts/build_company_kb.py 生成）
  - 被依赖：routers/company.py；可在 agent.py 中作为本地知识源注入
"""
import json
import os
import re
import threading
from typing import Dict, List, Optional

_BASE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
KB_PATH = os.path.join(_BASE, "data", "knowledge", "companies_kb.json")

_lock = threading.Lock()
_kb_cache: Optional[dict] = None
_name_index: Dict[str, int] = {}   # 规范化名称/别名 -> 企业下标
_mtime = 0


def _norm(s: str) -> str:
    """规范化名称：去空白、统一括号、去常见公司后缀噪声，便于匹配。"""
    if not s:
        return ""
    s = str(s).strip().lower()
    s = s.replace("（", "(").replace("）", ")")
    s = re.sub(r"\s+", "", s)
    return s


def _build_index(kb: dict):
    _name_index.clear()
    for i, c in enumerate(kb.get("企业", [])):
        for key in c.get("检索别名", []):
            nk = _norm(key)
            if nk and nk != "文档未提供" and nk not in _name_index:
                _name_index[nk] = i


def load_kb(force: bool = False) -> dict:
    """懒加载知识库；文件变更(mtime)后自动重载。"""
    global _kb_cache, _mtime
    try:
        cur_mtime = os.path.getmtime(KB_PATH)
    except OSError:
        cur_mtime = 0
    with _lock:
        if _kb_cache is None or force or cur_mtime != _mtime:
            if not os.path.exists(KB_PATH):
                # 知识库文件缺失：降级为空库，保证其余功能（对话/联网检索）可用
                _kb_cache = {"企业": [], "元信息": {"status": "missing", "path": KB_PATH}}
                _build_index(_kb_cache)
                _mtime = cur_mtime
                return _kb_cache
            with open(KB_PATH, encoding="utf-8") as f:
                _kb_cache = json.load(f)
            _build_index(_kb_cache)
            _mtime = cur_mtime
    return _kb_cache


def _company_view(c: dict) -> dict:
    """返回给调用方的企业视图（保持知识库字段，去掉内部下标）。"""
    basic = dict(c.get("基本信息", {}) or {})
    return {
        "名称": c.get("名称"),
        "基本信息": basic,
        "企业简介": c.get("企业简介"),
        "产业链定位": c.get("产业链定位"),
        "是否属于光电产业": c.get("是否属于光电产业"),
        "政策关联": c.get("政策关联", []),
        "政策说明": c.get("政策说明", ""),
        "文档来源位置": c.get("文档来源位置"),
    }


def lookup_company(name: str, limit: int = 10) -> dict:
    """按公司名称检索。

    返回结构：
      {status: exact|alias|fuzzy|not_found|ambiguous,
       query, matches:[企业视图...], hint}
    """
    kb = load_kb()
    companies = kb.get("企业", [])
    q = _norm(name)
    result = {"status": "not_found", "query": name, "matches": [], "hint": ""}

    if not q:
        result["hint"] = "文档未提供（未提供公司名称）"
        return result

    # 1) 精确匹配：全称
    idx = _name_index.get(q)
    if idx is not None:
        result["status"] = "exact"
        result["matches"] = [_company_view(companies[idx])]
        return result

    # 2) 精确匹配：去公司后缀后的核心名（如输入"邦力达科技"）
    core_aliases = [_norm(a) for a in re.sub(r"(股份有限公司|有限责任公司|有限公司|\(个体工商户\))", "", name).split()]
    for ca in core_aliases:
        if ca and ca in _name_index:
            result["status"] = "alias"
            result["matches"] = [_company_view(companies[_name_index[ca]])]
            return result

    # 3) 模糊包含匹配：查询词包含于别名，或别名包含查询词
    fuzzy = []
    for nk, i in _name_index.items():
        if q in nk or nk in q:
            fuzzy.append(i)
    # 去重保序
    seen, uniq = set(), []
    for i in fuzzy:
        if i not in seen:
            seen.add(i)
            uniq.append(i)
    uniq.sort(key=lambda i: (len(_norm(companies[i].get("名称", ""))), i))
    if uniq:
        result["status"] = "fuzzy" if len(uniq) == 1 else "ambiguous"
        result["matches"] = [_company_view(companies[i]) for i in uniq[:limit]]
        if result["status"] == "ambiguous":
            result["hint"] = f"模糊匹配到 {len(uniq)} 家企业，已返回前 {min(limit, len(uniq))} 家；请使用更完整名称。"
        return result

    result["hint"] = "文档未提供（知识库中未检索到该公司，不做推测）"
    return result


def search_names(keyword: str, limit: int = 20) -> List[str]:
    """名称联想：输入部分关键字，返回候选公司全称列表。"""
    kb = load_kb()
    companies = kb.get("企业", [])
    q = _norm(keyword)
    if not q:
        return []
    out, seen = [], set()
    for c in companies:
        nm = c.get("名称", "")
        if q in _norm(nm) or any(q in _norm(a) for a in c.get("检索别名", [])):
            if nm not in seen:
                seen.add(nm)
                out.append(nm)
        if len(out) >= limit:
            break
    return out


def format_for_model(result: dict) -> str:
    """把检索结果格式化为结构化资料文本，供对话/报告模式注入模型。

    输出完全来自知识库字段，不新增任何解释性推断。
    """
    if result.get("status") == "not_found":
        return ("【企业知识库检索结果】\n"
                f"查询：{result.get('query')}\n"
                "结论：文档未提供（源文档企业名录中未检索到该公司，未做任何推测）。")

    matches = result.get("matches", [])
    if not matches:
        return "【企业知识库检索结果】文档未提供（无匹配企业）。"

    parts = ["【企业知识库检索结果】（来源：江西光电产业企业名录4.xlsx）"]
    if result.get("status") == "ambiguous":
        parts.append(result.get("hint", ""))
    for mi, c in enumerate(matches, 1):
        if len(matches) > 1:
            parts.append(f"\n—— 匹配 {mi} ——")
        parts.append(f"企业名称：{c.get('名称')}")
        parts.append(f"文档来源位置：{c.get('文档来源位置')}")
        parts.append(f"产业链定位：{c.get('产业链定位')}；是否属于光电产业：{c.get('是否属于光电产业')}")

        basic = c.get("基本信息", {})
        # 基本信息：逐字段列出（跳过"文档未提供"的可选展示，但保留关键字段）
        key_fields = ["登记状态", "法定代表人", "注册资本", "成立日期", "统一社会信用代码",
                      "注册地址", "所属省份", "所属城市", "所属区县", "企业(机构)类型",
                      "企业规模", "参保人数", "年营业收入", "专利数量", "高新技术企业",
                      "专精特新", "科技型中小企业", "经营范围", "国标行业门类", "国标行业大类",
                      "国标行业中类", "企查查行业小类", "官网网址", "邮箱"]
        parts.append("基本信息：")
        for k in key_fields:
            if k in basic:
                parts.append(f"  - {k}：{basic[k]}")

        parts.append(f"企业简介（原文）：{c.get('企业简介')}")

        links = c.get("政策关联", [])
        parts.append("政策/资质关联列表：")
        if links:
            for pi, p in enumerate(links, 1):
                parts.append(f"  {pi}. 政策名称：{p.get('政策名称')}")
                parts.append(f"     信息类型：{p.get('信息类型')}")
                parts.append(f"     关联依据：{p.get('关联依据')}")
                parts.append(f"     适用范围或条件：{p.get('适用范围或条件')}")
                parts.append(f"     关键内容摘要：{p.get('关键内容摘要')}")
                parts.append(f"     文档来源位置：{p.get('文档来源位置')}")
                parts.append(f"     可信度标注：{p.get('可信度标注')}")
        else:
            parts.append(f"  {c.get('政策说明') or '文档未提供'}")

    parts.append("\n说明：以上均为源文档记载内容；标注'需确认'的条目来自企业简介(由AI生成)，非政策原文；'文档未提供'表示源文档无对应信息。")
    return "\n".join(parts)


def format_full_for_model(result: dict) -> str:
    """把检索结果格式化为「完整字段」资料文本，供深度研究模式第一段逐项列举。

    与 format_for_model 的区别：基本信息列出知识库中记录的**全部字段**（含值为
    "文档未提供"的字段），不对字段做精简，确保「文档里关于该公司的所有内容」都被列举。
    内容仍严格来自知识库，不新增任何解释性推断。
    """
    if result.get("status") == "not_found" or not result.get("matches"):
        return format_for_model(result)  # 未命中沿用统一提示，避免重复文案

    matches = result.get("matches", [])
    parts = ["【企业知识库·完整资料】（来源：江西光电产业企业名录4.xlsx）"]
    if result.get("status") == "ambiguous":
        parts.append(result.get("hint", ""))
    for mi, c in enumerate(matches, 1):
        if len(matches) > 1:
            parts.append(f"\n—— 匹配 {mi} ——")
        parts.append(f"企业名称：{c.get('名称')}")
        parts.append(f"文档来源位置：{c.get('文档来源位置')}")

        basic = c.get("基本信息", {}) or {}
        parts.append("基本信息（知识库记录的全部字段）：")
        for k, v in basic.items():
            parts.append(f"  - {k}：{v}")

        for k in ("产业链定位", "是否属于光电产业"):
            if k in c:
                parts.append(f"{k}：{c.get(k)}")

        parts.append(f"企业简介（原文）：{c.get('企业简介')}")

        links = c.get("政策关联", []) or []
        parts.append("政策/资质关联列表：")
        if links:
            for pi, p in enumerate(links, 1):
                parts.append(f"  {pi}. 政策名称：{p.get('政策名称')}")
                parts.append(f"     信息类型：{p.get('信息类型')}")
                parts.append(f"     关联依据：{p.get('关联依据')}")
                parts.append(f"     适用范围或条件：{p.get('适用范围或条件')}")
                parts.append(f"     关键内容摘要：{p.get('关键内容摘要')}")
                parts.append(f"     文档来源位置：{p.get('文档来源位置')}")
                parts.append(f"     可信度标注：{p.get('可信度标注')}")
        else:
            parts.append(f"  {c.get('政策说明') or '文档未提供'}")

    parts.append("\n说明：以上均为源文档记载内容；标注'需确认'的条目来自企业简介(由AI生成)，非政策原文；'文档未提供'表示源文档无对应信息。")
    return "\n".join(parts)


def kb_stats() -> dict:
    kb = load_kb()
    return dict(kb.get("元信息", {}))

"""
【所属模块】知识库服务 · 政策清单与企业-政策关联（Policy KB Service）
【文件作用】加载 policies_kb.json（源：江西光电产业_政策与企业清单.xlsx），提供：
            - 按企业查询其与相关政策的关系（直接点名 / 方向区域间接，严格区分）；
            - 按政策查询关联的企业与政策要素；
            - 输出政策清单摘要；
            - 格式化为供模型使用的资料文本。
【设计原则·严格不编造】
  - 所有内容来自知识库（表格原文抽取），不做任何补充生成。
  - 直接关联与间接关联严格分开，回答时不得把"方向/区域间接关联"表述成"政策点名该企业"。
  - 「未获取」等占位原样返回；失效/到期政策标记现行有效=false，回答现行政策时须提示。
  - 未命中明确说明，绝不猜测企业或政策的归属关系。
【依赖关系】
  - 依赖：data/knowledge/policies_kb.json（由 scripts/build_policy_kb.py 生成）
  - 被依赖：routers/chat.py、agent.py（企业/政策问答强制注入）
"""
import json
import os
import re
import threading
from typing import Optional

_BASE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
KB_PATH = os.path.join(_BASE, "data", "knowledge", "policies_kb.json")

_lock = threading.Lock()
_cache: Optional[dict] = None
_mtime = 0

MISSING = "未获取"


def _norm(s: str) -> str:
    if not s:
        return ""
    s = str(s).strip().lower()
    s = s.replace("（", "(").replace("）", ")")
    return re.sub(r"\s+", "", s)


def load_kb(force: bool = False) -> dict:
    """懒加载；文件变更(mtime)后自动重载。缺失降级为空库，不影响对话。"""
    global _cache, _mtime
    try:
        cur = os.path.getmtime(KB_PATH)
    except OSError:
        cur = 0
    with _lock:
        if _cache is None or force or cur != _mtime:
            if not os.path.exists(KB_PATH):
                _cache = {"政策": [], "企业": [], "直接关联": [], "间接关联": [],
                          "元信息": {"status": "missing", "path": KB_PATH}}
            else:
                with open(KB_PATH, encoding="utf-8") as f:
                    _cache = json.load(f)
            _mtime = cur
    return _cache


def _core_names(fullname: str):
    """从企业全称提取可嵌入自然语言的核心名（去括号后缀/公司后缀）。"""
    s = _norm(fullname)
    s = re.sub(r"\([^)]*\)", "", s)          # 去括号及其内容
    s = re.sub(r"(股份有限公司|有限责任公司|有限公司|集团公司|公司)$", "", s)
    return s


def extract_company_name(text: str, limit: int = 3) -> list:
    """从自然语言提问中提取企业名（最长核心名优先）。

    例如"晶能光电和哪些政策有关" → ["晶能光电（江西）有限公司"]。
    只返回表中真实存在的企业全称，不生成新名称；核心名需≥3字符以防误命中通用词。
    """
    kb = load_kb()
    q = _norm(text)
    if not q:
        return []
    cands = []
    for c in kb.get("企业", []):
        full = c.get("公司名称", "")
        core = _core_names(full)
        if core and len(core) >= 3 and (core in q or _norm(full) in q):
            cands.append((len(core), full))
    cands.sort(key=lambda t: -t[0])
    # 最长匹配去重：若短名是长名的子串则丢弃短名
    out = []
    for _, full in cands:
        if any(_norm(full) in _norm(o) or _norm(o) in _norm(full) for o in out):
            continue
        out.append(full)
        if len(out) >= limit:
            break
    return out


def _match_companies(kb: dict, name: str):
    """按企业匹配主题，返回 [(企业, 匹配方式)]。

    匹配方式三类：
      - exact    ：输入即完整企业名；
      - contains ：输入包含完整企业名，或完整企业名包含输入；
      - embedded ：企业核心名嵌入自然语言问句（如"晶能光电和哪些政策有关"）。
    """
    q = _norm(name)
    if not q:
        return []
    out = []
    for c in kb.get("企业", []):
        n = _norm(c.get("公司名称", ""))
        if not n:
            continue
        if n == q:
            out.append((c, "exact"))
        elif q in n or n in q:
            out.append((c, "contains"))
        else:
            core = _core_names(c.get("公司名称", ""))
            if core and len(core) >= 3 and core in q:
                out.append((c, "embedded"))
    # 精确/包含优先，其次按核心名长度（最长匹配优先）
    order = {"exact": 0, "contains": 1, "embedded": 2}
    out.sort(key=lambda t: (order[t[1]], -len(_core_names(t[0].get("公司名称", "")))))
    # 同一企业去重
    seen, uniq = set(), []
    for c, how in out:
        key = c.get("公司名称")
        if key in seen:
            continue
        seen.add(key)
        uniq.append((c, how))
    return uniq


def _match_policies(kb: dict, name: str):
    q = _norm(name)
    if not q:
        return []
    out = []
    for p in kb.get("政策", []):
        n = _norm(p.get("政策名称", ""))
        if n and (n == q or q in n or n in q):
            out.append(p)
    return out


def company_policy_view(kb: dict, company: dict) -> dict:
    """某企业的完整政策关系视图：基本信息 + 直接关联 + 间接关联。"""
    cname = company.get("公司名称")
    direct = [d for d in kb.get("直接关联", []) if d.get("企业名称") == cname]
    indirect = [i for i in kb.get("间接关联", []) if i.get("企业名称") == cname]
    return {
        "企业名称": cname,
        "所在设区市": company.get("所在设区市"),
        "主营业务/代表产品": company.get("主营业务/代表产品"),
        "上市情况": company.get("上市情况"),
        "企业性质": company.get("企业性质"),
        "母公司/集团归属": company.get("母公司/集团归属"),
        "产业大类": company.get("产业大类"),
        "备注": company.get("备注"),
        "信息来源": company.get("信息来源"),
        "企业置信度": company.get("置信度"),
        "企业表行号": company.get("源行号"),
        "直接关联政策": direct,
        "间接关联政策": indirect,
    }


def lookup_company_policies(name: str, limit: int = 3) -> dict:
    """按企业名查其与政策清单的关系。返回 {status, query, matches, hint}。"""
    kb = load_kb()
    hits = _match_companies(kb, name)
    if not hits:
        return {"status": "not_found", "query": name, "matches": [],
                "hint": "政策清单/企业表（表：细分产业-企业）中未检索到该公司，不做推测"}
    views = [company_policy_view(kb, c) for c, _ in hits[:limit]]
    status = "exact" if hits[0][1] in ("exact", "contains") else "fuzzy"
    hint = ""
    if status == "fuzzy":
        hint = f"按名称包含匹配到 {len(hits)} 家企业，返回前 {min(limit, len(hits))} 家；请核对具体法人。"
    return {"status": status, "query": name, "matches": views, "hint": hint}


def lookup_policy_companies(name: str) -> dict:
    """按政策名查政策要素与关联企业。"""
    kb = load_kb()
    hits = _match_policies(kb, name)
    if not hits:
        return {"status": "not_found", "query": name, "policies": []}
    out = []
    for p in hits:
        direct = [d["企业名称"] for d in kb.get("直接关联", []) if d.get("政策行号") == p.get("源行号")]
        indirect = [i["企业名称"] for i in kb.get("间接关联", []) if i.get("政策行号") == p.get("源行号")]
        out.append({**p, "直接点名企业": direct, "方向区域关联企业": indirect})
    return {"status": "exact" if any(_norm(name) == _norm(p["政策名称"]) for p in hits) else "fuzzy",
            "query": name, "policies": out}


def policy_list(level: str = None, current_only: bool = False) -> list:
    """政策清单（可按层级/现行有效过滤）。"""
    kb = load_kb()
    out = kb.get("政策", [])
    if level:
        out = [p for p in out if level in p.get("层级", "")]
    if current_only:
        out = [p for p in out if p.get("现行有效")]
    return out


def format_company_for_model(result: dict, include_indirect: bool = True) -> str:
    """把企业-政策关系检索结果格式化为模型资料文本，严格标注证据强度。"""
    if result.get("status") == "not_found" or not result.get("matches"):
        return ("【政策清单/企业表检索结果】\n"
                f"查询：{result.get('query')}\n"
                "结论：表内未检索到该公司（不做推测）。")

    policies_by_line = {p.get("源行号"): p for p in load_kb().get("政策", [])}
    parts = ["【政策清单 / 企业表检索结果】（来源：江西光电产业_政策与企业清单.xlsx）"]
    if result.get("hint"):
        parts.append(result["hint"])
    for mi, v in enumerate(result["matches"], 1):
        if len(result["matches"]) > 1:
            parts.append(f"\n—— 匹配 {mi} ——")
        parts.append(f"企业名称：{v['企业名称']}（企业表第{v['企业表行号']}行）")
        parts.append(f"所在设区市：{v['所在设区市']}；产业大类：{v['产业大类']}")
        parts.append(f"主营业务：{v['主营业务/代表产品']}")
        parts.append(f"上市情况：{v['上市情况']}；企业性质：{v['企业性质']}；集团归属：{v['母公司/集团归属']}")
        parts.append(f"信息来源：{v['信息来源']}；企业置信度：{v['企业置信度']}")
        if v.get("备注") and v["备注"] != MISSING:
            parts.append(f"备注（原文）：{v['备注']}")

        direct = v.get("直接关联政策", [])
        parts.append("一、与政策的【直接关联】（政策正文/落点或企业备注中明确点名，证据最强）：")
        if direct:
            for i, d in enumerate(direct, 1):
                parts.append(f"  {i}. 政策：{d['政策名称']}（{d['政策层级']}，{d['政策状态']}）")
                parts.append(f"     关联依据：{d['关联依据']}")
                pl = policies_by_line.get(d["政策行号"])
                parts.append(f"     政策摘要：{pl['光电相关核心摘要'] if pl else MISSING}")
                parts.append(f"     原文链接：{d['原文链接']}；政策置信度：{d['置信度']}")
        else:
            parts.append("  表内未见明确点名该企业的政策（不据此断言企业与政策无关）。")

        if include_indirect:
            indirect = v.get("间接关联政策", [])
            parts.append("二、与政策的【方向/区域层面间接关联】（非政策点名，仅作背景，严禁表述为政策直接点名该企业）：")
            if indirect:
                # 间接关联可能很多，只列前 8 条并提示总数
                show = indirect[:8]
                for i, d in enumerate(show, 1):
                    parts.append(f"  {i}. 政策：{d['政策名称']}（{d['政策层级']}，{d['政策状态']}）— {d['关联依据']}")
                if len(indirect) > len(show):
                    parts.append(f"  ……另有 {len(indirect) - len(show)} 条同类间接关联（完整见政策知识库）。")
            else:
                parts.append("  无。")

    parts.append("\n说明：以上均为表格原文抽取内容；『未获取』表示表格未提供；标注失效/到期的政策不应作为现行有效政策引用。"
                 "直接关联与间接关联证据强度不同，回答须如实区分，不得编造表格之外的政策归属或内容。")
    return "\n".join(parts)


def format_policy_list_for_model(policies: list) -> str:
    """政策清单摘要（供模型作为政策依据引用）。"""
    if not policies:
        return "【政策清单】未检索到符合条件的政策。"
    parts = [f"【政策清单】（共 {len(policies)} 条，来源：江西光电产业_政策与企业清单.xlsx）"]
    for i, p in enumerate(policies, 1):
        parts.append(f"{i}. [{p['层级']}] {p['政策名称']} — {p['发文机关']}；文号：{p['发文字号']}；"
                     f"发布时间：{p['发布时间']}；状态：{p['有效期/状态']}；类别：{p['政策类别']}")
        parts.append(f"   核心摘要：{p['光电相关核心摘要']}")
        parts.append(f"   涉及方向：{p['涉及细分方向']}；江西落点：{p['江西落点']}")
        parts.append(f"   原文：{p['原文链接']}；置信度：{p['置信度']}")
    return "\n".join(parts)


def kb_stats() -> dict:
    return dict(load_kb().get("元信息", {}))

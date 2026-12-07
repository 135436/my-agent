# -*- coding: utf-8 -*-
"""
【所属模块】服务层 · 企业-政策确定性匹配（Policy Match Service）
【文件作用】不依赖大模型的推断，按四条规则逐条判断：
  1) 属地合规：国家级/省级/市级政策分别匹配企业注册地；
  2) 行业对口：政策支持方向与企业经营范围/主营产品/产业链定位做标签交集；
  3) 条件达标：比较注册资本、营收、专利、高新技术企业等结构化门槛；
  4) 事实支撑：官方公示名单 > 政策正文点名 > 企业简介线索 > 无。
【设计原则】
  - 只使用本地知识库字段；缺失字段明确标注“无法判定/待核实”，绝不默认通过。
  - 结构化门槛存在时比较；文字条件/奖励条款/企业数据缺失时返回 unknown。
  - 官方名单只按法人全称匹配；政策正文中的集团/品牌简称单独标注层级。
  - 输出既供模型使用（Markdown），也供 API/前端使用（结构化 JSON）。
"""
import copy
import os
import re
import threading
from typing import Optional

from . import company_kb_service as cks
from . import policy_kb_service as pks

MISSING = "文档未提供"
STATUS_LABELS = {"pass": "通过", "fail": "不通过", "unknown": "无法判定"}

JIANGXI_CITIES = [
    "南昌", "景德镇", "萍乡", "九江", "新余", "鹰潭",
    "赣州", "吉安", "宜春", "抚州", "上饶",
]

# 政策方向 -> 企业侧关键词（用于把经营范围/简介映射到统一方向标签）
TAG_KEYWORDS = {
    "光伏": [
        "光伏", "太阳能", "单晶硅", "多晶硅", "硅片", "硅料", "电池片",
        "光伏组件", "逆变器", "光伏电池",
    ],
    "LED半导体照明": [
        "LED", "发光二极管", "半导体照明", "照明器件", "封装", "灯具", "光源", "照明",
    ],
    "新型显示触控": [
        "显示", "触控", "触摸屏", "面板", "液晶", "OLED", "LCD",
        "Mini LED", "Micro LED", "显示屏", "显示模组", "背光",
    ],
    "光学元件与镜头": [
        "光学", "镜头", "镜片", "棱镜", "滤光片", "光学元件", "光学仪器", "光学玻璃",
    ],
    "激光": ["激光", "激光器", "光纤激光"],
    "光纤光通信": ["光纤", "光缆", "光通信", "光模块", "光传输"],
    "光电子器件传感器": [
        "光电子器件", "光电器件", "传感器", "探测器", "红外", "光电芯片", "半导体器件",
    ],
}

# 产业链定位（企业名录里的粗分类）-> 政策方向
POSITION_TAGS = {
    "半导体照明": "LED半导体照明",
    "显示器件": "新型显示触控",
    "光学元件": "光学元件与镜头",
    "光电芯片": "光电子器件传感器",
    "光电材料": None,      # 上游材料需结合经营范围细分
    "光电专用设备": None,  # 设备需结合经营范围细分
    "光电应用产品": None,  # 应用产品需结合经营范围细分
    "全产业链": None,
}

_COMPANY_SUFFIX = re.compile(
    r"(股份有限公司|有限责任公司|有限公司|集团公司|集团有限公司|公司|厂|研究院|研究所)$"
)


def _norm(s: str) -> str:
    if s is None:
        return ""
    s = str(s).strip().lower()
    s = s.replace("（", "(").replace("）", ")")
    s = re.sub(r"\s+", "", s)
    s = re.sub(r"[，,。；;：:、\-—_/\\|]+", "", s)
    return s


def _core_name(name: str) -> str:
    # 先去括号内容，再做规范化；否则“晶能光电（江西）有限公司”会变成“晶能光电江西有限公司”
    s = re.sub(r"[（(][^）)]*[）)]", "", str(name or ""))
    s = _norm(s)
    return _COMPANY_SUFFIX.sub("", s)


def _norm_city(value: str) -> str:
    s = str(value or "").strip()
    s = re.sub(r"[（(].*?[）)]", "", s)  # 吉安（泰和） -> 吉安
    s = s.replace("市", "").strip()
    for city in JIANGXI_CITIES:
        if city in s:
            return city
    return s


def _cities_in_text(text: str) -> list:
    text = str(text or "")
    return [c for c in JIANGXI_CITIES if c in text]


def _clean_cell(value) -> str:
    s = "" if value is None else str(value)
    return s.replace("|", "／").replace("\n", " ").strip()


def _parse_wan(value) -> Optional[float]:
    """把“5631.25万元”“1.2亿元”转成万元。"""
    if value is None:
        return None
    s = str(value).replace(",", "").strip()
    m = re.search(r"([\d.]+)\s*(亿元|亿|万元|万)", s)
    if not m:
        return None
    try:
        num = float(m.group(1))
    except ValueError:
        return None
    if m.group(2).startswith("亿"):
        return num * 10000
    return num


def _parse_int(value) -> Optional[int]:
    if value is None:
        return None
    m = re.search(r"\d+", str(value).replace(",", ""))
    return int(m.group()) if m else None


def _extract_patent_count(text: str) -> Optional[int]:
    """从企业简介中提取专利数量；只作辅助，不当作官方资质证明。"""
    if not text:
        return None
    cat_counts = {}
    for m in re.finditer(
            r"(发明专利|实用新型专利|实用新型|外观设计专利|外观设计)[^。；;\n]{0,12}?(\d+)\s*项", text):
        cat_counts[m.group(1)] = max(cat_counts.get(m.group(1), 0), int(m.group(2)))
    if cat_counts:
        return sum(cat_counts.values())
    nums = [int(m.group(1)) for m in re.finditer(r"(\d+)\s*项\s*(?:发明|实用新型|外观设计)?\s*专利", text)]
    return max(nums) if nums else None


def _extract_high_tech(text: str) -> Optional[bool]:
    if not text:
        return None
    if "高新技术企业" in text:
        return True
    return None


def _canonical_direction(value: str) -> Optional[str]:
    s = str(value or "").strip()
    if not s:
        return None
    if "光伏" in s:
        return "光伏"
    if "LED" in s.upper() or "半导体照明" in s:
        return "LED半导体照明"
    if "显示" in s or "触控" in s:
        return "新型显示触控"
    if "光学" in s or "镜头" in s:
        return "光学元件与镜头"
    if "激光" in s:
        return "激光"
    if "光纤" in s or "光通信" in s:
        return "光纤光通信"
    if "光电子" in s or "传感器" in s:
        return "光电子器件传感器"
    return None


def _industry_tags(company: dict) -> set:
    """从产业链定位、主营产品、经营范围、简介中提取政策方向标签。"""
    tags = set()
    position = str(company.get("产业链定位") or "")
    for key, tag in POSITION_TAGS.items():
        if key in position and tag:
            tags.add(tag)

    text = " ".join(str(x or "") for x in (
        company.get("名称"),
        company.get("主营业务/代表产品"),
        company.get("经营范围"),
        company.get("企业简介"),
        company.get("产业大类"),
        company.get("备注"),
        company.get("产业链定位"),
    ))
    upper = text.upper()
    for tag, keywords in TAG_KEYWORDS.items():
        if any((kw.upper() in upper) for kw in keywords):
            tags.add(tag)
    return tags


_RECORDS_CACHE = {"key": None, "records": []}
_RECORDS_LOCK = threading.Lock()
_MATCH_CACHE: dict = {}
_MATCH_LOCK = threading.Lock()


def _kb_mtime_key():
    try:
        return (os.path.getmtime(cks.KB_PATH), os.path.getmtime(pks.KB_PATH))
    except OSError:
        return None


def _build_company_records() -> list:
    records = {}
    try:
        for c in cks.load_kb().get("企业", []):
            records[_norm(c.get("名称"))] = dict(c, _source="company_kb")
    except Exception:
        pass
    # 企业补充页的法人全称可能与企业名录全称不同（如“晶能光电（江西）有限公司” vs
    # “晶能光电股份有限公司”），按核心名建立二次索引，优先合并到已有企业档案。
    core_index = {}
    for key, c in records.items():
        core = _core_name(c.get("名称"))
        if core and core not in core_index:
            core_index[core] = key
    try:
        for c in pks.load_kb().get("企业", []):
            key = _norm(c.get("公司名称"))
            if not key:
                continue
            target = records.get(key)
            if target is None:
                core = _core_name(c.get("公司名称"))
                target = records.get(core_index.get(core))
            if target is not None:
                target["_policy_company"] = c
                target.setdefault("_policy_names", [])
                target["_policy_names"].append(c.get("公司名称"))
                continue
            records[key] = {
                "名称": c.get("公司名称"),
                "基本信息": {
                    "所属省份": "江西省",
                    "所属城市": c.get("所在设区市"),
                },
                "企业简介": "",
                "产业链定位": c.get("产业大类"),
                "是否属于光电产业": "是",
                "_policy_company": c,
                "_source": "policy_kb",
            }
    except Exception:
        pass
    return list(records.values())


def _all_company_records() -> list:
    """企业名录 2289 家 + 政策表 113 家（去重合并），按知识库 mtime 缓存。"""
    key = _kb_mtime_key()
    with _RECORDS_LOCK:
        if _RECORDS_CACHE["key"] == key and _RECORDS_CACHE["records"]:
            return _RECORDS_CACHE["records"]
        records = _build_company_records()
        _RECORDS_CACHE["key"] = key
        _RECORDS_CACHE["records"] = records
        return records


def _find_record_by_name(name: str) -> Optional[dict]:
    q = _norm(name)
    if not q:
        return None
    records = _all_company_records()
    for c in records:
        if _norm(c.get("名称")) == q:
            return c
    # 补充页法人名与企业名录全称不同，退回核心名匹配；优先带政策企业记录的档案
    qc = _core_name(name)
    candidates = [c for c in records if qc and _core_name(c.get("名称")) == qc]
    if candidates:
        with_policy = [c for c in candidates if c.get("_policy_company")]
        return (with_policy or candidates)[0]
    return None


def resolve_company_from_text(text: str) -> Optional[dict]:
    """从自然语言问句中找出企业名录里的企业（最长匹配优先）。

    只返回单个明确命中的企业；多个同长度候选时返回 None，避免误判。
    """
    q = _norm(text)
    if not q:
        return None
    # 太泛的行业词不作为企业名
    if q in ("江西光电产业", "光电产业", "光电产业政策", "江西光电"):
        return None

    best = []
    best_len = 0
    for c in _all_company_records():
        name = str(c.get("名称") or "")
        aliases = [name] + [str(a) for a in (c.get("检索别名") or [])]
        for alias in aliases:
            a = _norm(alias)
            if len(a) < 3:
                continue
            if a in q and len(a) > best_len:
                best = [c]
                best_len = len(a)
            elif a in q and len(a) == best_len:
                best.append(c)
            # 用户只输入简称/核心名时（如“邦力达”），反向检查查询是否是企业名的一部分
            elif len(q) >= 3 and q in a and len(q) > best_len:
                best = [c]
                best_len = len(q)
            elif len(q) >= 3 and q in a and len(q) == best_len:
                best.append(c)
        core = _core_name(name)
        if len(core) >= 4 and core in q:
            if len(core) > best_len:
                best = [c]
                best_len = len(core)
            elif len(core) == best_len:
                best.append(c)

    unique = {}
    for c in best:
        unique[_norm(c.get("名称"))] = c
    if len(unique) == 1:
        return next(iter(unique.values()))
    # 同一简称对应多个法人时，优先选择政策表里有的企业（它有直接/间接政策线索）
    policy_hits = [c for c in unique.values() if c.get("_policy_company")]
    if len(policy_hits) == 1:
        return policy_hits[0]
    return None


def resolve_company(name_or_text: str, limit: int = 1) -> dict:
    """解析企业。返回 {status, company}；status=exact/alias/extracted/not_found。"""
    q = (name_or_text or "").strip()
    if not q:
        return {"status": "not_found", "company": None}

    # 1) 政策表 113 家优先：它们有直接/间接政策线索，且覆盖常见龙头企业
    try:
        extracted = pks.extract_company_name(q, limit=1)
        if extracted:
            rec = _find_record_by_name(extracted[0])
            if rec:
                return {"status": "exact", "company": rec}
    except Exception:
        pass
    try:
        res = pks.lookup_company_policies(q, limit=limit)
        if res.get("status") == "exact" and res.get("matches"):
            name = res["matches"][0].get("企业名称")
            rec = _find_record_by_name(name)
            if rec:
                return {"status": "exact", "company": rec}
    except Exception:
        pass

    # 2) 企业名录精确/别名
    try:
        res = cks.lookup_company(q, limit=limit)
        if res.get("status") in ("exact", "alias") and res.get("matches"):
            name = res["matches"][0].get("名称")
            rec = _find_record_by_name(name)
            if rec:
                return {"status": res["status"], "company": rec}
    except Exception:
        pass

    # 3) 从自然语言中提取（2289 家全量）
    rec = resolve_company_from_text(q)
    if rec:
        return {"status": "extracted", "company": rec}
    return {"status": "not_found", "company": None}


def _profile(record: dict) -> dict:
    basic = record.get("基本信息") or {}
    pc = record.get("_policy_company") or {}
    supp = record.get("补充信息") or {}
    name = record.get("名称") or pc.get("公司名称") or ""
    province = basic.get("所属省份") or ("江西省" if pc else "")
    city_raw = basic.get("所属城市") or pc.get("所在设区市") or supp.get("所在设区市") or ""
    city = _norm_city(city_raw)
    county = basic.get("所属区县") or ""
    intro = record.get("企业简介") or ""
    main_products = pc.get("主营业务/代表产品") or supp.get("主营业务/代表产品") or intro[:400]
    text = " ".join(str(x or "") for x in (
        name, main_products, basic.get("经营范围"), intro,
        pc.get("备注"), pc.get("企业性质"), record.get("产业链定位"),
    ))

    revenue = pc.get("年营业收入_万元")
    if revenue is None:
        revenue = supp.get("年营业收入_万元")
    if revenue is None:
        revenue = _parse_wan(basic.get("年营业收入") or basic.get("营业收入"))
    patents = pc.get("专利数量_采用值")
    if patents is None:
        patents = supp.get("专利数量_采用值")
    if patents is None:
        patents = _extract_patent_count(text)
    high_tech = pc.get("高新技术企业_布尔")
    if high_tech is None:
        high_tech = supp.get("高新技术企业_布尔")
    if high_tech is None:
        high_tech = _extract_high_tech(text)
    specialized = pc.get("专精特新_布尔")
    if specialized is None:
        specialized = supp.get("专精特新_布尔")
    sme = pc.get("科技型中小企业_布尔")
    if sme is None:
        sme = supp.get("科技型中小企业_布尔")

    return {
        "名称": name,
        "所属省份": province,
        "所属城市": city,
        "所属区县": county,
        "注册地址": basic.get("注册地址") or "",
        "有效手机号": basic.get("有效手机号") or "",
        "更多电话": basic.get("更多电话") or "",
        "邮箱": basic.get("邮箱") or "",
        "官网网址": basic.get("官网网址") or "",
        "注册资本_万元": _parse_wan(basic.get("注册资本")),
        "年营收_万元": revenue,
        "参保人数": _parse_int(basic.get("参保人数")),
        "企业规模": basic.get("企业规模") or "",
        "企业类型": basic.get("企业(机构)类型") or pc.get("企业性质") or "",
        "上市情况": pc.get("上市情况") or supp.get("上市情况") or "",
        "产业链定位": record.get("产业链定位") or basic.get("产业链定位") or "",
        "是否属于光电产业": record.get("是否属于光电产业") or basic.get("是否属于光电产业") or "",
        "主营业务": main_products,
        "经营范围": basic.get("经营范围") or "",
        "国标行业": " / ".join(str(basic.get(k) or "") for k in (
            "国标行业大类", "国标行业中类", "国标行业小类"
        ) if basic.get(k)),
        "行业标签": sorted(_industry_tags({
            **record, **pc,
            "名称": name,
            "主营业务/代表产品": main_products,
            "经营范围": basic.get("经营范围"),
            "企业简介": intro,
        })),
        "专利数": patents,
        "高新技术企业": high_tech,
        "专精特新": specialized,
        "科技型中小企业": sme,
        "营收原文": pc.get("年营业收入") or supp.get("年营业收入") or "",
        "专利原文": pc.get("专利数量") or supp.get("专利数量") or "",
        "别名": list(dict.fromkeys(
            [record.get("名称")] + list(record.get("检索别名") or [])
            + list(record.get("_policy_names") or [])
        )),
        "数据来源": record.get("_source") or "",
        "企业简介": intro,
    }


def _policy_directions(policy: dict) -> set:
    out = set()
    for d in policy.get("方向列表") or []:
        c = _canonical_direction(d)
        if c:
            out.add(c)
    if not out:
        c = _canonical_direction(policy.get("涉及细分方向") or "")
        if c:
            out.add(c)
    return out


def _direct_index() -> dict:
    """(规范化企业名, 政策源行号) -> 直接关联记录。"""
    out = {}
    try:
        for d in pks.load_kb().get("直接关联", []):
            out[(_norm(d.get("企业名称")), d.get("政策行号"))] = d
    except Exception:
        pass
    return out


def _threshold_status(policy: dict, profile: dict) -> dict:
    """按政策结构化门槛比较。

    新政策表把“无/未要求”等明确写为空值。若所有门槛字段都为空，说明该政策
    没有申报门槛，第 3 条视为通过；若存在“其他条件”文字说明但未数值化，
    则返回 unknown，不能当作已满足。
    """
    rules = policy.get("申报门槛") or policy.get("门槛") or {}
    if not isinstance(rules, dict) or not rules:
        return {
            "status": "unknown",
            "reason": "政策表未结构化申报门槛（注册资本/营收/专利/高企等），需查政策原文",
            "checks": [],
        }
    checks = []
    failed = False
    unknown = False
    has_requirement = False
    gate_type = str(rules.get("门槛类型") or "")
    reward_mode = ("奖励" in gate_type) or ("条款" in gate_type)

    def add(label, required, actual):
        nonlocal failed, unknown, has_requirement
        if required in (None, "", "未获取") or reward_mode:
            return
        has_requirement = True
        if actual is None:
            unknown = True
            checks.append(f"{label}：企业数据缺失（政策要求 {required}）")
        elif actual < required:
            failed = True
            checks.append(f"{label}：不达标（企业 {actual} < 政策 {required}）")
        else:
            checks.append(f"{label}：达标（企业 {actual} ≥ 政策 {required}）")

    if reward_mode:
        checks.append(f"门槛类型：{gate_type}（奖励/条款起点，不作为企业准入不通过依据）")
    add("最低注册资本(万元)", rules.get("最低注册资本_万元"), profile.get("注册资本_万元"))
    add("最低年营收(万元)", rules.get("最低年营收_万元"), profile.get("年营收_万元"))
    add("最低专利数", rules.get("最低专利数"), profile.get("专利数"))

    req_ht = rules.get("要求高新技术企业")
    if req_ht is True:
        has_requirement = True
        if profile.get("高新技术企业") is None:
            unknown = True
            checks.append("高新技术企业：企业数据缺失")
        elif not profile.get("高新技术企业"):
            failed = True
            checks.append("高新技术企业：不达标")
        else:
            checks.append("高新技术企业：达标")
    elif req_ht is False:
        checks.append("高新技术企业：政策未要求")

    other = str(rules.get("其他条件") or "").strip()
    # 表里明确写“无（规划类文件/非申报政策）”的，不应被当成未知门槛
    if other and not (other.startswith("无") or other.startswith("不适用")):
        has_requirement = True
        unknown = True
        checks.append(f"其他条件：需人工核实（{other[:200]}）")
    elif other.startswith("无"):
        checks.append("其他条件：无（表内明确说明）")

    if not has_requirement:
        return {"status": "pass", "reason": "政策未设申报门槛（无/未要求）", "checks": checks}
    if failed:
        return {"status": "fail", "reason": "；".join(checks), "checks": checks}
    if unknown:
        return {"status": "unknown", "reason": "；".join(checks), "checks": checks}
    return {"status": "pass", "reason": "；".join(checks), "checks": checks}


def _jurisdiction_status(policy: dict, profile: dict) -> dict:
    level = str(policy.get("层级") or "")
    city = profile.get("所属城市") or ""
    province = profile.get("所属省份") or ""
    region_province = str(policy.get("适用区域省份") or "")
    region_cities = str(policy.get("适用区域城市列表") or "")

    if level == "国家级" or "全国" in region_province:
        return {
            "status": "pass",
            "reason": "国家级政策适用全国；江西落点/城市列表仅表示实施重点，不作为属地限制",
        }
    if level == "省级":
        if not province:
            return {"status": "unknown", "reason": "企业所属省份缺失"}
        # 只看企业注册地；政策适用省份是“江西”不代表外省企业也适用
        if "江西" in province:
            return {"status": "pass", "reason": "企业注册地在江西省，适用省级政策"}
        return {"status": "fail", "reason": f"企业注册地不在江西省（{province}）"}
    if level == "市级":
        cities = _cities_in_text(region_cities)
        if not cities:
            cities = _cities_in_text(" ".join(str(x or "") for x in (
                policy.get("政策名称"), policy.get("江西落点"), policy.get("发文机关")
            )))
        if not cities:
            return {"status": "unknown", "reason": "政策表未提供明确的市级适用城市"}
        if not city:
            return {"status": "unknown", "reason": "企业所属城市缺失"}
        if city in cities:
            return {"status": "pass", "reason": f"企业注册地 {city} 在政策适用城市 {cities} 内"}
        return {"status": "fail", "reason": f"企业注册地 {city} 不在政策适用城市 {cities} 内"}
    return {"status": "unknown", "reason": f"未知政策层级：{level or '空'}"}


def _exact_name_matches(candidate: str, name: str) -> bool:
    return bool(candidate) and _norm(candidate) == _norm(name)


def _name_match_level(candidate: str, name: str) -> Optional[str]:
    """返回 None（不匹配）/ 法人 / 集团或品牌。

    官方名单只接受全称精确匹配；政策正文允许简称，但必须标明“集团/品牌”层级，
    不能把集团点名直接当成某个子公司的法人强关联。
    """
    c = _norm(candidate)
    n = _norm(name)
    if not c or not n:
        return None
    if c == n:
        return "法人"
    # 注意：核心名相同不等于同一法人（“木林森”是集团/品牌，不是某个子公司全称）
    cc = _core_name(candidate)
    nn = _core_name(name)
    if len(c) >= 3 and (c in n or n in c):
        return "集团/品牌"
    if cc and nn and len(cc) >= 3 and (cc in nn or nn in cc):
        return "集团/品牌"
    return None


def _name_matches(candidate: str, name: str) -> bool:
    return _name_match_level(candidate, name) is not None


def _is_legal_name(name: str) -> bool:
    """是否像完整法人名称（用于把曾用名/全称别名认定为法人层面）。"""
    s = _norm(name)
    return any(k in s for k in ("股份有限公司", "有限责任公司", "有限公司", "集团公司"))


def _alias_legal_match(candidate: str, aliases: list) -> bool:
    c = _norm(candidate)
    if not c:
        return False
    for a in aliases or []:
        if _is_legal_name(a) and _norm(a) == c:
            return True
    return False


def _evidence(policy: dict, profile: dict, direct: dict) -> dict:
    name = profile.get("名称") or ""
    # 1) 官方公示名单（最高证据等级）
    official = policy.get("官方公示名单") or policy.get("受惠企业名单") or []
    if isinstance(official, list):
        for x in official:
            candidate = x if isinstance(x, str) else (x or {}).get("企业名称")
            # 官方名单只接受法人全称精确匹配，避免简称误伤子公司
            if _exact_name_matches(candidate, name):
                return {
                    "type": "official_list",
                    "label": "官方公示名单",
                    "reason": (f"企业全称出现在官方名单：{policy.get('官方公示名单_名称') or ''}"
                               f"（{policy.get('官方公示名单_日期') or '日期未提供'}）"),
                    "confidence": "高",
                    "关联主体层级": "法人",
                    "source_url": policy.get("官方公示名单_链接") or "",
                }
    # 2) 政策正文/落点点名（新表扩展字段）
    named = policy.get("政策正文点名企业") or []
    if isinstance(named, list):
        for x in named:
            candidate = x if isinstance(x, str) else (x or {}).get("企业名称")
            level = "法人" if _alias_legal_match(candidate, profile.get("别名") or []) else _name_match_level(candidate, name)
            if level:
                return {
                    "type": "policy_text",
                    "label": "政策正文/落点点名",
                    "reason": f"政策正文/落点明确出现「{candidate}」（{level}层面）",
                    "confidence": policy.get("置信度") or "中",
                    "关联主体层级": level,
                }
    # 3) 兼容旧直接关联索引
    key = (_norm(name), policy.get("源行号"))
    if key in direct:
        d = direct[key]
        return {
            "type": "policy_text",
            "label": "政策正文/落点点名",
            "reason": d.get("关联依据") or "",
            "confidence": d.get("置信度") or "中",
            "关联主体层级": "法人",
        }
    # 4) 企业简介中的政策/资质线索（AI 生成，弱证据）
    intro = profile.get("企业简介") or ""
    pname = str(policy.get("政策名称") or "")
    if pname and pname in intro:
        return {
            "type": "ai_intro",
            "label": "企业简介提及（AI生成，需确认）",
            "reason": f"企业简介出现「{pname}」",
            "confidence": "低",
        }
    return {"type": "none", "label": "无直接证据", "reason": "", "confidence": ""}


# 规划/方向类政策：可以说明“相关”，但不能说“企业符合申报条件”
_DIRECTION_CATEGORY_WORDS = (
    "规划", "纲要", "行动计划", "行动方案", "指导意见", "实施意见",
    "条例", "目录", "指南", "通知",
)


def _is_direction_policy(policy: dict) -> bool:
    category = str(policy.get("政策类别") or "")
    if "规范条件" in category:
        return False
    return any(w in category for w in _DIRECTION_CATEGORY_WORDS)


def _conclusion(policy: dict, profile: dict, jurisdiction: dict, industry: dict,
                threshold: dict, evidence: dict) -> str:
    if policy.get("现行有效") is False:
        return "已失效（不纳入现行政策）"
    if evidence.get("type") == "official_list":
        level = evidence.get("关联主体层级") or "法人"
        return f"强关联（官方公示名单·{level}）"
    if evidence.get("type") == "policy_text":
        level = evidence.get("关联主体层级") or "法人"
        if level == "法人":
            return f"强关联（政策正文点名·法人，置信度{evidence.get('confidence') or '中'}）"
        return f"强关联（政策正文点名·{level}层面，置信度{evidence.get('confidence') or '中'}）"
    if jurisdiction.get("status") == "fail":
        return "不适用（属地不符）"
    if industry.get("status") == "fail":
        return "不适用（行业不符）"
    # 规划/方向类：即使没有门槛，也只能说与方向相关，不能说符合申报条件
    if (_is_direction_policy(policy)
            and jurisdiction.get("status") == "pass"
            and industry.get("status") == "pass"):
        return f"方向相关（{policy.get('政策类别') or '规划/方向类'}，非申报条件）"
    if threshold.get("status") == "fail":
        return "不适用（门槛不达标）"
    if (jurisdiction.get("status") == "pass"
            and industry.get("status") == "pass"
            and threshold.get("status") == "pass"):
        return "符合（数据库可验证）"
    if jurisdiction.get("status") == "pass" and industry.get("status") == "pass":
        return "候选（待核实门槛/官方名单）"
    return "无法判定（关键数据缺失）"


def _company_view(profile: dict) -> dict:
    return {
        "名称": profile.get("名称"),
        "所属省份": profile.get("所属省份"),
        "所属城市": profile.get("所属城市"),
        "所属区县": profile.get("所属区县"),
        "注册地址": profile.get("注册地址"),
        "有效手机号": profile.get("有效手机号"),
        "更多电话": profile.get("更多电话"),
        "邮箱": profile.get("邮箱"),
        "官网网址": profile.get("官网网址"),
        "注册资本_万元": profile.get("注册资本_万元"),
        "年营收_万元": profile.get("年营收_万元"),
        "参保人数": profile.get("参保人数"),
        "企业规模": profile.get("企业规模"),
        "企业类型": profile.get("企业类型"),
        "产业链定位": profile.get("产业链定位"),
        "是否属于光电产业": profile.get("是否属于光电产业"),
        "主营业务": profile.get("主营业务"),
        "国标行业": profile.get("国标行业"),
        "行业标签": profile.get("行业标签"),
        "专利数": profile.get("专利数"),
        "高新技术企业": profile.get("高新技术企业"),
        "专精特新": profile.get("专精特新"),
        "科技型中小企业": profile.get("科技型中小企业"),
        "上市情况": profile.get("上市情况"),
    }


def match_company(name_or_text: str, limit: int = 10) -> dict:
    """企业与 51 条政策的逐条确定性匹配（按知识库 mtime 缓存）。"""
    cache_key = (_norm(name_or_text), _kb_mtime_key())
    with _MATCH_LOCK:
        cached = _MATCH_CACHE.get(cache_key)
        if cached is not None:
            return copy.deepcopy(cached)
    resolved = resolve_company(name_or_text, limit=limit)
    if not resolved.get("company"):
        return {
            "status": "not_found",
            "query": name_or_text,
            "company": None,
            "policies": [],
            "summary": {},
            "missing": [],
        }

    profile = _profile(resolved["company"])
    policies = pks.load_kb().get("政策", [])
    direct = _direct_index()
    results = []
    for p in policies:
        j = _jurisdiction_status(p, profile)
        dirs = _policy_directions(p)
        tags = set(profile.get("行业标签") or [])
        if not dirs:
            industry = {"status": "unknown", "reason": "政策未提供支持方向",
                        "policy_directions": [], "company_tags": sorted(tags)}
        elif not tags:
            industry = {"status": "unknown", "reason": "企业行业标签缺失",
                        "policy_directions": sorted(dirs), "company_tags": []}
        else:
            inter = dirs & tags
            industry = {
                "status": "pass" if inter else "fail",
                "reason": (f"方向交集：{sorted(inter)}" if inter
                           else f"无交集（政策 {sorted(dirs)}；企业 {sorted(tags)}）"),
                "policy_directions": sorted(dirs),
                "company_tags": sorted(tags),
            }
        threshold = _threshold_status(p, profile)
        evidence = _evidence(p, profile, direct)
        conclusion = _conclusion(p, profile, j, industry, threshold, evidence)
        results.append({
            "政策名称": p.get("政策名称"),
            "层级": p.get("层级"),
            "政策状态": p.get("有效期/状态"),
            "现行有效": p.get("现行有效"),
            "政策类别": p.get("政策类别"),
            "涉及细分方向": p.get("涉及细分方向"),
            "支持方向标准标签": p.get("支持方向标准标签列表") or [],
            "适用区域": {
                "省份": p.get("适用区域省份") or "",
                "城市列表": p.get("适用区域城市列表") or "",
            },
            "光电相关核心摘要": p.get("光电相关核心摘要"),
            "江西落点": p.get("江西落点"),
            "原文链接": p.get("原文链接"),
            "置信度": p.get("置信度"),
            "证据类型": p.get("证据类型") or "",
            "官方公示名单_名称": p.get("官方公示名单_名称") or "",
            "官方公示名单_日期": p.get("官方公示名单_日期") or "",
            "官方公示名单_链接": p.get("官方公示名单_链接") or "",
            "属地": j,
            "行业": industry,
            "门槛": threshold,
            "证据": evidence,
            "结论": conclusion,
        })

    priority = {
        "强关联": 0,
        "符合（数据库可验证）": 1,
        "方向相关": 2,
        "候选": 3,
        "无法判定": 4,
        "不适用": 5,
        "已失效": 6,
    }

    def rank(x):
        c = x["结论"]
        for k, v in priority.items():
            if c.startswith(k):
                return v
        return 9

    results.sort(key=lambda x: (rank(x), x.get("政策名称") or ""))
    summary = {
        "total": len(results),
        "strong": sum(1 for x in results if x["结论"].startswith("强关联")),
        "eligible": sum(1 for x in results if x["结论"].startswith("符合")),
        "direction_related": sum(1 for x in results if x["结论"].startswith("方向相关")),
        "candidate": sum(1 for x in results if x["结论"].startswith("候选")),
        "not_applicable": sum(1 for x in results if x["结论"].startswith("不适用")),
        "unknown": sum(1 for x in results if x["结论"].startswith("无法判定")),
        "expired": sum(1 for x in results if x["结论"].startswith("已失效")),
    }
    missing = []
    if profile.get("年营收_万元") is None:
        missing.append("企业年营业收入（政策门槛无法核对）")
    if profile.get("专利数") is None:
        missing.append("企业专利数量（仅部分企业简介提及）")
    if profile.get("高新技术企业") is None:
        missing.append("企业高新技术企业资质（未结构化/未查到）")
    if profile.get("专精特新") is None:
        missing.append("企业专精特新资质（未查到）")
    if profile.get("科技型中小企业") is None:
        missing.append("企业科技型中小企业资质（未查到）")
    if any(p["门槛"].get("status") == "unknown" for p in results):
        missing.append("部分政策的申报门槛仍是文字描述或未结构化，相关条目标为待核实")
    if not any(p["证据"].get("type") == "official_list" for p in results):
        missing.append("该企业与本次匹配政策之间没有命中官方公示名单（仅 1 条政策有独立名单）")
    result = {
        "status": resolved.get("status"),
        "query": name_or_text,
        "company": _company_view(profile),
        "policies": results,
        "summary": summary,
        "missing": missing,
    }
    with _MATCH_LOCK:
        if len(_MATCH_CACHE) >= 100:
            _MATCH_CACHE.clear()
        _MATCH_CACHE[cache_key] = copy.deepcopy(result)
    return result


def format_policy_match_for_model(name_or_text: str) -> str:
    """把确定性匹配结果格式化为给模型/前端看的第一段资料。"""
    data = match_company(name_or_text)
    if not data.get("company"):
        return ""
    c = data["company"]
    s = data["summary"]
    resolved = resolve_company(name_or_text)
    basic = (resolved.get("company") or {}).get("基本信息") or {}
    # 企业档案用表格展示（联系方式按数据库原样输出）
    def _yn(v):
        return "是" if v is True else ("否" if v is False else "未查到/未提供")

    lines = [
        "【企业档案（数据库）】",
        "| 项目 | 内容 |",
        "| --- | --- |",
        f"| 企业名称 | {_clean_cell(c.get('名称'))} |",
        f"| 属地 | {_clean_cell((c.get('所属省份') or '未提供') + ' / ' + (c.get('所属城市') or '未提供') + ' / ' + (c.get('所属区县') or '未提供'))} |",
        f"| 注册地址 | {_clean_cell(c.get('注册地址') or '未提供')} |",
        f"| 联系电话 | {_clean_cell(c.get('有效手机号') or c.get('更多电话') or '未提供')} |",
        f"| 更多电话 | {_clean_cell(c.get('更多电话') or '未提供')} |",
        f"| 邮箱 | {_clean_cell(c.get('邮箱') or '未提供')} |",
        f"| 官网 | {_clean_cell(c.get('官网网址') or '未提供')} |",
        f"| 注册资本(万元) | {c.get('注册资本_万元') if c.get('注册资本_万元') is not None else '未提供'} |",
        f"| 年营业收入(万元) | {c.get('年营收_万元') if c.get('年营收_万元') is not None else '未提供'} |",
        f"| 参保人数 | {c.get('参保人数') if c.get('参保人数') is not None else '未提供'} |",
        f"| 企业规模 | {_clean_cell(c.get('企业规模') or '未提供')} |",
        f"| 产业链定位 | {_clean_cell(c.get('产业链定位') or '未提供')} |",
        f"| 是否属于光电产业 | {_clean_cell(c.get('是否属于光电产业') or '未提供')} |",
        f"| 行业标签 | {_clean_cell('、'.join(c.get('行业标签') or []) or '未识别')} |",
        f"| 主营/代表产品 | {_clean_cell(c.get('主营业务') or '未提供')} |",
        f"| 专利数 | {c.get('专利数') if c.get('专利数') is not None else '未提供'} |",
        f"| 高新技术企业 | {_yn(c.get('高新技术企业'))} |",
        f"| 专精特新 | {_yn(c.get('专精特新'))} |",
        f"| 科技型中小企业 | {_yn(c.get('科技型中小企业'))} |",
        f"| 上市情况 | {_clean_cell(c.get('上市情况') or '未提供')} |",
        "",
        "【原始工商字段】",
        "| 字段 | 内容 |",
        "| --- | --- |",
    ]
    if basic:
        for k, v in basic.items():
            if k == "企业简介":
                continue
            lines.append(f"| {_clean_cell(k)} | {_clean_cell(v)} |")
    else:
        lines.append("| 文档未提供 | — |")
    intro = (resolved.get("company") or {}).get("企业简介") or ""
    if intro:
        lines += ["", f"企业简介（原文）：{intro[:3000]}"]

    # 只展示“匹配/待核实/无法判定”的政策，不逐条列不适用和已失效
    matched = [p for p in data["policies"]
               if not p["结论"].startswith(("不适用", "已失效"))]
    lines += [
        "",
        f"【政策匹配结果（仅展示匹配/待核实项，共 {len(matched)} 条；不适用/已失效不逐条列出）】",
        "判定规则：属地（国家级全国/省级全省/市级本市）→ 行业（支持方向与行业标签交集）→ 门槛（注册资本/营收/专利/高企）→ 证据（官方名单>政策正文点名>企业简介线索）。",
        "说明：政策表没有结构化的门槛或官方名单时，一律标“待核实/无法判定”，不得把候选写成已确定。",
        "",
        "| 结论 | 政策名称 | 层级 | 状态 | 属地 | 行业 | 门槛 | 证据 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    if not matched:
        lines.append("| 无 | — | — | — | — | — | — | — |")
    for p in matched:
        j = p["属地"]; ind = p["行业"]; th = p["门槛"]; ev = p["证据"]
        lines.append(
            "| {concl} | {name} | {level} | {status} | {j} | {ind} | {th} | {ev} |".format(
                concl=_clean_cell(p["结论"]),
                name=_clean_cell(p["政策名称"]),
                level=_clean_cell(p["层级"]),
                status=_clean_cell(p["政策状态"]),
                j=_clean_cell(STATUS_LABELS.get(j.get("status"), j.get("status"))),
                ind=_clean_cell(STATUS_LABELS.get(ind.get("status"), ind.get("status"))),
                th=_clean_cell(STATUS_LABELS.get(th.get("status"), th.get("status"))),
                ev=_clean_cell(ev.get("label")),
            )
        )
    lines += [
        "",
        f"【结论摘要】强关联 {s.get('strong', 0)} 条；符合 {s.get('eligible', 0)} 条；"
        f"方向相关（规划类） {s.get('direction_related', 0)} 条；候选（待核实） {s.get('candidate', 0)} 条；"
        f"不适用 {s.get('not_applicable', 0)} 条（不逐条列出）；"
        f"无法判定 {s.get('unknown', 0)} 条；已失效 {s.get('expired', 0)} 条（不逐条列出）。",
        "",
        "【强关联/候选政策详情（仅数据库）】",
    ]
    detailed = [p for p in matched
                if p["结论"].startswith(("强关联", "符合", "方向相关", "候选", "无法判定"))][:15]
    if not detailed:
        lines.append("无强关联或候选政策。")
    for p in detailed:
        lines.append(
            f"- {p['政策名称']}（{p['层级']}，{p['政策状态']}）→ {p['结论']}；"
            f"属地：{p['属地'].get('reason')}；行业：{p['行业'].get('reason')}；"
            f"门槛：{p['门槛'].get('reason')}；证据：{p['证据'].get('reason') or '无'}；"
            f"链接：{p['证据'].get('source_url') or p.get('原文链接') or '未提供'}"
        )
    lines += [
        "",
        "【数据缺口（这些项不能当作已满足）】",
        *[f"- {m}" for m in data.get("missing", [])],
    ]
    return "\n".join(lines)

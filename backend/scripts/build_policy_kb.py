# -*- coding: utf-8 -*-
"""
【脚本作用】把「江西光电产业_政策与企业清单.xlsx」解析为结构化政策知识库 policies_kb.json。

【为什么不用 openpyxl】源 xlsx 由 WPS 生成，styles.xml 含非法 aRGB 颜色，openpyxl 加载即抛
「Colors must be aRGB hex values」。这里改用 zipfile + ElementTree 直接读 XML，绕过样式层，
与原配置环境对「企业名录4.xlsx」的处理方式一致。

【设计原则·严格不编造】
  1. 只抽取表格原文单元值，不生成任何政策名称/文号/企业归属。
  2. 「未获取」「待确认」等占位值原样保留，绝不猜填。
  3. 企业与政策的关系分两类存储：
     - direct  ：政策摘要/落点或企业备注中「明确点名企业」的可验证关联（证据最强）；
     - indirect：仅按「细分方向 + 设区市」交叉得到的方向/区域级关联，明确标注为间接。
     两类严格分开，回答时不得把间接关联表述为政策直接点名该企业。
  4. 已失效/已到期/有效性存疑的政策保留 status 字段，回答现行政策时须排除。

【运行】python scripts/build_policy_kb.py
       可用 POLICY_XLSX 指定新版本源文件；默认读取 2026-11 扩展版（含适用区域/门槛/名单字段）。
"""
import json
import os
import re
import zipfile
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# 可通过环境变量 POLICY_XLSX 指定新版本源文件；默认使用 2026-11 扩展版
SRC = os.environ.get(
    "POLICY_XLSX",
    r"D:\2026-10-11-09-50-22\江西光电产业_政策与企业清单.xlsx",
)
OUT = os.path.join(BASE, "data", "knowledge", "policies_kb.json")
AUDIT_OUT = os.path.join(BASE, "data", "knowledge", "policies_audit.json")

NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
MISSING = "未获取"


def col_letters(ref: str) -> str:
    return re.match(r"([A-Z]+)", ref).group(1)


def col_index(letters: str) -> int:
    n = 0
    for ch in letters:
        n = n * 26 + (ord(ch) - 64)
    return n - 1


def load_shared_strings(z):
    try:
        root = ET.fromstring(z.read("xl/sharedStrings.xml"))
    except KeyError:
        return []
    out = []
    for si in root.findall("m:si", NS):
        out.append("".join(t.text or "" for t in si.iter("{http://schemas.openxmlformats.org/spreadsheetml/2006/main}t")))
    return out


def read_sheet(z, sheet_path, shared):
    """返回 {row_num: {col_index: value}}，值只取字符串/数字，跳过样式。"""
    root = ET.fromstring(z.read(sheet_path))
    grid = {}
    for row in root.findall(".//m:sheetData/m:row", NS):
        rnum = int(row.get("r"))
        cells = {}
        for c in row.findall("m:c", NS):
            ref = c.get("r", "")
            ci = col_index(col_letters(ref))
            t = c.get("t")
            v = c.find("m:v", NS)
            if t == "s" and v is not None:
                val = shared[int(v.text)] if v.text is not None else ""
            elif t == "inlineStr":
                is_el = c.find("m:is", NS)
                val = "".join(x.text or "" for x in is_el.iter("{http://schemas.openxmlformats.org/spreadsheetml/2006/main}t")) if is_el is not None else ""
            elif v is not None:
                val = v.text
            else:
                val = ""
            cells[ci] = (val or "").strip()
        grid[rnum] = cells
    return grid


def clean(v):
    if v is None:
        return MISSING
    v = str(v).strip()
    return v if v and v not in ("-", "—") else MISSING


def is_merged_title_row(cells):
    """企业表的大类/小类分块标题行：只有 A 列有值，其余列空。"""
    nonempty = [k for k, v in cells.items() if v]
    return len(nonempty) == 1 and 0 in nonempty


# ---------------------------------------------------------------- 政策表
POLICY_HEADERS = [
    "层级", "政策名称", "发文机关", "发文字号", "发布时间", "有效期/状态",
    "政策类别", "光电相关核心摘要", "涉及细分方向", "江西落点", "原文链接", "置信度",
    # 2026-11 扩展字段
    "适用区域_省份", "适用区域_城市列表", "支持方向_标准标签",
    "申报门槛_最低注册资本", "申报门槛_最低营收", "申报门槛_最低专利数",
    "申报门槛_是否要求高企", "申报门槛_其他条件",
    "官方公示名单_企业名称", "官方公示名单_名单名称",
    "官方公示名单_公示日期", "官方公示名单_来源链接", "证据类型",
]

NONE_VALUES = {"", MISSING, "无", "未获取", "-", "—", "无（未获取）"}


def is_none(v) -> bool:
    return str(v or "").strip() in NONE_VALUES


def parse_wan(v) -> float | None:
    """把“20亿元”“2000万元”转成万元。"""
    if is_none(v):
        return None
    s = str(v).replace(",", "").strip()
    m = re.search(r"([\d.]+)\s*(亿元|亿|万元|万)", s)
    if not m:
        return None
    try:
        num = float(m.group(1))
    except ValueError:
        return None
    return num * 10000 if m.group(2).startswith("亿") else num


def parse_int(v):
    if is_none(v):
        return None
    m = re.search(r"\d+", str(v).replace(",", ""))
    return int(m.group()) if m else None


def parse_high_tech(v):
    if is_none(v):
        return None
    s = str(v).strip()
    if s in ("未要求", "不要求") or s.startswith("否"):
        return False
    if s.startswith("是") or "要求高企" in s or "要求高新技术企业" in s:
        return True
    return None


def split_names(v) -> list:
    if is_none(v):
        return []
    parts = [x.strip() for x in re.split(r"[,，、;；\n]", str(v)) if x.strip()]
    return [x for x in parts if not is_none(x)]


def parse_policies(grid):
    policies = []
    for rnum in sorted(grid):
        if rnum < 3:
            continue
        cells = grid[rnum]
        vals = [clean(cells.get(i)) for i in range(len(POLICY_HEADERS))]
        if not vals[1] or vals[1] == MISSING:
            continue
        p = {POLICY_HEADERS[i]: vals[i] for i in range(len(POLICY_HEADERS))}
        p["源行号"] = rnum
        # 状态判定（供回答现行政策时过滤）
        status = p["有效期/状态"]
        p["现行有效"] = not any(k in status for k in ("已失效", "已到期", "存疑"))

        # 支持方向：优先用新增的标准标签列；没有则退回“涉及细分方向”
        tags = split_names(p.get("支持方向_标准标签"))
        p["支持方向标准标签列表"] = tags
        p["方向列表"] = tags or [
            x.strip() for x in re.split(r"[,，、/]", p.get("涉及细分方向") or "")
            if x.strip() and x.strip() != MISSING
        ]

        # 结构化适用区域
        p["适用区域省份"] = p.get("适用区域_省份") or ""
        p["适用区域城市列表"] = p.get("适用区域_城市列表") or ""

        # 结构化申报门槛（保留原文，便于核对）
        other_condition = "" if is_none(p.get("申报门槛_其他条件")) else str(p.get("申报门槛_其他条件"))
        p["申报门槛"] = {
            "最低注册资本_万元": parse_wan(p.get("申报门槛_最低注册资本")),
            "最低年营收_万元": parse_wan(p.get("申报门槛_最低营收")),
            "最低专利数": parse_int(p.get("申报门槛_最低专利数")),
            "要求高新技术企业": parse_high_tech(p.get("申报门槛_是否要求高企")),
            "其他条件": other_condition,
        }
        # 区分“硬性申报门槛”和“奖励/条款起点”，避免把奖励金额当成准入门槛
        threshold_text = " ".join(str(x or "") for x in (
            p.get("申报门槛_最低注册资本"), p.get("申报门槛_最低营收"),
            p.get("申报门槛_最低专利数"), p.get("申报门槛_是否要求高企"),
            other_condition,
        ))
        has_numeric = any(p["申报门槛"].get(k) is not None
                          for k in ("最低注册资本_万元", "最低年营收_万元", "最低专利数"))
        if any(k in threshold_text for k in ("奖励", "奖补", "补贴", "分档", "阶梯", "给予最高")):
            gate_type = "奖励/条款门槛"
        elif has_numeric or (other_condition and not other_condition.startswith("无")):
            gate_type = "硬性/文字门槛"
        else:
            gate_type = "未设门槛"
        p["申报门槛"]["门槛类型"] = gate_type
        p["申报门槛原文"] = {
            "最低注册资本": p.get("申报门槛_最低注册资本"),
            "最低营收": p.get("申报门槛_最低营收"),
            "最低专利数": p.get("申报门槛_最低专利数"),
            "是否要求高企": p.get("申报门槛_是否要求高企"),
            "其他条件": p.get("申报门槛_其他条件"),
        }

        # 证据字段：严格区分官方名单 / 政策正文点名 / 仅方向匹配
        evidence_type = str(p.get("证据类型") or "").strip()
        names = split_names(p.get("官方公示名单_企业名称"))
        p["证据类型"] = evidence_type
        p["官方公示名单"] = names if evidence_type == "官方名单" else []
        p["政策正文点名企业"] = names if evidence_type == "政策正文点名" else []
        p["官方公示名单_名称"] = p.get("官方公示名单_名单名称") or ""
        p["官方公示名单_日期"] = p.get("官方公示名单_公示日期") or ""
        p["官方公示名单_链接"] = p.get("官方公示名单_来源链接") or ""

        policies.append(p)
    return policies


# ---------------------------------------------------------------- 企业表
COMPANY_HEADERS = ["公司名称", "所在设区市", "主营业务/代表产品", "上市情况", "企业性质",
                   "母公司/集团归属", "备注", "信息来源", "置信度",
                   "年营业收入", "专利数量", "高新技术企业", "专精特新", "科技型中小企业"]


def parse_company_revenue(v):
    """从“2024年营收5.5亿元；2025年11.66亿元”等文本中取最新年份的营收（万元）。"""
    if is_none(v) or str(v).strip() in ("未公开", "未查到"):
        return None
    s = str(v)
    matches = []
    for m in re.finditer(r"(20\d{2})?年?[^。；;\n]{0,35}?([\d.]+)\s*(亿元|亿|万元|万)", s):
        year = int(m.group(1)) if m.group(1) else 0
        num = float(m.group(2))
        unit = m.group(3)
        matches.append((year, num * 10000 if unit.startswith("亿") else num, m.start()))
    if not matches:
        return None
    # 优先最新年份；没有年份时取第一个主营收数字
    with_year = [x for x in matches if x[0]]
    if with_year:
        return max(with_year, key=lambda x: (x[0], x[2]))[1]
    return matches[0][1]


def parse_patent_count(v):
    """提取专利数量。

    优先按专利类型汇总（发明专利 + 实用新型 + 外观设计），避免只取到其中一个数字；
    没有类型信息时再取“持有/授权/有效/拥有”的保守值，最后才取文本最大值。
    """
    if is_none(v) or str(v).strip() in ("未公开", "未查到"):
        return None
    s = str(v)
    cat_counts = {}
    for m in re.finditer(
            r"(发明专利|实用新型专利|实用新型|外观设计专利|外观设计)[^。；;\n]{0,12}?(\d+)\s*项", s):
        cat_counts[m.group(1)] = max(cat_counts.get(m.group(1), 0), int(m.group(2)))
    if cat_counts:
        return sum(cat_counts.values())
    preferred = []
    for m in re.finditer(r"(?:持有|授权|有效|拥有|获得)[^。；;\n]{0,15}?([\d]+)\s*项", s):
        preferred.append(int(m.group(1)))
    if preferred:
        return max(preferred)
    nums = [int(x) for x in re.findall(r"([\d]+)\s*项", s)]
    return max(nums) if nums else None


def parse_yes_no(v):
    if is_none(v) or str(v).strip() in ("未查到", "未公开", "无"):
        return None
    s = str(v).strip()
    if s.startswith("是") or "入库" in s or "专精特新" in s or "小巨人" in s:
        return True
    if s.startswith("否"):
        return False
    return None


def parse_high_tech_value(v):
    """高新技术企业：考虑证书有效期，已过期的证书不算当前有效。"""
    if is_none(v) or str(v).strip() in ("未查到", "未公开", "无"):
        return None
    s = str(v).strip()
    m = re.search(r"有效期至\s*(20\d{2})年\s*(\d{1,2})月", s)
    if m:
        y, mo = int(m.group(1)), int(m.group(2))
        # 取当月最后一天作为到期日
        if mo == 12:
            end = datetime(y, 12, 31)
        else:
            end = datetime(y, mo + 1, 1) - timedelta(days=1)
        return end.date() >= datetime.now().date()
    if "已过期" in s or "已失效" in s:
        return False
    if s.startswith("是") or "高新技术企业" in s:
        return True
    if s.startswith("否"):
        return False
    return None


def parse_companies(grid):
    companies = []
    current_category = ""
    for rnum in sorted(grid):
        if rnum < 3:
            continue
        cells = grid[rnum]
        if is_merged_title_row(cells):
            current_category = clean(cells.get(0))
            continue
        vals = [clean(cells.get(i)) for i in range(len(COMPANY_HEADERS))]
        if not vals[0] or vals[0] == MISSING:
            continue
        c = {COMPANY_HEADERS[i]: vals[i] for i in range(len(COMPANY_HEADERS))}
        c["源行号"] = rnum
        c["产业大类"] = current_category
        c["年营业收入_万元"] = parse_company_revenue(c.get("年营业收入"))
        c["专利数量_采用值"] = parse_patent_count(c.get("专利数量"))
        c["高新技术企业_布尔"] = parse_high_tech_value(c.get("高新技术企业"))
        c["专精特新_布尔"] = parse_yes_no(c.get("专精特新"))
        c["科技型中小企业_布尔"] = parse_yes_no(c.get("科技型中小企业"))
        companies.append(c)
    return companies


# ---------------------------------------------------------------- 关联
JX_CITIES = ["南昌", "景德镇", "萍乡", "九江", "新余", "鹰潭",
             "赣州", "吉安", "宜春", "抚州", "上饶"]
TAG_WORDS = {
    "光伏": ["光伏", "太阳能", "单晶硅", "多晶硅", "硅片", "硅料", "电池片", "光伏组件", "逆变器"],
    "LED半导体照明": ["LED", "发光二极管", "半导体照明", "照明器件", "封装", "灯具", "光源", "照明"],
    "新型显示触控": ["显示", "触控", "触摸屏", "面板", "液晶", "OLED", "LCD", "Mini LED", "Micro LED", "显示屏"],
    "光学元件与镜头": ["光学", "镜头", "镜片", "棱镜", "滤光片", "光学元件", "光学仪器", "光学玻璃"],
    "激光": ["激光", "激光器"],
    "光纤光通信": ["光纤", "光缆", "光通信", "光模块"],
    "光电子器件传感器": ["光电子器件", "光电器件", "传感器", "探测器", "红外", "光电芯片", "半导体器件"],
}


def _norm_text(s):
    return re.sub(r"[\s，,。；;：:、\-—_/\\|]+", "", str(s or "")).lower()


def _core_name(s):
    s = re.sub(r"[（(][^）)]*[）)]", "", str(s or ""))
    s = _norm_text(s)
    return re.sub(r"(股份有限公司|有限责任公司|有限公司|集团公司|公司|厂)$", "", s)


def _city_norm(s):
    s = re.sub(r"[（(].*?[）)]", "", str(s or "")).replace("市", "").strip()
    for c in JX_CITIES:
        if c in s:
            return c
    return s


def _name_match(a, b):
    a, b = _norm_text(a), _norm_text(b)
    if not a or not b:
        return False
    if a == b:
        return True
    ca, cb = _core_name(a), _core_name(b)
    return bool(ca and cb and len(ca) >= 3 and (ca in cb or cb in ca or a in b or b in a))


def _company_tags(c):
    text = " ".join(str(c.get(k) or "") for k in ("公司名称", "主营业务/代表产品", "产业大类", "备注"))
    upper = text.upper()
    tags = set()
    for tag, words in TAG_WORDS.items():
        if any(w.upper() in upper for w in words):
            tags.add(tag)
    return tags


def _region_ok(p, c):
    level = p.get("层级")
    if level == "国家级" or "全国" in str(p.get("适用区域省份") or ""):
        return True
    city = _city_norm(c.get("所在设区市"))
    if level == "省级":
        return True  # 企业表全部为江西企业
    if level == "市级":
        area = " ".join(str(p.get(k) or "") for k in ("适用区域城市列表", "江西落点", "政策名称"))
        cities = [x for x in JX_CITIES if x in area]
        return bool(city and cities and city in cities)
    return False


def build_links(policies, companies):
    direct, indirect = [], []
    direct_pairs = set()

    for p in policies:
        named = list(p.get("政策正文点名企业") or []) + list(p.get("官方公示名单") or [])
        official_names = set(p.get("官方公示名单") or [])
        for c in companies:
            cname = c["公司名称"]
            hit_name = None
            is_official = False
            for n in named:
                if _name_match(n, cname):
                    hit_name = n
                    is_official = n in official_names
                    break
            if hit_name:
                direct_pairs.add((cname, p["源行号"]))
                direct.append({
                    "企业名称": cname, "企业行号": c["源行号"],
                    "政策名称": p["政策名称"], "政策行号": p["源行号"],
                    "政策层级": p["层级"], "政策状态": p["有效期/状态"],
                    "现行有效": p["现行有效"],
                    "关联类型": "官方公示名单" if is_official else "政策正文/落点明确点名企业",
                    "关联依据": (f"官方名单「{p.get('官方公示名单_名称') or ''}」包含「{hit_name}」"
                                 if is_official else
                                 f"政策「{p['政策名称']}」正文/落点出现「{hit_name}」"),
                    "原文链接": p.get("官方公示名单_链接") if is_official else p["原文链接"],
                    "置信度": "高" if is_official else p["置信度"],
                })
                continue
            # indirect：方向交集 + 区域匹配；不表示政策点名
            dirs = set(p.get("方向列表") or [])
            tags = _company_tags(c)
            inter = dirs & tags
            if inter and _region_ok(p, c):
                indirect.append({
                    "企业名称": cname, "企业行号": c["源行号"],
                    "政策名称": p["政策名称"], "政策行号": p["源行号"],
                    "政策层级": p["层级"], "政策状态": p["有效期/状态"],
                    "现行有效": p["现行有效"],
                    "关联类型": "方向/区域层面间接关联（非政策点名）",
                    "关联依据": f"企业方向「{'、'.join(sorted(inter))}」、所在地「{c.get('所在设区市')}」；政策方向「{'、'.join(sorted(dirs))}」。仅方向/区域匹配，不表示政策点名该企业",
                    "原文链接": p["原文链接"], "置信度": p["置信度"],
                    })
    return direct, indirect


def main():
    z = zipfile.ZipFile(SRC)
    shared = load_shared_strings(z)
    g1 = read_sheet(z, "xl/worksheets/sheet1.xml", shared)  # 政策清单
    g2 = read_sheet(z, "xl/worksheets/sheet2.xml", shared)  # 细分产业-企业
    z.close()

    policies = parse_policies(g1)
    companies = parse_companies(g2)
    direct, indirect = build_links(policies, companies)

    kb = {
        "元信息": {
            "知识库名称": "江西光电产业政策与企业关联知识库",
            "源文档": os.path.basename(SRC),
            "数据采集截止": "2026-10-11（源表说明行标注）",
            "构建时间": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "政策总数": len(policies),
            "企业总数": len(companies),
            "直接关联数": len(direct),
            "间接关联数": len(indirect),
            "官方名单政策数": sum(1 for p in policies if p.get("证据类型") == "官方名单"),
            "政策正文点名政策数": sum(1 for p in policies if p.get("证据类型") == "政策正文点名"),
            "仅方向匹配政策数": sum(1 for p in policies if p.get("证据类型") == "仅方向匹配"),
            "含结构化门槛政策数": sum(
                1 for p in policies
                if (
                    any((p.get("申报门槛") or {}).get(k) is not None
                        for k in ("最低注册资本_万元", "最低年营收_万元", "最低专利数"))
                    or (p.get("申报门槛") or {}).get("要求高新技术企业") is True
                    or (str((p.get("申报门槛") or {}).get("其他条件") or "").strip()
                        and not str((p.get("申报门槛") or {}).get("其他条件") or "").startswith("无"))
                )
            ),
            "口径说明": "政策51条（国家/省/市）+ 企业113家（7大光电细分方向）；扩展字段含适用区域、支持方向标准标签、申报门槛、官方公示名单、证据类型；关联分直接点名与方向/区域间接两类，严格区分；失效/到期政策保留状态字段。",
            "数据局限": "政策表部分文号/链接为『未获取』；部分申报门槛为文字描述，数值化时仅取最低值；官方名单仅1条政策有独立名单；置信度中低条目需核实；企业归属存在个别争议备注。回答须基于表内可验证信息，不得编造。",
        },
        "政策": policies,
        "企业": companies,
        "直接关联": direct,
        "间接关联": indirect,
    }
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(kb, f, ensure_ascii=False, indent=2)

    # 数据审计：把“解析可疑项”列出来，便于人工核对，不参与判定
    company_names = [c["公司名称"] for c in companies]
    audit = {
        "生成时间": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "源文件": os.path.abspath(SRC),
        "官方名单中未匹配到企业表的名称": [],
        "政策正文点名中未匹配到企业表的名称": [],
        "门槛原文存在但数值解析失败": [],
        "市级政策未识别到江西城市": [],
        "证据类型缺失的政策": [],
    }
    for p in policies:
        for n in p.get("官方公示名单") or []:
            if not any(_name_match(n, c) for c in company_names):
                audit["官方名单中未匹配到企业表的名称"].append({"政策": p["政策名称"], "名称": n})
        for n in p.get("政策正文点名企业") or []:
            if not any(_name_match(n, c) for c in company_names):
                audit["政策正文点名中未匹配到企业表的名称"].append({"政策": p["政策名称"], "名称": n})
        raw_p = p.get("申报门槛_最低注册资本")
        raw_q = p.get("申报门槛_最低营收")
        raw_r = p.get("申报门槛_最低专利数")
        parsed = p.get("申报门槛") or {}
        if ((not is_none(raw_p) and parsed.get("最低注册资本_万元") is None)
                or (not is_none(raw_q) and parsed.get("最低年营收_万元") is None)
                or (not is_none(raw_r) and parsed.get("最低专利数") is None)):
            audit["门槛原文存在但数值解析失败"].append({
                "政策": p["政策名称"], "最低注册资本": raw_p, "最低营收": raw_q, "最低专利数": raw_r,
            })
        if p.get("层级") == "市级":
            area = " ".join(str(p.get(k) or "") for k in ("适用区域城市列表", "江西落点"))
            if not any(c in area for c in JX_CITIES):
                audit["市级政策未识别到江西城市"].append(p["政策名称"])
        if not p.get("证据类型"):
            audit["证据类型缺失的政策"].append(p["政策名称"])
    with open(AUDIT_OUT, "w", encoding="utf-8") as f:
        json.dump(audit, f, ensure_ascii=False, indent=2)

    print(f"政策 {len(policies)} 条 | 企业 {len(companies)} 家")
    print(f"直接关联 {len(direct)} 条 | 间接关联 {len(indirect)} 条")
    print(f"输出：{OUT}")
    print(f"审计：{AUDIT_OUT}")
    for k, v in audit.items():
        if isinstance(v, list):
            print(f"  {k}: {len(v)}")
    # 抽样打印直接关联，便于人工核对
    print("--- 直接关联抽样 ---")
    for d in direct[:15]:
        print(f"  {d['企业名称']} <- {d['政策名称']} [{d['关联类型']}]")


if __name__ == "__main__":
    main()

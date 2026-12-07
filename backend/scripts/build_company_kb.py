# -*- coding: utf-8 -*-
"""
【脚本作用】把「江西光电产业企业名录4.xlsx」解析结果(companies_raw.json)构建成
           可供智能体直接导入与检索的结构化知识库 companies_kb.json。
【设计原则·严格不编造】
  1. 文档只有「企业信息」「统计结果」两个 sheet，没有独立政策文件表。
  2. 「政策关联信息」只能从企业简介(AD列)叙述中提取"资质/荣誉/认定/入选名单"线索；
     原文明确标注"由AI生成，仅供参考"，因此每条线索一律标注"需确认"。
  3. 文档没有政策适用条件/文号/原文 → "适用范围或条件"一律"文档未提供"。
  4. 所有占位符 "-" 统一转成"文档未提供"。
  5. 只做抽取与结构化，不新增任何文档中不存在的政策名称、内容或归属。
【运行】python scripts/build_company_kb.py
"""
import json
import os
import re
import zipfile
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RAW = os.path.join(BASE, "data", "knowledge", "companies_raw.json")
OUT = os.path.join(BASE, "data", "knowledge", "companies_kb.json")
# 2026-11 政策表配套的“细分产业-企业”补充页（含营收/专利/高企/专精特新/科技型中小企业）
SUPPLEMENT_XLSX = os.environ.get(
    "POLICY_XLSX",
    r"D:\2026-10-11-09-50-22\江西光电产业_政策与企业清单.xlsx",
)
SUPPLEMENT_SHEET = "xl/worksheets/sheet2.xml"

MISSING = "文档未提供"
NEED_CHECK = "需确认（原文标注由AI生成；非政策原文）"

# 简介列在源表中的列名与地址模板
INTRO_COL = "企业简介"
SOURCE_SHEET = "企业信息"
SOURCE_COL_LETTER = "AD"  # 企业简介列

# 政策/资质关联关键词：从词频统计中筛选出的真实出现的认定/荣誉/入选类词。
# 按"长词优先"排序，避免"专精特新"先于"专精特新中小企业"命中导致截断。
POLICY_KEYWORDS = [
    "国家级科技型中小企业", "科技型中小企业",
    "高新技术企业", "国家高新技术企业",
    "专精特新中小企业", "创新型中小企业", "专精特新", "小巨人",
    "制造业单项冠军", "单项冠军",
    "企业技术中心", "国家级企业技术中心",
    "技术创新示范企业", "绿色工厂", "智能工厂", "数智工厂",
    "博士后科研工作站", "工程技术研究中心", "科技重大专项",
    "知识产权示范企业", "知识产权优势企业",
    "瞪羚企业", "瞪羚", "独角兽企业", "独角兽",
    "产教融合培育企业", "重点上市后备企业", "上市后备企业",
    "先进制造业集群", "先进集体", "数字化转型",
    "专项资金", "灯塔企业", "小灯塔企业", "创新型领军企业",
]
# 荣誉/榜单类关键词（非政策文件，单独归类）
HONOR_KEYWORDS = [
    "财富中国500强", "中国500强", "电子信息竞争力百强", "江西省企业百强",
    "中国科创企业创新力500强", "创新力500强", "显示产业50强",
    "中国电子行业上市企业营收50强", "营收50强", "民营企业发明专利500家",
    "民营企业研发投入500家", "全国科技创新企业500强", "上市仪器公司营收40强",
    "业绩增速40强", "国家技术发明奖",
]
# 触发句式的动词（用于判断某句是否为"认定/入选"陈述）
TRIGGER_RE = re.compile(r"获评|入选|荣获|被评为|被认定为|认定为|评为|获得|列为|进入.{0,12}名单|入选名单|通过.{0,6}认定|取得.{0,6}资质")

LEVEL_PREFIX_RE = re.compile(r"^(20\d{2}年)?(国家级|省级|市级|县级|国家|省|市)?(重点)?")
SENT_SPLIT_RE = re.compile(r"[。！；;\n]+")


def clean(v):
    """占位符规整：None/'-'/纯空白 -> 文档未提供。"""
    if v is None:
        return MISSING
    s = str(v).strip()
    if s == "" or s == "-":
        return MISSING
    return s


# ---------------------------------------------------------------- 2026-11 企业补充页
_XLSX_NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}


def _col_index(letters):
    n = 0
    for ch in letters:
        n = n * 26 + (ord(ch) - 64)
    return n - 1


def _read_sheet(path, sheet_path):
    with zipfile.ZipFile(path) as z:
        shared = []
        try:
            root = ET.fromstring(z.read("xl/sharedStrings.xml"))
            for si in root.findall("m:si", _XLSX_NS):
                shared.append("".join(t.text or "" for t in si.iter(
                    "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}t")))
        except KeyError:
            pass
        root = ET.fromstring(z.read(sheet_path))
        grid = {}
        for row in root.findall(".//m:sheetData/m:row", _XLSX_NS):
            rnum = int(row.get("r"))
            cells = {}
            for c in row.findall("m:c", _XLSX_NS):
                ref = c.get("r", "")
                ci = _col_index(re.match(r"([A-Z]+)", ref).group(1))
                t = c.get("t")
                v = c.find("m:v", _XLSX_NS)
                if t == "s" and v is not None:
                    val = shared[int(v.text)] if v.text else ""
                elif t == "inlineStr":
                    el = c.find("m:is", _XLSX_NS)
                    val = "".join(x.text or "" for x in el.iter(
                        "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}t")) if el is not None else ""
                elif v is not None:
                    val = v.text
                else:
                    val = ""
                cells[ci] = (val or "").strip()
            grid[rnum] = cells
        return grid


def _is_none(v):
    return str(v or "").strip() in ("", MISSING, "无", "未获取", "未公开", "未查到", "-", "—")


def _parse_revenue(v):
    if _is_none(v):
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
    with_year = [x for x in matches if x[0]]
    if with_year:
        return max(with_year, key=lambda x: (x[0], x[2]))[1]
    return matches[0][1]


def _parse_patents(v):
    if _is_none(v):
        return None
    s = str(v)
    cat_counts = {}
    for m in re.finditer(
            r"(发明专利|实用新型专利|实用新型|外观设计专利|外观设计)[^。；;\n]{0,12}?(\d+)\s*项", s):
        cat_counts[m.group(1)] = max(cat_counts.get(m.group(1), 0), int(m.group(2)))
    if cat_counts:
        return sum(cat_counts.values())
    preferred = [int(x) for x in re.findall(
        r"(?:持有|授权|有效|拥有|获得)[^。；;\n]{0,15}?([\d]+)\s*项", s)]
    if preferred:
        return max(preferred)
    nums = [int(x) for x in re.findall(r"([\d]+)\s*项", s)]
    return max(nums) if nums else None


def _parse_yes_no(v):
    if _is_none(v):
        return None
    s = str(v).strip()
    if s.startswith("是") or "入库" in s or "专精特新" in s or "小巨人" in s:
        return True
    if s.startswith("否"):
        return False
    return None


def _parse_high_tech(v):
    if _is_none(v):
        return None
    s = str(v).strip()
    m = re.search(r"有效期至\s*(20\d{2})年\s*(\d{1,2})月", s)
    if m:
        y, mo = int(m.group(1)), int(m.group(2))
        end = datetime(y, 12, 31) if mo == 12 else datetime(y, mo + 1, 1) - timedelta(days=1)
        return end.date() >= datetime.now().date()
    if "已过期" in s or "已失效" in s:
        return False
    if s.startswith("是") or "高新技术企业" in s:
        return True
    if s.startswith("否"):
        return False
    return None


def load_supplement():
    """读取政策表 sheet2，返回补充页企业字段。"""
    if not os.path.exists(SUPPLEMENT_XLSX):
        print(f"[提示] 未找到企业补充表：{SUPPLEMENT_XLSX}")
        return []
    grid = _read_sheet(SUPPLEMENT_XLSX, SUPPLEMENT_SHEET)
    out = []
    current_category = ""
    for rnum in sorted(grid):
        if rnum < 3:
            continue
        cells = grid[rnum]
        vals = [cells.get(i, "") for i in range(14)]
        if vals[0].startswith("【"):
            current_category = vals[0]
            continue
        if vals[0].startswith("①"):
            continue
        if not vals[0] or (not vals[1] and not any(vals[2:])):
            continue
        out.append({
            "公司名称": vals[0],
            "产业大类": current_category,
            "所在设区市": vals[1],
            "主营业务/代表产品": vals[2],
            "上市情况": vals[3],
            "企业性质": vals[4],
            "母公司/集团归属": vals[5],
            "备注": vals[6],
            "信息来源": vals[7],
            "置信度": vals[8],
            "年营业收入": vals[9],
            "专利数量": vals[10],
            "高新技术企业": vals[11],
            "专精特新": vals[12],
            "科技型中小企业": vals[13],
            "年营业收入_万元": _parse_revenue(vals[9]),
            "专利数量_采用值": _parse_patents(vals[10]),
            "高新技术企业_布尔": _parse_high_tech(vals[11]),
            "专精特新_布尔": _parse_yes_no(vals[12]),
            "科技型中小企业_布尔": _parse_yes_no(vals[13]),
            "源行号": rnum,
        })
    return out


def _norm_name(s):
    return re.sub(r"[\s，,。；;：:、\-—_/\\|（）()]+", "", str(s or "")).lower()


def _core_name(s):
    s = re.sub(r"[（(][^）)]*[）)]", "", str(s or ""))
    s = _norm_name(s)
    return re.sub(r"(股份有限公司|有限责任公司|有限公司|集团公司|公司|厂)$", "", s)


def _apply_supplement(companies, supplement):
    """把 113 家补充页字段合并到 2289 家企业库（按全称/核心名匹配）。"""
    index = {}
    for c in companies:
        index.setdefault(_norm_name(c.get("名称")), c)
        index.setdefault(_core_name(c.get("名称")), c)
    matched, unmatched = 0, []
    for s in supplement:
        name = s.get("公司名称")
        target = index.get(_norm_name(name)) or index.get(_core_name(name))
        if not target:
            # 补充页简称与公司库全称的宽松匹配
            for c in companies:
                if _core_name(name) and _core_name(name) in _core_name(c.get("名称")):
                    target = c
                    break
        if not target:
            unmatched.append(s)
            continue
        matched += 1
        target["补充信息"] = s
        basic = target.setdefault("基本信息", {})
        for k in ("年营业收入", "专利数量", "高新技术企业", "专精特新",
                  "科技型中小企业", "上市情况", "企业性质",
                  "主营业务/代表产品", "所在设区市"):
            if s.get(k) not in (None, "", MISSING):
                basic[k] = s.get(k)
        for k in ("年营业收入_万元", "专利数量_采用值",
                  "高新技术企业_布尔", "专精特新_布尔", "科技型中小企业_布尔"):
            if s.get(k) is not None:
                basic[k] = s.get(k)
    return matched, unmatched


def make_aliases(name, former):
    """生成检索别名：全称 + 曾用名 + 常见简称（去地域/公司后缀）。返回去重列表。"""
    aliases = []
    for x in [name, former]:
        s = clean(x)
        if s == MISSING:
            continue
        if s not in aliases:
            aliases.append(s)
    short = re.sub(r"^(江西省|江西|南昌|上饶|吉安|赣州|九江|抚州|宜春|萍乡|鹰潭|新余|景德镇)?", "", name)
    short = re.sub(r"(股份有限公司|有限责任公司|有限公司|（个体工商户）|\(个体工商户\))$", "", short).strip()
    for cand in [short, name.replace("江西省", "").replace("江西", "")]:
        if len(cand) >= 3 and cand not in aliases:
            aliases.append(cand)
    return aliases


def expand_policy_name(sent, kw):
    """向左扩展抓取该资质词的年份/级别等限定词，形成政策名称。"""
    idx = sent.find(kw)
    if idx < 0:
        return kw
    left = sent[max(0, idx - 24):idx]
    # 取触发词之后紧邻的限定部分
    left = re.split(r"获评|入选|荣获|被评为|被认定为|认定为|评为|获得|列为|、|，|,|并|和|以及", left)[-1]
    m = LEVEL_PREFIX_RE.match(left.strip())
    prefix = ""
    if m:
        prefix = "".join(g for g in m.groups() if g) or ""
    return (prefix + kw).strip()


def longest_only(kws):
    """同一句中若命中存在包含关系的关键词(如'单项冠军'⊂'制造业单项冠军')，只保留最长者，避免重复条目。"""
    out = []
    for kw in sorted(set(kws), key=len, reverse=True):
        if not any(kw in longer for longer in out):
            out.append(kw)
    return out


def extract_policy_links(intro, row_no):
    """从简介文本抽取政策/资质/荣誉关联线索。绝不补写文档外内容。"""
    if intro == MISSING:
        return [], MISSING + "（该企业简介为空，无政策/资质线索）"
    # 去掉 AI 生成免责句，避免污染摘要
    body = re.sub(r"以上内容由AI生成.*$", "", intro).strip()
    if not body:
        return [], MISSING + "（简介仅含免责说明）"

    sents = [s.strip() for s in SENT_SPLIT_RE.split(body) if len(s.strip()) >= 4]
    links = []
    seen = set()

    for sent in sents:
        # 只从"认定/入选"陈述句中抽，避免把纯业务描述误当成政策
        if not TRIGGER_RE.search(sent):
            continue
        hit_policy = longest_only([kw for kw in POLICY_KEYWORDS if kw in sent])
        hit_honor = longest_only([kw for kw in HONOR_KEYWORDS if kw in sent])
        for kw in hit_policy:
            pname = expand_policy_name(sent, kw)
            key = (pname, "政策/资质认定")
            if key in seen:
                continue
            seen.add(key)
            links.append({
                "政策名称": pname,
                "信息类型": "政策/资质认定（企业简介中陈述，非政策原文）",
                "关联依据": sent,
                "适用范围或条件": MISSING,
                "关键内容摘要": sent if len(sent) <= 120 else sent[:117] + "…",
                "文档来源位置": f"{SOURCE_SHEET}!{SOURCE_COL_LETTER}{row_no}（企业简介）",
                "可信度标注": NEED_CHECK,
            })
        for kw in hit_honor:
            pname = expand_policy_name(sent, kw)
            key = (pname, "荣誉榜单")
            if key in seen:
                continue
            seen.add(key)
            links.append({
                "政策名称": pname,
                "信息类型": "荣誉/榜单（非政策文件）",
                "关联依据": sent,
                "适用范围或条件": MISSING,
                "关键内容摘要": sent if len(sent) <= 120 else sent[:117] + "…",
                "文档来源位置": f"{SOURCE_SHEET}!{SOURCE_COL_LETTER}{row_no}（企业简介）",
                "可信度标注": NEED_CHECK,
            })

    if not links:
        note = "简介有文本，但未出现明确的资质/荣誉/认定/入选陈述；政策关联" + MISSING
        return [], note
    return links, ""


def build():
    with open(RAW, encoding="utf-8") as f:
        raw = json.load(f)

    companies = []
    with_links = 0
    total_links = 0
    for rec in raw:
        name = clean(rec.get("企业名称"))
        former = clean(rec.get("曾用名"))
        intro = clean(rec.get(INTRO_COL))
        row_no = rec.get("_row")
        links, note = extract_policy_links(intro, row_no)
        if links:
            with_links += 1
            total_links += len(links)

        basic = {}
        for k, v in rec.items():
            if k in ("_row", INTRO_COL):
                continue
            basic[k] = clean(v)

        companies.append({
            "id": row_no,
            "名称": name,
            "检索别名": make_aliases(name, former),
            "基本信息": basic,
            "企业简介": intro,
            "产业链定位": clean(rec.get("产业链定位")),
            "是否属于光电产业": clean(rec.get("是否属于光电产业")),
            "政策关联": links,
            "政策说明": note,
            "文档来源位置": f"{SOURCE_SHEET}!第{row_no}行",
        })

    supplement = load_supplement()
    matched, unmatched = _apply_supplement(companies, supplement)

    # 补充页中未出现在 2289 家企业库的公司，补建为独立企业档案
    for s in unmatched:
        name = s.get("公司名称")
        if not name:
            continue
        basic = {
            "企业名称": name,
            "所属省份": "江西省",
            "所属城市": s.get("所在设区市") or MISSING,
            "年营业收入": s.get("年营业收入"),
            "专利数量": s.get("专利数量"),
            "高新技术企业": s.get("高新技术企业"),
            "专精特新": s.get("专精特新"),
            "科技型中小企业": s.get("科技型中小企业"),
            "上市情况": s.get("上市情况"),
            "企业性质": s.get("企业性质"),
            "主营业务/代表产品": s.get("主营业务/代表产品"),
            "年营业收入_万元": s.get("年营业收入_万元"),
            "专利数量_采用值": s.get("专利数量_采用值"),
            "高新技术企业_布尔": s.get("高新技术企业_布尔"),
            "专精特新_布尔": s.get("专精特新_布尔"),
            "科技型中小企业_布尔": s.get("科技型中小企业_布尔"),
        }
        companies.append({
            "id": f"supp_{s.get('源行号')}",
            "名称": name,
            "检索别名": make_aliases(name, ""),
            "基本信息": {k: v for k, v in basic.items() if v not in (None, "")},
            "企业简介": "",
            "产业链定位": s.get("产业大类") or MISSING,
            "是否属于光电产业": "是",
            "政策关联": [],
            "政策说明": "来自政策表企业补充页（仅结构化字段，无企业简介）",
            "文档来源位置": f"企业补充页!第{s.get('源行号')}行",
            "补充信息": s,
        })

    kb = {
        "元信息": {
            "知识库名称": "江西光电产业企业名录与政策关联知识库",
            "源文档": os.path.basename(RAW).replace("companies_raw.json", "江西光电产业企业名录4.xlsx"),
            "构建时间": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "企业总数": len(companies),
            "有政策/资质线索的企业数": with_links,
            "政策关联条目总数": total_links,
            "企业补充页匹配数": matched,
            "企业补充页新增数": len(unmatched),
            "企业补充页未匹配合集": [x.get("公司名称") for x in unmatched[:50]],
            "企业补充页来源": os.path.basename(SUPPLEMENT_XLSX),
            "数据来源与局限": [
                "源文档为企业名录，含'企业信息'(2289家×37列)与'统计结果'两个工作表，不含独立政策文件表。",
                "政策关联信息仅来自'企业简介'(AD列)中的资质/荣誉/认定/入选叙述；原文标注'由AI生成，仅供参考'。",
                "所有政策关联条目均标注'需确认'；'适用范围或条件'因文档未提供而统一标注'文档未提供'。",
                "本知识库只抽取文档已有内容，未新增任何政策名称、文号、原文或归属。",
                "空值与占位符'-'统一标注为'文档未提供'。",
            ],
            "字段说明": {
                "名称": "企业全称（检索主键）",
                "检索别名": "全称、曾用名与常见简称，用于模糊匹配",
                "基本信息": "企业名录原始37列工商信息（已剔除企业简介列，占位符已规整）",
                "企业简介": "源文档AD列原文",
                "政策关联": "从企业简介抽取的资质/荣誉/认定/入选线索列表，每条含政策名称/关联依据/适用范围或条件/关键内容摘要/文档来源位置/可信度标注",
                "政策说明": "无政策线索时的说明（文档未提供）",
                "文档来源位置": "企业在源工作表中的行位置",
            },
        },
        "企业": companies,
    }

    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(kb, f, ensure_ascii=False)

    size = os.path.getsize(OUT)
    print("知识库已生成:", OUT)
    print("企业总数:", len(companies))
    print("有政策/资质线索企业数:", with_links)
    print("政策关联条目总数:", total_links)
    print("企业补充页匹配:", matched, "新增:", len(unmatched))
    if unmatched:
        print("新增示例:", [x.get("公司名称") for x in unmatched[:10]])
    print("文件大小(字节):", size)
    # 抽样打印，便于人工核对
    for c in companies[:2]:
        print("\n样例:", c["名称"], "| 政策条目", len(c["政策关联"]))
        for p in c["政策关联"][:3]:
            print("  -", p["政策名称"], "|", p["信息类型"], "|", p["文档来源位置"])


if __name__ == "__main__":
    build()

"""临时验证：报告生成（docx/excel/指定路径）+ 权威来源管理与加权。"""
import os
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# 本用例验证“保存到指定外部目录”的能力，需显式开启（默认出于安全禁止写到 data/files 之外）
os.environ.setdefault("ALLOW_EXTERNAL_OUTPUT_DIR", "1")

from app.services import file_service as fs
from app.services import source_service as ss

passed = failed = 0


def check(name, cond, detail=""):
    global passed, failed
    if cond:
        passed += 1
        print(f"[PASS] {name}")
    else:
        failed += 1
        print(f"[FAIL] {name} {detail}")


# ---- 1. 权威来源管理 ----
ss.load_sources()
srcs = ss.list_sources()
check("默认权威来源已加载", len(srcs) >= 15, f"count={len(srcs)}")
check("含中国政府网", any(s["id"] == "gov_cn" for s in srcs))
check("含权威媒体新华网", any(s["id"] == "xinhuanet" for s in srcs))
check("政府域名识别", ss.match_authority("https://www.gov.cn/zhengce/xx") is not None)
check("部门域名识别", (ss.match_authority("https://www.miit.gov.cn/art") or {}).get("category") == "government")
check("权威媒体识别", (ss.match_authority("http://www.news.cn/politics") or {}).get("category") == "authority_media")
check("杂乱站点不识别", ss.match_authority("https://www.zhihu.com/question/1") is None)

# CRUD：新增一个自定义来源
from app.models import SourceEntry
before = len(ss.list_sources())
ss.upsert_source(SourceEntry(id="test_custom", name="测试官方源", domain="test.gov.cn", category="government", priority=88))
check("新增来源生效", len(ss.list_sources()) == before + 1)
check("新来源域名可识别", ss.match_authority("https://test.gov.cn/a") is not None)
ss.delete_source("test_custom")
check("删除来源生效", len(ss.list_sources()) == before)

# 加权排序
raw = [
    {"title": "杂乱报道", "url": "https://www.zhihu.com/x", "snippet": ""},
    {"title": "普通网页", "url": "https://example.com/x", "snippet": ""},
    {"title": "部委政策", "url": "https://www.miit.gov.cn/x", "snippet": ""},
]
ranked = ss.rank_results(raw)
check("权威结果排最前", ranked[0]["title"] == "部委政策", f"first={ranked[0]['title']}")
check("权威结果带标注", ranked[0].get("authoritative") is True and ranked[0].get("authority_label"))
check("普通结果标注普通来源", any(r.get("authoritative") is False for r in ranked))

# ---- 2. 报告生成 ----
sources = [{
    "name": "政策表.xlsx",
    "kind": "table",
    "text": "层级\t政策名称\n国家级\t关于促进产业发展的意见",
    "tables": [{
        "sheet": "政策",
        "headers": ["层级", "政策名称"],
        "rows": [["国家级", "关于促进产业发展的意见"], ["省级", "配套实施方案"]],
        "row_count": 2,
        "col_count": 2,
    }],
}]
content = "# 产业发展研究报告\n\n## 摘要\n本报告基于官方数据。\n\n- 要点一：见 [工信部](https://www.miit.gov.cn/x)\n\n| 指标 | 数值 |\n| --- | --- |\n| 产值 | 100 |\n"
sources_list = [{"title": "工信部政策", "url": "https://www.miit.gov.cn/x", "authority_label": "政府官网", "authoritative": True}]

# docx 默认路径
rep = fs.build_docx_report("verify_sid", sources, "测试报告", content, sources_list=sources_list)
p = Path(rep["file_path"])
check("docx 生成成功", p.exists() and p.suffix == ".docx", rep)
check("docx 返回文件名", rep["file_name"].endswith(".docx"))
check("docx 返回绝对路径", p.is_absolute())
from docx import Document
d = Document(str(p))
all_text = "\n".join(x.text for x in d.paragraphs) + "\n" + "\n".join(
    c.text for t in d.tables for r in t.rows for c in r.cells
)
check("docx 含报告正文", "产业发展研究报告" in all_text)
check("docx 含附件表格", "关于促进产业发展的意见" in all_text)
check("docx 含来源标注", "政府官网" in all_text)
check("docx 含Word表格", len(d.tables) >= 2, f"tables={len(d.tables)}")

# 指定保存路径（绝对路径）
custom_dir = Path("data/reports_custom_verify")
if custom_dir.exists():
    shutil.rmtree(custom_dir)
rep2 = fs.build_report("verify_sid", sources, "指定路径表格", output_dir=str(custom_dir.resolve()))
p2 = Path(rep2["file_path"])
check("指定路径保存成功", p2.exists() and p2.parent.resolve() == custom_dir.resolve(), rep2)
check("外部路径 rel_path 为空", rep2["rel_path"] == "", rep2.get("rel_path"))

# docx 指定路径
rep3 = fs.build_docx_report("verify_sid", sources, "指定路径文档", content, output_dir=str(custom_dir.resolve()))
check("docx 指定路径保存", Path(rep3["file_path"]).exists())

# excel 默认路径含 sheets
rep4 = fs.build_report("verify_sid2", sources, "默认路径表格")
check("excel 生成含工作表", "报告概览" in rep4["sheets"], rep4.get("sheets"))
check("excel 返回下载相对路径", rep4["rel_path"].startswith("reports/"), rep4.get("rel_path"))

# markdown 仍可用
rep5 = fs.build_document_report("verify_sid", sources, "MD报告", content, "markdown")
check("markdown 仍可用", Path(rep5["file_path"]).exists())

# 清理
for rp in [rep, rep4, rep5]:
    try:
        Path(rp["file_path"]).unlink()
    except Exception:
        pass
if custom_dir.exists():
    shutil.rmtree(custom_dir)

print(f"\nRESULT: passed={passed} failed={failed}")
sys.exit(0 if failed == 0 else 1)

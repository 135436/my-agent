# -*- coding: utf-8 -*-
"""验证：从回答正文提取表格并生成"只含表格内容"的文件。"""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# 本用例验证“保存到指定外部目录”的能力，需显式开启（默认出于安全禁止写到 data/files 之外）
os.environ.setdefault("ALLOW_EXTERNAL_OUTPUT_DIR", "1")

from fastapi.testclient import TestClient

from app.main import app
from app.services import file_service as fs

ANSWER = """下面是对您上传材料的整理分析过程，仅供参考，不应进入输出文件。

### 表1 政策分级表

| 层级 | 政策文件名称 | 发布时间 | 相关要点 |
| --- | --- | --- | --- |
| 国家级 | 《关于促进光电产业发展的若干政策》 | 2023-05 | 支持龙头企业 |
| 省级 | 《江西省光电产业规划》 | 2024-01 | 建设产业基地 |

以上为推理说明文字，也不应进入文件。

### 表2 细分产业-企业表

| 细分产业 | 代表企业 | 所在地 |
| --- | --- | --- |
| LED | 企业甲 | 南昌 |
| 光伏 | 企业乙 | 赣州 |

## 参考资料
1. [某来源](https://example.com)
"""

fails = []


def check(cond, msg):
    if cond:
        print("PASS", msg)
    else:
        print("FAIL", msg)
        fails.append(msg)


# 1) 表格提取：只提取表格，忽略分析文字与参考资料
tables = fs.extract_markdown_tables(ANSWER)
check(len(tables) == 2, f"提取到 2 张表格（实际 {len(tables)}）")
check(tables[0]["name"] == "表1 政策分级表", f"表格1 名称={tables[0]['name']}")
check(tables[0]["headers"] == ["层级", "政策文件名称", "发布时间", "相关要点"], "表格1 表头正确")
check(tables[0]["row_count"] == 2, f"表格1 数据行=2（实际 {tables[0]['row_count']}）")
check(tables[1]["name"] == "表2 细分产业-企业表", f"表格2 名称={tables[1]['name']}")

# 2) 三种格式生成，内容只含表格
client = TestClient(app)
for fmt, ext in (("excel", "xlsx"), ("docx", "docx"), ("markdown", "md")):
    r = client.post("/api/files/export-tables", json={
        "session_id": "verify_sid",
        "content": ANSWER,
        "title": "光电产业表格",
        "mode": fmt,
    })
    check(r.status_code == 200, f"{fmt} 导出接口 200（实际 {r.status_code}: {r.text[:120]}）")
    if r.status_code != 200:
        continue
    data = r.json()
    rep = data["report"]
    check(rep["file_name"].endswith("." + ext), f"{fmt} 文件扩展名 {ext}")
    p = Path(rep["file_path"])
    check(p.exists() and p.stat().st_size > 0, f"{fmt} 文件已落盘且非空")
    check(rep["total_tables"] == 2, f"{fmt} total_tables=2（实际 {rep.get('total_tables')}）")

    if fmt == "excel":
        from openpyxl import load_workbook
        wb = load_workbook(p, data_only=True)
        check(len(wb.sheetnames) == 2, f"excel 仅 2 个工作表（实际 {wb.sheetnames}）")
        vals = []
        for ws in wb.worksheets:
            vals.extend(v for row in ws.iter_rows(values_only=True) for v in row)
        joined = " ".join(str(v) for v in vals) + " " + " ".join(wb.sheetnames)
        wb.close()
    elif fmt == "docx":
        from docx import Document
        doc = Document(p)
        text = "\n".join(par.text for par in doc.paragraphs)
        for t in doc.tables:
            for row in t.rows:
                text += "\n" + " ".join(c.text for c in row.cells)
        joined = text
    else:
        joined = p.read_text(encoding="utf-8")

    check("政策分级表" in joined and "政策文件名称" in joined, f"{fmt} 含表格内容")
    check("细分产业" in joined and "企业甲" in joined, f"{fmt} 含表格2内容")
    check("分析过程" not in joined and "推理说明" not in joined,
          f"{fmt} 不含分析/推理文字")
    check("参考资料" not in joined and "example.com" not in joined,
          f"{fmt} 不含参考资料")

# 3) 未要求类型时的默认与无表格报错
r = client.post("/api/files/export-tables", json={
    "session_id": "verify_sid", "content": "这是一段没有表格的普通文字。", "mode": "excel",
})
check(r.status_code == 400, f"无表格时返回 400（实际 {r.status_code}）")

# 4) 指定保存路径
import tempfile
with tempfile.TemporaryDirectory() as td:
    r = client.post("/api/files/export-tables", json={
        "session_id": "verify_sid", "content": ANSWER, "mode": "excel", "output_dir": td,
    })
    check(r.status_code == 200, "指定路径导出 200")
    if r.status_code == 200:
        rep = r.json()["report"]
        check(Path(rep["file_path"]).parent.samefile(td), "文件保存到指定目录")
        check(rep["rel_path"] == "", "外部路径 rel_path 为空")

print("\n==== 结果 ====")
print("全部通过" if not fails else f"失败 {len(fails)} 项: {fails}")
sys.exit(0 if not fails else 1)

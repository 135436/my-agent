# -*- coding: utf-8 -*-
"""
【所属模块】测试 · 测试数据生成（gen_fixtures）
【文件作用】在"当前项目"内生成文件解析链路的测试夹具（fixtures）。
            用户提供的 Excel（表1_江西光电产业政策汇总）由测试套件直接引用，不在此复制。
            本脚本仅生成"补充的 10 个 Excel + 若干文档"测试数据，覆盖不同格式、
            字段、数据量、空值与异常内容。
【运行方式】用当前后端同一 Python 环境运行：python tests/gen_fixtures.py
【说明】不新建虚拟环境、不引入外部服务、不产生占位数据；所有文件为真实可解析文档。
"""
import csv
import json
from pathlib import Path

from openpyxl import Workbook

HERE = Path(__file__).resolve().parent
OUT = HERE / "fixtures"
OUT.mkdir(parents=True, exist_ok=True)


def build_excels():
    """生成 10 个补充 Excel 表格（.xlsx），覆盖多场景。"""
    # 1) 单 sheet 标准表格
    wb = Workbook()
    ws = wb.active
    ws.title = "销售明细"
    ws.append(["订单号", "客户", "金额", "日期"])
    for i in range(1, 51):
        ws.append([f"SO{i:04d}", f"客户{i%7}", 100 + i * 3.5, f"2024-01-{i%28+1:02d}"])
    wb.save(OUT / "excel_01_standard.xlsx")

    # 2) 多 sheet
    wb = Workbook()
    ws1 = wb.active
    ws1.title = "华东"
    ws1.append(["城市", "营收"])
    for r in [["上海", 120], ["杭州", 90]]:
        ws1.append(r)
    ws2 = wb.create_sheet("华南")
    ws2.append(["城市", "营收"])
    for r in [["深圳", 110], ["广州", 85]]:
        ws2.append(r)
    wb.save(OUT / "excel_02_multisheet.xlsx")

    # 3) 大数据量（1200 行，测试截断）
    wb = Workbook()
    ws = wb.active
    ws.title = "大数据"
    ws.append(["序号", "随机值", "分类"])
    for i in range(1, 1201):
        ws.append([i, (i * 37) % 997, "A" if i % 2 else "B"])
    wb.save(OUT / "excel_03_large.xlsx")

    # 4) 含空值
    wb = Workbook()
    ws = wb.active
    ws.title = "空值表"
    ws.append(["姓名", "年龄", "城市", "备注"])
    ws.append(["张三", None, "北京", ""])
    ws.append([None, 30, None, "缺姓名"])
    ws.append(["李四", None, None, None])
    wb.save(OUT / "excel_04_nulls.xlsx")

    # 5) 异常内容：公式 + 特殊字符 + 换行
    wb = Workbook()
    ws = wb.active
    ws.title = "异常内容"
    ws.append(["项目", "公式", "特殊文本"])
    ws.append(["小计", "=SUM(1,2,3)", '含"引号"与\t制表'])
    ws.append(["说明", "=1/0", "第一行\n第二行"])
    wb.save(OUT / "excel_05_special.xlsx")

    # 6) 合并单元格
    wb = Workbook()
    ws = wb.active
    ws.title = "合并"
    ws.append(["部门", "Q1", "Q2"])
    ws.append(["研发", 10, 20])
    ws.merge_cells("A4:C4")
    ws["A4"] = "合计：研发中心"
    wb.save(OUT / "excel_06_merged.xlsx")

    # 7) 纯表头（无数据行）
    wb = Workbook()
    ws = wb.active
    ws.title = "仅表头"
    ws.append(["字段A", "字段B", "字段C"])
    wb.save(OUT / "excel_07_header_only.xlsx")

    # 8) 宽表（多列）
    wb = Workbook()
    ws = wb.active
    ws.title = "宽表"
    ws.append([f"列{i}" for i in range(1, 31)])
    ws.append([f"值{i}" for i in range(1, 31)])
    wb.save(OUT / "excel_08_wide.xlsx")

    # 9) 中文多字段（政策场景，模仿用户表格）
    wb = Workbook()
    ws = wb.active
    ws.title = "产业企业"
    ws.append(["细分产业", "代表企业", "所在地", "营收(亿元)"])
    rows = [
        ["LED封装", "三安光电", "厦门", 120],
        ["硅衬底LED", "晶能光电", "南昌", 45],
        ["光伏组件", "晶科能源", "上饶", 800],
    ]
    for r in rows:
        ws.append(r)
    wb.save(OUT / "excel_09_cn_industry.xlsx")

    # 10) 篡改 dimension 元数据（模拟用户表格的根因场景）
    wb = Workbook()
    ws = wb.active
    ws.title = "错误dimension"
    ws.append(["编号", "名称", "描述"])
    for i in range(1, 31):
        ws.append([i, f"项目{i}", f"这是第{i}条描述信息"])
    p = OUT / "excel_10_bad_dimension.xlsx"
    wb.save(p)
    # 直接改写 sheet xml 的 dimension ref 为 A1，制造与用户表格一致的缺陷
    import re
    import shutil
    import zipfile

    tmp = OUT / "_bad_dim_tmp.xlsx"
    with zipfile.ZipFile(p, "r") as zin, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename.startswith("xl/worksheets/") and item.filename.endswith(".xml"):
                text = data.decode("utf-8")
                text = re.sub(r'(<dimension[^>]*ref=")[^"]*(")', r"\g<1>A1\g<2>", text, count=1)
                data = text.encode("utf-8")
            zout.writestr(item, data)
    shutil.move(str(tmp), str(p))


def build_csv():
    p = OUT / "doc_11_utf8.csv"
    with p.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["编码", "语言", "值"])
        w.writerow(["UTF-8", "中文", "你好"])
        w.writerow(["UTF-8", "English", "hello"])


def build_docs():
    """生成文档类测试数据（docx/txt/md/json）。"""
    from docx import Document

    # docx：段落 + 表格
    doc = Document()
    doc.add_heading("季度分析报告", 0)
    doc.add_paragraph("本报告汇总了华东与华南区域的销售表现。")
    doc.add_paragraph("总体营收保持稳健增长。")
    t = doc.add_table(rows=1, cols=3)
    t.cell(0, 0).text = "区域"
    t.cell(0, 1).text = "营收"
    t.cell(0, 2).text = "同比"
    for row in [("华东", "210", "+12%"), ("华南", "195", "+8%")]:
        cells = t.add_row().cells
        for i, v in enumerate(row):
            cells[i].text = v
    doc.save(OUT / "doc_12_report.docx")

    # docx：空文档（仅一个空段落）
    doc2 = Document()
    doc2.save(OUT / "doc_13_empty.docx")

    # txt UTF-8
    (OUT / "doc_14_utf8.txt").write_text(
        "这是一个 UTF-8 编码的测试文本。\n包含中文、English 与数字 123。\n第二行内容。",
        encoding="utf-8",
    )

    # txt GBK
    (OUT / "doc_15_gbk.txt").write_bytes(
        "这是 GBK 编码的中文测试文本。\n用于验证编码回退逻辑。".encode("gbk")
    )

    # markdown
    (OUT / "doc_16_notes.md").write_text(
        "# 会议纪要\n\n## 议题\n- 项目进度\n- 风险点\n\n结论：按计划推进。",
        encoding="utf-8",
    )

    # json
    (OUT / "doc_17_data.json").write_text(
        json.dumps({"name": "配置", "enabled": True, "items": [1, 2, 3], "note": "中文说明"},
                   ensure_ascii=False),
        encoding="utf-8",
    )

    # 超长文本
    (OUT / "doc_18_long.txt").write_text("长文本" * 20000, encoding="utf-8")

    # 含特殊字符的 markdown
    (OUT / "doc_19_special.md").write_text(
        "# 特殊字符\n\n价格：¥100，税率 13%，符号 <>&\"' 均需保留。\n公式：E=mc^2",
        encoding="utf-8",
    )


if __name__ == "__main__":
    build_excels()
    build_csv()
    build_docs()
    files = sorted(p.name for p in OUT.iterdir())
    print(f"生成测试数据 {len(files)} 个：")
    for name in files:
        print("  -", name)

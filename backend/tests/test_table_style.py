# -*- coding: utf-8 -*-
"""验证：结构化清单表格渲染（说明行/深蓝表头/分组/层级着色/链接/置信度/汇总/冻结/筛选）。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from openpyxl import load_workbook

from app.services import file_service as fs

# 模拟报告模式输出：说明行 + 12列表头 + 大类分组 + 子类分组 + 数据行 + 汇总
ANSWER = """以下是整理结果。

说明：本表收录 2021 年至今与光电产业相关且现行有效的政策，口径为大口径。

### 政策清单

| 层级 | 政策名称 | 发文机关 | 发文字号 | 发布时间 | 有效期/状态 | 政策类别 | 光电相关核心摘要 | 涉及细分方向 | 江西落点 | 原文链接 | 置信度 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 【一、国家级】共 1 项 |  |  |  |  |  |  |  |  |  |  |  |
| 国家级 | 关于推动能源电子产业发展的指导意见 | 工信部等六部门 | 工信部联电子〔2022〕181号 | 2023-01-03 | 现行有效 | 指导意见 | 将光储端信作为主线 | 光伏, 光电子器件 | 全省 | https://www.gov.cn/zhengce/abc.htm | 高 |
| 合计：共 1 项 |  |  |  |  |  |  |  |  |  |  |  |

分析过程说明（不应进入文件）。
## 参考资料
1. [来源](https://example.com)
"""

fails = []


def check(cond, msg):
    print("PASS" if cond else "FAIL", msg)
    if not cond:
        fails.append(msg)


tables = fs.extract_markdown_tables(ANSWER)
check(len(tables) == 1, f"提取到 1 张表（实际 {len(tables)}）")
check(tables[0]["note"].startswith("说明："), f"捕获说明行 note={tables[0]['note'][:20]}")

rep = fs.build_tables_file("style_sid", ANSWER, "政策清单", "excel")
p = Path(rep["file_path"])
check(p.exists() and p.stat().st_size > 0, "文件已落盘且非空")

wb = load_workbook(p)
ws = wb.active
# R1 说明行 + R2 表头 + R3 大类分组 + R4 数据 + R5 汇总
check(ws.cell(1, 1).value.startswith("说明："), "R1 为说明行")
check(ws.cell(1, 1).font.bold, "说明行加粗")
check(ws["A2"].value == "层级" and ws["B2"].value == "政策名称", "R2 表头字段正确")
check(ws["A2"].fill.fgColor.rgb.endswith("2F5496"), f"表头深蓝填充（实际 {ws['A2'].fill.fgColor.rgb}）")
check(ws["A2"].font.color.rgb.endswith("FFFFFF"), "表头白字")
check(ws["A3"].value.startswith("【一、国家级】"), "R3 大类分组行")
check(ws["A3"].fill.fgColor.rgb.endswith("1F4E79"), f"大类分组深蓝（实际 {ws['A3'].fill.fgColor.rgb}）")
check("A3:L3" in [str(r) for r in ws.merged_cells.ranges], "大类分组整行合并")
check(ws["A4"].value == "国家级", "R4 层级数据")
check(ws["A4"].fill.fgColor.rgb.endswith("FCE4D6"), f"层级列浅橙（实际 {ws['A4'].fill.fgColor.rgb}）")
check(ws["B4"].border.left.style == "thin", "数据行有边框")
check(ws["K4"].value.startswith("https://"), "链接单元格保留 URL")
check(ws["K4"].hyperlink is not None, "链接列生成超链接")
check(ws["L4"].value == "高" and ws["L4"].font.color.rgb.endswith("375623"), "置信度高=绿色")
check(ws["A5"].value.startswith("合计"), "R5 汇总行")
check(ws["A5"].fill.fgColor.rgb.endswith("E2EFDA"), "汇总行浅绿")
check(ws.freeze_panes == "A3", f"冻结表头下方（实际 {ws.freeze_panes}）")
check(ws.auto_filter.ref == "A2:L5", f"自动筛选范围（实际 {ws.auto_filter.ref}）")
# 宽度：摘要列比层级列宽
from openpyxl.utils import column_index_from_string
w_level = ws.column_dimensions["A"].width
w_summary = ws.column_dimensions["H"].width
check(w_summary > w_level, f"摘要列宽于层级列（{w_summary} > {w_level}）")
# 字体
check(ws["B4"].font.name == "微软雅黑", f"数据字体微软雅黑（实际 {ws['B4'].font.name}）")
wb.close()

print("\n==== 结果 ====")
print("全部通过" if not fails else f"失败 {len(fails)} 项: {fails}")
sys.exit(0 if not fails else 1)

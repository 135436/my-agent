# -*- coding: utf-8 -*-
"""本次改动测试：
1) 深度研究第一段——知识库完整字段格式化与主题检索命中/未命中；
2) 报告清理——单文件删除（含路径穿越/越界防护）、按修改时间保留最近 N 个的自动清理。
"""
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import company_kb_service as ks
from app.services import file_service as fs
from app import agent

PASS = 0
FAIL = 0


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {name}")
    else:
        FAIL += 1
        print(f"  [FAIL] {name} {detail}")


def test_kb_full_format():
    print("=== 1. 知识库完整字段格式化（深度研究第一段）===")
    r = ks.lookup_company("江西沃格光电集团股份有限公司")
    check("精确命中", r["status"] == "exact", r["status"])
    full = ks.format_full_for_model(r)
    check("含完整字段标题", "全部字段" in full)
    check("含企业名称", "江西沃格光电集团股份有限公司" in full)
    # 完整版应包含精简版未列出的字段（如 邮箱 / 官网 / 参保人数 等字段行）
    for field in ("统一社会信用代码", "注册地址", "经营范围", "参保人数", "企业简介（原文）"):
        check(f"含字段：{field}", field in full)
    check("含政策关联列表", "政策/资质关联列表" in full)
    check("含可信度标注", "可信度标注" in full)

    miss = ks.lookup_company("不存在的公司XYZ123")
    check("未命中状态", miss["status"] == "not_found", miss["status"])
    miss_text = ks.format_full_for_model(miss)
    check("未命中不编造", "文档未提供" in miss_text)


def test_local_kb_block():
    print("\n=== 2. _local_kb_block 主题检索 ===")
    hit = agent._local_kb_block("江西沃格光电集团股份有限公司")
    check("公司名主题命中并给出完整字段", "全部字段" in hit and "沃格光电" in hit)
    miss = agent._local_kb_block("随便一个完全无关的话题abc")
    check("无关主题返回空串（退化为纯联网）", miss == "", repr(miss[:80]))


def test_report_delete_and_cleanup():
    print("\n=== 3. 报告删除与自动清理 ===")
    # 用临时目录替换报告目录，避免污染真实 reports
    orig_dir = fs.REPORT_DIR
    with tempfile.TemporaryDirectory() as td:
        fs.REPORT_DIR = Path(td)
        # 造 4 个报告文件，按创建顺序设置不同 mtime
        names = []
        for i in range(4):
            name = f"report_test_{i}.xlsx"
            p = fs.REPORT_DIR / name
            p.write_text("x", encoding="utf-8")
            os.utime(p, (1000 + i, 1000 + i))  # i 越大越新
            names.append(name)

        # 单文件删除
        check("删除单个报告成功", fs.delete_report(names[0]) is True)
        check("删除后文件不存在", not (fs.REPORT_DIR / names[0]).exists())
        check("重复删除返回 False", fs.delete_report(names[0]) is False)

        # 路径穿越 / 非法文件名防护
        check("拒绝路径穿越", fs.delete_report("../evil.xlsx") is False)
        check("拒绝非法扩展名", fs.delete_report("note.exe") is False)
        check("拒绝空名", fs.delete_report("") is False)

        # 自动清理：保留最近 2 个
        result = fs.cleanup_reports(keep=2)
        remaining = sorted(p.name for p in fs.REPORT_DIR.iterdir())
        check("自动清理返回 removed 列表", isinstance(result.get("removed"), list))
        check("仅保留最近 2 个", len(remaining) == 2, str(remaining))
        check("保留的是最新的两个", remaining == ["report_test_2.xlsx", "report_test_3.xlsx"], str(remaining))

        # keep=0 不清理
        before = len(list(fs.REPORT_DIR.iterdir()))
        fs.cleanup_reports(keep=0)
        check("keep=0 不清理", len(list(fs.REPORT_DIR.iterdir())) == before)
    fs.REPORT_DIR = orig_dir


def main():
    test_kb_full_format()
    test_local_kb_block()
    test_report_delete_and_cleanup()
    print(f"\n=== 结果：PASS={PASS} FAIL={FAIL} ===")
    if FAIL:
        sys.exit(1)


if __name__ == "__main__":
    main()

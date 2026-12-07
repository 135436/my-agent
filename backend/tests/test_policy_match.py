# -*- coding: utf-8 -*-
"""企业-政策确定性匹配测试（Phase 1）。

覆盖：
- 从自然语言中识别企业（含简称）；
- 51 条政策逐条输出；
- 属地/行业/门槛/证据四维字段；
- 强关联来自官方名单或政策正文点名；
- 无门槛政策可判“符合”；其他条件/营收缺失必须 unknown/待核实。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import policy_match_service as pms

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


def main():
    print("=== 1. 企业识别 ===")
    r = pms.resolve_company("晶能光电和哪些政策有关")
    check("从问句识别晶能光电", r["status"] != "not_found" and "晶能光电" in (r["company"] or {}).get("名称", ""),
          str(r))
    r = pms.resolve_company("邦力达")
    check("简称邦力达可识别", r["status"] != "not_found" and "邦力达" in (r["company"] or {}).get("名称", ""),
          str(r))
    r = pms.resolve_company("江西光电产业有哪些政策")
    check("泛问题不误判企业", r["status"] == "not_found", str(r))

    print("\n=== 2. 晶能光电：51 条逐条匹配 ===")
    m = pms.match_company("晶能光电")
    check("返回 51 条政策", m["summary"].get("total") == 51, str(m["summary"]))
    check("城市识别为南昌", m["company"].get("所属城市") == "南昌", str(m["company"].get("所属城市")))
    check("行业标签含 LED", "LED半导体照明" in (m["company"].get("行业标签") or []),
          str(m["company"].get("行业标签")))
    strong = [p for p in m["policies"] if p["结论"].startswith("强关联")]
    check("至少 1 条强关联", len(strong) >= 1, str([p["政策名称"] for p in strong]))
    check("硅衬底 LED 政策被点名为强关联",
          any("硅衬底" in p["政策名称"] for p in strong), str([p["政策名称"] for p in strong]))
    check("无门槛政策门槛判定为通过",
          any(p["门槛"]["status"] == "pass" for p in m["policies"]))
    check("有额外条件的政策门槛为 unknown",
          any(p["门槛"]["status"] == "unknown" for p in m["policies"]))
    check("晶能不在官方名单中", not any("官方公示名单" in p["结论"] for p in m["policies"]))
    check("晶能至少有政策按条件符合", any(p["结论"].startswith("符合") for p in m["policies"]))
    check("企业补充页营收已进入档案", m["company"].get("年营收_万元") == 55000.0,
          str(m["company"].get("年营收_万元")))
    check("企业补充页专利数已进入档案", m["company"].get("专利数") == 262,
          str(m["company"].get("专利数")))
    check("企业补充页高企标记已进入档案", m["company"].get("高新技术企业") is True,
          str(m["company"].get("高新技术企业")))

    print("\n=== 3. 其他龙头企业 ===")
    m = pms.match_company("木林森")
    check("木林森识别为吉安", m["company"].get("所属城市") == "吉安", str(m["company"].get("所属城市")))
    check("木林森含 LED 标签", "LED半导体照明" in (m["company"].get("行业标签") or []),
          str(m["company"].get("行业标签")))
    check("木林森有政策正文点名", any(p["结论"].startswith("强关联") for p in m["policies"]))

    m = pms.match_company("晶科能源")
    check("晶科能源含光伏标签", "光伏" in (m["company"].get("行业标签") or []),
          str(m["company"].get("行业标签")))
    check("晶科能源有强关联", any(p["结论"].startswith("强关联") for p in m["policies"]))
    official = [p for p in m["policies"] if "官方公示名单" in p["结论"]]
    check("晶科命中官方光伏规范名单", bool(official),
          str([p["政策名称"] for p in official]))
    check("官方名单只按法人全称匹配",
          bool(official) and official[0]["证据"].get("关联主体层级") == "法人",
          str(official[0]["证据"] if official else None))

    m = pms.match_company("凤凰光学")
    check("凤凰光学含光学标签", "光学元件与镜头" in (m["company"].get("行业标签") or []),
          str(m["company"].get("行业标签")))
    check("凤凰光学不被误标为光伏", "光伏" not in (m["company"].get("行业标签") or []),
          str(m["company"].get("行业标签")))

    print("\n=== 4. 规划类/属地边界 ===")
    m = pms.match_company("晶能光电")
    planning = [p for p in m["policies"]
                if any(w in (p.get("政策类别") or "") for w in ("规划", "行动方案", "指导意见", "目录"))
                and p["属地"].get("status") == "pass"
                and p["行业"].get("status") == "pass"
                and not p["结论"].startswith(("强关联", "已失效"))]
    check("规划类政策不输出“符合”",
          bool(planning) and all(p["结论"].startswith("方向相关") for p in planning),
          str([(p["政策名称"], p["结论"]) for p in planning[:3]]))
    j = pms._jurisdiction_status(
        {"层级": "省级", "适用区域省份": "江西省"},
        {"所属省份": "广东省", "所属城市": "深圳"},
    )
    check("外省企业不因政策适用江西而通过省级属地", j["status"] == "fail", str(j))

    print("\n=== 5. 第一段格式化 ===")
    text = pms.format_policy_match_for_model("晶能光电")
    check("含企业档案", "【企业档案（数据库" in text)
    check("企业档案用表格展示", "| 项目 | 内容 |" in text and "| 字段 | 内容 |" in text)
    check("政策匹配结果用表格展示", "| 结论 | 政策名称 |" in text)
    check("不逐条列举不适用/已失效", "不适用（" not in text and "已失效（" not in text)
    check("含数据缺口", "【数据缺口" in text and "官方公示名单" in text)

    print(f"\n=== 结果：PASS={PASS} FAIL={FAIL} ===")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())

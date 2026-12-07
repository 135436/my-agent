# -*- coding: utf-8 -*-
"""政策知识库测试：数据完整、企业-政策关联（直接/间接严格区分）、政策查询、格式化、失效政策标记。"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import policy_kb_service as pk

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
    print("=== 1. 数据完整性 ===")
    kb = pk.load_kb()
    stats = pk.kb_stats()
    check("政策数=51", stats.get("政策总数") == 51, str(stats.get("政策总数")))
    check("企业数=113", stats.get("企业总数") == 113, str(stats.get("企业总数")))
    check("直接关联>0", stats.get("直接关联数", 0) > 0, str(stats.get("直接关联数")))
    check("间接关联>0", stats.get("间接关联数", 0) > 0, str(stats.get("间接关联数")))
    check("三条硬字段", all(k in kb for k in ("政策", "企业", "直接关联", "间接关联")))
    # 政策必填字段
    p0 = kb["政策"][0]
    for f in ("政策名称", "发文机关", "发文字号", "发布时间", "有效期/状态",
              "光电相关核心摘要", "涉及细分方向", "江西落点", "原文链接", "置信度"):
        check(f"政策字段存在:{f}", f in p0)
    # 失效政策正确标记
    not_current = [p for p in kb["政策"] if not p["现行有效"]]
    check("失效/到期政策被标记", len(not_current) >= 3, str(len(not_current)))
    check("现行政策=48", len(pk.policy_list(current_only=True)) == 48,
          str(len(pk.policy_list(current_only=True))))

    print("\n=== 2. 企业查政策（直接关联）===")
    r = pk.lookup_company_policies("晶能光电")
    check("晶能光电命中", r["status"] in ("exact", "fuzzy"), r["status"])
    v = r["matches"][0]
    direct = v["直接关联政策"]
    check("晶能光电有直接关联政策", len(direct) >= 1, str(len(direct)))
    check("直接关联指向硅衬底LED行动方案", any("硅衬底LED" in d["政策名称"] for d in direct))
    check("直接关联含证据强度和依据", all("关联依据" in d and "关联类型" in d for d in direct))

    r2 = pk.lookup_company_policies("凤凰光学")
    d2 = r2["matches"][0]["直接关联政策"]
    check("凤凰光学至少两条直接关联", len(d2) >= 2, str(len(d2)))

    print("\n=== 3. 间接关联严格区分 ===")
    # 间接关联的关联类型必须明确写"非政策点名"
    check("间接关联标注非点名", all("非政策点名" in i["关联类型"] for i in kb["间接关联"]))
    # 直接关联与间接关联不应重复同一（企业,政策）对
    dpairs = {(d["企业名称"], d["政策行号"]) for d in kb["直接关联"]}
    ipairs = {(i["企业名称"], i["政策行号"]) for i in kb["间接关联"]}
    check("直接/间接无重复对", not (dpairs & ipairs), str(len(dpairs & ipairs)))

    print("\n=== 4. 政策查企业 ===")
    pr = pk.lookup_policy_companies("关于推进现代光学产业发展的实施意见")
    check("政策命中", pr["status"] in ("exact", "fuzzy"), pr["status"])
    names = pr["policies"][0]["直接点名企业"]
    check("政策点名凤凰光学", any("凤凰光学" in n for n in names), str(names))
    check("政策点名宇瞳光学", any("宇瞳" in n for n in names), str(names))

    print("\n=== 4b. 自然语言企业名提取 ===")
    ext = pk.extract_company_name("晶能光电和哪些政策有关")
    check("提取晶能光电全称", ext and "晶能光电" in ext[0], str(ext))
    check("提取凤凰光学", any("凤凰光学" in x for x in pk.extract_company_name("凤凰光学有哪些扶持政策")))
    rn = pk.lookup_company_policies("晶能光电和哪些政策有关", limit=1)
    check("自然语言问句命中企业", rn["status"] in ("exact", "fuzzy") and bool(rn["matches"]), rn["status"])

    print("\n=== 5. 未命中不编造 ===")
    miss = pk.lookup_company_policies("不存在的宇宙公司zzz999")
    check("未命中返回not_found", miss["status"] == "not_found", miss["status"])
    check("未命中无matches", not miss["matches"])

    print("\n=== 6. 格式化文本 ===")
    fmt = pk.format_company_for_model(r)
    check("格式含企业名称", "晶能光电" in fmt)
    check("格式区分直接关联", "【直接关联】" in fmt)
    check("格式区分间接关联", "【方向/区域层面间接关联】" in fmt)
    check("格式含不编造声明", "不得编造" in fmt)
    fmt_miss = pk.format_company_for_model(miss)
    check("未命中格式说明", "未检索到该公司" in fmt_miss and "不做推测" in fmt_miss)
    plist = pk.format_policy_list_for_model(pk.policy_list(level="国家级"))
    check("政策清单含国家级", "国家级" in plist and "政策名称" not in plist.splitlines()[0])

    print("\n=== 7. 深度模式第一段双表注入 ===")
    from app import agent
    block = agent._local_kb_block("晶能光电")
    check("本地块命中非空", bool(block), "empty")
    check("含企业名录表", "企业名录表" in block)
    check("含政策清单表", "政策清单表" in block)
    check("含企业问答强制规则", "企业问答强制规则" in block)
    check("规则要求结合两表", "企业名录表" in block and "政策清单表" in block and "不得编造" in block)
    check("规则附于资料之前", block.find("企业问答强制规则") < block.find("【企业档案（数据库"))
    blank = agent._local_kb_block("完全无关的xyz主题999")
    check("未命中返回空串", blank == "", repr(blank[:40]))

    print(f"\n=== 结果：PASS={PASS} FAIL={FAIL} ===")
    if FAIL:
        sys.exit(1)


if __name__ == "__main__":
    main()

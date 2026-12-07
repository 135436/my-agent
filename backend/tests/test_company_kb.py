# -*- coding: utf-8 -*-
"""企业知识库检索测试：精确/别名/模糊/未命中/政策字段/格式化文本/HTTP接口。"""
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import company_kb_service as ks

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
    print("=== 1. 知识库加载与元信息 ===")
    kb = ks.load_kb()
    stats = ks.kb_stats()
    check("企业总数>=2289", stats.get("企业总数", 0) >= 2289, str(stats.get("企业总数")))
    check("有政策线索企业>0", stats.get("有政策/资质线索的企业数", 0) > 0)
    check("政策条目>0", stats.get("政策关联条目总数", 0) > 0)
    check("含数据来源局限说明", len(stats.get("数据来源与局限", [])) >= 4)

    print("\n=== 2. 精确匹配 ===")
    r = ks.lookup_company("江西邦力达科技股份有限公司")
    check("全称精确命中", r["status"] == "exact", r["status"])
    c = r["matches"][0]
    check("返回名称一致", c["名称"] == "江西邦力达科技股份有限公司")
    check("基本信息非空", len(c["基本信息"]) >= 30)
    check("政策关联非空", len(c["政策关联"]) >= 1)
    check("产业链定位存在", c["产业链定位"] not in (None, ""))
    check("文档来源位置存在", "第" in c["文档来源位置"])

    print("\n=== 3. 别名匹配（曾用名/简称） ===")
    r2 = ks.lookup_company("江西邦力达电子科技有限公司")  # 曾用名
    check("曾用名别名命中", r2["status"] in ("alias", "exact", "fuzzy"), r2["status"])
    check("别名指向同一企业", r2["matches"][0]["名称"] == "江西邦力达科技股份有限公司")

    print("\n=== 4. 政策关联5字段完整性（抽样全部有线索企业） ===")
    req = ["政策名称", "关联依据", "适用范围或条件", "关键内容摘要", "文档来源位置"]
    bad = 0
    total = 0
    for comp in kb["企业"]:
        for p in comp["政策关联"]:
            total += 1
            if any(k not in p or not p[k] for k in req):
                bad += 1
    check(f"全部政策条目含5字段({total}条)", bad == 0, f"缺失{bad}条")
    check("适用范围均为文档未提供(不编造)",
          all(p["适用范围或条件"] == "文档未提供"
              for comp in kb["企业"] for p in comp["政策关联"]))

    print("\n=== 5. 未命中与缺失标注 ===")
    r3 = ks.lookup_company("某某不存在的光电集团有限公司")
    check("未命中状态", r3["status"] == "not_found", r3["status"])
    check("未命中不返回matches", r3["matches"] == [])
    check("未命中提示含文档未提供", "文档未提供" in r3["hint"])
    # 无政策线索的企业
    nopolicy = [c for c in kb["企业"] if not c["政策关联"]]
    check("存在无政策线索企业", len(nopolicy) > 0)
    check("无政策企业有说明标注", all(c["政策说明"] for c in nopolicy))

    print("\n=== 6. 模糊匹配与名称联想 ===")
    r4 = ks.lookup_company("沃格光电")
    check("模糊/别名命中沃格光电", len(r4["matches"]) >= 1 and "沃格光电" in r4["matches"][0]["名称"], r4["status"])
    sugg = ks.search_names("邦力达", limit=5)
    check("名称联想返回结果", len(sugg) >= 1, str(sugg))

    print("\n=== 7. 格式化文本（供模型注入） ===")
    txt = ks.format_for_model(r)
    for kw in ["企业名称", "基本信息", "政策/资质关联列表", "文档来源位置", "需确认"]:
        check(f"格式化文本含[{kw}]", kw in txt)
    txt_nf = ks.format_for_model(r3)
    check("未命中文本含文档未提供", "文档未提供" in txt_nf)

    print("\n=== 8. HTTP 接口（TestClient） ===")
    from fastapi.testclient import TestClient
    from app.main import app
    client = TestClient(app)
    resp = client.post("/api/company/lookup", json={"name": "江西邦力达科技股份有限公司"})
    check("POST /lookup 200", resp.status_code == 200, str(resp.status_code))
    check("/lookup 返回exact", resp.json().get("status") == "exact")
    resp2 = client.get("/api/company/stats")
    check("GET /stats 200", resp2.status_code == 200)
    check("/stats 企业总数>=2289", resp2.json().get("企业总数", 0) >= 2289)
    resp3 = client.post("/api/company/lookup-text", json={"name": "晶能光电股份有限公司"})
    check("POST /lookup-text 200", resp3.status_code == 200)
    check("/lookup-text 文本含政策名称", "政策名称" in resp3.json().get("text", ""))
    resp4 = client.get("/api/company/search", params={"keyword": "合力泰"})
    check("GET /search 200", resp4.status_code == 200)
    check("/search 返回候选", len(resp4.json().get("names", [])) >= 1)

    print(f"\n===== 结果：PASS={PASS} FAIL={FAIL} =====")
    if FAIL:
        sys.exit(1)


if __name__ == "__main__":
    main()

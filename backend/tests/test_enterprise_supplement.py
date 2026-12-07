# -*- coding: utf-8 -*-
"""企业名单扩量专项测试：验证来源分类、企业 site: 定向、细分子查询、专项补搜聚合去重达标即止。

用确定性 mock（adapter + search_and_read）避免真实网络波动，聚焦本轮 P1-4/P1-5/P1-6 逻辑。
用法：python tests/test_enterprise_supplement.py
"""
import asyncio
import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import agent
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


# ---------- 1. 来源分类与识别（P1-4） ----------
ss.load_sources()
check("新增企业名录分类", ss.CATEGORY_LABELS.get("directory") == "企业名录/协会")
check("新增财经媒体分类", ss.CATEGORY_LABELS.get("finance_media") == "财经媒体")
check("信通院来源可识别", (ss.match_authority("https://www.caict.ac.cn/r") or {}).get("category") == "directory")
check("证券时报来源可识别", (ss.match_authority("https://www.stcn.com/a") or {}).get("category") == "finance_media")
check("企业源域名可取", len(ss.authority_domains(categories=["directory", "finance_media"], limit=5)) >= 3)


# ---------- 2. Mock adapter ----------
class FakeAdapter:
    """按 system 提示词内容返回不同的确定性文本，模拟"规划/缺口/综合"。"""

    async def generate_stream(self, conv, tools):
        sys_text = conv[0].get("content", "") if conv else ""
        if "细分方向" in sys_text:
            text = "LED芯片\n光伏组件\n光通信器件\n激光设备"
        elif "研究规划助手" in sys_text:
            text = "产业现状\n龙头企业名单\n政策支持\n发展数据\n争议风险"
        elif "研究质量审查员" in sys_text:
            text = ""
        else:
            text = "测试报告正文。"
        yield {"type": "content", "text": text}


# ---------- 3. plan_enterprise_queries 生成细分定向查询（P1-6） ----------
async def test_plan():
    qs = await agent.plan_enterprise_queries("江西光电产业", FakeAdapter())
    check("企业子查询已生成", len(qs) >= 6, f"count={len(qs)}")
    check("含LED方向定向", any("LED" in q and "名单" in q for q in qs), f"{qs[:3]}")
    check("每方向含名单/龙头/园区三类", any("生产企业" in q for q in qs) and any("龙头" in q for q in qs) and (any("园区" in q for q in qs) or any("产业园" in q for q in qs)))
    check("查询无重复", len(qs) == len(set(qs)))


# ---------- 4. 专项补搜聚合：URL 去重 + 达标即止（P1-6） ----------
async def test_supplement():
    # mock search_and_read：每次返回 5 条带 URL 的"来源"，其中部分 URL 重复
    call_count = {"n": 0}

    def fake_search(q, top_k, fetch_n, max_chars):
        call_count["n"] += 1
        idx = call_count["n"]
        srcs = []
        for j in range(5):
            # 用 idx+j 作为公司序号，但 URL 用全局重复池（制造跨查询重复）
            uid = (idx + j) % 9
            srcs.append({"title": f"企业{uid}", "url": f"https://example.com/co/{uid}",
                         "authoritative": False, "authority_label": "普通来源", "authority_name": ""})
        return f"检索内容 {q}", srcs

    dossier_parts, sources, seen = [], [], set()
    with mock.patch.object(agent, "search_and_read", side_effect=fake_search), \
         mock.patch.object(agent, "plan_enterprise_queries", return_value=[f"查询{i}" for i in range(12)]):
        events = []
        async for ev in agent._enterprise_supplement("江西光电产业企业名单", FakeAdapter(), dossier_parts, sources, seen, 8):
            events.append(ev)

    unique_urls = {s["url"] for s in sources}
    check("补搜产生了检索事件", len(events) >= 1, f"events={len(events)}")
    check("按URL全局去重", len(sources) == len(unique_urls), f"sources={len(sources)} unique={len(unique_urls)}")
    check("来源数受去重池限制(<原始累计)", len(sources) <= 9, f"sources={len(sources)}")
    check("来源带URL可追溯", all(s.get("url") for s in sources))
    check("dossier段含企业专项标记", any("企业专项检索" in p for p in dossier_parts))


async def main():
    await test_plan()
    await test_supplement()
    print(f"\n结果：{passed} PASS / {failed} FAIL")
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())

# -*- coding: utf-8 -*-
"""深度检索规则测试（规则变更 2026-11-25）：
旧规则：无结果即回一句「未搜索到相关信息」并跳过模型综合。
新规则：未直接命中不得立即放弃，须继续深入检索（换角度补搜）并综合现有数据判断，
        只有深入后仍无可靠依据才如实说明依据不足。

测试点：
1) 三个模式提示词含新的 DEEP_SEARCH_GUIDANCE，且不再含旧的单句兜底约束；
2) _has_usable_search_data 对占位/有效资料判定正确（仍作为"是否需要补搜"的依据）；
3) run_report / run_deep_research 无结果时：触发深度补搜(web_search_retry)、
   仍进入模型综合、不再直接输出旧的短句兜底；
4) 有有效结果时仍正常走综合，不触发补搜。
"""
import asyncio
import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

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


class CountingAdapter:
    """统计 generate_stream 调用次数，供检查是否进入模型综合/补搜。"""

    def __init__(self):
        self.calls = 0
        self.prompts = []

    async def generate_stream(self, conv, tools):
        self.calls += 1
        if conv and conv[0].get("role") == "system":
            self.prompts.append(conv[0].get("content", ""))
        # 规划/缺口/补搜关键词生成返回关键词行；综合返回固定正文
        yield {"type": "content", "text": "关键词A\n关键词B\n关键词C"}


def collect_events(agen):
    events = []

    async def _run():
        async for ev in agen:
            events.append(ev)

    asyncio.run(_run())
    return events


def tokens(events):
    return "".join(
        e.split("data: ", 1)[1].strip().strip('"')
        for e in events
        if "event: token" in e
    )


def has_tool(events, name):
    return any(f'"name": "{name}"' in e or f'"name":"{name}"' in e for e in events)


def test_prompts():
    print("=== 1. 提示词约束（新规则）===")
    for name in ("SYSTEM_PROMPT", "REPORT_SYSTEM_PROMPT", "RESEARCH_SYSTEM_PROMPT"):
        p = getattr(agent, name)
        check(f"{name} 含深度检索约束", "不得立即回复" in p and "换一个检索策略" not in p and "继续深入检索" in p)
        check(f"{name} 不再含旧单句兜底", agent.INSUFFICIENT_REPLY in p and "只回复一句" not in p)
    check("新规则提示词含『依据不足』说明", "依据不足" in agent.SYSTEM_PROMPT
          or agent.INSUFFICIENT_REPLY in agent.SYSTEM_PROMPT)


def test_has_usable():
    print("\n=== 2. 可用信息判定 ===")
    check("空来源+占位资料→无可用", not agent._has_usable_search_data(
        ["### 子问题：x\n未找到相关结果。"], []))
    check("检索失败占位→无可用", not agent._has_usable_search_data(
        ["### 子问题：x\n检索失败: timeout"], []))
    check("有真实来源→有可用", agent._has_usable_search_data(
        ["### 子问题：x\n未找到相关结果。"], [{"title": "t", "url": "http://x"}]))
    check("有实质正文→有可用", agent._has_usable_search_data(
        ["### 子问题：x\n2026年江西光电产业产值达万亿。"], []))
    check("全空→无可用", not agent._has_usable_search_data([], []))


def test_report_no_result():
    print("\n=== 3. run_report 无结果：深度补搜 + 仍综合 ===")
    adapter = CountingAdapter()
    messages = [{"role": "user", "content": "某主题", "topic": "某主题"}]
    with mock.patch.object(agent, "search_and_read", return_value=("未找到相关结果。", [])):
        events = collect_events(agent.run_report(messages, None, adapter))
    txt = tokens(events)
    check("触发深度补搜(web_search_retry)", has_tool(events, "web_search_retry"))
    check("不再输出旧短句兜底", "未搜索到相关信息" not in txt, txt[:120])
    check("仍进入模型综合（有正文）", "关键词A" in txt or "关键词B" in txt, txt[:120])
    check("写入 assistant 消息", messages[-1]["role"] == "assistant")


def test_deep_no_result():
    print("\n=== 4. run_deep_research 无结果：深度补搜 + 仍综合 ===")
    adapter = CountingAdapter()
    topic = "完全无关的xyz主题999"  # 确保本地两库不命中
    messages = [{"role": "user", "content": topic, "topic": topic}]
    with mock.patch.object(agent, "search_and_read", return_value=("未找到相关结果。", [])):
        events = collect_events(agent.run_deep_research(messages, None, adapter))
    txt = tokens(events)
    check("触发深度补搜(web_search_retry)", has_tool(events, "web_search_retry"))
    check("不再输出旧短句兜底", "未搜索到相关信息" not in txt, txt[:120])
    check("仍进入模型综合", "关键词A" in txt or "关键词B" in txt, txt[:160])


def test_report_with_result():
    print("\n=== 5. 有有效结果：正常综合、不补搜 ===")
    adapter = CountingAdapter()
    messages = [{"role": "user", "content": "某主题", "topic": "某主题"}]
    src = {"title": "官方发布", "url": "http://gov.cn/x", "authoritative": True,
           "authority_label": "政府官网"}
    with mock.patch.object(agent, "search_and_read", return_value=("真实正文内容。", [src])):
        events = collect_events(agent.run_report(messages, None, adapter))
    txt = tokens(events)
    check("未触发深度补搜", not has_tool(events, "web_search_retry"))
    check("含模型综合文本", "关键词A" in txt or "关键词B" in txt, txt[:120])


def main():
    test_prompts()
    test_has_usable()
    test_report_no_result()
    test_deep_no_result()
    test_report_with_result()
    print(f"\n=== 结果：PASS={PASS} FAIL={FAIL} ===")
    if FAIL:
        sys.exit(1)


if __name__ == "__main__":
    main()

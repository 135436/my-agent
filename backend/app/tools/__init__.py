"""
【所属模块】联网工具层（Tools）
【文件作用】定义并分发平台的联网工具（搜索 + 抓取），以 function-calling 形式交给模型自主调用。
【核心功能】
  - OPENAI_TOOLS / ANTHROPIC_TOOLS：两套工具定义（web_search、web_fetch），分别适配 OpenAI 与 Anthropic 格式。
  - get_tools_for_provider(provider)：按厂商返回对应工具定义。
  - execute_tool(call)：根据模型返回的 tool_call 执行对应工具（web_search / web_fetch）并返回文本结果。
  - search_and_read：深度检索核心（搜索 + 自动抓取 Top 结果正文 + 去重），供 agent 做深度研究/报告。
【依赖关系】
  - 依赖：tools.web.web_search / web_fetch / search_and_read（工具具体实现）
  - 被依赖：agent.py（注入工具定义、执行工具、深度检索编排）
"""
import os

from .web import web_search, web_fetch, search_and_read

# OpenAI 兼容工具定义（function calling）
OPENAI_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": "当需要获取实时、最新或不确定信息时，使用此工具在互联网上搜索，返回相关网页标题、链接与摘要。",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string", "description": "搜索关键词"}},
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "web_fetch",
            "description": "抓取指定网页链接并提取其正文文本内容，用于深入阅读搜索结果。",
            "parameters": {
                "type": "object",
                "properties": {"url": {"type": "string", "description": "要抓取的网页 URL"}},
                "required": ["url"],
            },
        },
    },
]

# Anthropic 工具定义（input_schema）
ANTHROPIC_TOOLS = [
    {
        "name": "web_search",
        "description": "当需要获取实时、最新或不确定信息时，使用此工具在互联网上搜索，返回相关网页标题、链接与摘要。",
        "input_schema": {
            "type": "object",
            "properties": {"query": {"type": "string", "description": "搜索关键词"}},
            "required": ["query"],
        },
    },
    {
        "name": "web_fetch",
        "description": "抓取指定网页链接并提取其正文文本内容，用于深入阅读搜索结果。",
        "input_schema": {
            "type": "object",
            "properties": {"url": {"type": "string", "description": "要抓取的网页 URL"}},
            "required": ["url"],
        },
    },
]


def get_tools_for_provider(provider: str = "openai"):
    return ANTHROPIC_TOOLS if provider == "anthropic" else OPENAI_TOOLS


TOOLS = OPENAI_TOOLS


def execute_tool(call: dict, search_api_key: str = None) -> str:
    """根据模型返回的 tool_call 执行对应工具并返回文本结果。

    search_api_key：访客自填的博查 Key（可选），只随本次请求使用，不落盘。
    """
    name = call.get("name")
    args = call.get("arguments", {}) or {}
    if name == "web_search":
        return web_search(args.get("query", ""), bocha_key=search_api_key)
    if name == "web_fetch":
        return web_fetch(args.get("url", ""))
    return f"未知工具: {name}"

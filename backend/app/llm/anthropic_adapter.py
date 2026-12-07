"""
【所属模块】模型适配层 · Anthropic 适配器（LLM Adapter / Anthropic）
【文件作用】对接 Anthropic Claude 系列模型，支持 tool_use 的流式解析。
【核心功能】
  - to_anthropic(messages)：将统一内部消息转换为 Anthropic Messages API 格式（system 单独抽取，tool 结果合并进 user）。
  - AnthropicAdapter.generate_stream()：以流式方式调用 api.anthropic.com/v1/messages，解析 text_delta 与 input_json_delta，统一产出 content / tool_call 事件。
【依赖关系】
  - 依赖：llm.base.BaseAdapter、httpx、json
  - 被依赖：llm.__init__.build_adapter（provider=="anthropic" 时返回本适配器）、agent.py
"""
import json

import httpx

from .base import BaseAdapter


def to_anthropic(messages):
    """将统一内部消息转换为 Anthropic Messages API 格式。"""
    system = None
    conv = []
    for m in messages:
        role = m.get("role")
        if role == "system":
            system = (system + "\n" if system else "") + m.get("content", "")
            continue
        if role == "tool":
            block = {"type": "tool_result", "tool_use_id": m["tool_call_id"], "content": m.get("content", "")}
            if conv and conv[-1]["role"] == "user":
                conv[-1]["content"].append(block)
            else:
                conv.append({"role": "user", "content": [block]})
            continue
        if role == "assistant" and m.get("tool_calls"):
            blocks = []
            if m.get("content"):
                blocks.append({"type": "text", "text": m["content"]})
            for tc in m["tool_calls"]:
                blocks.append({"type": "tool_use", "id": tc["id"], "name": tc["name"], "input": tc.get("arguments", {})})
            conv.append({"role": "assistant", "content": blocks})
        else:
            conv.append({"role": role, "content": [{"type": "text", "text": m.get("content", "")}]})
    return system, conv


class AnthropicAdapter(BaseAdapter):
    async def generate_stream(self, messages, tools):
        system, conv = to_anthropic(messages)
        extra = getattr(self.cfg, "extra", {}) or {}
        max_tokens = int(extra.get("max_tokens") or 8192)
        payload = {"model": self.cfg.model, "messages": conv, "max_tokens": max_tokens, "stream": True}
        self.last_finish_reason = None
        if system:
            payload["system"] = system
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = {"type": "auto"}

        headers = {
            "x-api-key": self.cfg.api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }
        # 尊重配置里的 base_url（支持代理/中转网关），默认官方地址
        base = (getattr(self.cfg, "base_url", "") or "https://api.anthropic.com").rstrip("/")
        url = base + "/messages" if base.endswith("/v1") else base + "/v1/messages"
        async with httpx.AsyncClient() as client:
            async with client.stream(
                "POST", url, headers=headers, json=payload, timeout=120
            ) as r:
                # 非 2xx 必须显式抛出，否则会被当成"正常空流"静默吞掉
                if r.status_code != 200:
                    try:
                        body = await r.aread()
                        detail = body.decode("utf-8", "ignore")[:500]
                    except Exception:
                        detail = ""
                    raise RuntimeError(
                        f"模型接口返回 HTTP {r.status_code}：{detail}"
                    )
                blocks: dict = {}
                cur = None
                async for line in r.aiter_lines():
                    if not line or not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    try:
                        obj = json.loads(data)
                    except Exception:
                        continue
                    # Anthropic 会在流中返回 {"type":"error",...}
                    if obj.get("type") == "error":
                        err = obj.get("error", {})
                        raise RuntimeError(
                            f"模型接口错误：{err.get('type', '')} {err.get('message', '')}"
                        )
                    etype = obj.get("type")
                    if etype == "content_block_start":
                        d = obj.get("delta", {})
                        if d.get("type") == "tool_use":
                            cur = {"id": d.get("id"), "name": d.get("name"), "input": ""}
                            blocks[obj["index"]] = cur
                    elif etype == "content_block_delta":
                        d = obj.get("delta", {})
                        if d.get("type") == "text_delta":
                            yield {"type": "content", "text": d.get("text", "")}
                        elif d.get("type") == "input_json_delta":
                            if cur is not None:
                                cur["input"] += d.get("partial_json", "")
                    elif etype == "content_block_stop":
                        cur = None
                    elif etype == "message_delta":
                        reason = (obj.get("delta") or {}).get("stop_reason")
                        if reason:
                            self.last_finish_reason = reason
                for idx in sorted(blocks):
                    b = blocks[idx]
                    try:
                        args = json.loads(b["input"] or "{}")
                    except Exception:
                        args = {}
                    if b.get("name"):
                        yield {
                            "type": "tool_call",
                            "call": {"id": b["id"], "name": b["name"], "arguments": args},
                        }

"""
【所属模块】模型适配层 · OpenAI 兼容适配器（LLM Adapter / OpenAI）
【文件作用】对接所有提供 OpenAI Chat Completions 兼容接口的厂商：OpenAI、DeepSeek、通义千问、Kimi、Moonshot 等。
【核心功能】
  - to_openai_messages(messages)：将统一内部消息转换为 OpenAI 消息格式（含 tool_calls）。
  - OpenAIAdapter.generate_stream()：以流式方式调用 `{base_url}/chat/completions`，解析 SSE 增量文本与分片 tool_calls，统一产出 content / tool_call 事件。
【依赖关系】
  - 依赖：llm.base.BaseAdapter、httpx、json
  - 被依赖：llm.__init__.build_adapter（provider!="anthropic" 时返回本适配器）、agent.py
"""
import json

import httpx

from .base import BaseAdapter


def to_openai_messages(messages):
    """将统一内部消息转换为 OpenAI Chat Completions 消息格式。"""
    out = []
    for m in messages:
        role = m.get("role")
        if role == "system":
            out.append({"role": "system", "content": m.get("content", "")})
        elif role == "user":
            out.append({"role": "user", "content": m.get("content", "")})
        elif role == "assistant":
            msg = {"role": "assistant"}
            c = m.get("content")
            msg["content"] = c if c else None
            tcs = m.get("tool_calls")
            if tcs:
                msg["tool_calls"] = [
                    {
                        "id": tc["id"],
                        "type": "function",
                        "function": {
                            "name": tc["name"],
                            "arguments": json.dumps(tc.get("arguments", {}), ensure_ascii=False),
                        },
                    }
                    for tc in tcs
                ]
            out.append(msg)
        elif role == "tool":
            out.append({"role": "tool", "tool_call_id": m["tool_call_id"], "content": m.get("content", "")})
    return out


class OpenAIAdapter(BaseAdapter):
    async def generate_stream(self, messages, tools):
        extra = getattr(self.cfg, "extra", {}) or {}
        payload = {
            "model": self.cfg.model,
            "messages": to_openai_messages(messages),
            "stream": True,
            "temperature": extra.get("temperature", 0.7),
        }
        if extra.get("max_tokens"):
            payload["max_tokens"] = int(extra["max_tokens"])
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        self.last_finish_reason = None

        headers = {
            "Authorization": f"Bearer {self.cfg.api_key}",
            "Content-Type": "application/json",
        }
        async with httpx.AsyncClient() as client:
            async with client.stream(
                "POST",
                f"{self.cfg.base_url}/chat/completions",
                headers=headers,
                json=payload,
                timeout=120,
            ) as r:
                # 非 2xx（如 401 鉴权失败、429 限流、404 地址错误）必须显式抛出，
                # 否则会被当成"正常空流"静默吞掉，导致前端只收到空白回答。
                if r.status_code != 200:
                    try:
                        body = await r.aread()
                        detail = body.decode("utf-8", "ignore")[:500]
                    except Exception:
                        detail = ""
                    raise RuntimeError(
                        f"模型接口返回 HTTP {r.status_code}：{detail}"
                    )
                tool_calls: dict = {}
                async for line in r.aiter_lines():
                    if not line or not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        obj = json.loads(data)
                    except Exception:
                        continue
                    # 部分兼容接口会在流中返回 {"error": {...}}，需捕获并抛出
                    if obj.get("error"):
                        raise RuntimeError(f"模型接口错误：{obj['error']}")
                    choice = (obj.get("choices") or [{}])[0]
                    if choice.get("finish_reason"):
                        self.last_finish_reason = choice["finish_reason"]
                    delta = choice.get("delta", {})
                    if delta.get("content"):
                        yield {"type": "content", "text": delta["content"]}
                    for tc in delta.get("tool_calls") or []:
                        idx = tc.get("index", 0)
                        slot = tool_calls.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                        if tc.get("id"):
                            slot["id"] = tc["id"]
                        fn = tc.get("function", {})
                        if fn.get("name"):
                            slot["name"] = fn["name"]
                        if fn.get("arguments"):
                            slot["arguments"] += fn["arguments"]
                for idx in sorted(tool_calls):
                    slot = tool_calls[idx]
                    try:
                        args = json.loads(slot["arguments"] or "{}")
                    except Exception:
                        args = {}
                    if slot["name"]:
                        yield {
                            "type": "tool_call",
                            "call": {"id": slot["id"], "name": slot["name"], "arguments": args},
                        }

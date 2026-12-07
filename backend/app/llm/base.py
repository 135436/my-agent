"""
【所属模块】模型适配层 · 抽象基类（LLM Adapter / Base）
【文件作用】定义所有厂商适配器必须实现的统一接口，使上层（agent.py）无需关心具体厂商细节。
【核心功能】
  - BaseAdapter(ABC)：抽象基类，构造时保存 ModelConfig。
  - generate_stream(messages, tools) 抽象方法：输入统一内部消息列表与工具定义，作为异步生成器产出
    {"type":"content","text":...}（流式文本增量）或 {"type":"tool_call","call":{id,name,arguments}}（模型请求的工具调用）。
【依赖关系】
  - 依赖：models.ModelConfig、abc
  - 被依赖：llm.openai_adapter / llm.anthropic_adapter 继承本基类；agent.py 通过基类接口调用
"""
from abc import ABC, abstractmethod

from ..models import ModelConfig


class BaseAdapter(ABC):
    def __init__(self, cfg: ModelConfig):
        self.cfg = cfg
        # 最近一次流式生成的结束原因（length / max_tokens / stop / ...）
        self.last_finish_reason = None

    @abstractmethod
    async def generate_stream(self, messages, tools):
        raise NotImplementedError

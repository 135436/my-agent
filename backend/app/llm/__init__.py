"""
【所属模块】模型适配层（LLM Adapter Factory）
【文件作用】适配器工厂：根据配置的 provider 选择对应的厂商适配器（策略模式），对上层屏蔽厂商差异。
【核心功能】
  - build_adapter(cfg)：当 provider=="anthropic" 返回 AnthropicAdapter，否则返回 OpenAIAdapter（覆盖 OpenAI 及所有兼容厂商）。
【依赖关系】
  - 依赖：llm.base.BaseAdapter、llm.openai_adapter.OpenAIAdapter、llm.anthropic_adapter.AnthropicAdapter、models.ModelConfig
  - 被依赖：agent.py 在生成回答前调用 build_adapter(cfg) 构建具体适配器
"""
from .base import BaseAdapter
from .openai_adapter import OpenAIAdapter
from .anthropic_adapter import AnthropicAdapter
from ..models import ModelConfig


def build_adapter(cfg: ModelConfig) -> BaseAdapter:
    """根据配置中的 provider 选择对应适配器（策略模式，便于扩展新厂商）。"""
    if cfg.provider == "anthropic":
        return AnthropicAdapter(cfg)
    return OpenAIAdapter(cfg)

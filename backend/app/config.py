"""
【所属模块】配置管理（Config）
【文件作用】动态模型配置管理：内存存储 + YAML 文件持久化，支持运行时热更新（无需重启服务即可生效）。
【核心功能】
  - load_config()：应用启动时从 config/models.yaml 加载；若为空则写入内置默认示例（OpenAI / DeepSeek / Claude）。
  - list_models() / get_model()：读取当前生效的模型配置。
  - upsert_model() / delete_model()：增删改模型配置，立即写回 YAML 并反映到内存，下次请求即生效。
【依赖关系】
  - 依赖：models.ModelConfig、yaml、threading（读写锁）
  - 被依赖：routers/config.py（管理接口）、routers/chat.py（对话前取模型配置）、main.py（启动时调用 load_config）
【数据文件】config/models.yaml（自动生成与维护）
"""
import os
import threading
import time
from pathlib import Path
from typing import Optional

import yaml

from .models import ModelConfig

_BASE_DIR = Path(__file__).resolve().parent.parent

# 配置文件路径：默认 config/models.yaml；可通过 MODELS_CONFIG_PATH 指向另一份
# （公网部署用 config/models.public.yaml，其中不含任何真实密钥）。
_path_cfg = (os.environ.get("MODELS_CONFIG_PATH") or "").strip()
CONFIG_PATH = Path(_path_cfg) if _path_cfg else _BASE_DIR / "config" / "models.yaml"
if not CONFIG_PATH.is_absolute():
    CONFIG_PATH = _BASE_DIR / CONFIG_PATH

_lock = threading.RLock()
_store: dict[str, ModelConfig] = {}


def _default_models() -> list[ModelConfig]:
    return [
        ModelConfig(
            id="openai-gpt4o", name="OpenAI GPT-4o", provider="openai",
            base_url="https://api.openai.com/v1", api_key="", model="gpt-4o", enabled=True,
        ),
        ModelConfig(
            id="deepseek-chat", name="DeepSeek Chat", provider="openai",
            base_url="https://api.deepseek.com/v1", api_key="", model="deepseek-chat", enabled=True,
        ),
        ModelConfig(
            id="anthropic-claude", name="Claude Sonnet 5.5", provider="anthropic",
            base_url="https://api.anthropic.com", api_key="", model="claude-sonnet-5-5", enabled=True,
        ),
    ]


def _atomic_write(text: str) -> None:
    """先写临时文件再替换，避免进程崩溃/断电留下半截 YAML。"""
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG_PATH.with_name(CONFIG_PATH.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    for attempt in range(5):
        try:
            os.replace(tmp, CONFIG_PATH)
            return
        except PermissionError:
            if attempt == 4:
                CONFIG_PATH.write_text(text, encoding="utf-8")
                try:
                    tmp.unlink()
                except OSError:
                    pass
                return
            time.sleep(0.05)


def _persist() -> None:
    payload = {"models": [m.model_dump() for m in _store.values()]}
    _atomic_write(yaml.safe_dump(payload, allow_unicode=True, sort_keys=False))


def load_config() -> None:
    """在 FastAPI 启动事件中调用一次。"""
    corrupted = False
    with _lock:
        if CONFIG_PATH.exists():
            try:
                data = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8")) or {}
                for m in data.get("models", []):
                    cfg = ModelConfig(**m)
                    _store[cfg.id] = cfg
            except Exception as e:  # noqa: BLE001
                corrupted = True
                print(f"[启动告警] models 配置解析失败，已备份原文件并使用默认模型：{e}")
                try:
                    CONFIG_PATH.replace(CONFIG_PATH.with_name(CONFIG_PATH.name + ".broken"))
                except OSError:
                    pass
        if not _store:
            for cfg in _default_models():
                _store[cfg.id] = cfg
            # 只有文件不存在、为空或已损坏时才写入默认值，避免覆盖用户有效配置
            if corrupted or not CONFIG_PATH.exists() or not CONFIG_PATH.read_text(
                encoding="utf-8", errors="ignore"
            ).strip():
                _persist()


def list_models() -> list[ModelConfig]:
    with _lock:
        return list(_store.values())


def get_model(model_id: str) -> Optional[ModelConfig]:
    with _lock:
        return _store.get(model_id)


def upsert_model(cfg: ModelConfig) -> ModelConfig:
    with _lock:
        _store[cfg.id] = cfg
        _persist()
    return cfg


def delete_model(model_id: str) -> bool:
    with _lock:
        if model_id in _store:
            del _store[model_id]
            _persist()
            return True
        return False

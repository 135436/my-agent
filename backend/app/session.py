"""
【所属模块】会话管理（Session）
【文件作用】会话历史管理：内存存储 + JSON 文件持久化，保证多轮对话历史可保留（网页刷新 / 服务重启后可恢复）。
【核心功能】
  - load_from_disk()：启动时恢复已持久化的会话历史。
  - get_or_create()：按 session_id 获取或新建一个消息列表。
  - get() / save() / delete()：读取、保存、删除会话。
【依赖关系】
  - 依赖：threading.Lock、json、pathlib
  - 被依赖：routers/chat.py（对话与会话存取）、main.py（启动时调用 load_from_disk）
【数据文件】data/sessions.json（自动生成与维护）
"""
import json
import os
import threading
import time
from pathlib import Path

DATA = Path(__file__).resolve().parent.parent / "data" / "sessions.json"

# 防止 sessions.json 无限膨胀：每会话只保留最近 N 条，单条内容过长时截断。
MAX_SESSION_MESSAGES = max(20, int(os.environ.get("MAX_SESSION_MESSAGES", "200")))
MAX_STORED_CHARS_PER_MSG = max(2000, int(os.environ.get("MAX_STORED_CHARS_PER_MSG", "50000")))

_lock = threading.Lock()
_store: dict[str, list] = {}  # session_id -> messages


def _atomic_write(text: str) -> None:
    DATA.parent.mkdir(parents=True, exist_ok=True)
    tmp = DATA.with_name(DATA.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    # Windows 上 os.replace 偶尔会被杀毒软件/索引服务短暂占用目标文件，
    # 重试几次；仍失败时退化为直接覆盖写，保证会话至少能保存。
    for attempt in range(5):
        try:
            os.replace(tmp, DATA)
            return
        except PermissionError:
            if attempt == 4:
                DATA.write_text(text, encoding="utf-8")
                try:
                    tmp.unlink()
                except OSError:
                    pass
                return
            time.sleep(0.05)


def _capped(messages: list) -> list:
    """返回用于落盘的副本：限制消息条数与单条正文长度。"""
    out = []
    for m in list(messages)[-MAX_SESSION_MESSAGES:]:
        if not isinstance(m, dict):
            continue
        item = dict(m)
        for key in ("content", "model_content"):
            value = item.get(key)
            if isinstance(value, str) and len(value) > MAX_STORED_CHARS_PER_MSG:
                item[key] = value[:MAX_STORED_CHARS_PER_MSG] + "\n…（持久化时已截断）"
        out.append(item)
    return out


def _persist() -> None:
    with _lock:
        _atomic_write(json.dumps(_store, ensure_ascii=False))


def load_from_disk() -> None:
    """启动时恢复已持久化的会话历史。"""
    if DATA.exists():
        try:
            raw = json.loads(DATA.read_text(encoding="utf-8"))
            with _lock:
                for sid, msgs in (raw or {}).items():
                    _store[sid] = _capped(msgs if isinstance(msgs, list) else [])
        except Exception:
            pass


def get_or_create(sid: str) -> list:
    with _lock:
        if sid not in _store:
            _store[sid] = []
        return _store[sid]


def get(sid: str):
    with _lock:
        return _store.get(sid)


def save(sid: str, messages: list) -> None:
    capped = _capped(messages)
    with _lock:
        _store[sid] = capped
    _persist()


def delete(sid: str) -> None:
    with _lock:
        _store.pop(sid, None)
    _persist()

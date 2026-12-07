"""
【所属模块】启动脚本（Launcher）
【文件作用】本地开发启动入口：以 uvicorn 运行 FastAPI 应用，监听 0.0.0.0:8000，开启热重载。
【核心功能】
  - 自举保护：若当前解释器不是"已安装本项目依赖"的环境，自动改用项目 venv 的 Python 重启，
    避免误用系统 Python（缺依赖 / 端口僵死 Bound 状态导致前端连不上）。
  - 端口预检：启动前若 8000 已被占用，打印明确告警，帮助快速定位僵死进程。
  - 入口：python run.py 启动 app.main:app，reload=True（代码改动自动重启）。
【依赖关系】
  - 依赖：uvicorn、app.main.app
  - 使用方式：python run.py（任意 Python 均可启动，脚本会自动切换到正确的 venv）
"""
import os
import socket
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
# 项目隔离 venv（本机已装好依赖）；也可用 backend/venv 作为可移植兜底
VENV_PY = Path(
    os.environ.get(
        "AGENT_PLATFORM_VENV_PY",
        str(Path.home() / ".workbuddy/binaries/python/envs/default/Scripts/python.exe"),
    )
)
LOCAL_VENV_PY = HERE / "venv/Scripts/python.exe"


def _has_deps() -> bool:
    """当前解释器是否已装好本项目关键依赖。"""
    try:
        import fastapi  # noqa: F401
        import uvicorn  # noqa: F401
        import yaml  # noqa: F401
        import openpyxl  # noqa: F401
        return True
    except Exception:
        return False


def _resolve_python():
    """按优先级返回一个可用的 Python 解释器路径（Path 或 None）。"""
    candidates = [VENV_PY, LOCAL_VENV_PY]
    for p in candidates:
        if p.exists() and str(p).lower() != str(Path(sys.executable)).lower():
            return p
    return None


def _bootstrap() -> None:
    """若当前环境缺依赖，则用 venv Python 重新执行本脚本（os.execv 替换进程，避免多开）。"""
    if _has_deps():
        return
    target = _resolve_python()
    if target is None:
        print(
            "[启动提示] 当前 Python 缺少项目依赖，且未找到项目 venv。\n"
            "  请先创建并安装依赖：python -m venv venv && venv\\Scripts\\pip install -r requirements.txt",
            file=sys.stderr,
        )
        return
    print(f"[启动引导] 当前解释器缺少依赖，自动切换到项目 venv：{target}", file=sys.stderr)
    os.execv(str(target), [str(target), str(Path(__file__).resolve())])


def _check_port(port: int) -> None:
    """端口被占用时给出明确告警（僵死进程常把端口绑成 Bound 却不监听）。"""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(0.5)
    try:
        if s.connect_ex(("127.0.0.1", port)) == 0:
            print(
                f"[端口告警] {port} 端口已有服务监听。若启动失败(WinError 10048)，"
                f"请先结束占用进程：\n  netstat -ano | findstr :{port}\n  taskkill /PID <PID> /F",
                file=sys.stderr,
            )
    finally:
        s.close()


if __name__ == "__main__":
    _bootstrap()
    _check_port(8000)
    import uvicorn

    # 本地开发默认只监听回环地址；需要局域网访问时设 AGENT_HOST=0.0.0.0
    uvicorn.run(
        "app.main:app",
        host=os.environ.get("AGENT_HOST", "127.0.0.1"),
        port=8000,
        reload=True,
    )

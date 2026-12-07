"""
【所属模块】应用根包（Package Root）
【文件作用】backend/app 包的初始化文件，将本目录标记为 Python 包，供 FastAPI 以相对导入方式组织各子模块。
【核心功能】声明 app 为一个可导入的包；本身不包含业务代码，仅作为子模块（config/session/agent/llm/tools/routers）的命名空间。
【依赖关系】
  - 依赖：无
  - 被依赖：main.py 通过 `from .xxx import ...` 导入本包内的 config、session、routers、agent、llm、tools 等子模块
"""

"""
【所属模块】路由聚合（Routers）
【文件作用】backend/app/routers 包的初始化文件，作为所有 HTTP API 路由的命名空间入口。
【核心功能】声明 routers 为包；实际路由分别在 config.py（模型管理接口）与 chat.py（对话接口）中定义。
【依赖关系】
  - 依赖：无
  - 被依赖：main.py 通过 `from .routers import config, chat` 加载并注册路由
"""

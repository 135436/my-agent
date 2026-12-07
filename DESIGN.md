# 多模型智能体对话平台 —— 设计与实现

> 一个可灵活接入多种大语言模型 API 的智能体对话平台：支持**运行时动态配置模型与密钥（热更新、无需重启）**、**多轮交互式对话并保留会话历史**、**联网检索与信息整合**辅助回答。

---

## 1. 整体功能设计

| 能力 | 说明 |
| --- | --- |
| 多模型接入 | 通过统一适配器（Adapter）抽象，接入 OpenAI 兼容（OpenAI/DeepSeek/通义千问/Kimi…）与 Anthropic（Claude）等厂商，扩展新厂商只需新增一个 Adapter 类。 |
| 动态配置（热更新） | 模型配置存于 `config/models.yaml` 并常驻内存。**新增 / 修改 / 删除模型或密钥后即时生效，无需重启服务**（管理接口直接改内存 + 落盘）。 |
| 多轮对话 + 历史 | 服务端按 `session_id` 保存完整消息列表（含系统提示、工具调用、工具结果），前端也保留历史；刷新或重启后可通过 `/api/sessions/{id}` 恢复。 |
| 联网能力 | 平台内置 `web_search`（默认 DuckDuckGo，可切换 Tavily/SerpAPI）与 `web_fetch`（抓取网页正文）两个工具。模型以 function-calling / tool_use 形式自主决定何时联网。 |
| 流式输出 | 对话采用 SSE（Server-Sent Events）逐 token 流式返回，体验接近原生客户端。 |
| 安全与隔离 | CORS 全开（开发期）；API Key 仅存于服务端配置，不返回前端；工具执行在后端沙箱化进行。 |

---

## 2. 系统架构方案

```
┌─────────────────────────┐         ┌──────────────────────────────────────────┐
│   前端 (React 19        │  HTTP   │   后端 (FastAPI)                          │
│   + antd 6 + craco)     │ ──────► │                                            │
│  - 模型选择/联网开关     │  SSE    │  ┌──────────┐  ┌──────────┐  ┌─────────┐  │
│  - 多轮流式对话          │ ◄────── │  │ Routers  │  │ Agent   │  │ Config │  │
│  - 模型配置管理弹窗      │         │  │(chat/conf)│─►│(工具循环)│  │ Session│  │
│  - 会话历史保留          │         │  └──────────┘  └────┬─────┘  └─────────┘  │
└─────────────────────────┘         │                   │                       │
                                     │          ┌────────▼────────┐              │
                                     │          │  LLM Adapters   │              │
                                     │          │ OpenAI / Anthropic              │
                                     │          └────────┬────────┘              │
                                     │          ┌────────▼────────┐              │
                                     │          │  Tools (联网)    │──► 搜索引擎/网页
                                     │          │ web_search/fetch│              │
                                     │          └─────────────────┘              │
                                     │  持久化: config/models.yaml, data/sessions.json │
                                     └──────────────────────────────────────────┘
```

**数据流（一次联网问答）：**
1. 前端把 `session_id + model_id + 用户消息 + enable_web` POST 到 `/api/chat`（SSE）。
2. 后端取会话历史，追加用户消息，交给 `Agent.run_agent`。
3. Agent 调用适配器流式生成：
   - 若模型返回 `tool_call`（如 `web_search("最新金价")`）→ 执行工具 → 把结果作为 `tool` 消息追加 → 再次调用模型。
   - 若模型不再请求工具 → 流式输出最终回答，并以 `done` 事件回传完整消息列表。
4. 前端实时拼接 token，收到 `done` 后与服务端历史同步，会话持久化落盘。

---

## 3. 前后端模块职责划分

### 后端（FastAPI, `backend/app/`）

| 模块 | 文件 | 职责 |
| --- | --- | --- |
| 配置管理 | `config.py` | 模型配置的内存存储 + YAML 持久化，提供 list/get/upsert/delete（热更新）。 |
| 会话存储 | `session.py` | 按 `session_id` 保存/恢复消息列表，JSON 落盘。 |
| 数据模型 | `models.py` | `ModelConfig`、`Message`、`ChatRequest` 定义。 |
| 适配器抽象 | `llm/base.py` | `BaseAdapter` 接口 + `generate_stream` 契约。 |
| OpenAI 适配器 | `llm/openai_adapter.py` | 对接 OpenAI 兼容接口，解析流式 function-calling。 |
| Anthropic 适配器 | `llm/anthropic_adapter.py` | 对接 Claude，解析流式 tool_use。 |
| 适配器工厂 | `llm/__init__.py` | `build_adapter(cfg)` 按 provider 选择实现（策略模式）。 |
| 联网工具 | `tools/web.py` + `tools/__init__.py` | `web_search` / `web_fetch` 实现与工具定义、分发。 |
| Agent 编排 | `agent.py` | 系统提示注入（分步推理/多角度检索/内联引用）+ 工具调用循环（ReAct）+ 三种模式（chat/report/deep）+ SSE 产出。 |
| 接口层 | `routers/config.py` | 模型配置 CRUD 接口。 |
| 接口层 | `routers/chat.py` | `/chat` 流式对话、`/sessions` 历史存取。 |
| 应用入口 | `main.py` / `run.py` | 装配 app、CORS、启动钩子、uvicorn 启动。 |

### 前端（React 19 + antd + craco, `frontend/src/`）

| 模块 | 文件 | 职责 |
| --- | --- | --- |
| API 封装 | `api.js` | 模型 CRUD、会话读写、SSE 流式解析。 |
| 主界面 | `App.jsx` | 布局、模型选择、联网开关、消息渲染、发送逻辑。 |
| 配置表单 | `App.jsx/ConfigForm` | 模型新增/编辑弹窗（受控表单）。 |
| 入口 | `index.jsx` | React 19 `createRoot` 挂载。 |
| 代理 | `craco.config.js` | 开发期把 `/api` 代理到后端 8000，免跨域。 |

---

## 4. 关键模块代码实现（核心片段）

### 4.1 动态配置（热更新，无需重启）
`config.py`：所有修改直接作用于内存字典并写回 YAML，下一次请求即读取新值。
```python
def upsert_model(cfg: ModelConfig) -> ModelConfig:
    with _lock:
        _store[cfg.id] = cfg
        _persist()          # 立即落盘
    return cfg

def delete_model(model_id: str) -> bool:
    with _lock:
        if model_id in _store:
            del _store[model_id]
            _persist()
            return True
    return False
```
前端通过 `POST /api/models` 保存后，立即重新拉取列表，配置即生效。

### 4.2 统一适配器 + 流式解析（OpenAI 兼容）
`llm/openai_adapter.py`：把内部消息转为厂商格式，逐行解析 SSE，累积工具调用参数。
```python
async def generate_stream(self, messages, tools):
    payload = {"model": self.cfg.model, "messages": to_openai_messages(messages), "stream": True}
    if tools:
        payload["tools"] = tools; payload["tool_choice"] = "auto"
    async with httpx.AsyncClient() as client:
        async with client.stream("POST", f"{self.cfg.base_url}/chat/completions", ...) as r:
            async for line in r.aiter_lines():
                ...
                # delta.content -> yield {"type":"content","text":...}
                # delta.tool_calls -> 累积 arguments 后 yield {"type":"tool_call",...}
```

### 4.3 Agent 工具调用循环（联网核心）
`agent.py`：模型可多次请求工具，循环直至产出最终回答；完整消息（含工具结果）回传前端以同步历史。
```python
async def run_agent(messages, cfg, enable_web=True):
    adapter = build_adapter(cfg)
    tools = get_tools_for_provider(cfg.provider) if enable_web else None
    if not any(m.get("role")=="system" for m in messages):
        messages.insert(0, {"role":"system","content":SYSTEM_PROMPT})
    for _ in range(6):
        tool_calls=[]; parts=[]
        async for ev in adapter.generate_stream(messages, tools):
            if ev["type"]=="content":
                parts.append(ev["text"]); yield sse("token", ev["text"])
            elif ev["type"]=="tool_call":
                tool_calls.append(ev["call"])
        content="".join(parts)
        if tool_calls:
            messages.append({"role":"assistant","content":content or None,"tool_calls":tool_calls})
            for tc in tool_calls:
                messages.append({"role":"tool","tool_call_id":tc["id"],"name":tc["name"],
                                 "content": execute_tool(tc)})   # 执行联网工具
            continue
        messages.append({"role":"assistant","content":content})
        yield sse("done", {"messages": messages})               # 同步历史
        return
```

### 4.4 联网工具实现
`tools/web.py`：默认 DuckDuckGo 免密钥（lite+html 双端点容错），可切换 Tavily / SerpAPI（需 KEY）；核心函数 `search_and_read` 实现「搜索 + 抓取正文 + 去重」的深度检索。
```python
def web_search(query, top_k=5, provider=None, api_key=None):
    provider = provider or PROVIDER
    if provider == "tavily" and api_key:   return _tavily(...)
    if provider == "serpapi" and api_key:  return _serpapi(...)
    return _duckduckgo(query, top_k)        # 默认免密钥
```

### 4.5 前端 SSE 流式接收
`api.js`：用 `fetch` + `ReadableStream` 解析 SSE，分别回调 `onToken / onDone / onError`。
```javascript
export function streamChat({session_id, model_id, message, enable_web}, onToken, onDone, onError) {
  fetch(`${BASE}/chat`, {method:"POST", headers:{...}, body: JSON.stringify({...})})
    .then(r => { /* reader.read() 循环，按 \n\n 切分事件，JSON.parse(data) 后分发 */ });
}
```

---

## 5. 扩展指引

- **新增厂商**：在 `app/llm/` 新建 `xxx_adapter.py` 继承 `BaseAdapter` 实现 `generate_stream`，在 `llm/__init__.py` 的 `build_adapter` 注册即可。
- **新增工具**：在 `tools/__init__.py` 的 `OPENAI_TOOLS`/`ANTHROPIC_TOOLS` 增加定义，并在 `execute_tool` 中补充分支。
- **搜索引擎切换**：设置环境变量 `WEB_SEARCH_PROVIDER=tavily`、`WEB_SEARCH_API_KEY=xxx`。
- **持久化升级**：当前配置用 YAML、会话用 JSON 文件；生产可替换为数据库（如 SQLite/Postgres）。

---

## 6. 模块地图（文件 → 职责 → 依赖）

> 以下每一份 Python 文件顶部都已标注【所属模块】【文件作用】【核心功能】【依赖关系】。此处汇总一览，便于快速建立全局认知。

### 后端 `backend/`

| 文件 | 所属模块 | 职责 | 主要被谁依赖 |
| --- | --- | --- | --- |
| `run.py` | 启动脚本 | `python run.py` 以 uvicorn 启动 FastAPI（`reload=True`） | —（入口） |
| `app/main.py` | 应用入口 | 创建 FastAPI 实例、CORS、注册路由、启动钩子 `load_config`/`load_from_disk` | `run.py` |
| `app/models.py` | 数据模型 | `ModelConfig` / `Message` / `ChatRequest` 等 Pydantic 模型 | 几乎全部模块 |
| `app/config.py` | 配置管理 | 模型配置内存缓存 + `models.yaml` 持久化、运行时热更新 | routers/config、routers/chat、main |
| `app/session.py` | 会话管理 | 会话历史内存缓存 + `sessions.json` 持久化 | routers/chat、main |
| `app/agent.py` | 智能体编排 | ReAct 工具循环 + 三种模式（chat/report/deep）+ SSE 编排；chat 模式对 `web_search` 自动增强为正文深读；`run_report`/`run_deep_research`/`_synthesize`/`_identify_gaps`/`plan_queries`/`_augmented_search` | routers/chat、tools.web |
| `app/llm/__init__.py` | 适配层·工厂 | `build_adapter(cfg)` 按 provider 选择适配器（策略模式） | agent |
| `app/llm/base.py` | 适配层·抽象基类 | `BaseAdapter` 统一 `generate_stream` 接口 | openai/anthropic 适配器 |
| `app/llm/openai_adapter.py` | 适配层·OpenAI | 对接所有 OpenAI 兼容接口（流式解析 + tool_calls 拼装） | llm 工厂、agent |
| `app/llm/anthropic_adapter.py` | 适配层·Anthropic | 对接 Claude（tool_use 流式解析） | llm 工厂、agent |
| `app/tools/__init__.py` | 联网工具·定义分发 | `web_search`/`web_fetch` 工具定义 + `execute_tool` 分发 + 导出 `search_and_read` | agent |
| `app/tools/web.py` | 联网工具·实现 | `web_search`/`web_search_structured`（DuckDuckGo 免密钥 lite+html 容错 / Tavily / SerpAPI）、`web_fetch` 正文抽取、**`search_and_read` 深度检索核心（搜索+抓取正文+去重）** | tools 分发 |
| `app/routers/config.py` | 路由·模型管理 | `GET/POST/PUT/DELETE /api/models`（热更新） | main |
| `app/routers/chat.py` | 路由·对话 | `POST /api/chat`（SSE）、会话历史存取 | main |

**调用链（一次对话）：**
`run.py → main.py → routers/chat.py → agent.run_agent → llm.build_adapter → 具体Adapter → (tools.execute_tool → tools.web.web_search/web_fetch) → SSE 逐事件回传前端`

### 前端 `frontend/`

| 文件 | 模块 | 职责 |
| --- | --- | --- |
| `src/api.js` | UI / API 层 | 封装与后端 HTTP 交互与 SSE 解析（`onToken/onTool/onDone/onError`） |
| `src/App.jsx` | UI / 对话交互 | 整体布局（侧边栏+对话区+输入区）、多轮对话、流式渲染、**信息收集面板**、模型配置弹窗、历史恢复 |
| `src/index.jsx` | UI / 引导 | React 挂载入口 |
| `craco.config.js` | 构建 | 将 `/api` 代理到后端 8000（免跨域） |

> 前端「信息收集」面板：当后端在工具调用前推送 `tool` 事件（含 `name` 与 `arguments.query/url`），前端实时追加到当前助手消息的 `tools` 列表，并以可折叠卡片展示搜索词与抓取链接，直观呈现智能体的信息收集过程。

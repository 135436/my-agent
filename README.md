# 多模型智能体对话平台（最小可运行完整示例）

> 公网访问、固定网址、搜索费用与后续改进方案，见 [`DEPLOY_AND_COST.md`](./DEPLOY_AND_COST.md)。
> 模型 API Key 已改为由使用者在页面「API 设置」中自行填写，服务端不保存明文 Key。

可灵活接入多种大模型 API 的智能体对话平台：**运行时动态配置模型与密钥（热更新、无需重启）**、**多轮对话并保留会话历史**、**内置联网检索与信息整合**，并对 `agent.py` 做了修复与能力增强——补齐了成熟产品才有的三类能力：**深度推理指令、多角度深网检索（搜索并自动抓取网页正文）、可追溯来源引用**；并提供 **`chat` / `report` / `deep`** 三种模式。

---

## 一、功能特性（对应三项核心要求）

1. **动态配置、热更新无需重启**
   - 模型配置存于 `backend/config/models.yaml`，并在内存中缓存；通过管理接口或前端「模型管理」增删改后**立即生效**，不必重启服务。
   - 支持 OpenAI 兼容协议（`base_url` 可自定义），可直接接入 OpenAI、DeepSeek、通义千问、Kimi、智谱等绝大多数厂商。
2. **多轮对话 + 会话历史**
   - 服务端按 `session_id` 持久化完整消息列表（含工具调用/工具结果），刷新或重启后可通过 `GET /api/sessions/{id}` 恢复。
3. **联网能力（信息收集与整合）**
   - 内置 `web_search` / `web_fetch` 两个工具（**默认 DuckDuckGo 免密钥，开箱即用**；可切 Tavily/SerpAPI）。
   - **对话模式（chat，默认）**：模型以 function-calling 自主决定检索；当模型发起 `web_search` 时，智能体自动「搜索 + 抓取 Top 结果正文」回灌，使回答基于真实网页内容而非仅一行摘要。
   - **报告模式（report）**：智能体先规划若干检索子问题 → 批量联网收集资料 → 交由模型按固定章节整合成结构化研究报告（附来源清单）。
   - **深度研究模式（deep，最强）**：在 report 基础上扩展——规划更多子问题、抓取更多页面、并增加「信息缺口识别 → 补充检索」闭环，产出 Perplexity 级别的深度报告（附来源清单）。
   - 所有外部信息均要求模型以 `[标题](URL)` 内联引用，结论可追溯。

---

## 二、技术栈

- 后端：FastAPI + httpx + pydantic + PyYAML + beautifulsoup4（联网抓取）
- 前端：React 19 + antd + craco（基于 create-react-app 自定义配置）
- 联网：DuckDuckGo（免密钥，默认）/ Tavily / SerpAPI（可切换）
- 流式：Server-Sent Events（SSE）

---

## 三、目录结构与每个代码文件的职责


### 3.1 目录树

```
llm-agent-platform/
├── DESIGN.md                       # 系统设计文档（架构与方案说明）
├── README.md                       # 本文件（使用说明 + 逐文件职责）
├── backend/
│   ├── run.py                      # 后端启动脚本
│   ├── requirements.txt            # Python 依赖清单
│   ├── .env.example                # 搜索 API Key 配置模板
│   ├── .gitignore                  # 忽略密钥/缓存/运行期数据
│   ├── config/
│   │   └── models.yaml             # 模型配置数据文件（运行时热更新）
│   ├── data/                       # 运行期数据（会话/上传/报告/信号，自动生成）
│   └── app/
│       ├── __init__.py             # 标记 app 为 Python 包
│       ├── main.py                 # FastAPI 应用入口
│       ├── config.py               # 模型配置管理（内存 + YAML）
│       ├── session.py              # 会话历史管理（内存 + JSON）
│       ├── models.py               # Pydantic 数据模型定义
│       ├── agent.py                # ★ 智能体编排核心
│       ├── llm/
│       │   ├── __init__.py         # 适配器工厂（按 provider 选择实现）
│       │   ├── base.py             # 适配器抽象基类
│       │   ├── openai_adapter.py   # OpenAI 兼容协议适配器
│       │   └── anthropic_adapter.py# Anthropic Claude 适配器
│       ├── tools/
│       │   ├── __init__.py         # 工具定义与分发（function calling）
│       │   └── web.py              # 联网搜索与网页抓取实现
│       ├── routers/
│       │   ├── __init__.py         # 路由包命名空间
│       │   ├── config.py           # 模型管理接口
│       │   ├── chat.py             # 对话与会话接口
│       │   └── files.py            # 文件/报告/信号接口
│       └── services/
│           ├── __init__.py         # 服务层包命名空间
│           └── file_service.py     # 文件解析/报告生成/信号总线
└── frontend/
    ├── package.json                # 前端依赖与 npm 脚本
    ├── craco.config.js             # craco 配置（/api 代理到后端）
    ├── public/index.html           # HTML 挂载模板
    └── src/
        ├── index.jsx               # React 应用入口（挂载根组件）
        ├── App.jsx                 # 主界面与所有交互逻辑
        ├── api.js                  # 后端 API 封装 + SSE 解析
        └── components/
            └── FileReceiver.jsx    # 通用文件接收组件（点击/拖拽导入）
```


### 3.2 后端文件逐一说明（`backend/`）

| 文件                             | 作用                                                                                                                                                                     |
| ------------------------------ | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `run.py`                       | 启动入口。调用 `uvicorn.run("app.main:app", host=0.0.0.0, port=8000, reload=True)`，代码改动自动热重载。**务必用项目 venv 的 Python 运行**（见下方故障排查）。                                             |
| `requirements.txt`             | 依赖清单：fastapi/uvicorn/httpx/pydantic/pyyaml/beautifulsoup4/openpyxl/xlrd/python-multipart。                                                                              |
| `.env.example`                 | 搜索 API Key 配置模板（BoCha/Tavily/SerpAPI），复制为 `.env` 使用。                                                                                                                   |
| `.gitignore`                   | 忽略 `.env`、Python 缓存、`data/files/`、`data/sessions.json` 等运行期产物。                                                                                                         |
| `config/models.yaml`           | **模型配置数据文件**。以 `models:` 列表保存每个模型的 id/name/provider/base_url/api_key/model/enabled/extra。前端"新增/编辑/删除模型"最终改写此文件；启动时由 `config.py` 加载到内存。                                 |
| `app/__init__.py`              | 包标记，使 `app` 成为可导入的 Python 包，本身无业务逻辑。                                                                                                                                   |
| `app/main.py`                  | FastAPI 应用入口：创建 app、配置 CORS、在启动时调用 `load_config()` 与 `load_from_disk()`、注册三个路由（config/chat/files）、提供 `GET /` 健康检查。                                                     |
| `app/config.py`                | **模型配置管理核心**。内存字典 `_store` + 线程锁；`load_config()` 从 models.yaml 加载（空则写入 3 个内置默认模型）；`list_models/get_model/upsert_model/delete_model` 增删改并立即持久化，实现"热更新无需重启"。             |
| `app/session.py`               | 会话历史管理：按 `session_id` 在内存中保存消息列表，并持久化到 `data/sessions.json`，支持刷新/重启后恢复多轮对话。                                                                                            |
| `app/models.py`                | Pydantic 数据模型：`ModelConfig`（模型接入配置）、`Message`（统一内部消息，兼容两种协议）、`ChatRequest`、`ReportRequest`、`SignalRequest`（各接口请求体）。                                                    |
| `app/agent.py`                 | **智能体编排核心**。把"模型推理"与"联网检索"编排成 SSE 流： ReAct 工具循环（自动搜索+抓取正文回灌）、`chat`/`report`/`deep` 三种模式的编排、SSE 事件构造、报告表格输出指引。不依赖 LangChain 等框架。                                       |
| `app/llm/__init__.py`          | 适配器工厂 `build_adapter(cfg)`：`provider=="anthropic"` 用 AnthropicAdapter，其余用 OpenAIAdapter（策略模式）。                                                                         |
| `app/llm/base.py`              | 适配器抽象基类 `BaseAdapter`，定义统一接口 `generate_stream(messages, tools)`（异步生成器，产出 content/tool_call 事件）。                                                                        |
| `app/llm/openai_adapter.py`    | OpenAI 兼容适配器：对接所有 OpenAI Chat Completions 兼容厂商（OpenAI/DeepSeek/通义/Kimi 等），流式调用 `{base_url}/chat/completions`，解析增量文本与分片 tool_calls。                                     |
| `app/llm/anthropic_adapter.py` | Anthropic 适配器：调用 Claude Messages API，解析 text_delta / input_json_delta，支持 tool_use。                                                                                     |
| `app/tools/__init__.py`        | 联网工具层：定义 `web_search`/`web_fetch` 两套 function-calling 工具定义（OpenAI/Anthropic 格式），`execute_tool()` 按模型返回的 tool_call 分发执行，`get_tools_for_provider()` 按厂商返回定义。             |
| `app/tools/web.py`             | 联网工具具体实现：`web_search`（多引擎兜底链 bing→baidu→sogou→so360→toutiao→duckduckgo，可选专业 API）、`web_fetch`（抓正文）、`search_and_read`（搜索+抓取 Top N 正文+去重，深度检索核心）。密钥仅来自环境变量/.env，不写死。      |
| `app/routers/__init__.py`      | 路由包标记，无业务逻辑。                                                                                                                                                           |
| `app/routers/config.py`        | **模型管理接口**：`GET /api/models`（列表）、`GET /api/models/{id}`、`POST /api/models`（新增）、`PUT /api/models/{id}`（更新）、`DELETE /api/models/{id}`。前端"添加模型"即调此路由。                     |
| `app/routers/chat.py`          | 对话接口：`POST /api/chat`（校验模型存在/启用/有 Key，产出 SSE 流，结束持久化）、`GET /api/sessions/{sid}`、`DELETE /api/sessions/{sid}`。                                                          |
| `app/routers/files.py`         | 文件/报告/信号接口：`/api/files/upload`（上传解析）、`/api/files/dataset/{sid}`、`/api/files/report`（生成 Excel）、`/api/files/reports`、`/api/files/download`、`/api/signals`（外部信号接收/轮询/清空）。 |
| `app/services/__init__.py`     | 服务层包标记。                                                                                                                                                                |
| `app/services/file_service.py` | 文件处理核心：文件落盘与安全校验、`parse_file` 解析表格(xlsx/xls/csv)与文本、`build_report` 用 openpyxl 生成多 Sheet Excel 报告、信号总线（emit/list/clear）、数据集缓存、报告清单与安全下载路径校验。                            |

### 3.3 前端文件逐一说明（`frontend/`）

| 文件                                | 作用                                                                                                                                                        |
| --------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `package.json`                    | 依赖声明（React 19/antd 5/craco/react-markdown）与脚本：`start`(开发)、`build`(生产构建)、`test`。                                                                           |
| `craco.config.js`                 | craco 配置：把开发服务器的 `/api` 请求代理到 `http://localhost:8000`，避免跨域。**仅 `npm start` 开发模式生效**；生产 build 需另行配置反向代理或同源部署。                                              |
| `public/index.html`               | CRA 的 HTML 模板，`<div id="root">` 为 React 挂载点。                                                                                                              |
| `src/index.jsx`                   | 前端入口：引入 antd 样式，用 `createRoot` 把 `<App/>` 挂载到 `#root`。                                                                                                    |
| `src/App.jsx`                     | **主界面与全部交互逻辑**：侧栏（模型选择/模式/文件与报告面板）、消息区（Markdown 渲染、信息收集面板）、输入区（发送、文件导入）、模型配置弹窗 `ConfigForm`、报告结果弹窗、信号轮询、模型列表加载状态（loading/ok/error，后端未连接时给出明确提示与"重新连接"按钮）。 |
| `src/api.js`                      | 后端 API 封装：`listModels/saveModel/deleteModel`（模型管理）、`streamChat`（SSE 流式对话解析，返回 Promise）、会话接口、文件上传/报告/信号等全部请求。                                              |
| `src/components/FileReceiver.jsx` | 通用文件接收组件：支持点击选择与拖拽导入、类型/大小/数量/自定义校验、图片与文本预览、不合规文件错误提示、受控/非受控用法、命令式句柄（clear/getFiles）。                                                                     |

---

## 四、环境搭建

### 1. 后端（Python 3.10+）

```bash
cd backend

# 创建并激活虚拟环境（Windows）
python -m venv venv
venv\Scripts\activate
# macOS / Linux: python3 -m venv venv && source venv/bin/activate

# 安装依赖
pip install -r requirements.txt
```

> 本项目已在本机隔离 venv（`C:\Users\HUAWEI\.workbuddy\binaries\python\envs\default`）安装好依赖，可直接运行 `python run.py`。

### 2. 前端（Node.js 18+）

```bash
cd frontend
npm install
```

> 前端依赖已安装，且 `npm run build` 已验证可编译通过。

---

## 五、配置模型（动态、热更新）

启动后通过接口或前端「新增模型配置」弹窗填写：

- **provider**：`openai`（兼容大多数厂商）或 `anthropic`
- **base_url**：如 `https://api.openai.com/v1`、`https://api.deepseek.com/v1`
- **api_key**：厂商密钥
- **model**：如 `gpt-4o`、`deepseek-chat`

通过接口增删改后**立即生效，无需重启**：

```bash
# 新增 / 更新
curl -X POST http://localhost:8000/api/models \
  -H "Content-Type: application/json" \
  -d '{"id":"my-model","name":"My GPT","provider":"openai","base_url":"https://api.openai.com/v1","api_key":"sk-xxx","model":"gpt-4o"}'

# 查看已配置模型列表
curl http://localhost:8000/api/models

# 删除
curl -X DELETE http://localhost:8000/api/models/my-model
```

> 配置保存在 `backend/config/models.yaml`。注意：`GET /api/models` 会返回 `api_key` 字段（用于前端编辑回显），因此该管理接口不应暴露到公网，生产环境须加鉴权（见第十一节部署建议）。

### 可选：切换联网搜索引擎

```bash
# 默认 duckduckgo（免密钥，开箱即用，无需任何配置）；可选 tavily / serpapi
export WEB_SEARCH_PROVIDER=tavily
export WEB_SEARCH_API_KEY=你的key
```

> 说明：此前版本默认 `tavily` 且源码中写死了一个（无效的）密钥，导致免密钥场景下一搜就失败；现已修复为默认 DuckDuckGo 免密钥，且**密钥仅来自环境变量，绝不写死**。

---

## 六、如何启动该网页（具体命令）

需要**两个终端**分别启动后端与前端：

### 终端 1：启动后端（监听 8000）

```bash
cd backend
# 方式一（推荐，带热重载）
python run.py
# 方式二
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

看到 `Uvicorn running on http://0.0.0.0:8000` 即启动成功。可访问 `http://localhost:8000/docs` 查看接口文档。

### 终端 2：启动前端（监听 3000）

```bash
cd frontend
npm start
```

启动后自动打开 `http://localhost:3000`（CRA 默认端口）。`craco.config.js` 已把 `/api` 代理到 `http://localhost:8000`，因此前端无需额外处理跨域。

### 使用网页

1. 左侧「模型管理」中选择已配置模型（或点「新增」填写 provider / base_url / api_key / model，即时生效）；
2. 打开「联网」开关；
3. 在底部输入框提问，支持多轮对话，历史自动保留（刷新页面可恢复）；
4. 涉及实时信息时，助手会自动 `web_search` / `web_fetch` 检索，并在「🔍 信息收集」折叠面板中实时展示检索步骤。

---

## 七、报告模式（信息收集 + 结构化报告）

报告模式由 `agent.py` 的 `run_report()` 驱动：**规划子问题 → 批量联网检索 → 整合生成报告**，不依赖模型自身的工具调用能力。

通过接口调用（在请求体中加 `"mode": "report"` 即可）：

```bash
curl -N -X POST http://localhost:8000/api/chat \
  -H "Content-Type: application/json" \
  -d '{
        "session_id": "report-001",
        "model_id": "my-model",
        "message": "请调研 2025 年生成式 AI 在金融风控中的应用",
        "enable_web": true,
        "mode": "report"
      }'
```

返回为 SSE 流：先推送若干 `tool` 事件（规划 + 每次 `web_search`），再流式推送报告正文 `token`，最后以 `done` 事件结束。报告固定包含章节：摘要 / 背景与概述 / 关键发现 / 数据与事实 / 结论与建议 / 参考资料。

### 深度研究模式（deep，最强）

在 `report` 基础上进一步增强，更贴近 Perplexity 的体验：规划更多子问题、每问抓取更多页面正文、并在综合前做一轮「信息缺口识别 → 补充检索」闭环，产出深度研究报告（附来源清单）。

```bash
curl -N -X POST http://localhost:8000/api/chat \
  -H "Content-Type: application/json" \
  -d '{
        "session_id": "deep-001",
        "model_id": "my-model",
        "message": "请深度研究 2025 年大模型在医疗诊断中的落地现状、风险与监管",
        "enable_web": true,
        "mode": "deep"
      }'
```

三种模式对比：

| 模式         | 触发方式                 | 联网行为                          | 适合场景         |
| ---------- | -------------------- | ----------------------------- | ------------ |
| `chat`（默认） | 不传 / `"mode":"chat"` | 模型自主检索，`web_search` 自动增强为正文深读 | 日常问答、即时查询    |
| `report`   | `"mode":"report"`    | 规划 5 个子问题 → 批量检索整合成报告         | 主题调研、产出报告    |
| `deep`     | `"mode":"deep"`      | 规划 6 个子问题 + 缺口补搜闭环 → 深度报告     | 深度研究、竞品/行业分析 |

---


## 八、`agent.py` 的缺陷定位与修复说明

原 `agent.py` 曾被错误覆盖为一个 **LangChain 版本**，存在严重缺陷，已重写修复：

**定位到的缺陷（修复前）：**

1. **后端无法启动（致命）**：`import langchain_openai / langchain_tavily / langchain.agents`，但这些包不在 `requirements.txt` 中，导入即崩溃，整个平台起不来。
2. **泄露密钥**：源码中硬编码了一个真实 Tavily Key。
3. **架构被架空**：完全绕过平台自有的 `app.llm`（适配器）、`app.tools`（联网工具）、`app.config`（热更新配置），无法使用可配置、可热更新的 OpenAI 兼容模型。
4. **无报告能力**：仅靠 prompt 声称「出报告」，没有任何检索/整合/结构化输出管线。
5. **缺防护**：无工具调用次数上限，模型可能陷入反复调用工具的死循环；且忽略 `cfg.provider`。

**修复与能力增强内容（当前 `agent.py`）：**

- 改为**自包含编排**，不再依赖任何 Agent 框架；保留原接口 `run_agent(messages, cfg, enable_web, mode)` 与 `sse()`，与 `routers/chat.py`、前端 SSE 契约完全兼容。
- `_chat_loop()`：ReAct 工具循环，流式输出 `token`、发出 `tool` 事件、执行 `execute_tool` 回灌结果，带 **`MAX_ITER=8` 防死循环**；工具异常被捕获为错误文本而非抛出。
  - **增强**：当模型发起 `web_search` 时，自动「搜索 + 抓取 Top 结果正文」后再回灌（见 `_augmented_search`），让回答基于真实网页内容而非仅一行摘要。
- `run_report()` + `plan_queries()`：报告模式，由智能体主动驱动检索并在规划解析失败时兜底，保证流程不中断。
- **新增 `run_deep_research()`**：深度研究闭环——规划子问题 → 多子问题深网检索 → 缺口识别 → 补充检索 → 综合成深度报告（含来源清单）。配套 `_synthesize()` / `_identify_gaps()`。
- **增强系统提示**：要求模型先拆解问题、多角度检索、交叉验证、并以内联 `[标题](URL)` 标注来源。
- `tools/web.py` 修复：`search_and_read()` 深度检索核心（搜索 + 自动抓取正文 + 去重）；默认搜索源修正为 **DuckDuckGo 免密钥**（lite+html 双端点容错），**移除写死的泄露密钥**。
- 配置校验：缺 `api_key` / `base_url` / `model` / `cfg` / `messages` 时立即以 `error` 事件阻断，绝不私自套用默认值。

---

## 九、API 速览

| 方法     | 路径                   | 说明                              |                      |
| ------ | -------------------- | ------------------------------- | -------------------- |
| GET    | `/api/models`        | 列出所有模型配置                        |                      |
| POST   | `/api/models`        | 新增/更新模型（热生效）                    |                      |
| PUT    | `/api/models/{id}`   | 更新指定模型                          |                      |
| DELETE | `/api/models/{id}`   | 删除模型                            |                      |
| POST   | `/api/chat` (SSE)    | 流式多轮对话；请求体可带 \`"mode": "report" | "deep"\` 进入报告/深度研究模式 |
| GET    | `/api/sessions/{id}` | 获取某会话历史                         |                      |
| DELETE | `/api/sessions/{id}` | 清空某会话                           |                      |

---


## 十、验证结果（本次自行运行，未写入任何测试文件）

验证脚本临时置于项目目录之外运行，运行后已删除，项目目录内不含任何测试文件。

1. **后端可正常导入**（关键修复验证）
   ```
   IMPORT app.main OK   (no langchain, no leaked key)
   ```
   说明原会导致崩溃的 langchain 导入与硬编码密钥已彻底移除。
2. **对话模式（chat）**
   - 含一次工具调用：`['tool','token','done']` —— 模型先检索、再回答、最后以 done 收尾。
   - 不含工具的直接回答：正常以 `done` 结束。
3. **报告模式（report）**
   ```
   ['tool','tool','tool','tool','token','token','done']
   ```
   依次为：规划（plan）+ 子问题 `web_search` + 流式报告正文 + 来源清单 + `done`，且 `done` 的消息列表含结构化报告与「参考资料」来源清单。
4. **深度研究模式（deep）**
   ```
   ['tool','tool','tool','tool','tool','tool','token','token','done']
   ```
   比 report 多出「缺口补搜」闭环（规划 + 子问题检索 + 2 次补充检索 + 深度报告 + 来源清单），`done` 包含带「参考资料」的深度报告。
5. **对话增强（chat + web_search）**
   ```
   ['tool','token','done']
   ```
   模型发起 `web_search` 时，`_augmented_search` 自动完成「搜索 + 抓取 Top 结果正文」，回灌给模型后再生成回答——回答基于真实网页内容。
6. **配置边界校验**（缺失关键信息时优雅阻断，不崩溃）
   - 缺 `api_key` → `error`（提示未配置 Key）
   - 缺 `model` → `error`（提示未配置 Model）
   - 空 `messages` → `error`（提示消息为空）
7. **API 透传验证**
   ```
   IMPORT_OK; mode field = report
   ```
   `ChatRequest` 已新增 `mode` 字段并通过 `routers/chat.py` 透传给 `run_agent`，report/deep 模式可经接口触发。
8. **前端编译**
   - `npm run build` → `Compiled successfully`（产物 `frontend/build/`）。

---

## 十一、部署建议（生产）

1. **后端**：用 `gunicorn` + `uvicorn.workers.UvicornWorker` 多进程部署，反向代理（Nginx）终止 HTTPS 并转发 `/api`；配置 CORS 白名单（不要用 `*`）；用环境变量或密钥管理服务注入 API Key。
2. **前端**：`npm run build` 产出 `build/` 静态文件，交由 Nginx / 对象存储 / CDN 托管。
3. **持久化**：示例用 YAML + JSON 文件，生产建议替换为数据库（SQLite/Postgres）并加鉴权。
4. **安全**：为管理接口加认证；对联网工具做 URL 白名单与超时限制，防止 SSRF。
5. **容器化**：分别编写 `Dockerfile`，用 `docker compose` 编排前后端。

---

## 十二、故障排查：模型列表为空 / 添加模型无反应

> 这是最容易误判为"配置数据丢失"或"代码 bug"的问题。实际排查结论供参考。

### 现象

- 左侧模型列表为空，或原本配置的模型"消失"；
- 点击「新增模型配置」填好信息保存后，列表没有变化、添加无效。

### 根因（本次实测结论）

**不是代码问题，也不是配置数据丢失，而是后端服务没有真正监听 8000 端口。**

排查过程发现：

1. 前端（`localhost:3000`）正常运行，但后端 8000 端口无有效监听；
2. 存在用**错误的 Python 解释器**（系统 Python 3.14 / WindowsApps PythonManager）启动的 `python run.py` 进程，把 8000 端口绑成了 `Bound` 僵死状态——占着端口却不响应请求；
3. 后果：前端所有 `/api/models` 请求失败 → `listModels()` 抛错 → 列表显示为空；`saveModel()` 请求失败 → 添加无反应；同时因端口被占，新的后端进程也起不来（`WinError 10048`）。
4. 而模型配置数据（`backend/config/models.yaml`）完好无损，接口与前端代码逻辑也均正确。

### 解决步骤

```powershell
# 1. 找出占用 8000 端口的进程
Get-NetTCPConnection -LocalPort 8000 | Select-Object State, OwningProcess

# 2. 结束僵死进程（把 <PID> 换成上一步的 OwningProcess）
Stop-Process -Id <PID> -Force

# 3. 用【项目 venv】的 Python 重新启动后端（关键：不要用系统 python）
cd backend
C:\Users\HUAWEI\.workbuddy\binaries\python\envs\default\Scripts\python.exe -m uvicorn app.main:app --host 0.0.0.0 --port 8000

# 4. 验证
curl http://127.0.0.1:8000/api/models     # 应返回模型数组
curl http://127.0.0.1:3000/api/models     # 经前端代理也应返回同样结果
```

### 验证结果（本次修复后）

- `GET /api/models` 正常返回 3 个原有模型（openai-gpt4o、deepseek-chat、anthropic-claude）；
- `POST /api/models` 新增模型成功，立即出现在列表且写入 `models.yaml`；
- 前端 3000 代理链路返回同样结果；
- 前端构建 `npm run build` 通过。

### 前端加固

为降低再次误判，`App.jsx` 的模型列表新增了加载状态：

- 后端连不上时显示红色「后端服务未连接」提示 + 「重新连接」按钮，而非静默的空列表；
- 加载中显示 Spin，确无模型时显示 Empty 提示；
- `listModels()` 兼容数组与 `{models:[...]}` 两种返回结构。

> **一句话总结**：遇到"模型全没了/加不上"，先确认后端 8000 端口是否真的在服务（`curl http://localhost:8000/api/models`），再用项目 venv 重启后端即可，配置数据不会丢。

---

## 十三、三项改进：后端连接 / 文件随对话发送 / 通用报告能力

### 13.1 后端连接失败——根治
- **现象**：前端连不上后端，模型列表为空、添加无反应（本次再次复现）。
- **根因**：用系统 Python（WindowsApps / 系统 3.14）执行 `python run.py`，把 8000 端口绑成 `Bound` 僵死态（占端口不监听），前端连不上、新后端又因端口被占起不来。
- **修复**：改造 `backend/run.py` 加入**自举保护**——启动时检测关键依赖，若当前解释器缺依赖自动 `os.execv` 切换到项目 venv 重启；并增加端口预检告警（打印 `netstat`/`taskkill` 命令）。现在**任意 Python 执行 `python run.py` 都会自动切到正确环境**，不再僵死。

### 13.2 文件随对话内容一起提交发送
- **原问题**：`FileReceiver` 选的文件只停在输入框/本地展示；聊天发送时只带附件元信息，模型读不到文件内容。
- **改动**：
  - 前端发送时把附件作为**用户消息的一部分**（`message.attachments`），用户气泡像"附件消息"一样展示文件名 chips；`cleanMessages` 保留附件字段，刷新历史后仍在。
  - 文件在「导入文件」时已上传到后端会话数据集；`POST /api/chat` 新增：`fs.format_dataset_for_chat(session_id)` 把表格（文本视图）/文字内容格式化后**拼接到用户消息正文**，模型真正读到。
  - 会话历史存原始输入 + `attachments` 元信息（界面干净），用 `model_content` 字段给模型读拼接版；用 `topic` 字段给报告模式提供纯净主题。
  - 修复细节：流式结束时用 `user_msg` 引用恢复原文（不能用 `session[-1]`，否则会覆盖助手回复），并用 `finally` 保证异常时也恢复与持久化。

### 13.3 报告模式 = 通用文件生成能力
- **原问题**：`agent.py` 硬编码"光电产业 / 江西 / LED / 光伏"表格模板与检索词，报告模式被限定为光电产业报告；且只输出文字，不落地文件。
- **改动（全部去行业绑定）**：
  - `TABLE_OUTPUT_GUIDANCE` 改为通用指引：表格结构/数量由模型依用户需求与资料自行决定，不预设任何行业/地区/固定表头。
  - `plan_queries` 的追加检索词改为基于**当前主题动态生成**（`{topic} 政策 文件`、`{topic} 龙头企业 名单`、`site:gov.cn {topic} 政策` 等），跟随用户输入。
  - 报告/深度模式主题从 `topic` 字段读取（不受附件正文干扰），并把用户随消息发送的附件内容并入检索资料。
  - 新增 `POST /api/files/report` 的 `mode` 支持：`excel`（表格）/ `markdown`（完整报告文档）/ `text`（纯文本），并可传 `content`（大模型生成的正文）直接落盘为文档——**无附件也能生成纯文档**。`ReportRequest` 增加 `content` 字段；`file_service.build_document_report()` 生成 `.md/.txt`；下载接口按扩展名返回正确的 `Content-Type`。
  - 前端：报告模式根据用户输入自动判断——提到"表格/Excel/xlsx"→生成 Excel 表格，否则→生成 Markdown 报告文档；「文件与报告」面板提供"生成 Excel 表格""生成 Markdown 报告文档"两个按钮。文案不再出现光电/固定产业限定。

### 验证结果
- 后端：py_compile 全通过；附件注入、主题提取、Markdown/Excel 生成、格式校验、消息恢复 5 项脚本检查全 PASS；HTTP 文档生成/下载全 PASS。
- 前端：`npm run build` → `Compiled successfully`。
- 连通：后端 `/` 与前端 `:3000/api/models` 均正常返回。

## 十四、附件内容理解与参考文献折叠

### 14.1 问题
- `.doc` / `.docx` 虽然在扩展名白名单里，但 `parse_file()` 没有对应解析分支，一律落入 `binary`，模型拿不到任何正文——表现为"只能接收文件，无法获取文件内容"。
- 前端一次可选 10 个文件，后端上传接口也没有数量上限，与"单次最多 3 个"的要求不一致。
- 网络搜索返回的 `## 参考资料` 是普通 Markdown 列表，默认全部展开，影响阅读。

### 14.2 修复
- **Word 真实解析**（`backend/app/services/file_service.py`）：
  - `.docx`：用 `python-docx` 按文档顺序遍历段落与表格；表格同时产出结构化 `tables`（供 Excel 报告与问答）和文本视图（供注入对话）。
  - `.doc`（旧版 OLE 二进制）：用 UTF-16LE / GB18030 双解码尽力抽取可读文本，并给出"建议另存为 .docx"的解析说明。
  - 解析说明 `note` 透传到上传结果、数据集接口并注入模型上下文，便于模型判断资料可靠性。
  - `requirements.txt` 增加 `python-docx==1.2.0`（本机 venv 已有 1.2.0）。
- **单次最多 3 个文件**：前端 `FILE_MAX_COUNT = 3`、`FileReceiver.maxCount` 默认 3；后端 `MAX_FILES_PER_UPLOAD = 3`，超限直接返回 400 且不落盘、不解析。前端超额文件被阻止并明确提示"单次最多只能接收 3 个文件，超出的 N 个已被阻止"。
- **发送兜底**（`frontend/src/App.jsx`）：`send()` 新增 `ensureAttachmentsParsed()`——用户选完文件直接点"发送"时，自动完成上传解析，确保 Excel/Word 正文进入模型上下文，无需先手动点"导入并读取"。
- **参考文献默认折叠**（`frontend/src/App.jsx`）：`splitReferences()` 把正文末尾的 `## 参考资料` 拆出，交给 `ReferenceCollapse` 面板（antd `Collapse`，`defaultActiveKey=[]`）渲染，标题显示"📚 参考资料（N 条）· 点击展开查看来源"，点击后才展开链接列表；从会话历史恢复后同样保持折叠。

### 验证结果
- 后端：py_compile 通过；docx（正文+表格）、xlsx、doc 降级抽取、对话内容注入、上传 4 个文件返回 400——五项脚本检查全 PASS。
- 前端：`npm run build` → `Compiled successfully`。
- 端到端：真实 HTTP 上传 `.docx` 后，数据集接口可读出段落与表格内容，模型上下文注入文本包含文件正文。

## 十五、表格/文档内容进入智能体的根因修复与 20 用例验证

### 15.1 根因（关键）
- 用户提供的 `表1_江西光电产业政策汇总(国家省市).xlsx` 内部 `<dimension ref="A1">` 元数据错误
  （实际有 20 行 4 列数据，却只声明 A1）。后端 `file_service.parse_table()` 使用
  `openpyxl.load_workbook(..., read_only=True)`，只读模式**信任该错误 dimension**，
  结果只解析出一个单元格（表头「层级」）——这就是"智能体无法接收输入表格内容"的真正原因。
- 次要问题：用户改回的原配置 Python 环境（pythoncore-3.14-64）缺少 `xlrd`、`python-docx`，
  旧版 `.xls` 与 Word 文档会解析失败。

### 15.2 修复
- `backend/app/services/file_service.py`：在遍历工作表前调用 `ws.reset_dimensions()`，
  忽略错误的 dimension 元数据，按实际单元格读取。修复后该 Excel 正确解析出 19 行数据、4 列表头。
- 在当前原配置环境补装项目 `requirements.txt` 已声明的 `xlrd==2.0.2`、`python-docx==1.2.0`
  （未新建虚拟环境、未切换运行环境）。

### 15.3 20 个测试用例与结果（全部 PASS）
- 测试数据：`backend/tests/fixtures/`（19 个夹具：10 个补充 Excel + 1 个 CSV + 8 个文档），
  加上用户桌面 Excel 作为用例 1，共 20 个用例。
- 生成脚本：`backend/tests/gen_fixtures.py`（在当前项目环境运行，生成真实可解析文档）。
- 测试套件：`backend/tests/test_upload_parse_chain.py`（标准库 unittest + FastAPI TestClient，
  无需 pytest、无需外部服务）。每个用例验证三段完整链路：
  1) `parse_file` 解析出非空内容且无错误；2) `/api/files/upload` 上传登记成功；
  3) `/api/chat` 交给模型的用户消息正文**确实包含文件关键内容**（直接证明智能体读到文件）。
- 运行命令（用后端同一环境）：
  ```
  cd backend
  python tests/gen_fixtures.py            # 首次生成测试数据
  python tests/test_upload_parse_chain.py # 运行 20 个用例
  ```
- 完整结果见 `backend/tests/test_result.txt`：`Ran 20 tests ... OK`（20/20 通过）。

| # | 用例 | 场景 | 结果 |
|---|------|------|------|
| 1 | 用户政策表 | dimension 错误的多行表（根因） | PASS |
| 2 | 标准 Excel | 50 行标准表格 | PASS |
| 3 | 多 Sheet | 2 个工作表 | PASS |
| 4 | 大数据量 | 1200 行 | PASS |
| 5 | 空值 | None / 空字符串混排 | PASS |
| 6 | 特殊内容 | 公式 / 引号 / 换行 | PASS |
| 7 | 合并单元格 | 跨列合并 | PASS |
| 8 | 纯表头 | 无数据行 | PASS |
| 9 | 宽表 | 30 列 | PASS |
| 10 | 中文产业表 | 中文字段与企业名 | PASS |
| 11 | 错误 dimension | 人工篡改 A1（根因回归） | PASS |
| 12 | CSV | UTF-8 BOM | PASS |
| 13 | docx 报告 | 段落 + 表格 | PASS |
| 14 | 空 docx | 空文档不报错 | PASS |
| 15 | UTF-8 txt | 中文文本 | PASS |
| 16 | GBK txt | 编码回退 | PASS |
| 17 | Markdown | 结构化文本 | PASS |
| 18 | JSON | 结构化数据 | PASS |
| 19 | 超长文本 | 6 万字截断 | PASS |
| 20 | 特殊字符 md | 货币/符号保留 | PASS |

### 15.4 真实后端端到端
- 通过真实 HTTP 上传用户 Excel 到运行中的服务（8000 端口），`table_count=1`、`row_count=19`，
  `/api/files/dataset/{sid}` 返回完整 20 行 4 列与政策正文，确认线上服务已加载修复代码。

## 十六、报告生成增强与权威来源优先检索

### 16.1 报告生成：可编辑 Word 文档 + 指定保存路径 + 明确返回

**新增能力**
- **可编辑 Word 文档（.docx）**：`build_docx_report()` 用 python-docx 生成真正的 Word 文档，
  WPS / Microsoft Word 桌面可双击直接打开编辑。正文支持 Markdown 标题、列表、表格、
  `[标题](URL)` 超链接（渲染为真正可点击的 Word 超链接）；附件数据以真实 Word 表格写入；
  末尾"参考资料"章节标注权威级别。
- **指定保存路径**：`/api/files/report` 与所有 build 函数新增 `output_dir` 参数，
  可传绝对路径（如桌面、WPS 云同步目录）或相对 `backend/data/files/` 的路径。
  前端面板提供"保存路径"输入框。保存到默认 reports 目录时 `download_url` 可用；
  保存到外部路径时返回绝对路径、`download_url` 为空并提示直接打开。
- **明确返回文件名与路径**：响应顶层与 `report` 内均含
  `file_name`（文件名）、`file_path`（绝对路径）、`rel_path`（下载相对路径）、`format`、`size`。
  前端结果弹窗清晰展示"文件名 / 完整保存路径 / 文件格式"。
- **报告模式自动额外落盘**：选择"报告模式"提问后，智能体除在对话区输出报告外，
  还会自动额外生成两份文件：用户要表格→Excel + 可编辑 Word；否则→可编辑 Word + Excel，
  保存路径跟随"保存路径"输入框。检索到的来源清单（含权威标注）一并写入文档。
- 下载接口 `/api/files/download` 新增 `.docx` 的 `Content-Type`；`list_reports` 纳入 `.docx`。

### 16.2 权威来源优先检索：提升查找准确性与严谨性

**核心问题**：此前搜索结果"谁排前用谁"，无来源分级，政府职能等信息易混入未证实的杂乱报道；
且 `web.py` 曾写死一个失效的 BoCha 密钥，失败时静默污染结果。

**修复与新增**
- 移除硬编码密钥，改为仅从环境变量 / `backend/.env` 读取 `BOCHA_API_KEY`，未配置走免费兜底链。
- 新增权威来源管理服务 `services/source_service.py` 与配置 `config/sources.yaml`，
  内置 17 个默认来源：政府官网(8)、官方发布(2)、权威媒体(7)。
  新增路由 `routers/sources.py`：
  - `GET /api/sources`（列表+偏好+统计）、`POST /api/sources`（增删改）、
    `DELETE /api/sources/{id}`、`PUT /api/sources/settings`（检索偏好）、
    `POST /api/sources/reset`（恢复默认）、`GET /api/sources/check?url=`（来源识别验证）。
- 前端"📁 文件与报告"面板新增【权威来源管理】入口，可增删来源、切换分类、设优先级，
  并配置检索偏好：优先检索权威来源 / 权威结果排前并标注 / 仅采信权威来源（严格）/ site 查询条数。
- 检索层 `web.py`：`web_search_structured()` 先用 `site:` 在政府/官方域名定向检索，
  再并入常规兜底结果，按权威来源加权重排并标注来源级别，过滤问答社区等杂乱站点；
  严格模式下仅保留权威来源。`search_and_read()` 优先抓取权威来源正文，
  整合文本中每条来源标注【政府官网】/【官方发布】/【权威媒体】/【普通来源】。
- 智能体 `agent.py`：各 system prompt 明确"政府职能/政策/官方数据以政府官网为准、
  权威媒体补充、普通来源标注证据等级、避免未证实报道"；
  政策类主题的 `plan_queries()` 基于用户配置的政府域名动态生成 `site:` 查询；
  参考资料清单标注权威级别。

### 16.3 验证结果（全部 PASS）
- `tests/test_report_and_sources.py`：来源识别/CRUD/加权、docx 正文与表格与来源、
  指定路径保存、excel/markdown 兼容等 **26 项全 PASS**。
- `tests/test_http_e2e.py`：真实 HTTP 来源 CRUD、报告生成(docx/excel/markdown/指定路径)、
  下载与 Content-Type、报告列表等 **20 项全 PASS**。
- 检索层：硬编码密钥已移除；真实联网检索"工业和信息化部 职责"返回结果 100% 为政府官网来源并正确标注。
- 前端 `npm run build` → `Compiled successfully`。
- 运行命令（原配置环境）：
  ```
  cd backend
  python tests/test_report_and_sources.py   # 函数级回归（需先启动服务可选）
  python tests/test_http_e2e.py             # HTTP 端到端（需后端在线）
  ```

## 十七、文件入口收敛与"只含表格"的纯净文件生成

### 17.1 需求与设计原则
- 用户输入提示词与上传文件是不可修改的任务前提：输出文件忠实呈现用户指定内容，不改写、不清理。
- 文件导入入口收敛到消息发送区唯一的【文件导入】按钮；左侧面板不再有导入入口。
- 文档类型由用户在消息中说明（"导出 Excel 表格"→xlsx；"生成可编辑 Word 文档"→docx；
  "生成 Markdown"→md），文件区域不再让用户选择文档类型。
- **报告模式 ≠ 把所有回答打印成报告**：助手的文字分析正常显示在对话区；只有用户在消息里
  明确要求生成文件时才落盘，且输出文件只包含用户指定的表格及其内容，不含分析过程、
  推理说明、参考资料等无关内容。一次只生成用户要求的那一份文件。

### 17.2 改动
- 后端 `services/file_service.py`：新增
  - `extract_markdown_tables(text)`：从回答正文提取 Markdown 表格块（表头 + 数据行，跳过分隔行），
    表格名取最近的 Markdown 标题，天然不含正文分析文字。
  - `build_tables_file(session_id, content, title, mode, output_dir)`：把提取到的表格写成
    xlsx（每表一个 Sheet）/ docx（可编辑 Word 真表格）/ md，文件内容只有表格本身。
- 后端 `models.py`：新增 `TableExportRequest`；`routers/files.py`：新增
  `POST /api/files/export-tables`（返回 file_name / file_path / download_url）。
- 前端 `api.js`：新增 `exportTables()`；`App.jsx`：
  - 新增 `detectOutputMode()` 从用户消息识别文件类型；
  - 新增 `doExportTables()`，报告模式按需只生成用户要求的一份文件；
  - 移除左侧文件导入按钮与三个文档类型生成按钮；消息区按钮文案改为【文件导入】；
  - 报告模式不再把 `assistantFullText` 整段写入文件。

### 17.3 验证（全部 PASS）
- `tests/test_table_export.py`：表格提取 2 张、三种格式（xlsx/docx/md）内容只含表格、
  不含"分析/推理/参考资料"、无表格返回 400、指定保存路径，共 30+ 项检查全 PASS。
- 真实 HTTP 端到端：含两个表格的回答经 `/api/files/export-tables` 生成 xlsx，
  sheet 为「政策分级表/企业表」，仅含表格数据，无分析/推理/参考资料。
- 前端 `npm run build` → `Compiled successfully`。
- 运行：`cd backend && python tests/test_table_export.py`（需后端在线）

---

## 十八、报告模式表格升级为专业清单版式（2026-11-16）

### 18.1 问题
用户对比两份表格发现差距大：参考成果表（`江西光电产业_政策与企业清单.xlsx`）具备
说明行、深蓝表头、多级分组、层级着色、来源链接、置信度、汇总、冻结与筛选；
而报告模式旧输出（`1.xlsx`）是平铺表格，仅普通蓝表头、默认字体、无边框/层级/列宽优化。

### 18.2 改动（仅作用于表格呈现，不改变任何提取到的文字，保证数据准确性）
- `services/file_service.py` 新增专业清单渲染层：
  - `_write_styled_excel_sheet(ws, table)`：微软雅黑、深蓝表头白字、全边框、自动换行；
    识别"说明：/【大类】/①子类/合计"行分别渲染为 浅灰说明行 / 深蓝合并分组 /
    浅蓝合并子分组 / 浅绿汇总；层级列浅橙底；链接列蓝色超链接；置信度高/中/低着色；
    智能列宽（摘要/链接列更宽）、冻结表头、自动筛选、横向打印适配。
  - `_classify_row()` / `_is_level_value()` / `_disp_width()` / `_norm_row()` 辅助函数。
  - `extract_markdown_tables()` 增加捕获表格前紧邻的"说明："行写入 `note` 字段。
- `agent.py` 的 `TABLE_OUTPUT_GUIDANCE` 增加"清单类表格结构化要求"：引导模型输出
  说明行、完整字段维度、大类/子类分组行、汇总行、来源链接与置信度（均为按需，不编造）。
- docx / markdown 导出逻辑保持不变，三种格式兼容性不受影响。

### 18.3 验证（全部 PASS）
- `tests/test_table_style.py`：说明捕获、深蓝表头、大类/子类分组与合并、层级着色、
  边框、超链接、置信度着色、汇总行、冻结、筛选、智能列宽、微软雅黑，共 20+ 项 PASS。
- 回归：`test_upload_parse_chain.py` 20 项、`test_report_and_sources.py` 26 项、
  `test_http_e2e.py` 20 项、`test_table_export.py` 30+ 项 全部 PASS。
- 样例：`data/files/reports/tables_demo_*.xlsx`，两 Sheet 结构与参考表对齐。

---

## 十九、检索逻辑修复：结果过少 / 大多是无关门户首页（2026-11-16）

### 19.1 问题
同一提示词（如"江西 光电产业 政策 规划"）下，参考智能体可返回 50~100 条有效结果，
本平台只搜到 3 条且大多是"江西省人民政府门户 / 江西简介 / 政府网首页"等无关页面。
本次仅改检索链路，未动任何表格/报告模板。

### 19.2 根因（均在 app/tools/web.py 与 app/agent.py）
1. `search_and_read` 把"进入资料的摘要条数"与"抓取正文数(fetch_n=3)"绑死，
   只有 3 条来源进入模型资料 → 表格只能写 3 条。
2. `rank_results` 纯按域名权威 priority 排序，**门户首页命中 gov.cn 高优先级而霸榜**，
   恰好占据被抓取的前 3 条 → "大多无关"。
3. `web_search_structured` 结果硬顶 `max(top_k,8)=8`，且 site: 查询先塞满名额。
4. `raw_search` **首个引擎命中即返回**，单引擎只给 3~5 条时不聚合其它引擎 → 召回过少。
5. 完全没有基于查询的相关性筛选/排序。

### 19.3 修改
- `web.py`：
  - 新增 `_relevance_score()` / `_query_tokens()` / `_is_homepage_like()` / `_STOP_TOKENS`：
    查询与结果的相关性打分（中文 2-4 字片段匹配，去停用词，标题权重更高）。
  - `web_search_structured` 重写：**多引擎聚合召回**（累计到 k 条即停，不再首命中即返回）、
    首页/栏目页**降权不删除**（严格模式才删）、综合排序 = 相关性(0.6) + 权威(0.25) - 首页惩罚(0.3)、
    返回上限放宽到 `max(top_k,20)`；新增**引擎熔断**（某引擎返回空则本次调用内跳过，
    解决 site: 多域名 × 失效引擎串行空转导致 55 秒卡顿）。
  - `search_and_read`：**摘要条数(max_sources=20)与正文抓取数(fetch_n)解耦**，全部相关摘要进入资料。
  - 各引擎 HTTP 超时 15s→10s。
- `agent.py`：SEARCH_TOP_K 8→20、SEARCH_FETCH_N 3→8、DEEP_FETCH_N 4→12。
- `config/sources.yaml` + `models.py`：max_site_queries 4/3→2（减少门户首页型无效查询与耗时）。
- 严守严谨性：黑名单与 strict_official 严格模式保留，未靠放宽过滤堆无关结果。

### 19.4 同提示词回归对比（tests/test_search_baseline.py，确定性模拟，公平同判据）
| 指标 | 修复前 | 修复后 |
|---|---|---|
| 单次检索结果数 | 5 | 13 |
| 其中相关结果 | 3 | 10 |
| 前 3 条相关 | 1 | 3 |
| 前 3 条门户首页 | 3 | 0 |
| 进入资料来源数 | 3 | 13 |
| 其中相关 | 1 | 8 |

真实网络冒烟：耗时 55s→16.5s；返回条数 7。注意：当前环境仅 bing 可返回、其余国内引擎被反爬返回 0，
且免费引擎对"光电产业"这类小众词召回弱（多为泛"江西"结果），已由相关性排序降权。
要稳定达到 50~100 条真实政策，需配置专业搜索 API（`.env` 中 `BOCHA_API_KEY` 或
`WEB_SEARCH_PROVIDER=tavily/serpapi` + `WEB_SEARCH_API_KEY`）——平台已支持，属外部配置。
- 回归测试：upload 20 / report&sources 26 / http_e2e 20 / table_export 30+ / table_style 20+ 全部 PASS。

---

## 二十、切换为"仅博查"检索模式（2026-11-17）

### 20.1 背景与真正的根因
用户反馈"已把 API 填进去了还是不行"。排查发现：博查 key 其实早已写在
`backend/.env.example`（`BOCHA_API_KEY=sk-e794...`），但**从未被复制成 `backend/.env`**，
而 `web.py` 只从 `backend/.env` / 环境变量读取 key → `BOCHA_API_KEY` 始终为空，
代码每次都跳过博查、走免费兜底链（仅 bing 可用、召回弱）。这就是"填了不生效"的真正原因。

### 20.2 改动
- 新建 `backend/.env`（由 `.env.example` 落地），写入真实博查 key，使 `BOCHA_API_KEY` 生效。
- `web.py` 新增开关 `WEB_SEARCH_ONLY_BOCHA`（`.env` 中已设为 `true`）：
  - `raw_search` 只调用博查；博查零结果或失败时**明确报错、不回退**到
    bing/baidu/sogou/so360/toutiao/duckduckgo（便于定位 key/额度/网络问题）。
  - 关闭开关即可恢复"博查优先 + 免费兜底链"的原逻辑，可逆。
- 未改任何表格/报告模板，未改相关性排序逻辑。

### 20.3 验证（同提示词"江西 光电产业 政策 规划"）
| 指标 | 免费兜底链（旧） | 仅博查（新） |
|---|---|---|
| 返回条数 | 7 | 20 |
| 耗时 | 16.5s | 0.7s |
| 门户首页类 | 混有泛首页 | 0 |

端到端 `search_and_read("江西 光电产业 政策")`：20 条来源进入资料、耗时 2.1s，
前两条为"江西省支持半导体发光二极管(LED)产业政策措施""江西省光伏产业规划"等精准政策。
博查 key 直连验证：单次 0.4s 返回 19 条。
- 回归：upload / report&sources 26 / http 20 / table_export / table_style 全部 PASS，基线对比不受影响。

---

## 二十一、企业名单完整度提升：从 17 家到可核实企业全量召回（2026-11-17）

### 21.1 诊断结论（非推测）
用户查"江西光电产业和政策"只出 17 家企业，其他智能体出上百家。核查发现：
- **没有"17 家"硬编码**——17 是模型自己统计的可核实条目数（`sessions.json` 原文"实际可核实 17 项"）。
- 企业**只来自实时联网检索**，全库无企业名录知识库。
- 五个叠加主因：①report/deep 提示词无"数量诉求"只有"严禁编造"抑制（且 `SYSTEM_PROMPT` 被重复定义、第二次覆盖第一次，导致严谨条款在 chat 模式丢失、企业二次搜索条款只在 chat 生效）；②`ONLY_BOCHA=true` 且博查命中即返回、单次 `count=20` 封顶；③site 定向只打政府官网，无企业名录/财经源；④企业站（普通来源、rel 低）被排序压制 + `max_sources=20` 硬截断；⑤`SEARCH_MAX_CHARS=3000` 把上百家名单页物理截断到十几家。

### 21.2 边界（已遵守）
- ✅ 全面调整数据源（企业专项检索、名录/协会/财经来源、博查多次查询、放开多源兜底）
- ✅ 严格可核实：每条企业来自检索且带 URL，绝不基于模型知识补未核实企业
- ✅ 只求政策表准确，不做企业→政策逐条映射

### 21.3 改动（按优先级）
- **P0-1 提示词错配**：`agent.py` 合并重复定义的 `SYSTEM_PROMPT`（恢复严谨条款并加入"企业名单穷尽"）；`REPORT/RESEARCH_SYSTEM_PROMPT` 补交叉验证；新增 `ENTERPRISE_LIST_GUIDANCE` 并追加到 report/deep 的 `extra`（穷尽可核实主体、不缩减、不编造）。
- **P0-2 放开单源**：`.env` 的 `WEB_SEARCH_ONLY_BOCHA=false`；`web.py` 的 `raw_search` 改为"博查优先但命中即收集、免费多引擎继续补齐"，零结果/异常告警后兜底（不再抛错），保留熔断。改回 true 可恢复单源对比。
- **P0-3 博查多次召回**：实测博查单次 `count=50` 返回 50、`count=100` 仍封顶 50；新增 `bocha_multi()`（不臆造分页，用不同关键词多次查询合并去重）与 `_bocha_variants()`（企业/名单类查询派生"企业名单/企业名录/生产企业"变体，site 与非企业查询不触发）。企业类查询实测召回从 20 → **114 条**。
- **P1-4 来源分类**：`source_service.py` + `sources.yaml` 新增 `directory`（信通院 caict.ac.cn、半导体协会 csa.org.cn）与 `finance_media`（证券时报 stcn.com、上证报 cnstock.com、东方财富 eastmoney.com）两类共 5 个来源，priority 60-72（低于政府）。
- **P1-5 site 扩展**：企业类查询时 `web.py`/`agent.py` 的 site: 定向并入 directory/finance_media 域名（单独取、避免被政府源高 priority 挤掉）；`max_site_queries` 4→8。政策类查询保持纯官方，不被黄页污染。
- **P1-6 核心补搜闭环**：新增 `plan_enterprise_queries()`（模型按主题抽最多 6 个细分方向，每方向产"生产企业名单/龙头企业上市公司/产业园入驻企业"3 条定向查询，避开泛词）；新增 `_enterprise_supplement()`（主循环后执行，URL 全局去重、累计到 `ENTERPRISE_TARGET=40` 或 `ENTERPRISE_MAX_ROUNDS=2` 即止，企业名称只取检索结果），report/deep 均调用。
- **P2-7 数量上限**：`agent.py` TOP_K 20→30、FETCH_N 8→12、DEEP 12→16、`SEARCH_MAX_CHARS` 3000→6000；`web.py` 返回截断 20→30、`max_sources` 20→30。

### 21.4 验证（全部 PASS）
- 新增 `tests/test_enterprise_supplement.py`：14 项（来源分类/识别、细分查询生成与去重、补搜 URL 去重、来源可追溯、专项 dossier 标记）全 PASS。
- 检索基线 `test_search_baseline.py`：单次结果 5→30、相关 3→27、前3相关 1→3、前3首页 3→0、进资料 3→30、相关 1→19。
- 真实网络冒烟（"江西 光电产业 企业 名单"）：单次 30 条（25 条含企业/光电关键词）、进资料 30 条/3.2 万字；细分定向查询去重后 77~128 条/方向（公司名类标题 37~65 条）。
- 全量回归：upload / report&sources 26 / http 20 / table_export / table_style / search_baseline / enterprise_supplement 全部 EXIT=0。

### 21.5 说明
真实细分检索会混入 B2B 平台/问答页（搜狗问问、阿里巴巴等）与"高新技术企业名单公示"类政府公告，质量参差；但它们带来源 URL、可被模型核实，符合"严格可核实"边界（黑名单已过滤知乎/百科等）。名单最终质量仍取决于模型按 `ENTERPRISE_LIST_GUIDANCE` 从资料中甄别真实企业。

---

## 二十二、企业名录知识库：按公司名检索基本信息与政策关联（2026-11-22）

### 22.1 需求与文档事实
用户提供 `桌面/测试数据/江西光电产业企业名录4.xlsx`，要求解析成智能体可直接导入/检索的结构化内容：
输入公司名立即返回基本信息 + 相关政策列表（政策名称/关联依据/适用范围或条件/关键内容摘要/文档来源位置），缺失标注"文档未提供/需确认"，不编造。

解析发现的关键事实（诚实告知，不掩盖）：
- 文档含 `企业信息`(2289 家 × 37 列) 与 `统计结果` 两个 sheet，**没有独立政策文件表**。
- "政策关联信息"只存在于 520 家企业的"企业简介"(AD 列)叙述中的资质/荣誉/认定/入选线索，
  且原文标注"由 AI 生成，仅供参考" → 全部条目标注"需确认"，政策原文/文号/适用条件均"文档未提供"。

### 22.2 产出物
- `backend/data/knowledge/companies_raw.json`：2289 行 × 37 列原始抽取（数据搬运，不改单元格）。
- `backend/data/knowledge/companies_kb.json`：结构化知识库（约 6.4MB）——
  每家企业含 名称/检索别名/基本信息(36列)/企业简介/产业链定位/是否光电/政策关联/政策说明/文档来源位置；
  政策条目 981 条，每条含 政策名称/信息类型/关联依据/适用范围或条件/关键内容摘要/文档来源位置/可信度标注。
- `backend/scripts/build_company_kb.py`：可复现的知识库构建脚本（含"最长匹配去重"，避免"单项冠军"⊂"制造业单项冠军"重复）。

### 22.3 检索能力与接入
- `backend/app/services/company_kb_service.py`：懒加载+缓存+文件 mtime 自动重载；
  `lookup_company()` 支持精确/别名(曾用名+简称)/模糊包含匹配，未命中明确返回"文档未提供"不推测；
  `format_for_model()` 生成可注入资料文本；`search_names()` 名称联想。
- `backend/app/routers/company.py` + 模型 `CompanyQueryRequest`：
  - `POST /api/company/lookup` → 结构化 JSON（status=exact/alias/fuzzy/ambiguous/not_found）
  - `POST /api/company/lookup-text` → 可直接展示/注入模型的资料文本
  - `GET /api/company/search?keyword=` → 名称联想
  - `GET /api/company/stats` → 知识库元信息（规模/构建时间/数据来源与局限）
- `main.py`：预加载知识库并注册 company 路由。
- `chat.py`：用户消息**精确/别名命中**公司时，自动注入本地企业资料作为权威来源（模糊不注入，避免误触发）；
  知识库不可用时静默降级，不影响正常对话。
- 全部检索来自文档抽取，未新增任何政策名称/文号/归属；联网检索功能保持不变。

### 22.4 验证（全部 PASS）
- `tests/test_company_kb.py`：35 项（加载/精确/别名/5字段完整/适用范围全"文档未提供"/未命中标注/模糊/联想/格式化/HTTP 4 接口）全 PASS。
- 真实 HTTP 演示：晶能光电→3 条精准政策(制造业单项冠军/企业技术中心/先进制造业集群)；沃格光电完整基本信息；未命中返回"文档未提供"；名称联想命中多家木林森。
- 回归：upload / report&sources 26 / http_e2e 20 / table_export / table_style / search_baseline / enterprise_supplement 14 全部通过。

## 二十三、公网发布（口令访问 + 访客自填 Key）

### 23.1 启动与访问
```bash
bash start_public.sh              # 后端 8022 + cloudflared 临时隧道，打印 https 地址
PUBLIC_PORT=9000 bash start_public.sh
```
- 后端单端口同时提供页面与 API：`/` 返回前端 HTML，`/api/*` 走接口。
- 生产使用 `config/models.public.yaml`（不含任何密钥），`deploy.env` 提供口令与令牌。
- 临时隧道（`*.trycloudflare.com`）**每次重启地址都会变**，且本机需保持开机；长期使用应改为
  命名隧道（需 Cloudflare 账号）或正式云托管（Render / Railway / 云服务器）。

### 23.2 访问控制
- `POST /api/auth/login` 校验 `ACCESS_CODE`，通过后写入 **HttpOnly + SameSite=Lax** 签名 Cookie（默认 7 天）。
- 未登录访问任何业务接口返回 401；`/api/auth/status` 用于前端判断是否展示登录页。
- 高频接口（对话/上传/报告）按 IP 限流，`RATE_LIMIT_PER_MIN` 默认 30。
- 模型配置的增删改需请求头 `X-Admin-Token`（值取 `deploy.env` 的 `ADMIN_TOKEN`）。

### 23.3 密钥策略（重要）
- `GET /api/models` 只返回 `has_key` 布尔值，**不再返回密钥明文**。
- 访客密钥仅存浏览器 localStorage，随每次 `/api/chat` 请求提交，服务端用完即弃、不落盘。
- 配置了口令后 `ALLOW_SERVER_KEY` 默认 `false`：服务端密钥**不会被使用**，访客不填 Key 会明确报 400，
  不会在无感知情况下消耗服务端额度。若确实要共享服务端密钥，需显式设 `ALLOW_SERVER_KEY=true`。

### 23.4 数据与清理
- 报告落盘在 `backend/data/files/reports`，每次生成后按修改时间只保留最近 `REPORT_KEEP_MAX`（默认 10）个。
- 历史报告支持单个删除：`DELETE /api/files/report/{name}`（仅允许报告目录内文件，含路径穿越校验）。
- `deploy.env`、`backend/data/`、`backend/webapp/` 已加入 `.gitignore`，勿提交密钥与用户数据。

### 23.5 上线自检
- [ ] 无痕窗口打开链接 → 出现登录页（口令正确才进主界面）
- [ ] 登录后模型列表可见，接口返回无密钥明文
- [ ] 访客未填 Key 时对话返回 400 且提示明确
- [ ] 完成一次流式对话（逐字输出，非等待后整段出现）
- [ ] 报告生成 / 下载 / 删除均可用；无管理员令牌改模型返回 403
- [ ] 手机 4G 网络可访问（排除本地代理干扰）

## 二十四、政策清单知识库与企业问答规则

### 24.1 数据来源与构建
- 源表：桌面「江西光电产业_政策与企业清单.xlsx」，含两个 sheet：政策清单（51 条，国家/省/市三级）、
  细分产业-企业（113 家，7 大光电细分方向）；数据采集截止 2026-10-11。
- 构建脚本 `backend/scripts/build_policy_kb.py`：因 WPS 生成文件含非法样式颜色，openpyxl 无法加载，
  改用 zipfile + ElementTree 直接读 XML（与企业名录4.xlsx 同一处理方式）。
- 产出 `backend/data/knowledge/policies_kb.json`，含：政策 / 企业 / 直接关联 / 间接关联 四部分。
  - **直接关联**（9 条）：政策正文/落点或企业备注中明确点名该企业，证据最强（晶能光电、木林森、
    凤凰光学、宇瞳光学、晶科系、赛维 LDK 等）。
  - **间接关联**（47 条）：仅按「细分方向 + 设区市」交叉得到，明确标注"非政策点名"，仅作背景。
  - 两类严格分开、无重复对；3 条失效/到期政策标记 `现行有效=false`，不作为现行政策引用。
  - 「未获取」「需确认」等占位原样保留，不猜填。

### 24.2 企业问答强制规则
- 服务：`app/services/policy_kb_service.py`（懒加载 + mtime 热重载）。`extract_company_name()` 可从
  自然语言问句提取企业全称（如"晶能光电和哪些政策有关"→"晶能光电（江西）有限公司"），最长匹配优先。
- 命中规则：询问任何企业时，chat 路由与深度模式都强制注入**两张本地表**——
  企业名录表（企业信息/资质线索）+ 政策清单表（直接/间接关联及政策要素），并附带问答规则：
  1. 结合两表如实说明企业与政策关系；明确点名=直接关联，仅方向/区域吻合=间接关联（严禁说成政策点名）；
  2. 只基于可验证信息，不编造政策名称/文号/归属；失效到期政策不作现行引用；
  3. 两表都未收录该企业时，如实说明依据不足，不猜测。
- 两表企业全称可能不一致（如名录库"…集团股份" vs 政策库"…股份"），查询时各按自身优先 probe 匹配。

### 24.3 深度检索规则变更（撤销"无结果即回一句"）
- 旧规则：联网无结果即输出"未搜索到相关信息"，跳过模型综合。
- 新规则：未直接命中不得立即放弃——
  - chat ReAct：web_search 无结果回灌"换关键词/拆子问题继续深入"指令；
  - report/deep：主检索 + 缺口补搜 + 企业专项补搜后仍无资料，触发 `_deep_retry_no_result()`
    生成 3 个换角度关键词再检索一轮，之后仍进入模型综合；
  - 提示词 `DEEP_SEARCH_GUIDANCE` 要求据实整理，只有深入后仍无可靠依据才如实说明
    "现有资料不足以可靠回答：已做深入检索，但未找到可核实的依据"，绝不编造。

### 24.4 验证
- `test_policy_kb.py` 45、`test_no_result_reply.py` 21、`test_company_kb.py` 35、
  `test_report_and_sources.py` 26、`test_deep_two_section_and_report_cleanup.py` 24、
  `test_public_deploy.py` 28、`test_enterprise_supplement.py` 14 —— 全部 PASS（原配置 Python）。
- 端到端：自然语言企业提问的 model_content 同时含问答规则 + 企业名录表 + 政策清单表 + 具体政策关联。

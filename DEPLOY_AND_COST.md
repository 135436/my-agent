# 公网访问、费用与后续改进方案

> 本文是给你做决策用的说明，不包含任何真实密钥。实际密钥请放在 `deploy.env` / `backend/.env`，这两个文件已被 `.gitignore` 忽略，不要发给别人。

---

## 一、怎样让别人用一个网址访问

可以，但“固定网址”必须依赖一个外部服务账号。**我无法替你在 ngrok/Cloudflare 上注册账号或申请域名**，但下面 4 种方案都给出了可执行的步骤；当前项目已经带好脚本。

### 方案 A：Cloudflare 临时隧道（最快，零账号，网址会变）

适合：临时演示、给同事看几分钟。

```bash
cd D:/2026-10-24-15-31-31/llm-agent-platform
bash start_public.sh
```

脚本会打印类似：

```text
公网地址：https://xxxx-xxxx.trycloudflare.com
访问口令：见 deploy.env 中的 ACCESS_CODE
```

特点：

- 不需要注册、不需要域名、免费。
- **每次重启网址都会变**。
- 你的电脑必须保持开机、不睡眠。
- 已经改成只监听 `127.0.0.1:8022`，外网只能经隧道进来，不能绕过访问口令直连。

### 方案 B：ngrok 免费固定域名（推荐先试）

适合：小范围长期使用，网址重启不变。

1. 注册 https://dashboard.ngrok.com/signup
2. 复制 authtoken，在项目根目录执行：

```bash
./tools/ngrok.exe config add-authtoken 你的authtoken
```

3. 在 https://dashboard.ngrok.com/domains 领取一个免费静态域名，例如 `my-agent.ngrok-free.app`。
4. 编辑 `ngrok.env`：

```ini
NGROK_DOMAIN=my-agent.ngrok-free.app
NGROK_REGION=ap
```

5. 启动：

```bash
bash start_fixed.sh
```

特点：

- 免费、固定网址、免费版有带宽/连接数限制。
- 浏览器首次访问会出现 ngrok 提示页，点 “Visit Site” 即可；接口调用可加 `ngrok-skip-browser-warning: 1`。
- 当前 `ngrok.env` 里的 `NGROK_DOMAIN` 是空的，所以**固定网址现在还没有启用**。

### 方案 C：Cloudflare Named Tunnel + 自己的域名（更正式）

适合：希望没有 ngrok 提示页、长期稳定、可绑定自己的域名。

成本：域名约几十元/年；Cloudflare Tunnel 本身免费。

大致步骤：

1. 买一个域名，DNS 托管到 Cloudflare。
2. 安装 cloudflared，执行 `cloudflared tunnel login`。
3. `cloudflared tunnel create llm-agent` 创建隧道。
4. 配置 `config.yml`：
   ```yaml
   tunnel: <tunnel-id>
   credentials-file: C:\Users\你的用户\.cloudflared\<tunnel-id>.json
   ingress:
     - hostname: agent.你的域名.com
       service: http://127.0.0.1:8022
     - service: http_status:404
   ```
5. `cloudflared tunnel route dns llm-agent agent.你的域名.com`
6. 后端用 `HOST=127.0.0.1 PORT=8022 bash start.sh`，再启动 `cloudflared tunnel run llm-agent`。

特点：固定网址、无提示页、免费隧道；需要域名和一点命令行操作。

### 方案 D：云服务器 / VPS（最稳定）

适合：真正给多人长期使用，不想依赖自己的电脑。

- 轻量云服务器约 50~100 元/月（以厂商当前价格为准）。
- 把项目放到服务器，`pip install -r backend/requirements.txt`，用 `start.sh` 或 `uvicorn` 启动。
- 前面加 Nginx/Caddy 做 HTTPS，绑定域名。
- 优点：不依赖你的电脑、可 7×24；缺点：有月费、需要运维、数据在云上。

### 方案对比

| 方案 | 固定网址 | 费用 | 需要账号 | 稳定性 | 适合 |
|---|---|---|---|---|---|
| Cloudflare 临时隧道 | 否 | 免费 | 否 | 中 | 临时演示 |
| ngrok 免费静态域名 | 是 | 免费 | 是 | 中 | 小范围长期 |
| Cloudflare 命名隧道 + 域名 | 是 | 域名年费 | 是 | 较高 | 正式对外 |
| 云服务器 + 域名 | 是 | 服务器月费 + 域名 | 是 | 高 | 多人长期 |

---

## 二、博查等搜索费用怎么处理

模型调用费用：**已经改成使用者自己填模型 Key**（页面「API 设置」），谁使用谁付模型费，平台不承担。

搜索费用有 4 种策略，代码都已支持：

### 策略 1：使用者自己填博查 Key（平台零搜索成本）

- 在页面「API 设置 → 搜索 Key」填写自己的博查 Key。
- 后端只用这个 Key，不消耗平台额度。
- 适合：不想承担任何搜索费用的场景。

### 策略 2：平台承担，但限额 + 降级（当前默认）

`deploy.env` 已配置：

```ini
ALLOW_SERVER_SEARCH_KEY=true
SERVER_SEARCH_DAILY_QUOTA=300
```

含义：

- 使用者没填搜索 Key 时，使用平台的 `BOCHA_API_KEY`；
- 每个 IP 每天最多用 300 次，超过后自动降级到免费搜索引擎（Bing/百度/搜狗/360/头条/DuckDuckGo）；
- 结果有 10 分钟缓存，重复查询不重复计费；
- 报告/深度研究的查询数和抓取页数已收敛，避免一次请求烧掉大量额度。

如果完全不想出搜索费，改成：

```ini
ALLOW_SERVER_SEARCH_KEY=false
```

### 策略 3：只用免费搜索引擎

不配置 `BOCHA_API_KEY` 即可。质量和速度会下降，但零费用。

### 策略 4：混合

- 平台博查 Key 只给“内部/付费用户”，通过不同访问口令或管理员配置区分；
- 外部用户必须自己填博查 Key；
- 或者把搜索 Key 作为订阅权益发放。

> 博查的具体价格/免费额度以 https://bochaai.com/ 当前页面为准；代码里没有写死任何价格。

---

## 三、这次已经改掉的主要问题

### 安全与数据

- 移除了 `models.yaml` 里的明文模型 Key；模型 Key 改为前端按模型填写、只存本机浏览器。
- 所有“模型 Key / 搜索 Key”都只在本次请求使用，不写入服务端配置、不回显。
- 来源管理、外部信号、报告删除/下载增加管理员或会话归属校验。
- 报告列表按 session 过滤，不再列出别人的报告名和会话 ID。
- 下载接口校验文件是否属于当前会话。
- 公网部署增加 `COOKIE_SECURE`、安全响应头、文档页面口令门禁。
- 修复了局域网伪造 `X-Forwarded-For` 绕过限流的问题（默认只信任本机回环代理）。
- 去掉默认 `CORS=*`，只有显式配置 `CORS_ORIGINS` 才开启跨域。

### 数据与存储

- 附件只注入“本次消息实际引用”的文件，不再污染后续对话。
- “清空会话”会同时清空数据集和上传原件。
- 数据集落盘到 `data/files/datasets`，服务重启后仍可读取。
- 上传目录按 `UPLOAD_KEEP_DAYS` 自动清理；报告按会话分别保留最近 10 个。
- 会话历史限制条数和单条长度，避免 `sessions.json` 无限膨胀。
- YAML/JSON 配置改为原子写入，避免断电留下半截文件。

### 性能与长任务

- 报告/深度研究增加查询数、总耗时、资料字符数三重预算。
- 搜索引擎增加跨查询熔断和 10 分钟结果缓存。
- 查询本身是 `site:` 时不再叠加第二层 `site:`。
- 网页抓取限制响应大小，并自动识别 GBK/GB2312 等编码。
- 上传解析、网页抓取、会话落盘移到线程池，避免阻塞所有用户的 SSE。
- 前端增加“停止生成”按钮和请求取消。
- 模型输出达到长度上限时给出提示。
- 修复百度跳转链接被错误拼成搜狗域名的问题。

### 企业-政策匹配（Phase 1）

- 新增确定性匹配服务 `policy_match_service.py`：企业 × 51 条政策逐条判断属地/行业/门槛/证据。
- 企业问题自动切换为企业模式：第一段数据库判定表，第二段才联网补充。
- 新增 `POST /api/company/policy-match`，前端/测试可直接拿结构化结果。
- 政策表已导入扩展字段：适用区域、支持方向标准标签、申报门槛、官方公示名单、证据类型。
  - 当前 1 条政策有独立官方名单（光伏制造规范条件）；
  - 7 条政策有可数值化/文字化门槛；
  - 17 条政策有正文点名企业；33 条仅方向匹配。
- 企业补充页的 113 家细分企业已导入：61 家合并到原企业库，52 家新建档案；营收/专利/高企/专精特新/科技型中小企业字段已进入企业档案。
  - 企业库总数 2289 → 2341。
  - 其余未在补充页的企业仍缺营收/专利/高企，相关门槛会标“待核实/无法判定”。
- 规划/行动方案/纲要类政策单独标“方向相关（非申报条件）”，不再误写“符合”。
- 区分“硬性申报门槛”和“奖励/条款起点”；企业联系方式（手机/邮箱/地址等）按数据库原样展示。
- 官方名单只按法人全称匹配；政策正文中的集团/品牌简称单独标“集团/品牌层面”。
- 新增 `policies_audit.json`：列出官方名单/正文点名中未匹配企业表、门槛解析失败、市级政策城市未识别等数据问题。
- 前端新增“企业政策匹配”面板，可按结论筛选查看 51 条判定。

### 文件与报告

- 支持 PDF 文本层解析（pypdf）和 PPTX 文本/表格解析（python-pptx）。
- 只允许真正能解析的类型；图片/压缩包/旧版 ppt 不再假装“已读取”。
- 没有提取到内容的文件会明确提示“仅保存”。
- 修正“生成报告”被误判为“只导出表格”的逻辑。
- 修复 Word“参考资料”不生成超链接的问题。
- 修复图片预览丢失/内存泄漏。

### 部署

- `start_public.sh` 改为只监听回环地址。
- `start_fixed.sh` 只结束本项目记录的 ngrok 进程，不再 `taskkill` 全机 ngrok。
- `.gitignore` 增加隧道二进制、pid、VS 垃圾目录等。

---

## 四、还可以继续改良的方向

这些不是“必须修”，而是下一阶段值得做的：

1. **用户账号/组织**：现在只有统一访问口令。要做真正的多人平台，建议加账号、角色、每用户数据隔离。
2. **数据库**：会话/报告从 JSON 文件迁到 SQLite/PostgreSQL，解决并发写入和查询。
3. **任务队列**：报告/深度研究改成后台任务（Celery/RQ/ARQ），前端轮询进度，避免长连接超时。
4. **向量检索**：企业/政策表很大时，加入 embedding + 向量库，先检索再注入，减少 token。
5. **OCR**：扫描版 PDF/图片需要 OCR（PaddleOCR/Tesseract）才能读到内容。
6. **对象存储**：上传文件放 MinIO/S3，本地只留索引。
7. **可观测性**：日志、错误追踪、每用户 token/搜索用量统计。
8. **备份与保留策略**：定期备份 `data/`，明确数据保留天数。
9. **前端工程化**：拆分 `App.jsx`、加 TypeScript/ESLint、前端测试、移动端适配。
10. **Docker 部署**：一条 `docker compose up` 启动，方便迁到云服务器。
11. **更细的限流**：按用户（不只是 IP）、按模型、按搜索次数分别限流。
12. **安全加固**：上传文件病毒扫描、内容安全策略（CSP）、管理员操作审计。

---

## 五、现在怎么启动

```bash
# 1) 安装后端依赖（已加入 PDF/PPTX 解析库）
cd D:/2026-10-24-15-31-31/llm-agent-platform/backend
python3 -m pip install -r requirements.txt

# 2) 临时公网（网址会变）
cd ..
bash start_public.sh

# 3) 固定网址（先在 ngrok.env 填域名）
bash start_fixed.sh
```

打开网页后：

1. 输入 `deploy.env` 里的访问口令；
2. 点右上角「API 设置」或左侧「API 设置」，填写当前模型的 Key；
3. 如不想消耗平台搜索额度，可在同一弹窗填写自己的博查 Key；
4. 选择模型/模式，开始对话或报告。

> 注意：`deploy.env`、`backend/.env` 里有访问口令、管理员令牌、博查 Key，**不要直接发给别人**。如果曾经把项目文件夹发给别人或上传网盘，请立即更换这些密钥。
>
> 另外：旧版 `backend/config/models.yaml` 里曾经明文保存过一个 DeepSeek Key，本次已清空。请到 DeepSeek 控制台**吊销旧 Key 并重新生成**，不要继续使用旧值。
>
> 如果需要重新生成访问口令/管理员令牌，可以运行：
>
> ```bash
> python3 -c "import secrets; print(secrets.token_urlsafe(12))"   # ACCESS_CODE
> python3 -c "import secrets; print(secrets.token_urlsafe(24))"   # ADMIN_TOKEN
> python3 -c "import secrets; print(secrets.token_hex(32))"       # AUTH_SECRET
> ```
>
> 然后更新 `deploy.env`，重启服务。

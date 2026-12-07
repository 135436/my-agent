# Render 免费部署（GitHub → 固定公网网址）

目标：把平台部署到 Render 免费 Web Service，得到一个固定网址，例如：

```
https://llm-agent-platform.onrender.com
```

使用者只需打开网址、输入访问口令即可，不再依赖你本机的后端。

> 当前选择：Render 免费 + 国内用户 + 仓库改私有。
> Render 免费实例 **15 分钟无访问会休眠**，再次打开约需 30–60 秒唤醒；
> 免费实例的磁盘是临时的，**上传文件 / 会话历史 / 已生成报告会在重启或休眠后丢失**；
> 企业知识库与政策数据已打包进代码，不受影响。

---

## 一、先把 GitHub 仓库改为私有（重要）

你的仓库目前是 public，任何人可下载 `backend/data/knowledge/` 里的企业名录与政策数据。
如果不想公开：

1. 打开 https://github.com/135436/my-agent/settings
2. 页面底部 **Danger Zone → Change repository visibility → Make private**
3. 输入仓库名确认。

改为私有后，Render 需要被授权访问该仓库（下一步连接 GitHub 时选择授权即可）。

---

## 二、在 Render 部署

1. 打开 https://render.com/ ，用 GitHub 账号登录（免费，无需信用卡）。
2. 右上角 **New → Blueprint**。
3. 连接 GitHub，授权 Render 访问 `135436/my-agent`（私有仓库需要这一步）。
4. 选择该仓库，Render 会自动读取根目录的 `render.yaml`。
5. 在环境变量页面填入三个密钥（其余已由 `render.yaml` 固定）：
   - `ACCESS_CODE`：发给使用者的访问口令（建议 12 位以上随机串）
   - `ADMIN_TOKEN`：管理员令牌（仅你用来改模型配置）
   - `AUTH_SECRET`：Cookie 签名密钥（泄露后登录态可被伪造）
6. 点击 **Apply / Create**，等待构建完成（首次约 3–6 分钟）。
7. 在服务详情页复制网址，形如 `https://xxx.onrender.com`。

生成随机密钥可在本机执行：

```bash
python -c "import secrets; print('ACCESS_CODE=', secrets.token_urlsafe(12))"
python -c "import secrets; print('ADMIN_TOKEN=', secrets.token_urlsafe(24))"
python -c "import secrets; print('AUTH_SECRET=', secrets.token_hex(32))"
```

> 仓库里的 `backend/config/models.public.yaml` 不含任何模型密钥；
> 使用者需要在页面「API 设置」里填自己的模型 Key（以及可选的博查搜索 Key）。
> `ALLOW_SERVER_SEARCH_KEY=false`，平台不承担搜索费用；不填搜索 Key 时自动用免费搜索引擎。

---

## 三、让免费实例尽量“常开”（可选）

Render 免费实例 15 分钟无请求即休眠。如果希望打开就有响应，可以用免费监控服务定时访问：

1. 注册 https://uptimerobot.com/ （免费）。
2. Add New Monitor → HTTP(s) → URL 填
   `https://你的服务.onrender.com/api/health` → 间隔 5 分钟。
3. 免费账号每月约 750 小时实例额度；一个服务 24/7 约 744 小时，刚好在额度内。
   如果还有其他免费服务，可能超额，请酌情调整间隔。

> 即便如此，Render 仍可能重启免费实例；这是免费方案的固有限制。

---

## 四、数据与持久化说明

- **会保留**：代码、企业知识库、政策清单（打包在部署镜像里）。
- **会丢失**：上传的附件、会话历史、已生成报告（免费实例无持久磁盘）。
  报告生成后可立即在弹窗中下载到本地；建议重要结果及时下载。
- 如果以后需要真正的持久化：
  - 升级到 Render Starter（约 $7/月）+ 持久磁盘（约 $0.25/GB/月）；或
  - 迁移到 Fly.io（$5/月额度内≈$0，可挂 1GB 卷）；或
  - 迁移到香港/国内轻量 VPS（约 ¥10–30/月）。

---

## 五、更新代码

1. 本机修改代码后：
   ```bash
   git add -A
   git commit -m "update"
   git push
   ```
2. 如果改了前端源码，先重新构建并同步到 `backend/webapp`：
   ```bash
   bash build_frontend.sh
   git add backend/webapp
   git commit -m "rebuild frontend"
   git push
   ```
3. Render 检测到 `main` 分支更新会自动重新部署（`autoDeploy: true`）。

---

## 六、国内访问提示

Render 节点在新加坡，国内访问速度和稳定性因运营商而异。如果用户反馈慢：

- 先把 `render.yaml` 的 `region` 改成离目标用户更近的区域再部署；或
- 改用香港/国内轻量 VPS（国内访问最好，约 ¥10–30/月）。

---

## 七、常见问题

| 现象 | 处理 |
|---|---|
| 打开要等 30–60 秒 | 免费实例休眠后冷启动，属正常；可用 UptimeRobot 保活 |
| 上传/会话/报告重启后没了 | 免费实例临时盘，属正常；重要文件及时下载 |
| 提示 401 / 需要口令 | 输入 Render 环境变量里的 `ACCESS_CODE` |
| 对话提示未填写 API Key | 在页面「API 设置」填自己的模型 Key（平台不提供模型 Key） |
| 搜索质量差 | 未填搜索 Key 时走免费搜索引擎；可在「API 设置」填自己的博查 Key |
| 构建失败 | 查看 Render Logs；确认仓库里 `backend/requirements.txt`、`backend/webapp` 均存在 |

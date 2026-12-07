# 固定网址部署（ngrok 免费静态域名）

目标：给平台一个**重启后也不变**的网址，其他人直接输入即可访问，例如：

```
https://my-agent.ngrok-free.app
```

本机仍然是后端与数据所在位置；ngrok 只负责把公网请求转发到本机 `127.0.0.1:8022`。
后端只绑定回环地址，外部无法绕过 ngrok 直连，访问口令照常生效。

---

## 一、准备工作（一次性）

### 1. 注册 ngrok 并配置 authtoken

1. 打开 https://dashboard.ngrok.com/signup 注册（免费）。
2. 登录后进入 **Getting Started → Your Authtoken**，复制 authtoken。
3. 在本项目根目录执行（Git Bash）：

```bash
./tools/ngrok.exe config add-authtoken 你的authtoken
```

> 注意：authtoken 是密钥，只通过上面这条命令写入 ngrok 自己的配置文件
> （`%LOCALAPPDATA%\ngrok\ngrok.yml`），不要写进任何脚本、文档或仓库。

### 2. 领取一个免费固定域名

1. 打开 https://dashboard.ngrok.com/domains
2. 点击 **New Domain** / **Create Domain**，在免费静态域名里选一个名字（如 `my-agent`）。
3. 领取后得到形如 `my-agent.ngrok-free.app` 的域名。

### 3. 填写本地配置

编辑项目根目录的 `ngrok.env`：

```ini
NGROK_DOMAIN=my-agent.ngrok-free.app
NGROK_REGION=ap
```

> `ngrok.env` 已被 `.gitignore` 忽略，不会提交；其中只有域名，没有密钥
> （authtoken 由 ngrok 自己保存在用户目录）。

---

## 二、启动

在项目根目录的 Git Bash 中执行：

```bash
bash start_fixed.sh
```

看到类似输出即成功：

```
[1/2] 后端已在 127.0.0.1:8022 运行，直接复用
[2/2] 启动 ngrok 固定域名：https://my-agent.ngrok-free.app
固定网址：https://my-agent.ngrok-free.app
```

把该网址和 `deploy.env` 里的 `ACCESS_CODE` 发给使用者即可。

停止：

```bash
taskkill //F //IM ngrok.exe     # 关掉隧道
# 后端按原方式结束（或结束占用 8022 的 python 进程）
```

---

## 三、让平台尽量 7×24 在线

1. **不要关机/睡眠**（Windows 设置 → 系统 → 电源）：
   ```powershell
   powercfg /change standby-timeout-ac 0
   powercfg /change hibernate-timeout-ac 0
   ```
   笔记本还需在“电源按钮/合盖”里选择“不采取任何操作”。

2. **登录后自动启动（已配置）**：
   - `keepalive.vbs` 已复制到启动目录
     `%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\LLMAgentPlatform.vbs`，
     登录后会自动检查并拉起后端与 ngrok。
   - 计划任务 `LLMAgentPlatformKeepalive` 每 5 分钟检查一次（见第六节）。

3. 更新代码后：结束旧后端与 ngrok，重新执行 `bash start_fixed.sh` 即可，
   **网址不会变**。

---

## 四、免费版限制（重要）

- **浏览器首次访问会出现 ngrok 提示页**，点击 “Visit Site” 后正常使用。
  这是免费版行为，付费版可去掉；程序/接口调用可通过请求头
  `ngrok-skip-browser-warning: 1` 跳过。
- 免费版有**带宽/请求数限制**（以 ngrok 官网当前政策为准）。本平台首屏已
  gzip + 长缓存（约 325KB，二次访问走缓存），文字对话流量较小，小范围使用够用。
- 免费静态域名只在你的 ngrok 账号下唯一且固定；请勿删除该域名，否则网址失效。
- 家宽上行带宽、电脑休眠都会影响访问体验。

---

## 五、排错

| 现象 | 处理 |
|---|---|
| `未配置固定域名` | 检查 `ngrok.env` 的 `NGROK_DOMAIN` |
| `ERR_NGROK_105` / 认证失败 | 重新执行 `./tools/ngrok.exe config add-authtoken ...` |
| `endpoint already online` | 已有 ngrok 在跑：`taskkill //F //IM ngrok.exe` 后重试 |
| 页面打不开/很慢 | 看 `tools/ngrok.log`；可尝试把 `NGROK_REGION` 改为 `jp` 或留空 |
| 提示 429 / 连接数超限 | 免费版限制，减少并发或升级 ngrok 套餐 |
| 改了代码但页面没变 | 重新构建前端并同步 `backend/webapp`，硬刷新浏览器 |

日志：`tools/backend.log`、`tools/ngrok.log`。

---

## 六、为什么会出现“重新点进去无法加载”

页面若显示 `ERR_NGROK_3200`，含义是 **endpoint offline**：固定域名本身没有失效，
而是**本机的后端或 ngrok 进程没有在运行**（电脑睡眠/重启、终端被关闭、进程退出）。
之前就发生过：12/2 网络中断后 ngrok 进入重连，之后本机进程停止，域名便一直离线。

现在已配置自动保活：

- `keepalive.sh`：检查「本地后端 + ngrok 进程 + 公网域名」，任一异常就自动执行
  `start_fixed.sh`；如果只是本机到 ngrok 的网络波动（本机隧道仍在线），不会无谓重启。
- 计划任务 `LLMAgentPlatformKeepalive`：每 5 分钟运行一次。
- 启动项 `LLMAgentPlatform.vbs`：登录时立即运行一次。
- 已关闭交流电下的睡眠/休眠（`standby-timeout-ac` / `hibernate-timeout-ac` = 0）。

注意：

- **整机断电/关机后**，需要开机并登录 Windows，保活才会拉起服务（最长 5 分钟）。
- 若开机停在登录界面、无人登录，用户级计划任务不会运行。
- 免费版浏览器首次访问仍会看到 ngrok 提示页，点 **Visit Site** 即可，这不是故障。

检查命令（Git Bash）：

```bash
curl -s http://127.0.0.1:8000/api/health
tail -20 tools/keepalive.log
tail -20 tools/ngrok.log
MSYS_NO_PATHCONV=1 schtasks /Query /TN LLMAgentPlatformKeepalive
```


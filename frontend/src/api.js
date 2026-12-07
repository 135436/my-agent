// 前端 API 封装（模块：UI / API 层）
// 职责：封装与后端的 HTTP 交互与 SSE 流式对话解析；
// 暴露 listModels / saveModel / deleteModel / loadSession / deleteSession / streamChat。
// 依赖：浏览器 fetch、fetch 的 SSE 解析。
const BASE = "/api";

// 统一处理 401：Cookie 过期/被清时通知 App 回到登录页，而不是一直弹“请求失败”。
const nativeFetch = window.fetch.bind(window);
async function apiFetch(url, options) {
  const r = await nativeFetch(url, options);
  if (r.status === 401 && !String(url).includes("/auth/")) {
    try {
      window.dispatchEvent(new CustomEvent("agent:unauthorized"));
    } catch (_) { /* ignore */ }
  }
  return r;
}

// ─────────────────────── 访问口令（公网部署门禁） ───────────────────────
// 口令保存在 HttpOnly Cookie 中，页面脚本读不到；同源请求自动携带。
export async function authStatus() {
  const r = await apiFetch(`${BASE}/auth/status`);
  if (!r.ok) throw new Error("读取访问状态失败（HTTP " + r.status + "）");
  return r.json();
}

export async function loginWithCode(code) {
  const r = await apiFetch(`${BASE}/auth/login`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ code }),
  });
  if (!r.ok) {
    let detail = "口令不正确";
    try {
      const j = await r.json();
      detail = typeof j.detail === "string" ? j.detail : detail;
    } catch (_) { /* ignore */ }
    throw new Error(detail);
  }
  return r.json();
}

export async function logout() {
  try {
    await apiFetch(`${BASE}/auth/logout`, { method: "POST" });
  } catch (_) { /* ignore */ }
}

// 管理员令牌：仅修改模型配置时需要（由后端校验）
function adminHeaders() {
  const t = localStorage.getItem("agent_admin_token") || "";
  return t ? { "X-Admin-Token": t } : {};
}

export async function listModels() {
  const r = await apiFetch(`${BASE}/models`);
  if (!r.ok) throw new Error("加载模型列表失败（HTTP " + r.status + "）");
  return r.json();
}

export async function saveModel(m) {
  const r = await apiFetch(`${BASE}/models`, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...adminHeaders() },
    body: JSON.stringify(m),
  });
  if (!r.ok) throw new Error("保存模型失败（HTTP " + r.status + "）");
  return r.json();
}

export async function deleteModel(id) {
  const r = await apiFetch(`${BASE}/models/${id}`, {
    method: "DELETE",
    headers: { ...adminHeaders() },
  });
  if (!r.ok) throw new Error("删除模型失败（HTTP " + r.status + "）");
}

export async function loadSession(id) {
  const r = await apiFetch(`${BASE}/sessions/${id}`);
  if (r.status === 404) return [];
  if (!r.ok) throw new Error("加载会话失败（HTTP " + r.status + "）");
  return r.json();
}

export async function deleteSession(id) {
  const r = await apiFetch(`${BASE}/sessions/${id}`, { method: "DELETE" });
  if (!r.ok) throw new Error("清空会话失败（HTTP " + r.status + "）");
}

// ─────────────────────── 文件 / 报告 / 信号 ───────────────────────
// 上传文件：File[] → 落盘 + 解析（表格数据 + 文字内容），返回每个文件的解析预览
export async function uploadFiles(files, sessionId, maxSizeMB = 20) {
  const fd = new FormData();
  files.forEach((f) => fd.append("files", f));
  fd.append("session_id", sessionId);
  fd.append("max_size_mb", String(maxSizeMB));
  const r = await apiFetch(`${BASE}/files/upload`, { method: "POST", body: fd });
  if (!r.ok) {
    let detail = "上传失败（HTTP " + r.status + "）";
    try {
      const j = await r.json();
      detail = j.detail || detail;
    } catch (_) { /* ignore */ }
    throw new Error(detail);
  }
  return r.json();
}

// 查看会话已解析数据集
export async function getDataset(sessionId) {
  const r = await apiFetch(`${BASE}/files/dataset/${encodeURIComponent(sessionId)}`);
  if (!r.ok) throw new Error("读取数据集失败（HTTP " + r.status + "）");
  return r.json();
}

// 清空会话数据集（重新导入前调用，避免残留旧文件）
export async function clearDataset(sessionId) {
  const r = await apiFetch(`${BASE}/files/dataset/${encodeURIComponent(sessionId)}`, {
    method: "DELETE",
  });
  if (!r.ok) throw new Error("清空数据集失败（HTTP " + r.status + "）");
}

// 生成报告：根据会话数据集/正文生成 Excel / Word(docx) / Markdown / 文本文档，
// 保存到指定路径，返回明确的文件名(file_name)与完整路径(file_path)。
export async function generateReport({
  sessionId, title, fileIds, sources, mode, content, outputDir, sourcesList,
}) {
  const r = await apiFetch(`${BASE}/files/report`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      session_id: sessionId,
      ...(title ? { title } : {}),
      ...(fileIds ? { file_ids: fileIds } : {}),
      ...(sources ? { sources } : {}),
      ...(mode ? { mode } : {}),
      ...(content ? { content } : {}),
      ...(outputDir ? { output_dir: outputDir } : {}),
      ...(sourcesList ? { sources_list: sourcesList } : {}),
    }),
  });
  if (!r.ok) {
    let detail = "报告生成失败（HTTP " + r.status + "）";
    try {
      const j = await r.json();
      detail = typeof j.detail === "string" ? j.detail : JSON.stringify(j.detail || j);
    } catch (_) { /* ignore */ }
    throw new Error(detail);
  }
  return r.json();
}

// 用户指定表格导出：从回答正文提取 Markdown 表格，生成只含表格内容的文件。
// mode: excel(xlsx) / docx(可编辑 Word) / markdown，由用户在消息中说明。
export async function exportTables({ sessionId, content, title, mode, outputDir }) {
  const r = await apiFetch(`${BASE}/files/export-tables`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      session_id: sessionId,
      content: content || "",
      ...(title ? { title } : {}),
      ...(mode ? { mode } : {}),
      ...(outputDir ? { output_dir: outputDir } : {}),
    }),
  });
  if (!r.ok) {
    let detail = "表格导出失败（HTTP " + r.status + "）";
    try {
      const j = await r.json();
      detail = typeof j.detail === "string" ? j.detail : JSON.stringify(j.detail || j);
    } catch (_) { /* ignore */ }
    throw new Error(detail);
  }
  return r.json();
}

// 已生成报告清单（只列当前会话的报告，避免看到别人的文件名/会话 ID）
export async function listReports(sessionId) {
  const q = sessionId ? `?session_id=${encodeURIComponent(sessionId)}` : "";
  const r = await apiFetch(`${BASE}/files/reports${q}`);
  if (!r.ok) throw new Error("加载报告列表失败（HTTP " + r.status + "）");
  return r.json();
}

// 删除单个报告（后端会校验报告是否属于当前会话）
export async function deleteReport(name, sessionId) {
  const q = sessionId ? `?session_id=${encodeURIComponent(sessionId)}` : "";
  const r = await apiFetch(`${BASE}/files/report/${encodeURIComponent(name)}${q}`, {
    method: "DELETE",
  });
  if (!r.ok) {
    let detail = "删除报告失败（HTTP " + r.status + "）";
    try {
      const j = await r.json();
      detail = typeof j.detail === "string" ? j.detail : detail;
    } catch (_) { /* ignore */ }
    throw new Error(detail);
  }
  return r.json();
}

// 下载 URL（后端安全校验路径与会话归属）
export function reportDownloadUrl(relPath, sessionId) {
  const s = sessionId ? `&session_id=${encodeURIComponent(sessionId)}` : "";
  return `${BASE}/files/download?path=${encodeURIComponent(relPath)}${s}`;
}

// 发送外部信号（signal=generate_report 时后端自动触发生成）
export async function sendSignal({ sessionId, signal, payload }) {
  const r = await apiFetch(`${BASE}/signals`, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...adminHeaders() },
    body: JSON.stringify({
      session_id: sessionId || "",
      signal,
      ...(payload ? { payload } : {}),
    }),
  });
  if (!r.ok) throw new Error("发送信号失败（HTTP " + r.status + "）");
  return r.json();
}

// 读取信号队列（前端轮询，接收外部信号）
export async function listSignals(sessionId) {
  const q = sessionId ? `?session_id=${encodeURIComponent(sessionId)}` : "";
  const r = await apiFetch(`${BASE}/signals${q}`);
  if (!r.ok) throw new Error("读取信号失败（HTTP " + r.status + "）");
  return r.json();
}

// 企业-政策确定性匹配：返回 51 条政策逐条判定（属地/行业/门槛/证据）
export async function matchCompanyPolicy(name) {
  const r = await apiFetch(`${BASE}/company/policy-match`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name, limit: 10 }),
  });
  if (!r.ok) {
    let detail = "查询政策匹配失败（HTTP " + r.status + "）";
    try {
      const j = await r.json();
      detail = typeof j.detail === "string" ? j.detail : detail;
    } catch (_) { /* ignore */ }
    throw new Error(detail);
  }
  return r.json();
}

// ─────────────────────── 权威来源管理 ───────────────────────
// 获取权威来源列表、检索偏好与分类统计
export async function listSources(category) {
  const q = category ? `?category=${encodeURIComponent(category)}` : "";
  const r = await apiFetch(`${BASE}/sources${q}`);
  if (!r.ok) throw new Error("加载权威来源失败（HTTP " + r.status + "）");
  return r.json();
}

// 新增或更新一个权威来源入口
export async function saveSource(source) {
  const r = await apiFetch(`${BASE}/sources`, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...adminHeaders() },
    body: JSON.stringify(source),
  });
  if (!r.ok) throw new Error("保存来源失败（HTTP " + r.status + "）");
  return r.json();
}

// 删除一个权威来源入口
export async function deleteSource(id) {
  const r = await apiFetch(`${BASE}/sources/${encodeURIComponent(id)}`, {
    method: "DELETE",
    headers: { ...adminHeaders() },
  });
  if (!r.ok) throw new Error("删除来源失败（HTTP " + r.status + "）");
  return r.json();
}

// 更新检索偏好（优先权威 / 权威排前 / 严格官方 / site 查询条数）
export async function saveSourceSettings(patch) {
  const r = await apiFetch(`${BASE}/sources/settings`, {
    method: "PUT",
    headers: { "Content-Type": "application/json", ...adminHeaders() },
    body: JSON.stringify(patch),
  });
  if (!r.ok) throw new Error("保存检索偏好失败（HTTP " + r.status + "）");
  return r.json();
}

// 恢复内置默认权威来源
export async function resetSources() {
  const r = await apiFetch(`${BASE}/sources/reset`, {
    method: "POST",
    headers: { ...adminHeaders() },
  });
  if (!r.ok) throw new Error("恢复默认来源失败（HTTP " + r.status + "）");
  return r.json();
}

// 流式对话：逐事件回调 onToken / onTool / onNotice / onDone / onError
//   onToken(json)  -> 文本增量（后端为字符串）；onTool(json) -> 信息收集步骤 {name, arguments}
//   onNotice(str)  -> 提示（如“达到模型长度上限/检索预算用完”）
//   onDone(json)   -> 完成事件 {messages}；onError(str) -> 错误信息（字符串）
// 注意：必须返回 Promise，调用方才能 await 到流式真正结束。
export function streamChat(
  {
    session_id, model_id, message, enable_web, mode, attachments,
    file_ids, api_key, search_api_key, signal,
  },
  onToken,
  onTool,
  onNotice,
  onDone,
  onError
) {
  const body = JSON.stringify({
    session_id,
    model_id,
    message,
    enable_web,
    ...(mode ? { mode } : {}),
    ...(attachments ? { attachments } : {}),
    ...(file_ids ? { file_ids } : {}),
    // 访客自填密钥：仅随本次请求发送，由后端临时使用，不落盘
    ...(api_key ? { api_key } : {}),
    ...(search_api_key ? { search_api_key } : {}),
  });

  return apiFetch(`${BASE}/chat`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body,
    signal,
  })
    .then((r) => {
      if (!r.ok) {
        // 非 2xx：优先读取后端错误体（chat 接口在非流式阶段会返回 JSON 错误）
        return r
          .json()
          .then((j) => {
            throw new Error(j.detail || j.message || "请求失败（HTTP " + r.status + "）");
          })
          .catch((e) => {
            if (e instanceof Error) throw e;
            throw new Error("请求失败（HTTP " + r.status + "）");
          });
      }
      const reader = r.body.getReader();
      const decoder = new TextDecoder();
      let buf = "";
      const pump = () =>
        reader.read().then(({ done, value }) => {
          if (done) {
            // 冲刷残留缓冲（若存在不完整事件则忽略）
            return;
          }
          buf += decoder.decode(value, { stream: true });
          const parts = buf.split("\n\n");
          buf = parts.pop();
          for (const part of parts) {
            let ev = "token";
            let data = "";
            for (const line of part.split("\n")) {
              if (line.startsWith("event:")) ev = line.slice(6).trim();
              else if (line.startsWith("data:")) data += line.slice(5).trim();
            }
            if (!data) continue;
            try {
              const json = JSON.parse(data);
              if (ev === "token") onToken && onToken(json);
              else if (ev === "tool") onTool && onTool(json);
              else if (ev === "notice") onNotice && onNotice(json);
              else if (ev === "done") onDone && onDone(json);
              else if (ev === "error") {
                if (onError) onError(json);
                else console.error("SSE error:", json);
              }
            } catch (e) {
              /* 忽略畸形事件，避免中断整个流 */
            }
          }
          return pump();
        });
      return pump();
    })
    .catch((e) => {
      // 用户主动停止：不当作错误弹窗
      if (e && e.name === "AbortError") return;
      const msg = e && e.message ? e.message : String(e);
      if (onError) onError(msg);
      else console.error("streamChat error:", msg);
    });
}

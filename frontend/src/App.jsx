import React, { useState, useEffect, useRef } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import {
  Layout,
  Select,
  Switch,
  Button,
  Input,
  List,
  Tag,
  Empty,
  message,
  Spin,
  Modal,
  Progress,
  Descriptions,
  Alert,
} from "antd";
import {
  SettingOutlined,
  SendOutlined,
  GlobalOutlined,
  PaperClipOutlined,
  FileExcelOutlined,
  DownloadOutlined,
  CheckCircleFilled,
  SyncOutlined,
  NotificationOutlined,
  DeleteOutlined,
  SafetyCertificateOutlined,
  KeyOutlined,
  StopOutlined,
} from "@ant-design/icons";
import {
  authStatus,
  loginWithCode,
  logout,
  listModels,
  saveModel,
  deleteModel,
  streamChat,
  loadSession,
  deleteSession,
  uploadFiles,
  clearDataset,
  generateReport,
  exportTables,
  listReports,
  deleteReport,
  reportDownloadUrl,
  sendSignal,
  listSignals,
  listSources,
  saveSource,
  deleteSource,
  saveSourceSettings,
  resetSources,
  matchCompanyPolicy,
} from "./api";
import FileReceiver from "./components/FileReceiver";
import PolicyMatchPanel from "./components/PolicyMatchPanel";
import SourceManager from "./components/SourceManager";
import ConfigForm from "./components/ConfigForm";
import InfoCollect from "./components/InfoCollect";
import ReferenceCollapse from "./components/ReferenceCollapse";
import { MD_STYLE, MD_COMPONENTS } from "./markdown";

// 文件接收器允许的导入类型与限制（按业务需要调整）
// 只保留后端真正能解析出内容的类型；图片/压缩包/旧版 ppt 不再假装“已读取”。
const ALLOWED_FILE_TYPES = [
  ".txt", ".md", ".markdown", ".pdf", ".csv", ".xlsx", ".xlsm", ".xls",
  ".doc", ".docx", ".pptx", ".json", ".log", ".xml", ".html", ".htm",
];
const FILE_MAX_SIZE_MB = 20;
// 单次最多 3 个文件，与后端 MAX_FILES_PER_UPLOAD / FileReceiver.maxCount 保持一致
const FILE_MAX_COUNT = 3;

const { Header, Sider, Content } = Layout;
const { TextArea } = Input;

function uid() {
  return "s_" + Math.random().toString(36).slice(2) + Date.now().toString(36);
}

// 仅保留可展示的消息：用户消息 + 无 tool_calls 的助手消息，
// 过滤掉 tool 角色与模型内部带 tool_calls 的中间推理消息。
function cleanMessages(list) {
  if (!Array.isArray(list)) return [];
  return list
    .filter(
      (m) =>
        m &&
        (m.role === "user" ||
          (m.role === "assistant" && !m.tool_calls))
    )
    .map((m) => ({
      role: m.role,
      content: m.content || "",
      ...(m.attachments ? { attachments: m.attachments } : {}),
    }));
}

// 把助手正文末尾的「## 参考资料」拆出来，交给可折叠面板单独渲染（默认收起）
function splitReferences(content) {
  const text = content || "";
  const m = text.match(/(?:^|\n)## 参考资料[ \t]*\n/);
  if (!m) return { body: text, refs: "" };
  const start = m.index + (m[0].startsWith("\n") ? 1 : 0);
  return {
    body: text.slice(0, start).trimEnd(),
    refs: text.slice(start + m[0].length).trim(),
  };
}

// 从回答末尾的「参考资料」中解析出 {title,url,authority_label}，供 Word 报告写入参考资料章节。
function parseReferences(content) {
  const { refs } = splitReferences(content || "");
  if (!refs) return [];
  const out = [];
  for (const line of refs.split("\n")) {
    const m = line.match(/^\s*\d+\.\s*(?:【([^】]+)】)?\s*\[([^\]]+)\]\((https?:\/\/[^)]+)\)/);
    if (m) out.push({ authority_label: m[1] || "普通来源", title: m[2], url: m[3] });
  }
  return out;
}

// 从用户消息中识别要生成的文件类型（文档类型由用户在消息中说明）。
// 只识别"生成/导出/保存为 xxx 文件"的明确诉求，避免误判普通提问。
// 返回 excel(xlsx) / docx(可编辑 Word) / markdown(md) / null(用户未要求生成文件)。
function detectOutputMode(text) {
  const t = (text || "").toLowerCase();
  // 明确的文件类型关键词
  if (/docx|word文档|word 文档|可编辑文档|可编辑 word|\.doc\b/.test(t)) return "docx";
  if (/markdown|\.md\b|md文档|md 文档/.test(t)) return "markdown";
  if (/xlsx|\.xls\b|excel|电子表格|数据表|表格|excel 表格/.test(t)) return "excel";
  // 泛化的"生成报告/文档"诉求——默认输出完整 Markdown 文档，不再错误地只导出表格
  if (/(生成|导出|输出|保存).{0,8}(报告|文档)/.test(t)) return "markdown";
  if (/(生成|导出|输出|保存).{0,8}文件/.test(t)) return "markdown";
  return null;
}

// 各对话模式的用途说明与示例：在模式选择下方展示，避免用户不清楚该选哪个。
const MODE_HELP = {
  chat: {
    title: "普通对话",
    desc: "一问一答的日常交流：解释、改写、闲聊、简单问答。不会主动联网；如果消息里出现具体企业名称，系统会自动切换到企业模式。",
    example: "帮我把这段话改得更正式一些",
  },
  deep: {
    title: "深度研究",
    desc: "自动联网检索并做深度分析整理。注意：本产品的联网检索能力有限，搜索结果可能不全或不准确，请务必点开来源链接自行核对。",
    example: "江西光电产业 2025 年有哪些新政策？（请核对来源）",
  },
  company: {
    title: "企业模式",
    desc: "先从本地知识库读取该企业的企业档案、相关政策，以及企业与政策之间的关联（第一段严格来自数据库，不编造）；第二段可选联网补充，联网内容仅供参考。",
    example: "晶能光电（江西）有限公司",
  },
  report: {
    title: "报告模式",
    desc: "把结果整理成报告文件（Excel / Word / Markdown），生成后可在弹窗中下载到你的电脑；也可在左侧填写保存路径。",
    example: "整理晶能光电的相关政策并导出为 Excel",
  },
};

export default function App() {
  const [models, setModels] = useState([]);
  // 模型列表加载状态：'loading' | 'ok' | 'error'，用于区分"后端未连接"与"确实无模型"
  const [modelsStatus, setModelsStatus] = useState("loading");
  const [modelId, setModelId] = useState(undefined);
  const [enableWeb, setEnableWeb] = useState(true);
  const [mode, setMode] = useState("chat");
  const modeHelp = MODE_HELP[mode] || MODE_HELP.chat;
  const [messages, setMessages] = useState([]);
  const [input, setInput] = useState("");
  const [loading, setLoading] = useState(false);
  const [cfgOpen, setCfgOpen] = useState(false);
  const [editing, setEditing] = useState(null);
  // 管理员令牌（公网部署修改模型配置时需要）：仅保存在本机浏览器，随请求头发送
  const [adminToken, setAdminToken] = useState(localStorage.getItem("agent_admin_token") || "");

  // 公网访问门禁：checking（检测中）/ need（需输入口令）/ ok（已通过）
  const [authState, setAuthState] = useState("checking");
  const [authRequired, setAuthRequired] = useState(false);
  const [code, setCode] = useState("");
  const [loginBusy, setLoginBusy] = useState(false);

  // 访客自填密钥：按模型分别保存在本机浏览器，随请求临时使用，不上传服务端
  const [apiKeys, setApiKeys] = useState(() => {
    try {
      const saved = JSON.parse(localStorage.getItem("agent_api_keys") || "{}");
      if (saved && typeof saved === "object") return saved;
    } catch (_) { /* ignore */ }
    // 兼容旧版单 Key
    const legacy = localStorage.getItem("agent_api_key");
    return legacy ? { __legacy__: legacy } : {};
  });
  const [searchApiKey, setSearchApiKey] = useState(
    localStorage.getItem("agent_search_api_key") || ""
  );
  const [keyOpen, setKeyOpen] = useState(false);
  const [keyDraft, setKeyDraft] = useState("");
  const [searchDraft, setSearchDraft] = useState("");
  const apiKey = (modelId && apiKeys[modelId]) || apiKeys.__legacy__ || "";

  // 文件接收：已接收的合规附件、导入弹窗开关、接收器命令式句柄
  const [attachments, setAttachments] = useState([]);
  const [fileOpen, setFileOpen] = useState(false);
  const fileRef = useRef(null);

  // 文件导入 → 解析结果（表格/文字）
  const [uploading, setUploading] = useState(false);
  const [dataset, setDataset] = useState(null); // upload 接口返回的解析预览
  const [reportBusy, setReportBusy] = useState(false);
  const [lastReport, setLastReport] = useState(null); // 最近生成的报告结果（含保存路径）
  const [reportList, setReportList] = useState([]);
  const [reportOpen, setReportOpen] = useState(false);
  const [signalBusy, setSignalBusy] = useState(false);
  const lastSignalIdRef = useRef(null); // 轮询外部信号去重
  const [signalWatch, setSignalWatch] = useState(true); // 是否轮询接收外部信号

  // 报告保存路径（用户指定；留空则用后端默认 reports 目录）
  const [savePath, setSavePath] = useState("");
  // 最近一次检索的来源清单（供写入文档"参考资料"，含权威标注）
  const lastSourcesRef = useRef([]);

  // 权威来源管理
  const [sourceOpen, setSourceOpen] = useState(false);
  const [sourceData, setSourceData] = useState({ items: [], settings: {}, stats: {}, categories: {} });
  const [sourceBusy, setSourceBusy] = useState(false);
  const [sourceForm, setSourceForm] = useState({
    id: "", name: "", domain: "", category: "government", homepage: "", priority: 50, enabled: true, note: "",
  });
  const [editingSource, setEditingSource] = useState(false);

  // 企业政策匹配面板（独立于聊天，便于直接查看 51 条判定表）
  const [policyOpen, setPolicyOpen] = useState(false);
  const [policyName, setPolicyName] = useState("");
  const [policyData, setPolicyData] = useState(null);
  const [policyBusy, setPolicyBusy] = useState(false);
  const [policyFilter, setPolicyFilter] = useState("matched");

  const [sessionId, setSessionId] = useState(
    () => localStorage.getItem("agent_sid") || uid()
  );
  const abortRef = useRef(null);
  const scrollRef = useRef();

  useEffect(() => {
    localStorage.setItem("agent_sid", sessionId);
  }, [sessionId]);
  useEffect(() => {
    try {
      localStorage.setItem("agent_api_keys", JSON.stringify(apiKeys));
    } catch (_) { /* ignore */ }
  }, [apiKeys]);
  useEffect(() => {
    if (searchApiKey) localStorage.setItem("agent_search_api_key", searchApiKey);
    else localStorage.removeItem("agent_search_api_key");
  }, [searchApiKey]);
  // 后端返回 401（Cookie 过期/被清）时回到登录页
  useEffect(() => {
    const onUnauthorized = () => {
      setAuthState("need");
      message.warning("登录已过期，请重新输入访问口令");
    };
    window.addEventListener("agent:unauthorized", onUnauthorized);
    return () => window.removeEventListener("agent:unauthorized", onUnauthorized);
  }, []);
  // 启动时先校验访问权限（决定显示登录页还是主界面），通过后再加载模型列表。
  // 注意：authState 初始为 "checking"，若这里不调用 checkAuth，页面会永远停在加载态。
  useEffect(() => {
    checkAuth();
    // eslint-disable-next-line
  }, []);
  useEffect(() => {
    if (authState === "ok") restoreSession();
    // eslint-disable-next-line
  }, [authState]);
  useEffect(() => {
    if (scrollRef.current)
      scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
  }, [messages]);
  useEffect(() => {
    if (authState !== "ok") return;
    refreshReports();
    refreshSources();
    // eslint-disable-next-line
  }, [authState, sessionId]);
  // 轮询外部信号：接收外部系统触发的处理结果
  useEffect(() => {
    if (!signalWatch || authState !== "ok") return;
    pollSignals();
    const timer = setInterval(pollSignals, 4000);
    return () => clearInterval(timer);
    // authState 必须进依赖：否则挂载时还处于 checking，登录成功后轮询也不会启动
    // eslint-disable-next-line
  }, [signalWatch, sessionId, authState]);

  // 公网门禁：先问后端是否需要口令，通过后再加载业务数据，避免未登录时满屏 401 报错
  async function checkAuth() {
    try {
      const st = await authStatus();
      setAuthRequired(!!st.required);
      if (st.ok) {
        setAuthState("ok");
        refreshModels();
      } else {
        setAuthState("need");
      }
    } catch (e) {
      // 后端不可达：不挡在登录页，交由模型列表的报错提示更直观
      setAuthState("ok");
      refreshModels();
    }
  }

  async function doLogin() {
    const c = code.trim();
    if (!c) {
      message.warning("请输入访问口令");
      return;
    }
    setLoginBusy(true);
    try {
      await loginWithCode(c);
      setAuthState("ok");
      message.success("口令验证通过");
      refreshModels();
      refreshReports();
      refreshSources();
      restoreSession();
    } catch (e) {
      message.error(e.message || "口令不正确");
    } finally {
      setLoginBusy(false);
    }
  }

  async function resetLocalSession() {
    const oldSid = sessionId;
    try { abortRef.current && abortRef.current.abort(); } catch (_) { /* ignore */ }
    try { await deleteSession(oldSid); } catch (_) { /* ignore */ }
    try { await clearDataset(oldSid); } catch (_) { /* ignore */ }
    const nextSid = uid();
    localStorage.setItem("agent_sid", nextSid);
    setSessionId(nextSid);
    setMessages([]);
    setInput("");
    setAttachments([]);
    setDataset(null);
    setLastReport(null);
    setReportList([]);
    setReportOpen(false);
    setFileOpen(false);
    setKeyOpen(false);
    setSourceOpen(false);
    lastSignalIdRef.current = null;
    fileRef.current && fileRef.current.clear();
  }

  async function doLogout() {
    await resetLocalSession();
    await logout();
    localStorage.removeItem("agent_api_keys");
    localStorage.removeItem("agent_search_api_key");
    localStorage.removeItem("agent_admin_token");
    localStorage.removeItem("agent_api_key");
    setApiKeys({});
    setSearchApiKey("");
    setAdminToken("");
    setAuthState("need");
    setCode("");
    message.success("已退出，并清除了本机保存的 Key/会话");
  }

  async function refreshModels() {
    try {
      const data = await listModels();
      // 后端可能返回数组或 {models:[...]}，做兼容，避免契约差异导致"列表为空"
      const list = Array.isArray(data) ? data : Array.isArray(data?.models) ? data.models : [];
      setModels(list);
      setModelsStatus("ok");
      setModelId((prev) => {
        if (prev && list.some((m) => m.id === prev && m.enabled)) return prev;
        const firstEnabled = list.find((m) => m.enabled);
        return firstEnabled ? firstEnabled.id : (list[0]?.id || undefined);
      });
    } catch (e) {
      setModelsStatus("error");
      message.error("加载模型列表失败，请确认后端已启动：" + e.message);
    }
  }

  async function restoreSession() {
    try {
      const data = await loadSession(sessionId);
      if (Array.isArray(data) && data.length) {
        setMessages(cleanMessages(data));
      }
    } catch (e) {
      /* ignore */
    }
  }

  async function refreshReports() {
    try {
      const data = await listReports(sessionId);
      setReportList(data.items || []);
    } catch (e) {
      /* 报告列表加载失败不阻断主流程 */
    }
  }

  // 删除单个报告：确认后删除并刷新列表，避免误删。
  async function removeReport(name) {
    if (!window.confirm(`确定删除报告「${name}」吗？此操作不可恢复。`)) return;
    try {
      await deleteReport(name, sessionId);
      message.success("报告已删除");
      setLastReport((cur) => (cur && cur.name === name ? null : cur));
      await refreshReports();
    } catch (e) {
      message.error("删除失败：" + e.message);
    }
  }

  // 加载权威来源入口、检索偏好与统计
  async function refreshSources() {
    try {
      const data = await listSources();
      setSourceData(data);
    } catch (e) {
      /* 来源加载失败不阻断主流程 */
    }
  }

  // 打开来源管理弹窗时刷新
  function openSourceManager() {
    setSourceOpen(true);
    refreshSources();
  }

  // 保存（新增/更新）一个权威来源
  async function submitSource() {
    if (!sourceForm.name || !sourceForm.domain) {
      message.warning("请填写来源名称与域名");
      return;
    }
    setSourceBusy(true);
    try {
      await saveSource({
        ...sourceForm,
        id: sourceForm.id || `custom_${sourceForm.domain.replace(/[^A-Za-z0-9]/g, "_")}`,
        priority: Number(sourceForm.priority) || 50,
      });
      message.success("来源已保存");
      setSourceForm({
        id: "", name: "", domain: "", category: "government", homepage: "", priority: 50, enabled: true, note: "",
      });
      setEditingSource(false);
      await refreshSources();
    } catch (e) {
      message.error("保存来源失败：" + e.message);
    } finally {
      setSourceBusy(false);
    }
  }

  // 编辑一个来源：把数据带入表单
  function editSource(s) {
    setSourceForm({
      id: s.id, name: s.name, domain: s.domain, category: s.category,
      homepage: s.homepage || "", priority: s.priority, enabled: s.enabled, note: s.note || "",
    });
    setEditingSource(true);
  }

  // 删除一个权威来源
  async function removeSource(id) {
    if (!window.confirm(`确定删除来源「${id}」吗？`)) return;
    setSourceBusy(true);
    try {
      await deleteSource(id);
      message.success("来源已删除");
      await refreshSources();
    } catch (e) {
      message.error("删除失败：" + e.message);
    } finally {
      setSourceBusy(false);
    }
  }

  async function runPolicyMatch(nameOverride) {
    const name = (nameOverride || policyName || "").trim();
    if (!name) {
      message.warning("请输入企业名称或简称");
      return;
    }
    setPolicyBusy(true);
    try {
      const data = await matchCompanyPolicy(name);
      setPolicyData(data);
      if (data.status === "not_found") {
        message.warning("没有识别到该企业，请尝试输入全称或简称");
      } else {
        message.success(`已匹配 ${data.summary?.total || 0} 条政策`);
      }
    } catch (e) {
      message.error("政策匹配失败：" + e.message);
    } finally {
      setPolicyBusy(false);
    }
  }

  // 更新检索偏好（Switch 直接切换后持久化）
  async function changeSourceSetting(key, value) {
    try {
      await saveSourceSettings({ [key]: value });
      await refreshSources();
      message.success("检索偏好已更新，后续检索生效");
    } catch (e) {
      message.error("更新检索偏好失败：" + e.message);
    }
  }

  // 恢复内置默认来源
  async function restoreDefaultSources() {
    Modal.confirm({
      title: "恢复内置默认权威来源？",
      content: "这会覆盖你当前自定义的来源配置（保留内置政府官网/官方发布/权威媒体）。",
      onOk: async () => {
        try {
          await resetSources();
          await refreshSources();
          message.success("已恢复默认来源");
        } catch (e) {
          message.error("恢复失败：" + e.message);
        }
      },
    });
  }

  // 轮询外部信号：发现带处理结果的新信号时，弹出报告并反馈
  async function pollSignals() {
    try {
      const data = await listSignals(sessionId);
      const items = data.items || [];
      const proc = items.filter((s) => s.processing && s.processing.status === "success");
      if (!proc.length) return;
      const newest = proc[proc.length - 1];
      if (newest.id !== lastSignalIdRef.current) {
        lastSignalIdRef.current = newest.id;
        if (newest.processing.report) {
          setLastReport(newest.processing.report);
          setReportOpen(true);
          message.success("收到外部信号：报告已自动生成并保存");
          refreshReports();
        }
      }
    } catch (e) {
      /* 轮询失败静默重试 */
    }
  }

  // 发送前兜底：若已选附件还没解析进本会话数据集，自动上传解析。
  // 这样用户选择文件后即使直接点"发送"（没先点"导入并读取"），
  // 后端也能把 Excel 表格 / Word 正文注入模型上下文，真正读到文件内容。
  async function ensureAttachmentsParsed() {
    if (!attachments.length) return { ok: true, files: [] };
    const okFiles = dataset?.files?.filter((f) => f.ok) || [];
    const knownNames = new Set(okFiles.map((f) => f.name));
    if (okFiles.length && attachments.every((a) => knownNames.has(a.name))) {
      return { ok: true, files: okFiles };
    }
    setUploading(true);
    try {
      await clearDataset(sessionId);
      const res = await uploadFiles(
        attachments.map((a) => a.file),
        sessionId,
        FILE_MAX_SIZE_MB
      );
      setDataset(res);
      setAttachments((prev) => prev.map((a) => {
        const hit = res.files.find((f) => f.ok && f.name === a.name);
        return hit ? { ...a, file_id: hit.file_id } : a;
      }));
      const bad = res.files.filter((f) => !f.ok);
      if (bad.length) {
        message.warning(
          `${bad.length} 个文件解析失败：${bad.map((f) => f.name).join("、")}`
        );
      }
      return { ok: res.files.some((f) => f.ok), files: res.files };
    } catch (e) {
      message.error("附件解析失败：" + e.message);
      return { ok: false, files: [] };
    } finally {
      setUploading(false);
    }
  }

  // 点击导入弹窗"完成"：上传文件 → 后端解析 → 展示解析状态
  async function confirmFiles() {
    if (!attachments.length) {
      setFileOpen(false);
      return;
    }
    setUploading(true);
    try {
      await clearDataset(sessionId);
      const res = await uploadFiles(
        attachments.map((a) => a.file),
        sessionId,
        FILE_MAX_SIZE_MB
      );
      setDataset(res);
      // 把后端 file_id 回填到附件项，发送时只注入本次真正引用的文件
      setAttachments((prev) => prev.map((a) => {
        const hit = res.files.find((f) => f.ok && f.name === a.name);
        return hit ? { ...a, file_id: hit.file_id } : a;
      }));
      const ok = res.files.filter((f) => f.ok).length;
      const parsed = res.files.filter((f) => f.ok && f.parsed !== false).length;
      const bad = res.files.filter((f) => !f.ok).length;
      if (ok) message.success(`已读取 ${parsed}/${ok} 个文件（有内容的才会进入模型）`);
      if (ok > parsed) message.warning(`${ok - parsed} 个文件未提取到可读内容，仅保存原文件`);
      if (bad) message.warning(`${bad} 个文件未通过校验，请查看提示`);
      setFileOpen(false);
    } catch (e) {
      message.error("文件导入失败：" + e.message);
    } finally {
      setUploading(false);
    }
  }

  // 用户指定表格导出：只把助手回答中的表格保存为文件，不含分析/推理/参考资料。
  // fmt 由用户消息决定（excel/docx/markdown），一次只生成用户要求的一份文件。
  async function doExportTables(title, fmt, content) {
    setReportBusy(true);
    try {
      const res = await exportTables({
        sessionId,
        content,
        title: title || "数据表格",
        mode: fmt,
        outputDir: savePath.trim() || undefined,
      });
      setLastReport({
        ...res.report,
        file_name: res.file_name || res.report?.file_name,
        file_path: res.file_path || res.report?.file_path,
        download_url: res.download_url,
      });
      setReportOpen(true);
      refreshReports();
      message.success(`已保存：${res.file_name || res.report?.name || "表格文件"}`);
      return true;
    } catch (e) {
      message.error("生成失败：" + e.message);
      return false;
    } finally {
      setReportBusy(false);
    }
  }

  // 通用文件生成（左侧保留能力时兼容）：根据用户需求把内容保存为 Excel / 文档 / 纯文本
  // format: excel | markdown | text；content: 报告正文（由大模型生成，用于文档）
  async function doGenerateReport(title, format = "excel", content = "") {
    const okFiles = dataset?.files?.filter((f) => f.ok) || [];
    if (!okFiles.length && !content) {
      message.warning("请先导入文件，或先让助手生成报告正文");
      return false;
    }
    setReportBusy(true);
    try {
      const res = await generateReport({
        sessionId,
        title: title || "数据报告",
        fileIds: okFiles.map((f) => f.file_id),
        mode: format,
        content,
        outputDir: savePath.trim() || undefined,
        // 正文里已经带「## 参考资料」时不再重复追加，避免 Word 出现两份来源清单
        sourcesList: (lastSourcesRef.current.length && !/##\s*参考资料/.test(content || ""))
          ? lastSourcesRef.current
          : undefined,
      });
      // 后端在顶层与 report 内都返回了明确的文件名与完整路径，做兼容读取
      setLastReport({
        ...res.report,
        file_name: res.file_name || res.report?.file_name,
        file_path: res.file_path || res.report?.file_path,
        download_url: res.download_url,
      });
      setReportOpen(true);
      refreshReports();
      message.success(`已保存：${res.file_name || res.report?.name || "报告文件"}`);
      return true;
    } catch (e) {
      message.error("生成失败：" + e.message);
      return false;
    } finally {
      setReportBusy(false);
    }
  }

  // 模拟外部系统发送信号，触发后端后续处理（生成报告）
  async function fireSignal() {
    setSignalBusy(true);
    try {
      const res = await sendSignal({
        sessionId,
        signal: "generate_report",
        payload: {
          title: "外部信号触发报告",
          ...(savePath.trim() ? { output_dir: savePath.trim() } : {}),
        },
      });
      const p = res.processing;
      if (p && p.status === "success") {
        setLastReport(p.report);
        setReportOpen(true);
        refreshReports();
        message.success("外部信号已触发报告生成并保存");
      } else if (p && p.status === "skipped") {
        message.warning(p.reason || "会话无数据，信号未触发处理");
      } else if (p && p.status === "error") {
        message.error("信号处理失败：" + p.reason);
      } else {
        message.success("信号已发送");
      }
    } catch (e) {
      message.error("发送信号失败：" + e.message);
    } finally {
      setSignalBusy(false);
    }
  }

  function stopStream() {
    try { abortRef.current && abortRef.current.abort(); } catch (_) { /* ignore */ }
    setLoading(false);
  }

  async function send() {
    const text = input.trim();
    if (!text || loading) return;
    if (!modelId) {
      message.warning("请先在左侧选择或配置模型");
      return;
    }
    if (authRequired && !apiKey) {
      message.warning("请先填写当前模型的 API Key（仅保存在本机浏览器）");
      setKeyDraft("");
      setKeyOpen(true);
      return;
    }
    // 确保附件已真正解析；返回本次可引用的 file_id 列表
    const prep = await ensureAttachmentsParsed();
    if (!prep.ok) return;
    const fileIds = attachments.map((a) => {
      if (a.file_id) return a.file_id;
      const hit = prep.files.find((f) => f.ok && f.name === a.name);
      return hit ? hit.file_id : null;
    }).filter(Boolean);
    const sentAttachments = attachments.map((a) => {
      const hit = prep.files.find((f) => f.ok && f.name === a.name);
      return {
        name: a.name,
        size: a.size,
        type: a.type,
        ext: a.ext,
        file_id: a.file_id || (hit ? hit.file_id : undefined),
      };
    });
    setMessages((prev) => [
      ...prev,
      {
        role: "user",
        content: text,
        ...(sentAttachments.length ? { attachments: sentAttachments } : {}),
      },
      { role: "assistant", content: "", steps: [] },
    ]);
    setInput("");
    setLoading(true);
    const controller = new AbortController();
    abortRef.current = controller;
    // 供报告模式生成文档：累加本次助手回答正文
    let assistantFullText = "";
    let streamFailed = false;
    try {
      await streamChat(
        {
          session_id: sessionId,
          model_id: modelId,
          message: text,
          enable_web: enableWeb,
          mode,
          api_key: apiKey || undefined,
          search_api_key: searchApiKey || undefined,
          attachments: sentAttachments,
          file_ids: fileIds,
          signal: controller.signal,
        },
        // onToken：文本增量，追加到末尾助手消息
        (tok) => {
          assistantFullText += tok;
          setMessages((prev) => {
            const c = [...prev];
            const last = c[c.length - 1];
            if (last && last.role === "assistant")
              c[c.length - 1] = { ...last, content: (last.content || "") + tok };
            return c;
          });
        },
        // onTool：信息收集步骤
        (step) => {
          setMessages((prev) => {
            const c = [...prev];
            const last = c[c.length - 1];
            if (last && last.role === "assistant")
              c[c.length - 1] = {
                ...last,
                steps: [...(last.steps || []), step],
              };
            return c;
          });
        },
        // onNotice：模型长度/检索预算等提示
        (msg) => { message.info(String(msg)); },
        // onDone
        () => {},
        // onError
        (err) => {
          streamFailed = true;
          message.error("请求出错：" + err);
          setMessages((prev) => {
            const c = [...prev];
            const last = c[c.length - 1];
            if (last && last.role === "assistant")
              c[c.length - 1] = {
                ...last,
                content: "（请求失败：" + err + "）",
              };
            return c;
          });
        }
      );
      // 用户停止/请求失败时不自动生成半成品文件
      if (!streamFailed && !controller.signal.aborted && mode === "report" && assistantFullText) {
        const fmt = detectOutputMode(text);
        if (fmt) {
          const title = text.slice(0, 40).trim() || "数据报告";
          const hasTable = /^\s*\|.*\|\s*$/m.test(assistantFullText);
          // 保存本次回答的参考来源，写入 Word 的“参考资料”章节
          lastSourcesRef.current = parseReferences(assistantFullText);
          if (fmt === "excel" && hasTable) {
            await doExportTables(title, "excel", assistantFullText);
          } else if (fmt === "excel") {
            await doGenerateReport(title, "markdown", assistantFullText);
          } else {
            await doGenerateReport(title, fmt, assistantFullText);
          }
        }
      }
    } finally {
      setLoading(false);
      if (abortRef.current === controller) abortRef.current = null;
      // 附件保留在输入区，便于继续追问同一批文件；用户可点 chip 上的 × 移除
    }
  }

  function openConfig(m) {
    setEditing(m || null);
    setCfgOpen(true);
  }

  async function submitConfig(values) {
    const payload = { ...values };
    // 密钥只在本机浏览器保存，绝不随模型配置提交到服务端
    delete payload.api_key;
    delete payload.has_key;
    if (editing) payload.id = editing.id;
    else if (!payload.id) payload.id = "m_" + Date.now().toString(36);
    try {
      await saveModel(payload);
      message.success("已保存，配置即时生效（无需重启）");
      setCfgOpen(false);
      refreshModels();
    } catch (e) {
      message.error(e.message);
    }
  }

  async function removeConfig(m) {
    if (!window.confirm(`确定删除模型「${m.name}」吗？`)) return;
    try {
      await deleteModel(m.id);
      message.success("已删除");
      refreshModels();
    } catch (e) {
      message.error(e.message);
    }
  }

  async function clearSession() {
    try {
      await resetLocalSession();
      message.success("会话、附件和报告列表已清空（服务端文件也已删除）");
    } catch (e) {
      message.error(e.message);
    }
  }

  if (authState === "checking") {
    return (
      <div style={{ height: "100vh", display: "flex", alignItems: "center", justifyContent: "center" }}>
        <Spin tip="正在校验访问权限…" />
      </div>
    );
  }

  if (authState === "need") {
    return (
      <div
        style={{
          height: "100vh",
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
          background: "#f5f7fa",
        }}
      >
        <div
          style={{
            width: 360,
            background: "#fff",
            padding: 28,
            borderRadius: 12,
            boxShadow: "0 6px 24px rgba(0,0,0,.08)",
          }}
        >
          <h2 style={{ marginTop: 0, marginBottom: 4 }}>多模型智能体平台</h2>
          <div style={{ fontSize: 12, color: "#888", marginBottom: 18 }}>请输入访问口令后使用</div>
          <Input.Password
            value={code}
            onChange={(e) => setCode(e.target.value)}
            onPressEnter={doLogin}
            placeholder="访问口令"
            size="large"
          />
          <Button
            type="primary"
            block
            size="large"
            loading={loginBusy}
            onClick={doLogin}
            style={{ marginTop: 12 }}
          >
            进入
          </Button>
          <div style={{ fontSize: 11, color: "#aaa", marginTop: 14, lineHeight: 1.7 }}>
            口令仅用于限制访问范围；模型密钥由你自行填写并只保存在本机浏览器。
          </div>
        </div>
      </div>
    );
  }

  return (
    <Layout style={{ height: "100vh" }}>
      <Sider
        width={300}
        theme="light"
        style={{ padding: 16, borderRight: "1px solid #f0f0f0", overflow: "auto" }}
      >
        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
          <h3 style={{ marginTop: 0, marginBottom: 8 }}>模型选择</h3>
          {authRequired && (
            <a style={{ fontSize: 12, color: "#999" }} onClick={doLogout}>
              退出
            </a>
          )}
        </div>
        <Select
          value={modelId}
          onChange={setModelId}
          style={{ width: "100%" }}
          placeholder="选择模型"
          options={models
            .filter((m) => m.enabled)
            .map((m) => ({
              label: `${m.name} (${m.provider})`,
              value: m.id,
            }))}
        />
        {/* 我的 API Key：按模型分别保存在本机浏览器，随请求临时使用 */}
        <div style={{ marginTop: 10, fontSize: 12, color: "#666" }}>
          {apiKey ? (
            <span>
              <Tag color="green">当前模型 Key 已填写（仅本机）</Tag>
              <a onClick={() => {
                setKeyDraft(apiKey);
                setSearchDraft(searchApiKey);
                setKeyOpen(true);
              }}>修改</a>
            </span>
          ) : (
            <span>
              <Tag color={authRequired ? "orange" : "default"}>未填写当前模型 Key</Tag>
              <a onClick={() => {
                setKeyDraft("");
                setSearchDraft(searchApiKey);
                setKeyOpen(true);
              }}>填写</a>
            </span>
          )}
          {searchApiKey && <Tag color="blue" style={{ marginLeft: 6 }}>已填搜索 Key</Tag>}
        </div>
        <Button
          block
          icon={<KeyOutlined />}
          style={{ marginTop: 8 }}
          onClick={() => {
            setKeyDraft(apiKey || "");
            setSearchDraft(searchApiKey || "");
            setKeyOpen(true);
          }}
        >
          API 设置（模型 Key / 搜索 Key）
        </Button>
        <Modal
          title={`API 设置${modelId ? "：" + (models.find((m) => m.id === modelId)?.name || modelId) : ""}`}
          open={keyOpen}
          onCancel={() => setKeyOpen(false)}
          okText="保存到本机"
          cancelText="取消"
          onOk={() => {
            if (!modelId) {
              message.warning("请先选择一个模型，再填写该模型的 Key");
              return;
            }
            const k = keyDraft.trim();
            setApiKeys((prev) => {
              const next = { ...prev };
              if (k) next[modelId] = k;
              else delete next[modelId];
              delete next.__legacy__;
              return next;
            });
            setSearchApiKey(searchDraft.trim());
            setKeyOpen(false);
            message.success("已保存到本机浏览器（不会上传到服务器配置）");
          }}
        >
          <div style={{ fontSize: 12, color: "#888", marginBottom: 8, lineHeight: 1.7 }}>
            <b>模型 Key</b>：填写你自己的模型密钥（如 DeepSeek 的 sk-…）。按模型分别保存在本机浏览器，
            随对话请求临时使用；服务器不保存、不回显。
          </div>
          <Input.Password
            value={keyDraft}
            onChange={(e) => setKeyDraft(e.target.value)}
            placeholder={modelId ? "当前模型的 API Key，如 sk-..." : "请先选择模型"}
            disabled={!modelId}
          />
          <div style={{ fontSize: 12, color: "#888", margin: "14px 0 8px", lineHeight: 1.7 }}>
            <b>搜索 Key（可选）</b>：填写你自己的博查 BoCHA Key 可不消耗平台搜索额度。
            留空则按平台策略使用服务端 Key（有限额）或自动降级到免费搜索引擎。
          </div>
          <Input.Password
            value={searchDraft}
            onChange={(e) => setSearchDraft(e.target.value)}
            placeholder="博查 API Key（可选，留空=平台策略/免费引擎）"
          />
          <div style={{ marginTop: 12 }}>
            <Button
              danger
              type="link"
              size="small"
              style={{ paddingLeft: 0 }}
              onClick={() => {
                setApiKeys((prev) => {
                  const next = { ...prev };
                  delete next[modelId];
                  delete next.__legacy__;
                  return next;
                });
                setSearchApiKey("");
                setKeyDraft("");
                setSearchDraft("");
                setKeyOpen(false);
                message.success("已清除本机保存的 Key");
              }}
            >
              清除本机所有 Key
            </Button>
          </div>
        </Modal>

        <div style={{ marginTop: 16 }}>
          <Tag icon={<GlobalOutlined />} color={enableWeb ? "blue" : "default"}>
            联网
          </Tag>
          <Switch checked={enableWeb} onChange={setEnableWeb} /> 启用联网检索
        </div>
        <div style={{ marginTop: 16 }}>
          <div style={{ fontSize: 12, color: "#666", marginBottom: 6 }}>对话模式</div>
          <Select
            value={mode}
            onChange={setMode}
            style={{ width: "100%" }}
            options={[
              { label: "普通对话", value: "chat" },
              { label: "企业模式", value: "company" },
              { label: "报告模式", value: "report" },
              { label: "深度研究", value: "deep" },
            ]}
          />
          <div
            style={{
              marginTop: 8,
              padding: "10px 12px",
              border: "1px solid #e6f0ff",
              background: "#f7fbff",
              borderRadius: 8,
              fontSize: 12,
              lineHeight: 1.7,
            }}
          >
            <div style={{ fontWeight: 600, color: "#1677ff", marginBottom: 4 }}>
              {modeHelp.title} · 用途说明
            </div>
            <div style={{ color: "#555" }}>{modeHelp.desc}</div>
            <div style={{ color: "#8c8c8c", marginTop: 6 }}>
              示例：{modeHelp.example}
              <a
                style={{ marginLeft: 8, color: "#1677ff" }}
                onClick={() => setInput(modeHelp.example)}
              >
                填入输入框
              </a>
            </div>
          </div>
        </div>

        {/* 文件与报告面板 */}
        <div
          style={{
            marginTop: 16,
            padding: 12,
            border: "1px solid #e6f0ff",
            borderRadius: 8,
            background: "#f7fbff",
          }}
        >
          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 8 }}>
            <span style={{ fontWeight: 600, fontSize: 13 }}>📁 文件与报告</span>
            <Button
              type="link"
              size="small"
              icon={<SafetyCertificateOutlined />}
              style={{ fontSize: 12, padding: 0 }}
              onClick={openSourceManager}
            >
              权威来源管理
            </Button>
          </div>
          <Button
            block
            size="small"
            icon={<SafetyCertificateOutlined />}
            onClick={() => setPolicyOpen(true)}
            style={{ marginBottom: 8 }}
          >
            企业政策匹配（数据库 51 条）
          </Button>

          {/* 已读取文件状态 */}
          {dataset && (
            <div style={{ marginTop: 10 }}>
              <div style={{ fontSize: 12, color: "#666", marginBottom: 4 }}>
                已读取 {dataset.files.filter((f) => f.ok).length} / {dataset.files.length} 个文件
              </div>
              {dataset.files.map((f, i) => (
                <div
                  key={i}
                  style={{
                    fontSize: 12,
                    padding: "4px 6px",
                    borderRadius: 4,
                    background: f.ok ? "#f6ffed" : "#fff2f0",
                    color: f.ok ? "#389e0d" : "#cf1322",
                    marginBottom: 4,
                    wordBreak: "break-all",
                  }}
                >
                  {f.ok ? "✓" : "✗"} {f.name}
                  {f.ok && f.table_count > 0 && ` · ${f.table_count} 表/${f.row_count} 行`}
                  {f.ok && f.kind === "text" && f.table_count === 0 && " · 文本"}
                  {!f.ok && ` · ${f.error}`}
                </div>
              ))}
            </div>
          )}

          {/* 指定保存路径：留空用后端默认 data/files/reports；可填绝对路径如桌面/WPS 云目录。
              文件类型由用户在消息中说明，此处不再让用户选择文档类型。 */}
          <div style={{ fontSize: 12, color: "#666", marginTop: 10, marginBottom: 4 }}>
            输出保存路径（可选）
          </div>
          <Input
            size="small"
            placeholder="留空=默认 reports 目录；可填 data/files 内相对路径"
            value={savePath}
            onChange={(e) => setSavePath(e.target.value)}
            style={{ marginBottom: 4, fontSize: 12 }}
            allowClear
          />

          {/* 外部信号 */}
          <div
            style={{
              marginTop: 12,
              paddingTop: 10,
              borderTop: "1px dashed #d6e4ff",
            }}
          >
            <div
              style={{
                display: "flex",
                alignItems: "center",
                justifyContent: "space-between",
                fontSize: 12,
                color: "#666",
              }}
            >
              <span><NotificationOutlined /> 监听外部信号</span>
              <Switch size="small" checked={signalWatch} onChange={setSignalWatch} />
            </div>
            <Button
              size="small"
              block
              icon={<SyncOutlined />}
              loading={signalBusy}
              style={{ marginTop: 8 }}
              onClick={fireSignal}
            >
              模拟外部信号触发处理
            </Button>
            {lastReport && (
              <div
                style={{
                  marginTop: 8,
                  fontSize: 12,
                  color: "#389e0d",
                  cursor: "pointer",
                }}
                onClick={() => setReportOpen(true)}
              >
                <CheckCircleFilled /> 查看最近生成的报告
              </div>
            )}
          </div>

          {reportList.length > 0 && (
            <div style={{ marginTop: 12, borderTop: "1px dashed #d6e4ff", paddingTop: 8 }}>
              <div style={{ fontSize: 12, color: "#666", marginBottom: 4 }}>
                历史报告（{reportList.length}，仅保留最近 10 个）
              </div>
              {reportList.slice(0, 5).map((r) => (
                <div
                  key={r.name}
                  style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 11, marginBottom: 4 }}
                >
                  <a
                    href={reportDownloadUrl(`reports/${r.name}`, sessionId)}
                    target="_blank"
                    rel="noreferrer"
                    style={{ flex: 1, wordBreak: "break-all" }}
                    title={r.path}
                  >
                    <DownloadOutlined /> {r.name}
                  </a>
                  <Button
                    type="text"
                    size="small"
                    danger
                    icon={<DeleteOutlined />}
                    onClick={() => removeReport(r.name)}
                    title="删除该报告"
                  />
                </div>
              ))}
            </div>
          )}
        </div>

        <Button
          icon={<SettingOutlined />}
          block
          style={{ marginTop: 16 }}
          onClick={() => openConfig(null)}
        >
          新增模型配置
        </Button>
        <Button
          block
          style={{ marginTop: 8 }}
          disabled={!models.length}
          onClick={() => openConfig(models.find((m) => m.id === modelId) || models[0])}
        >
          编辑当前配置
        </Button>
        {/* 管理员令牌：公网部署配置了 ADMIN_TOKEN 后，修改模型配置需携带该令牌 */}
        <div style={{ marginTop: 12, fontSize: 12, color: "#666" }}>
          管理员令牌（修改模型配置时需要，仅存本机）
        </div>
        <Input.Password
          size="small"
          value={adminToken}
          placeholder="未配置 ADMIN_TOKEN 时可留空"
          onChange={(e) => {
            const v = e.target.value;
            setAdminToken(v);
            if (v.trim()) localStorage.setItem("agent_admin_token", v.trim());
            else localStorage.removeItem("agent_admin_token");
          }}
          style={{ marginTop: 4 }}
        />
        {modelsStatus === "error" ? (
          <div
            style={{
              marginTop: 16,
              padding: 10,
              border: "1px solid #ffccc7",
              background: "#fff2f0",
              borderRadius: 6,
              fontSize: 12,
              color: "#a8071a",
            }}
          >
            <div style={{ marginBottom: 6 }}>
              ⚠️ 后端服务未连接，无法加载/保存模型。请先启动后端（<code>python run.py</code>）。
            </div>
            <Button size="small" icon={<SyncOutlined />} onClick={refreshModels}>
              重新连接
            </Button>
          </div>
        ) : modelsStatus === "loading" ? (
          <div style={{ marginTop: 16, fontSize: 12, color: "#999" }}>
            <Spin size="small" /> 正在加载模型列表…
          </div>
        ) : models.length === 0 ? (
          <div style={{ marginTop: 16 }}>
            <Empty
              image={Empty.PRESENTED_IMAGE_SIMPLE}
              description="暂无模型，点击下方「新增模型配置」添加"
            />
          </div>
        ) : (
          <List
            style={{ marginTop: 16 }}
            size="small"
            dataSource={models}
            renderItem={(m) => (
              <List.Item
                actions={[
                  <a key="e" onClick={() => openConfig(m)}>
                    编辑
                  </a>,
                  <a key="d" onClick={() => removeConfig(m)}>
                    删除
                  </a>,
                ]}
              >
                <List.Item.Meta
                  title={m.name}
                  description={`${m.provider} · ${m.model}`}
                />
              </List.Item>
            )}
          />
        )}
      </Sider>
      <Layout>
        <Header
          style={{
            background: "#fff",
            borderBottom: "1px solid #f0f0f0",
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
          }}
        >
          <span style={{ fontWeight: 600 }}>多模型智能体对话平台</span>
          <div style={{ display: "flex", gap: 8 }}>
            <Button
              icon={<KeyOutlined />}
              onClick={() => {
                setKeyDraft(apiKey || "");
                setSearchDraft(searchApiKey || "");
                setKeyOpen(true);
              }}
            >
              API 设置
            </Button>
            {loading && (
              <Button danger icon={<StopOutlined />} onClick={stopStream}>
                停止生成
              </Button>
            )}
            <Button onClick={clearSession}>清空会话</Button>
          </div>
        </Header>
        <Content
          ref={scrollRef}
          style={{ padding: 24, overflow: "auto", background: "#fafafa" }}
        >
          {messages.length === 0 ? (
            <Empty description="在下方输入消息开始对话" style={{ marginTop: 80 }} />
          ) : (
            <List
              dataSource={messages}
              renderItem={(m) => {
                const { body, refs } = splitReferences(m.content || "");
                return (
                <div
                  style={{
                    display: "flex",
                    justifyContent:
                      m.role === "user" ? "flex-end" : "flex-start",
                    marginBottom: 16,
                  }}
                >
                  <div style={{ maxWidth: "75%" }}>
                    <div
                      style={{
                        fontSize: 12,
                        color: "#999",
                        marginBottom: 4,
                        textAlign: m.role === "user" ? "right" : "left",
                      }}
                    >
                      {m.role === "user" ? "你" : "助手"}
                    </div>
                    <div
                      style={{
                        padding: "10px 14px",
                        borderRadius: 8,
                        background: m.role === "user" ? "#1677ff" : "#fff",
                        color: m.role === "user" ? "#fff" : "#000",
                        border: "1px solid #eee",
                      }}
                    >
                      {m.role === "assistant" ? (
                        <>
                          {m.steps && m.steps.length > 0 && (
                            <InfoCollect steps={m.steps} />
                          )}
                          {!m.content && loading ? (
                            <Spin size="small" />
                          ) : (
                            <>
                              <div style={MD_STYLE}>
                                <ReactMarkdown
                                  remarkPlugins={[remarkGfm]}
                                  components={MD_COMPONENTS}
                                >
                                  {body}
                                </ReactMarkdown>
                              </div>
                              {refs && <ReferenceCollapse text={refs} />}
                            </>
                          )}
                        </>
                      ) : (
                        <div>
                          <div
                            style={{
                              whiteSpace: "pre-wrap",
                              wordBreak: "break-word",
                            }}
                          >
                            {m.content}
                          </div>
                          {/* 附件消息：像聊天附件一样随该条消息展示 */}
                          {m.attachments && m.attachments.length > 0 && (
                            <div
                              style={{
                                marginTop: 8,
                                display: "flex",
                                flexWrap: "wrap",
                                gap: 6,
                              }}
                            >
                              {m.attachments.map((att, i) => (
                                <Tag
                                  key={i}
                                  icon={<PaperClipOutlined />}
                                  style={{
                                    background: "rgba(255,255,255,0.18)",
                                    color: "#fff",
                                    borderColor: "rgba(255,255,255,0.35)",
                                    margin: 0,
                                  }}
                                >
                                  {att.name || att.file_name || "附件"}
                                </Tag>
                              ))}
                            </div>
                          )}
                        </div>
                      )}
                    </div>
                  </div>
                </div>
                );
              }}
            />
          )}
        </Content>
        <div
          style={{
            padding: 16,
            borderTop: "1px solid #f0f0f0",
            background: "#fff",
          }}
        >
          {authRequired && !apiKey && (
            <Alert
              type="warning"
              showIcon
              style={{ marginBottom: 10 }}
              message="还没有填写当前模型的 API Key"
              description="模型 Key 由使用者自行填写，只保存在你自己的浏览器，不会上传到服务器配置。平台方不承担你的模型调用费用。"
              action={
                <Button size="small" type="primary" icon={<KeyOutlined />} onClick={() => {
                  setKeyDraft("");
                  setSearchDraft(searchApiKey || "");
                  setKeyOpen(true);
                }}>
                  填写 Key
                </Button>
              }
            />
          )}
          {/* 已选附件 chips */}
          {attachments.length > 0 && (
            <div style={{ display: "flex", flexWrap: "wrap", gap: 8, marginBottom: 10 }}>
              {attachments.map((a) => (
                <Tag
                  key={a.id}
                  color="blue"
                  closable
                  onClose={() =>
                    setAttachments((prev) => prev.filter((x) => x.id !== a.id))
                  }
                  style={{ marginRight: 0 }}
                >
                  📎 {a.name}（{a.sizeText}）
                </Tag>
              ))}
            </div>
          )}
          <div style={{ display: "flex", gap: 8 }}>
            <TextArea
              value={input}
              onChange={(e) => setInput(e.target.value)}
              placeholder="输入消息，Enter 发送（Shift+Enter 换行）"
              autoSize={{ minRows: 1, maxRows: 4 }}
              onPressEnter={(e) => {
                // 中文输入法合成期间不触发发送，避免误发
                if (!e.shiftKey && !e.nativeEvent.isComposing) {
                  e.preventDefault();
                  send();
                }
              }}
            />
            {/* 唯一的文件导入入口：仅放在消息发送区域 */}
            <Button
              icon={<PaperClipOutlined />}
              onClick={() => setFileOpen(true)}
            >
              文件导入
            </Button>
            <Button
              type="primary"
              icon={<SendOutlined />}
              loading={loading}
              onClick={send}
            >
              发送
            </Button>
          </div>
        </div>
      </Layout>
      <Modal
        title={editing ? "编辑模型" : "新增模型配置"}
        open={cfgOpen}
        onCancel={() => setCfgOpen(false)}
        footer={null}
        destroyOnClose
      >
        <ConfigForm initial={editing} onSubmit={submitConfig} />
      </Modal>
      {/* 文件导入弹窗：集成通用 FileReceiver 组件 */}
      <Modal
        title="导入文件"
        open={fileOpen}
        onCancel={() => setFileOpen(false)}
        footer={[
          <Button
            key="clear"
            onClick={() => {
              fileRef.current && fileRef.current.clear();
              setAttachments([]);
            }}
          >
            清空
          </Button>,
          <Button
            key="ok"
            type="primary"
            loading={uploading}
            disabled={!attachments.length}
            onClick={confirmFiles}
          >
            {uploading ? "正在读取…" : "导入并读取"}
          </Button>,
        ]}
        width={560}
      >
        <FileReceiver
          ref={fileRef}
          value={attachments}
          onChange={setAttachments}
          accept={ALLOWED_FILE_TYPES}
          multiple
          maxSizeMB={FILE_MAX_SIZE_MB}
          maxCount={FILE_MAX_COUNT}
        />
        <div style={{ marginTop: 8, fontSize: 12, color: "#999" }}>
          单次最多 {FILE_MAX_COUNT} 个文件；Excel/CSV、Word、PDF、PPTX、文本会解析正文与表格。
          图片/压缩包不再接受（避免“已读取”但模型看不到内容）。附件会保留在输入区，便于继续追问。
        </div>
        {uploading && (
          <div style={{ marginTop: 12 }}>
            <Progress percent={99} status="active" showInfo={false} />
            <div style={{ fontSize: 12, color: "#999", marginTop: 4 }}>
              正在保存文件并解析表格 / 文字内容…
            </div>
          </div>
        )}
      </Modal>

      {/* 报告结果弹窗：清晰展示保存路径与输出状态 */}
      <Modal
        title={
          <span>
            <FileExcelOutlined style={{ color: "#389e0d" }} /> 报告生成结果
          </span>
        }
        open={reportOpen}
        onCancel={() => setReportOpen(false)}
        footer={[
          <Button key="close" onClick={() => setReportOpen(false)}>
            关闭
          </Button>,
          lastReport && (lastReport.download_url || lastReport.rel_path) && (
            <Button
              key="dl"
              type="primary"
              icon={<DownloadOutlined />}
              href={lastReport.rel_path
                ? reportDownloadUrl(lastReport.rel_path, sessionId)
                : (lastReport.download_url || undefined)}
              target="_blank"
              rel="noreferrer"
            >
              下载报告
            </Button>
          ),
        ]}
        width={620}
      >
        {lastReport && (
          <>
            <div
              style={{
                background: "#f6ffed",
                border: "1px solid #b7eb8f",
                borderRadius: 6,
                padding: "8px 12px",
                marginBottom: 16,
                color: "#389e0d",
              }}
            >
              <CheckCircleFilled /> 报告已生成并保存到本地
            </div>
            <Descriptions column={1} size="small" bordered>
              <Descriptions.Item label="文件名">
                <b>{lastReport.file_name || lastReport.name}</b>
              </Descriptions.Item>
              <Descriptions.Item label="完整保存路径">
                <code style={{ wordBreak: "break-all" }}>{lastReport.file_path || lastReport.path}</code>
              </Descriptions.Item>
              {lastReport.rel_path && (
                <Descriptions.Item label="相对路径">
                  <code>{lastReport.rel_path}</code>
                </Descriptions.Item>
              )}
              <Descriptions.Item label="文件格式">{lastReport.format || "xlsx"}</Descriptions.Item>
              <Descriptions.Item label="文件大小">
                {((lastReport.size || 0) / 1024).toFixed(1)} KB
              </Descriptions.Item>
              <Descriptions.Item label="生成时间">{lastReport.created_at}</Descriptions.Item>
              {lastReport.sheets?.length > 0 && (
                <Descriptions.Item label="包含工作表">
                  {(lastReport.sheets || []).join("、")}
                </Descriptions.Item>
              )}
              {lastReport.total_tables !== undefined && (
                <Descriptions.Item label="数据表格数">{lastReport.total_tables}</Descriptions.Item>
              )}
            </Descriptions>
            <div style={{ marginTop: 12, fontSize: 12, color: "#999" }}>
              提示：{lastReport.format === "docx"
                ? "报告为 .docx 可编辑文档，WPS / Word 桌面可直接双击打开编辑；正文中的来源链接为可点击超链接。"
                : lastReport.format === "excel"
                ? "报告为 .xlsx 表格，包含「报告概览」、各数据表工作表与「文字内容」工作表，WPS / Excel 可直接打开。"
                : "报告已保存。可点击\"下载报告\"保存到本地指定位置。"}
              {!lastReport.rel_path && " 当前保存到外部路径，请到上方完整路径处直接打开文件。"}
            </div>
          </>
        )}
      </Modal>

      {/* 企业政策匹配弹窗 */}
      <PolicyMatchPanel
        open={policyOpen}
        onClose={() => setPolicyOpen(false)}
        name={policyName}
        setName={setPolicyName}
        data={policyData}
        busy={policyBusy}
        filter={policyFilter}
        setFilter={setPolicyFilter}
        onSearch={runPolicyMatch}
      />

      {/* 权威来源管理弹窗 */}
      <SourceManager
        open={sourceOpen}
        onClose={() => setSourceOpen(false)}
        data={sourceData}
        busy={sourceBusy}
        form={sourceForm}
        setForm={setSourceForm}
        editing={editingSource}
        setEditing={setEditingSource}
        onSubmit={submitSource}
        onEdit={editSource}
        onDelete={removeSource}
        onChangeSetting={changeSourceSetting}
        onReset={restoreDefaultSources}
      />
    </Layout>
  );
}


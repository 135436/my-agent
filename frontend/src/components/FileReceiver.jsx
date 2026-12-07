/**
 * 组件：FileReceiver —— 通用文件接收器
 * -------------------------------------------------------------
 * 【所属模块】前端 · 通用组件（components/FileReceiver）
 * 【文件作用】提供一个"选择 / 拖拽"导入文件的受控型组件，内置：
 *   1) 文件类型校验（扩展名或 MIME，支持 image/* 通配）
 *   2) 单文件大小上限校验
 *   3) 多文件数量上限校验
 *   4) 自定义校验器（validator）
 *   5) 合规文件预览（图片缩略图 / 文本前 N 字符）/ 状态反馈
 *   6) 不合规文件的红色错误提示与汇总
 * 【设计目标】接口清晰、与业务解耦，可嵌入任意页面（如聊天输入框、表单等）。
 *
 * ───────────────────────── 组件接口（Props）─────────────────────────
 * | 属性            | 类型                              | 默认        | 说明
 * | value           | FileItem[] (可选)                | 未传        | 受控值；传入则由父组件管理文件列表（含预览）。
 * | onChange        | (files: FileItem[]) => void      | —          | 合规文件列表变化回调（每次增删后触发）。
 * | accept          | string[]                         | []         | 允许类型：扩展名 ['.pdf'] 或 MIME ['image/*','text/plain']；空=不限制。
 * | multiple        | boolean                          | false      | 是否多文件；false=单文件（新选替换旧选）。
 * | maxSizeMB       | number                           | 10         | 单个文件大小上限（MB）。
 * | maxCount        | number                           | 3          | 多文件模式下最大文件数量（单次上传上限）。
 * | validator       | (file: File) => string | null     | —          | 自定义校验，返回 null 通过，返回字符串即错误提示。
 * | preview         | boolean                          | true       | 是否生成预览（图片缩略图 / 文本片段）。
 * | previewTextChars| number                           | 512        | 文本预览读取的最大字符数。
 * | disabled        | boolean                          | false      | 是否禁用。
 * | dragText        | string                           | 见下方      | 拖拽区主文案。
 * | acceptHint      | string                           | 自动生成    | 拖拽区下方类型/大小提示；不传则按 accept/maxSizeMB 自动拼接。
 * | onReject        | (errors: RejectItem[]) => void   | —          | 不合规文件回调；每项 {name, reason}。
 *
 * ──────────────────────── 返回数据结构 ─────────────────────────────
 * FileItem:
 *   { id:string, file:File, name:string, size:number, sizeText:string,
 *     ext:string, type:string, status:'ready',
 *     previewUrl?:string,        // 图片 objectURL（组件负责回收）
 *     previewText?:string }      // 文本预览内容
 * RejectItem:
 *   { name:string, reason:string }
 *
 * ──────────────────────── 暴露的命令式句柄（ref）──────────────────────
 * 通过 ref 可调用：
 *   - clear()：清空已选文件并回收预览资源。
 *   - getFiles()：获取当前合规文件列表。
 * （仅当未使用 value 受控模式时，clear 才会清空内部状态。）
 */
import React, {
  useState,
  useRef,
  useEffect,
  useImperativeHandle,
  forwardRef,
} from "react";
import {
  Button,
  Tag,
  Empty,
  Tooltip,
  Alert,
  message,
  Typography,
} from "antd";
import {
  FileImageOutlined,
  FilePdfOutlined,
  FileTextOutlined,
  FileExcelOutlined,
  FileWordOutlined,
  FileZipOutlined,
  FileOutlined,
  DeleteOutlined,
  InboxOutlined,
} from "@ant-design/icons";

const { Text } = Typography;

const MB = 1024 * 1024;

// 按扩展名归类的文本型文件（浏览器对部分文件 type 为空，用扩展名兜底）
const TEXT_EXT = new Set([
  ".txt",".md",".markdown",".json",".csv",".log",".xml",".html",".htm",
  ".js",".jsx",".ts",".tsx",".py",".java",".c",".cpp",".h",".css",".scss",
  ".yml",".yaml",".ini",".toml",".sql",".sh",".bat",".ps1",".env",".gitignore",
]);
const EXCEL_EXT = new Set([".xls", ".xlsx", ".xlsm", ".csv"]);
const WORD_EXT = new Set([".doc", ".docx"]);
const ZIP_EXT = new Set([".zip", ".rar", ".7z", ".tar", ".gz"]);

function formatBytes(bytes) {
  if (!bytes && bytes !== 0) return "—";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < MB) return `${(bytes / 1024).toFixed(1)} KB`;
  if (bytes < 1024 * MB) return `${(bytes / MB).toFixed(2)} MB`;
  return `${(bytes / 1024 / MB).toFixed(2)} GB`;
}

function getExt(name = "") {
  const i = name.lastIndexOf(".");
  return i >= 0 ? name.slice(i).toLowerCase() : "";
}

function isTextLike(file) {
  if (file.type && file.type.startsWith("text/")) return true;
  return TEXT_EXT.has(getExt(file.name));
}

// 判断文件是否命中 accept 规则（扩展名精确 / MIME 精确 / MIME 通配 image/*）
function matchAccept(file, accept) {
  if (!accept || accept.length === 0) return true;
  const ext = getExt(file.name);
  const mime = file.type || "";
  return accept.some((rule) => {
    const r = rule.trim().toLowerCase();
    if (r.startsWith(".")) return ext === r;
    if (r.endsWith("/*")) return mime.startsWith(r.slice(0, r.indexOf("/") + 1));
    return mime === r;
  });
}

function pickIcon(file) {
  const ext = getExt(file.name);
  const type = file.type || "";
  if (type.startsWith("image/")) return <FileImageOutlined style={{ color: "#1677ff" }} />;
  if (type === "application/pdf" || ext === ".pdf") return <FilePdfOutlined style={{ color: "#cf1322" }} />;
  if (EXCEL_EXT.has(ext)) return <FileExcelOutlined style={{ color: "#389e0d" }} />;
  if (WORD_EXT.has(ext)) return <FileWordOutlined style={{ color: "#1677ff" }} />;
  if (ZIP_EXT.has(ext)) return <FileZipOutlined style={{ color: "#d46b08" }} />;
  if (isTextLike(file)) return <FileTextOutlined style={{ color: "#595959" }} />;
  return <FileOutlined style={{ color: "#8c8c8c" }} />;
}

function uid() {
  return "f_" + Math.random().toString(36).slice(2) + Date.now().toString(36);
}

const FileReceiver = forwardRef(function FileReceiver(props, ref) {
  const {
    value,
    onChange,
    accept = [],
    multiple = false,
    maxSizeMB = 10,
    maxCount = 3,
    validator = null,
    preview = true,
    previewTextChars = 512,
    disabled = false,
    dragText = "点击选择，或将文件拖拽到此处",
    acceptHint,
    onReject,
  } = props;

  const isControlled = value !== undefined;
  const [inner, setInner] = useState([]);
  const items = isControlled ? value : inner;

  // 用 ref 镜像最新列表，避免异步预览回调中捕获到过期的 items（多文件时丢项）
  const itemsRef = useRef(items);
  itemsRef.current = items;

  const [rejects, setRejects] = useState([]);
  const [dragActive, setDragActive] = useState(false);
  const inputRef = useRef(null);
  // 记录所有已生成的 objectURL，便于卸载/清空时回收，避免内存泄漏
  const urlRegistry = useRef(new Set());
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      // 组件卸载时回收全部预览 URL
      urlRegistry.current.forEach((u) => URL.revokeObjectURL(u));
      urlRegistry.current.clear();
    };
  }, []);

  // 受控/非受控统一的写入出口
  const commit = (next) => {
    if (!isControlled) setInner(next);
    onChange && onChange(next);
  };

  const updateItem = (id, patch) => {
    const next = itemsRef.current.map((it) =>
      it.id === id ? { ...it, ...patch } : it
    );
    commit(next);
  };

  const revokeItem = (it) => {
    if (it.previewUrl && urlRegistry.current.has(it.previewUrl)) {
      URL.revokeObjectURL(it.previewUrl);
      urlRegistry.current.delete(it.previewUrl);
    }
  };

  // 文本预览：必须在 commit 之后调用，否则 itemsRef 里还没有新条目，预览会丢
  const buildTextPreview = (item) => {
    const f = item.file;
    if (!preview || !isTextLike(f)) return;
    const reader = new FileReader();
    reader.onload = () => {
      if (!mountedRef.current) return;
      const text = String(reader.result || "");
      updateItem(item.id, { previewText: text.slice(0, previewTextChars) });
    };
    reader.onerror = () => {};
    try {
      reader.readAsText(f);
    } catch (_) {
      /* 二进制误判，忽略 */
    }
  };

  // 单文件校验，返回 null(通过) 或 错误原因
  const validate = (file) => {
    if (accept.length && !matchAccept(file, accept))
      return `不支持的文件类型（${getExt(file.name) || file.type || "未知"}）`;
    if (file.size > maxSizeMB * MB)
      return `文件过大（${formatBytes(file.size)} > ${maxSizeMB} MB）`;
    if (validator) {
      const err = validator(file);
      if (err) return String(err);
    }
    return null;
  };

  const makeItem = (file) => ({
    id: uid(),
    file,
    name: file.name,
    size: file.size,
    sizeText: formatBytes(file.size),
    ext: getExt(file.name),
    type: file.type || "",
    status: "ready",
  });

  // 核心：处理一次选择/拖拽得到的文件列表
  const handleFiles = (fileList) => {
    if (disabled) return;
    let incoming = Array.from(fileList || []);
    if (!incoming.length) return;
    if (!multiple) incoming = incoming.slice(0, 1); // 单文件模式仅取首个

    const batchRejects = [];
    let countRejected = 0; // 因超过数量上限被阻止的文件数，用于给出明确提示
    let accepted = multiple ? [...items] : [];

    // 单文件模式：先回收旧预览再替换
    if (!multiple) accepted.forEach(revokeItem);
    accepted = multiple ? accepted : [];

    for (const file of incoming) {
      const err = validate(file);
      if (err) {
        batchRejects.push({ name: file.name, reason: err });
        continue;
      }
      if (multiple && accepted.length >= maxCount) {
        countRejected += 1;
        batchRejects.push({
          name: file.name,
          reason: `超过单次上传上限（最多 ${maxCount} 个）`,
        });
        continue;
      }
      const item = makeItem(file);
      // 图片预览 URL 必须在 commit 前写入 item，否则父组件拿到的列表没有预览
      if (preview && file.type && file.type.startsWith("image/")) {
        try {
          const url = URL.createObjectURL(file);
          urlRegistry.current.add(url);
          item.previewUrl = url;
        } catch (_) { /* ignore */ }
      }
      accepted.push(item);
    }

    commit(accepted);
    // 先把 ref 同步到最新列表，再启动异步文本预览，避免 FileReader 回调覆盖新列表
    itemsRef.current = accepted;
    accepted.slice(multiple ? items.length : 0).forEach(buildTextPreview);
    if (batchRejects.length) {
      setRejects((prev) => [...prev, ...batchRejects]);
      onReject && onReject(batchRejects);
      if (countRejected > 0) {
        message.error(
          `单次最多只能接收 ${maxCount} 个文件，超出的 ${countRejected} 个已被阻止`
        );
      } else {
        message.error(`有 ${batchRejects.length} 个文件未通过校验`);
      }
    }
  };

  const onInputChange = (e) => {
    handleFiles(e.target.files);
    // 允许重复选择同名文件
    e.target.value = "";
  };

  const onDrop = (e) => {
    e.preventDefault();
    e.stopPropagation();
    setDragActive(false);
    if (disabled) return;
    handleFiles(e.dataTransfer.files);
  };

  const openPicker = () => {
    if (disabled) return;
    inputRef.current && inputRef.current.click();
  };

  const removeFile = (id) => {
    const target = items.find((it) => it.id === id);
    if (target) revokeItem(target);
    commit(items.filter((it) => it.id !== id));
  };

  const clearRejects = () => setRejects([]);

  // 暴露命令式句柄
  useImperativeHandle(ref, () => ({
    clear() {
      itemsRef.current.forEach(revokeItem);
      if (!isControlled) setInner([]);
      setRejects([]);
      onChange && onChange([]);
    },
    getFiles() {
      return itemsRef.current;
    },
  }));

  const hint =
    acceptHint ||
    `${accept.length ? "支持类型：" + accept.join("、") : "支持任意文件类型"}` +
      ` · 单文件 ≤ ${maxSizeMB} MB` +
      (multiple ? ` · 最多 ${maxCount} 个` : " · 单文件模式");

  const zoneStyle = {
    border: `1.5px dashed ${dragActive ? "#1677ff" : "#d9d9d9"}`,
    borderRadius: 10,
    padding: "26px 16px",
    textAlign: "center",
    cursor: disabled ? "not-allowed" : "pointer",
    background: dragActive ? "#e6f4ff" : "#fafafa",
    transition: "all .2s",
    color: "#666",
    userSelect: "none",
    opacity: disabled ? 0.6 : 1,
  };

  return (
    <div style={{ width: "100%" }}>
      {/* 拖拽 / 点击 区域 */}
      <div
        role="button"
        tabIndex={disabled ? -1 : 0}
        aria-disabled={disabled}
        onClick={openPicker}
        onKeyDown={(e) => {
          if (!disabled && (e.key === "Enter" || e.key === " ")) {
            e.preventDefault();
            openPicker();
          }
        }}
        onDragOver={(e) => {
          e.preventDefault();
          if (!disabled) setDragActive(true);
        }}
        onDragLeave={(e) => {
          e.preventDefault();
          setDragActive(false);
        }}
        onDrop={onDrop}
        style={zoneStyle}
      >
        <InboxOutlined style={{ fontSize: 28, color: dragActive ? "#1677ff" : "#bfbfbf" }} />
        <div style={{ marginTop: 8, fontSize: 14 }}>{dragText}</div>
        <div style={{ marginTop: 6, fontSize: 12, color: "#999" }}>{hint}</div>
        <input
          ref={inputRef}
          type="file"
          multiple={multiple}
          accept={accept.join(",")}
          onChange={onInputChange}
          style={{ display: "none" }}
        />
      </div>

      {/* 不合规文件汇总提示 */}
      {rejects.length > 0 && (
        <Alert
          type="error"
          showIcon
          style={{ marginTop: 12 }}
          message={`${rejects.length} 个文件被拒绝`}
          description={
            <ul style={{ margin: "4px 0 0", paddingLeft: 18, fontSize: 13 }}>
              {rejects.map((r, i) => (
                <li key={i}>
                  <Text strong>{r.name}</Text>：{r.reason}
                </li>
              ))}
            </ul>
          }
          action={
            <Button size="small" onClick={clearRejects}>
              知道了
            </Button>
          }
          closable
          afterClose={clearRejects}
        />
      )}

      {/* 已接收文件列表 */}
      <div style={{ marginTop: 12 }}>
        {items.length === 0 ? (
          <Empty
            image={Empty.PRESENTED_IMAGE_SIMPLE}
            description="尚未选择文件"
            style={{ margin: "8px 0" }}
          />
        ) : (
          items.map((it) => (
            <div
              key={it.id}
              style={{
                display: "flex",
                gap: 12,
                alignItems: "flex-start",
                padding: "10px 12px",
                border: "1px solid #f0f0f0",
                borderRadius: 8,
                marginBottom: 8,
                background: "#fff",
              }}
            >
              {/* 图标 / 图片缩略图 */}
              <div style={{ flex: "0 0 48px", textAlign: "center" }}>
                {it.previewUrl ? (
                  <img
                    src={it.previewUrl}
                    alt={it.name}
                    style={{
                      width: 48,
                      height: 48,
                      objectFit: "cover",
                      borderRadius: 6,
                      border: "1px solid #eee",
                    }}
                  />
                ) : (
                  <span style={{ fontSize: 26 }}>{pickIcon(it.file)}</span>
                )}
              </div>

              {/* 文件信息 */}
              <div style={{ flex: 1, minWidth: 0 }}>
                <div
                  style={{
                    fontSize: 14,
                    fontWeight: 500,
                    overflow: "hidden",
                    textOverflow: "ellipsis",
                    whiteSpace: "nowrap",
                  }}
                  title={it.name}
                >
                  {it.name}
                </div>
                <div style={{ marginTop: 2 }}>
                  <Tag color="blue" style={{ marginRight: 6 }}>
                    {it.ext || (it.type || "file")}
                  </Tag>
                  <Text type="secondary" style={{ fontSize: 12 }}>
                    {it.sizeText}
                  </Text>
                  <Tag color="success" style={{ marginLeft: 6 }}>
                    已就绪
                  </Tag>
                </div>
                {/* 文本预览 */}
                {it.previewText != null && (
                  <pre
                    style={{
                      margin: "8px 0 0",
                      padding: 8,
                      background: "#fafafa",
                      border: "1px solid #f0f0f0",
                      borderRadius: 6,
                      fontSize: 12,
                      maxHeight: 96,
                      overflow: "auto",
                      whiteSpace: "pre-wrap",
                      wordBreak: "break-word",
                      color: "#595959",
                    }}
                  >
                    {it.previewText}
                    {it.previewText.length >= previewTextChars ? "…" : ""}
                  </pre>
                )}
              </div>

              {/* 操作 */}
              <Tooltip title="移除">
                <Button
                  type="text"
                  danger
                  icon={<DeleteOutlined />}
                  onClick={() => removeFile(it.id)}
                />
              </Tooltip>
            </div>
          ))
        )}
      </div>

      {/* 底部统计与清空 */}
      {items.length > 0 && (
        <div
          style={{
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
            marginTop: 4,
          }}
        >
          <Text type="secondary" style={{ fontSize: 12 }}>
            已选 {items.length}
            {multiple ? ` / ${maxCount}` : ""} 个文件
          </Text>
          <Button
            size="small"
            type="link"
            icon={<DeleteOutlined />}
            onClick={() => {
              items.forEach(revokeItem);
              commit([]);
            }}
          >
            清空
          </Button>
        </div>
      )}
    </div>
  );
});

FileReceiver.displayName = "FileReceiver";

export default FileReceiver;
export { formatBytes, getExt, matchAccept };

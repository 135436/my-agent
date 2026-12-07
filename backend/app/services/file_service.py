"""
【所属模块】服务层 · 文件处理（File Service）
【文件作用】文件导入与报告生成的核心能力：落盘、解析、Excel 报告生成、信号总线。
【核心功能】
  1) save_upload()：把上传文件安全落盘到 data/files/uploads/<sid>/，返回元信息。
  2) parse_file()：解析表格（xlsx/xls/csv）、Word（docx 正文+表格 / doc 尽力抽取）与文本（txt/md/json/log…），抽取"表格数据 + 文字内容"，供模型真正读取并回答。
  3) build_report()：把一个或多个解析结果汇总成一个 Excel 报告（多 Sheet），保存到 data/files/reports/。
  3b) extract_markdown_tables()/build_tables_file()：从助手回答中提取 Markdown 表格，生成"只含表格内容"的
      Excel/Word/Markdown 文件（无分析过程、无推理说明、无参考资料），文档类型由用户消息决定。
  4) 信号总线：emit_signal()/list_signals()/clear_signals()，接收外部信号触发后续处理。
  5) list_reports()/resolve_safe_path()：报告清单与安全下载路径校验。
【数据目录】
  data/files/uploads/<sid>/<file>   原始上传文件
  data/files/reports/<report.xlsx>  生成的报告
  data/files/signals.json           外部信号记录
【依赖】openpyxl（xlsx 读写）、xlrd（旧版 xls 读取）、python-docx（docx 正文与表格解析）、标准库 csv/json/pathlib/re。
"""
import csv
import io
import json
import os
import re
import shutil
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Optional

from fastapi import UploadFile

# ---------- 路径与常量 ----------
BASE_DIR = Path(__file__).resolve().parent.parent.parent / "data" / "files"
UPLOAD_DIR = BASE_DIR / "uploads"
REPORT_DIR = BASE_DIR / "reports"
DATASET_DIR = BASE_DIR / "datasets"
SIGNAL_FILE = BASE_DIR / "signals.json"

DEFAULT_MAX_SIZE_MB = 20
DEFAULT_MAX_TOTAL_MB = 100
MAX_TABLE_ROWS = max(1000, int(os.environ.get("MAX_TABLE_ROWS", "20000")))
DATASET_PERSIST_MAX_MB = max(1, int(os.environ.get("DATASET_PERSIST_MAX_MB", "8")))
UPLOAD_KEEP_DAYS = max(0, int(os.environ.get("UPLOAD_KEEP_DAYS", "7")))
MAX_SESSION_UPLOAD_MB = max(0, int(os.environ.get("MAX_SESSION_UPLOAD_MB", "200")))
MIN_FREE_DISK_MB = max(0, int(os.environ.get("MIN_FREE_DISK_MB", "500")))

# 报告保留上限：每次生成报告后按修改时间保留最近 N 个，超出的自动删除，防止目录持续堆积。
# 设为 0 或负数表示不自动清理（保留全部）。可通过环境变量 REPORT_KEEP_MAX 覆盖。
DEFAULT_REPORT_KEEP_MAX = 10


def _report_keep_max() -> int:
    try:
        return max(0, int(os.environ.get("REPORT_KEEP_MAX", str(DEFAULT_REPORT_KEEP_MAX))))
    except (TypeError, ValueError):
        return DEFAULT_REPORT_KEEP_MAX


def _allow_external_output() -> bool:
    """是否允许把报告保存到 data/files 之外的目录（默认禁止，防任意路径写文件）。"""
    return (os.environ.get("ALLOW_EXTERNAL_OUTPUT_DIR") or "").strip().lower() in (
        "1", "true", "yes", "on",
    )

# 文字型扩展名（无表格结构，按纯文本读取）
TEXT_EXT = {
    ".txt", ".md", ".markdown", ".json", ".log", ".xml", ".html", ".htm",
    ".js", ".jsx", ".ts", ".tsx", ".py", ".java", ".c", ".cpp", ".h",
    ".css", ".scss", ".yml", ".yaml", ".ini", ".toml", ".sql", ".sh",
    ".env", ".csv",
}
# 表格型扩展名
TABLE_EXT = {".xlsx", ".xlsm", ".xls", ".csv"}
# Word 型扩展名：docx 用 python-docx 完整解析正文与表格；doc 为旧版 OLE 二进制，尽力抽取可读文本
DOCX_EXT = {".docx"}
DOC_EXT = {".doc"}
WORD_EXT = DOCX_EXT | DOC_EXT
# PDF / PPTX：依赖 pypdf / python-pptx（requirements.txt 已加入），未安装时给出明确提示
PDF_EXT = {".pdf"}
PPTX_EXT = {".pptx"}
# 允许的全部扩展名（与前端 ALLOWED_FILE_TYPES 对齐）
# 只保留“真的能读到内容”的类型：图片/压缩包/旧版 ppt 不再接受，避免显示“已读取”但模型看不到内容。
ALLOWED_EXT = TABLE_EXT | TEXT_EXT | WORD_EXT | PDF_EXT | PPTX_EXT

_signal_lock = threading.RLock()
_upload_lock = threading.RLock()
_dataset_lock = threading.RLock()
# session_id -> {file_id: parsed source}；服务进程内缓存，供报告/对话复用已解析数据
_dataset_store: dict[str, dict] = {}


def _ensure_dirs() -> None:
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    DATASET_DIR.mkdir(parents=True, exist_ok=True)


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    for attempt in range(5):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == 4:
                path.write_text(text, encoding="utf-8")
                try:
                    tmp.unlink()
                except OSError:
                    pass
                return
            time.sleep(0.05)


def _safe_sid(session_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]", "_", str(session_id or ""))[:80] or "session"


def _safe_name(name: str) -> str:
    """清洗文件名：去目录、去危险字符，避免路径穿越。"""
    name = (name or "file").replace("\\", "/").split("/")[-1]
    name = re.sub(r'[<>:"|?*\x00-\x1f]', "_", name).strip(" .")
    return name or "file"


def get_ext(name: str) -> str:
    i = (name or "").rfind(".")
    return name[i:].lower() if i >= 0 else ""


def validate_upload(data: bytes, name: str, max_size_mb: int = DEFAULT_MAX_SIZE_MB):
    """上传前校验：扩展名白名单 + 单文件大小。返回错误字符串或 None。"""
    ext = get_ext(name)
    if ext not in ALLOWED_EXT:
        return f"不支持的文件类型：{ext or '无扩展名'}"
    if len(data) > max_size_mb * 1024 * 1024:
        return f"文件超过单文件上限 {max_size_mb} MB"
    return None


def session_upload_bytes(session_id: str) -> int:
    d = UPLOAD_DIR / _safe_sid(session_id)
    if not d.exists():
        return 0
    return sum(p.stat().st_size for p in d.rglob("*") if p.is_file())


def check_upload_budget(session_id: str, extra_bytes: int) -> str:
    """返回错误字符串或 None。用于在落盘前阻止单会话/磁盘无限增长。"""
    if MAX_SESSION_UPLOAD_MB > 0:
        used = session_upload_bytes(session_id)
        if used + extra_bytes > MAX_SESSION_UPLOAD_MB * 1024 * 1024:
            return f"该会话上传总量超过上限 {MAX_SESSION_UPLOAD_MB} MB，请先清空会话附件"
    if MIN_FREE_DISK_MB > 0:
        try:
            free = shutil.disk_usage(BASE_DIR).free
            if free - extra_bytes < MIN_FREE_DISK_MB * 1024 * 1024:
                return "服务器磁盘空间不足，请联系管理员清理"
        except OSError:
            pass
    return None


# ---------- 落盘 ----------
def save_upload(session_id: str, filename: str, data: bytes) -> dict:
    """把单文件字节写入 uploads/<sid>/，返回元信息（不含解析内容）。"""
    _ensure_dirs()
    sid_dir = UPLOAD_DIR / re.sub(r"[^A-Za-z0-9_-]", "_", session_id)
    sid_dir.mkdir(parents=True, exist_ok=True)
    safe = _safe_name(filename)
    stored = f"{uuid.uuid4().hex[:8]}_{safe}"
    path = sid_dir / stored
    path.write_bytes(data)
    return {
        "file_id": stored,
        "name": safe,
        "ext": get_ext(safe),
        "size": len(data),
        "path": str(path.relative_to(BASE_DIR)),
        "saved_at": datetime.now().isoformat(timespec="seconds"),
    }


# ---------- 解析 ----------
def _decode_text(data: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "gbk", "gb18030", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _clean_cell(v) -> object:
    """把 openpyxl 单元格值转成 JSON 可序列化类型。"""
    if v is None:
        return ""
    if isinstance(v, (str, int, float, bool)):
        return v
    # datetime / date / timedelta 等
    return str(v)


def parse_table(data: bytes, ext: str) -> list:
    """解析表格为 [{sheet, headers, rows, row_count, col_count}]。"""
    tables = []
    if ext in (".xlsx", ".xlsm"):
        from openpyxl import load_workbook

        wb = load_workbook(io.BytesIO(data), data_only=True, read_only=True)
        try:
            for ws in wb.worksheets:
                # 关键修复：部分 xlsx（如前端库/AI 生成的表格）内部 dimension 元数据
                # 错误地声明为 A1，openpyxl 的 read_only 模式会信任它而只读一个单元格，
                # 导致智能体拿到的表格为空。reset_dimensions() 让迭代器按实际单元格读取。
                try:
                    ws.reset_dimensions()
                except Exception:
                    pass
                rows_iter = ws.iter_rows(values_only=True)
                first = next(rows_iter, None)
                if first is None:
                    continue
                headers = [_clean_cell(c) for c in first]
                body, truncated = [], False
                for r in rows_iter:
                    if len(body) >= MAX_TABLE_ROWS:
                        truncated = True
                        break
                    body.append([_clean_cell(c) for c in r])
                # 去掉尾部全空行
                while body and all(str(c).strip() == "" for c in body[-1]):
                    body.pop()
                tables.append({
                    "sheet": ws.title,
                    "headers": headers,
                    "rows": body,
                    "row_count": len(body),
                    "col_count": len(headers),
                    "truncated": truncated,
                })
        finally:
            wb.close()
    elif ext == ".xls":
        import xlrd

        book = xlrd.open_workbook(file_contents=data)
        for sheet in book.sheets():
            if sheet.nrows == 0:
                continue
            headers = [_clean_cell(sheet.cell_value(0, c)) for c in range(sheet.ncols)]
            max_rows = min(sheet.nrows, MAX_TABLE_ROWS + 1)
            body = [
                [_clean_cell(sheet.cell_value(r, c)) for c in range(sheet.ncols)]
                for r in range(1, max_rows)
            ]
            tables.append({
                "sheet": sheet.name,
                "headers": headers,
                "rows": body,
                "row_count": len(body),
                "col_count": len(headers),
                "truncated": sheet.nrows - 1 > MAX_TABLE_ROWS,
            })
    elif ext == ".csv":
        text = _decode_text(data)
        sample = text[:4096]
        try:
            dialect = csv.Sniffer().sniff(sample)
        except csv.Error:
            dialect = csv.excel
        reader = csv.reader(io.StringIO(text), dialect)
        rows, truncated = [], False
        for r in reader:
            if not any(str(c).strip() for c in r):
                continue
            if len(rows) > MAX_TABLE_ROWS:
                truncated = True
                break
            rows.append(r)
        if rows:
            headers = [_clean_cell(c) for c in rows[0]]
            body = [[_clean_cell(c) for c in r] for r in rows[1:]]
            tables.append({
                "sheet": "CSV",
                "headers": headers,
                "rows": body,
                "row_count": len(body),
                "col_count": len(headers),
                "truncated": truncated,
            })
    return tables


# 旧版 .doc 的 OLE 复合文档中常见的结构名，抽取文本时作为噪声剔除
_DOC_NOISE = {
    "WordDocument", "1Table", "Data", "CompObj", "ObjectPool", "Root Entry",
    "SummaryInformation", "DocumentSummaryInformation", "Microsoft", "OLE",
}


def _extract_readable_strings(data: bytes, min_len: int = 5) -> str:
    """从二进制中尽力抽取可读文本片段（旧版 .doc 的降级解析方案）。

    .doc 是 OLE 二进制格式，无重量级依赖时无法完整还原版式；这里按 UTF-16LE
    与 GB18030 两种方式解码并提取连续可读片段，尽量恢复正文供模型理解。
    """
    pat = re.compile(
        r"[\u4e00-\u9fffA-Za-z0-9，。；：、！？（）【】《》“”‘’—.,;:!?()\[\]{}\s]{%d,}" % min_len
    )
    seen = set()
    out = []
    for enc in ("utf-16-le", "gb18030"):
        try:
            raw = data.decode(enc, errors="ignore")
        except Exception:
            continue
        for match in pat.finditer(raw):
            s = match.group().strip()
            if len(s) < min_len or s in _DOC_NOISE:
                continue
            key = s[:80]
            if key in seen:
                continue
            seen.add(key)
            out.append(s)
    return "\n".join(out)


def parse_docx(data: bytes) -> dict:
    """解析 .docx：按文档顺序抽取段落正文，表格同时转成结构化 tables 与文本视图。

    返回 {"text": str, "tables": list, "note": str}。表格写入 text 是为了让
    "文字内容可发送"与基于文件内容的问答都能读到表格数据。
    """
    from docx import Document
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    doc = Document(io.BytesIO(data))
    lines = []
    tables = []
    for child in doc.element.body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            txt = Paragraph(child, doc).text.strip()
            if txt:
                lines.append(txt)
        elif tag == "tbl":
            table = Table(child, doc)
            grid = [
                [_clean_cell(cell.text.strip()) for cell in row.cells]
                for row in table.rows
            ]
            grid = [row for row in grid if any(str(c).strip() for c in row)]
            if not grid:
                continue
            headers, body_rows = grid[0], grid[1:MAX_TABLE_ROWS + 1]
            tables.append({
                "sheet": f"表格{len(tables) + 1}",
                "headers": headers,
                "rows": body_rows,
                "row_count": len(body_rows),
                "col_count": len(headers),
                "truncated": len(grid) - 1 > MAX_TABLE_ROWS,
            })
            lines.append(f"[表格{len(tables)}]")
            lines.append("\t".join(str(h) for h in headers))
            for row in body_rows[:200]:
                lines.append("\t".join(str(c) for c in row))
    return {"text": "\n".join(lines)[:20000], "tables": tables, "note": ""}


def parse_doc_legacy(data: bytes) -> dict:
    """解析旧版 .doc（OLE 二进制）：尽力抽取可读文本，并给出转 .docx 的提示。"""
    note = (
        "旧版 .doc 为二进制格式，已尽力抽取可读文本；"
        "建议另存为 .docx 以获得完整的段落与表格解析。"
    )
    return {"text": _extract_readable_strings(data)[:20000], "tables": [], "note": note}


def parse_pdf(data: bytes) -> dict:
    """解析 PDF 文本层（扫描件没有文字层，会给出提示）。"""
    try:
        from pypdf import PdfReader
    except Exception:
        return {
            "text": "",
            "tables": [],
            "note": "服务端未安装 PDF 解析库 pypdf，无法读取 PDF 正文；请安装 requirements.txt。",
        }
    reader = PdfReader(io.BytesIO(data))
    parts = []
    for page in reader.pages:
        try:
            txt = page.extract_text() or ""
        except Exception:
            txt = ""
        if txt.strip():
            parts.append(txt.strip())
        if sum(len(p) for p in parts) >= 20000:
            break
    text = "\n\n".join(parts)[:20000]
    note = "" if text.strip() else "PDF 未提取到文字层，可能是扫描件/图片型 PDF，需要 OCR。"
    return {"text": text, "tables": [], "note": note}


def parse_pptx(data: bytes) -> dict:
    """解析 PPTX 文本与表格。"""
    try:
        from pptx import Presentation
    except Exception:
        return {
            "text": "",
            "tables": [],
            "note": "服务端未安装 PPTX 解析库 python-pptx；请安装 requirements.txt。",
        }
    prs = Presentation(io.BytesIO(data))
    lines, tables = [], []
    for slide_idx, slide in enumerate(prs.slides, 1):
        for shape in slide.shapes:
            if getattr(shape, "has_text_frame", False):
                for p in shape.text_frame.paragraphs:
                    txt = "".join(r.text for r in p.runs).strip()
                    if txt:
                        lines.append(txt)
            if getattr(shape, "has_table", False):
                grid = [[_clean_cell(c.text.strip()) for c in row.cells] for row in shape.table.rows]
                grid = [r for r in grid if any(str(c).strip() for c in r)]
                if grid:
                    headers, body = grid[0], grid[1:][:500]
                    tables.append({
                        "sheet": f"幻灯片{slide_idx}-表格{len(tables) + 1}",
                        "headers": headers,
                        "rows": body,
                        "row_count": len(body),
                        "col_count": len(headers),
                    })
                    lines.append(f"[幻灯片{slide_idx} 表格]")
                    lines.append("\t".join(str(h) for h in headers))
                    for row in body[:200]:
                        lines.append("\t".join(str(c) for c in row))
    text = "\n".join(lines)[:20000]
    note = "" if (text.strip() or tables) else "PPTX 未提取到文字或表格内容。"
    return {"text": text, "tables": tables, "note": note}


def parse_file(data: bytes, filename: str) -> dict:
    """统一解析入口：返回 {kind, text, tables, note, ...}。
    kind ∈ table / text / binary；text 为文字内容（截断预览），tables 为结构化表格。
    """
    ext = get_ext(filename)
    meta = {"ext": ext, "kind": "binary", "text": "", "tables": [], "note": ""}
    if ext in TABLE_EXT:
        try:
            tables = parse_table(data, ext)
            meta["tables"] = tables
            meta["kind"] = "table" if tables else "binary"
        except Exception as e:  # noqa: BLE001 - 解析失败降级为二进制，错误随元信息返回
            meta["parse_error"] = f"表格解析失败：{e}"
        # 表格文件也保留一份纯文本视图（便于"文字内容可发送"）
        if meta["tables"]:
            lines = []
            for t in meta["tables"]:
                lines.append(f"[Sheet: {t['sheet']}]")
                lines.append("\t".join(str(h) for h in t["headers"]))
                for row in t["rows"][:200]:
                    lines.append("\t".join(str(c) for c in row))
            meta["text"] = "\n".join(lines)[:20000]
            if any(t.get("truncated") for t in meta["tables"]):
                meta["note"] = (
                    (meta.get("note") or "")
                    + f" 部分工作表超过 {MAX_TABLE_ROWS} 行，已截断。"
                ).strip()
    elif ext in WORD_EXT:
        try:
            if ext in DOCX_EXT:
                parsed = parse_docx(data)
                meta["kind"] = "text"
            else:
                parsed = parse_doc_legacy(data)
                meta["kind"] = "text" if parsed["text"].strip() else "binary"
            meta["text"] = parsed["text"]
            meta["tables"] = parsed.get("tables", [])
            meta["note"] = parsed.get("note", "")
            if meta["tables"]:
                meta["kind"] = "table"
        except Exception as e:  # noqa: BLE001 - 解析失败降级，错误随元信息返回
            meta["parse_error"] = f"Word 文档解析失败：{e}"
    elif ext in PDF_EXT:
        try:
            parsed = parse_pdf(data)
            meta["text"] = parsed.get("text", "")
            meta["note"] = parsed.get("note", "")
            meta["kind"] = "text" if meta["text"].strip() else "binary"
        except Exception as e:  # noqa: BLE001
            meta["parse_error"] = f"PDF 解析失败：{e}"
            meta["note"] = "PDF 解析失败，仅保存原文件。"
    elif ext in PPTX_EXT:
        try:
            parsed = parse_pptx(data)
            meta["text"] = parsed.get("text", "")
            meta["tables"] = parsed.get("tables", [])
            meta["note"] = parsed.get("note", "")
            meta["kind"] = "table" if meta["tables"] else ("text" if meta["text"].strip() else "binary")
        except Exception as e:  # noqa: BLE001
            meta["parse_error"] = f"PPTX 解析失败：{e}"
            meta["note"] = "PPTX 解析失败，仅保存原文件。"
    elif ext in TEXT_EXT:
        text = _decode_text(data)
        meta["kind"] = "text"
        meta["text"] = text[:20000]
    if meta["kind"] == "binary" and not meta.get("note") and not meta.get("parse_error"):
        meta["note"] = "该文件未提取到可读内容，仅保存原文件。"
    return meta


# ---------- Excel 报告生成 ----------
# 会被 Excel 当作公式/命令的前缀（含紧挨在开头的这些字符）
_FORMULA_PREFIX = ("=", "+", "-", "@", "\t", "\r")


def _needs_text_guard(value) -> bool:
    """字符串是否会被 Excel 当成公式执行（用于防公式注入）。"""
    return isinstance(value, str) and value.lstrip(" \t\r\n").startswith(_FORMULA_PREFIX)


def _write_cell(ws, row: int, col: int, value):
    """写入单元格；对 =、+、-、@ 开头的字符串强制按文本保存，防止打开时执行公式。

    openpyxl 会把 "=..." 存成公式（data_type='f'），攻击者可通过上传文件/模型输出
    注入 HYPERLINK/DDE 载荷。这里把 data_type 强制改为 's'，内容原样保留为文本。
    """
    cell = ws.cell(row, col, value)
    if _needs_text_guard(value):
        cell.data_type = "s"
    return cell


def _safe_sheet_title(title: str, used: set) -> str:
    """Excel Sheet 名限制 31 字符且不含 []:*?/\\，且不可重复。"""
    base = re.sub(r"[\[\]:*?/\\]", "_", str(title or "Sheet"))[:31].strip() or "Sheet"
    candidate, i = base, 1
    while candidate in used:
        suffix = f"_{i}"
        candidate = base[: 31 - len(suffix)] + suffix
        i += 1
    used.add(candidate)
    return candidate


def resolve_output_dir(output_dir: Optional[str] = None) -> Path:
    """解析报告保存目录：未指定则用默认 reports/；指定则创建并校验为目录。

    默认只允许 data/files 内的路径（相对或绝对均可），防止拿到访问口令的人
    让服务器往任意目录写文件。确需保存到外部目录（如桌面/WPS 云同步）时，
    显式设置环境变量 ALLOW_EXTERNAL_OUTPUT_DIR=1 才放开。
    """
    _ensure_dirs()
    if not output_dir:
        return REPORT_DIR
    p = Path(output_dir).expanduser()
    if not p.is_absolute():
        p = BASE_DIR / p
    p = p.resolve()
    if not _allow_external_output():
        try:
            p.relative_to(BASE_DIR.resolve())
        except ValueError:
            raise ValueError(
                "保存路径必须位于 data/files 目录内"
                "（如需保存到外部路径，请设置 ALLOW_EXTERNAL_OUTPUT_DIR=1）"
            )
    if p.exists() and not p.is_dir():
        raise ValueError(f"保存路径不是目录：{p}")
    p.mkdir(parents=True, exist_ok=True)
    return p


def _report_meta(path: Path, fmt: str, report_id: str, **extra) -> dict:
    """统一的报告返回结构：清晰给出文件名与绝对路径，并兼容下载接口。"""
    base = BASE_DIR.resolve()
    try:
        rel = path.resolve().relative_to(base).as_posix()
    except ValueError:
        rel = ""
    meta = {
        "report_id": report_id,
        "file_name": path.name,          # 明确返回文件名
        "name": path.name,               # 兼容旧字段
        "file_path": str(path.resolve()),# 明确返回完整绝对路径
        "path": str(path.resolve()),     # 兼容旧字段
        "rel_path": rel,                 # data/files 内相对路径（下载接口使用）
        "size": path.stat().st_size,
        "format": fmt,
        "created_at": datetime.now().isoformat(timespec="seconds"),
    }
    meta.update(extra)
    # 自动清理：仅当本次报告落在默认 reports 目录内时，按保留上限删除更旧的报告。
    # 放到统一返回结构里，覆盖 build_report / build_document_report / build_docx_report /
    # build_tables_file 全部生成入口；失败不影响报告返回。
    if rel.startswith("reports/"):
        try:
            cleanup_reports(session_id=_report_session_of(path.name) or None)
        except Exception:
            pass
    return meta


def build_report(session_id: str, sources: list, title: str = "数据报告",
                 output_dir: Optional[str] = None) -> dict:
    """把解析结果列表汇总生成一个 Excel 报告（.xlsx，兼容 WPS/Excel 桌面直接打开）。

    sources: [{name, ext, kind, text, tables:[{sheet, headers, rows}]}]
    output_dir: 可选保存目录（绝对路径或相对 data/files 的路径），未指定用默认 reports/。
    返回统一结构，含 file_name / file_path(绝对路径) / rel_path / sheets 等。
    """
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    out_dir = resolve_output_dir(output_dir)
    wb = Workbook()
    header_fill = PatternFill("solid", fgColor="1677FF")
    header_font = Font(bold=True, color="FFFFFF")

    # 1) 概览 Sheet
    overview = wb.active
    overview.title = "报告概览"
    overview["A1"] = title
    overview["A1"].font = Font(bold=True, size=14)
    overview["A2"] = "生成时间"
    overview["B2"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    overview["A3"] = "会话 ID"
    overview["B3"] = session_id
    overview["A4"] = "数据源文件数"
    overview["B4"] = len(sources)
    overview["A6"] = "序号"
    overview["B6"] = "文件名"
    overview["C6"] = "类型"
    overview["D6"] = "表格数"
    overview["E6"] = "数据行合计"
    for c in ("A6", "B6", "C6", "D6", "E6"):
        overview[c].fill = header_fill
        overview[c].font = header_font
    row_cursor = 7
    total_tables = 0
    for idx, src in enumerate(sources, 1):
        tables = src.get("tables") or []
        total_tables += len(tables)
        _write_cell(overview, row_cursor, 1, idx)
        _write_cell(overview, row_cursor, 2, src.get("name", ""))
        _write_cell(overview, row_cursor, 3, src.get("kind", ""))
        _write_cell(overview, row_cursor, 4, len(tables))
        _write_cell(overview, row_cursor, 5, sum(t.get("row_count", 0) for t in tables))
        row_cursor += 1
    overview.column_dimensions["A"].width = 8
    overview.column_dimensions["B"].width = 40
    for col in ("C", "D", "E"):
        overview.column_dimensions[col].width = 14

    # 2) 数据 Sheet（每个表格一个 Sheet）
    used_titles = {"报告概览"}
    for src in sources:
        prefix = Path(src.get("name", "data")).stem
        for t in src.get("tables") or []:
            ws = wb.create_sheet(_safe_sheet_title(f"{prefix}-{t.get('sheet', 'Sheet')}", used_titles))
            headers = t.get("headers") or []
            for ci, h in enumerate(headers, 1):
                cell = _write_cell(ws, 1, ci, str(h))
                cell.fill = header_fill
                cell.font = header_font
                cell.alignment = Alignment(vertical="center")
            for ri, row in enumerate(t.get("rows") or [], 2):
                for ci, val in enumerate(row, 1):
                    _write_cell(ws, ri, ci, val if isinstance(val, (int, float)) else str(val))
            # 列宽自适应（抽样前 100 行）
            for ci, h in enumerate(headers, 1):
                sample = [str(h)] + [
                    str(r[ci - 1]) for r in (t.get("rows") or [])[:100] if ci - 1 < len(r)
                ]
                width = min(max((len(s) for s in sample), default=8) + 2, 40)
                ws.column_dimensions[get_column_letter(ci)].width = max(width, 10)
            ws.freeze_panes = "A2"

    # 3) 文字内容 Sheet
    text_blocks = [s for s in sources if s.get("text")]
    if text_blocks:
        ws = wb.create_sheet(_safe_sheet_title("文字内容", used_titles))
        ws.cell(1, 1, "来源文件").fill = header_fill
        ws.cell(1, 1).font = header_font
        ws.cell(1, 2, "内容").fill = header_fill
        ws.cell(1, 2).font = header_font
        r = 2
        for src in text_blocks:
            _write_cell(ws, r, 1, src.get("name", ""))
            cell = _write_cell(ws, r, 2, src.get("text", ""))
            cell.alignment = Alignment(wrap_text=True, vertical="top")
            r += 1
        ws.column_dimensions["A"].width = 28
        ws.column_dimensions["B"].width = 100
        ws.freeze_panes = "A2"

    report_id = datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:6]
    # 文件名清洗 session_id，避免路径穿越字符
    safe_sid = re.sub(r"[^A-Za-z0-9_-]", "_", session_id)[:24] or "session"
    name = f"report_{safe_sid}_{report_id}.xlsx"
    path = out_dir / name
    wb.save(path)
    return _report_meta(
        path, "excel", report_id,
        sheets=wb.sheetnames, total_tables=total_tables,
    )


def build_document_report(
    session_id: str,
    sources: list,
    title: str = "数据报告",
    content: str = "",
    fmt: str = "markdown",
    output_dir: Optional[str] = None,
) -> dict:
    """把报告正文与附件数据写入文档文件（Markdown / 纯文本），保存到指定目录。

    与 build_report（Excel 表格）并列，构成"通用文件生成能力"：
    用户要表格 → excel；要完整报告/文档 → markdown/text/docx。不绑定任何行业主题。
    """
    out_dir = resolve_output_dir(output_dir)
    ext = "md" if fmt != "text" else "txt"
    report_id = datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:6]
    safe_sid = re.sub(r"[^A-Za-z0-9_-]", "_", session_id)[:24] or "session"
    name = f"report_{safe_sid}_{report_id}.{ext}"
    path = out_dir / name

    lines = [f"# {title}", "", f"> 生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
             f"> 会话 ID：{session_id}", ""]
    body = (content or "").strip()
    if body:
        lines += ["## 报告正文", "", body, ""]
    if sources:
        lines += ["## 附件数据", ""]
        for src in sources:
            sname = src.get("name") or src.get("file_name") or "附件"
            lines += [f"### {sname}", ""]
            text = (src.get("text") or "").strip()
            if text:
                lines += [text, ""]
            for t in src.get("tables") or []:
                lines += [f"#### 工作表：{t.get('sheet', 'Sheet')}", ""]
                headers = t.get("headers") or []
                if headers:
                    lines.append("| " + " | ".join(str(h) for h in headers) + " |")
                    lines.append("| " + " | ".join("---" for _ in headers) + " |")
                for row in (t.get("rows") or [])[:500]:
                    lines.append("| " + " | ".join(str(c) for c in row) + " |")
                lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")
    return _report_meta(path, fmt, report_id)


def build_docx_report(
    session_id: str,
    sources: list,
    title: str = "数据报告",
    content: str = "",
    output_dir: Optional[str] = None,
    sources_list: Optional[list] = None,
) -> dict:
    """生成真正可编辑的 Word 文档（.docx），WPS / Microsoft Word 桌面可双击直接打开编辑。

    这是"可编辑文档"的核心交付物：相比 Markdown/纯文本，.docx 是 WPS 原生可编辑格式。
    正文支持 Markdown 的标题(#)、无序/有序列表、Markdown 表格与 [标题](URL) 链接；
    附件数据以真正的 Word 表格写入；末尾附来源清单（标注权威级别）。

    Args:
        sources: 已解析的附件数据源（可含表格），写入"附件数据"章节。
        content: 报告正文（Markdown 文本），写入"报告正文"章节。
        sources_list: 检索来源清单 [{title,url,authority_label}]，写入"参考资料"章节。

    返回与 build_report 一致的统一结构（file_name / file_path / rel_path 等）。
    """
    from docx import Document
    from docx.shared import Pt, RGBColor
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.opc.constants import RELATIONSHIP_TYPE as RT

    out_dir = resolve_output_dir(output_dir)
    report_id = datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:6]
    safe_sid = re.sub(r"[^A-Za-z0-9_-]", "_", session_id)[:24] or "session"
    name = f"report_{safe_sid}_{report_id}.docx"
    path = out_dir / name

    doc = Document()

    def append_hyperlink(paragraph, text: str, url: str) -> None:
        """用底层 XML 在段落追加真正的 Word 超链接（python-docx 1.x 无 Run.hyperlink）。"""
        r_id = paragraph.part.relate_to(url, RT.HYPERLINK, is_external=True)
        hyperlink = OxmlElement("w:hyperlink")
        hyperlink.set(qn("r:id"), r_id)
        run = OxmlElement("w:r")
        rpr = OxmlElement("w:rPr")
        color = OxmlElement("w:color")
        color.set(qn("w:val"), "1677FF")
        underline = OxmlElement("w:u")
        underline.set(qn("w:val"), "single")
        rpr.append(color)
        rpr.append(underline)
        run.append(rpr)
        t = OxmlElement("w:t")
        t.text = text
        run.append(t)
        hyperlink.append(run)
        paragraph._p.append(hyperlink)

    def add_md_link(paragraph, text: str) -> None:
        """把一段文本中的 [标题](URL) 渲染为真正的 Word 超链接，其余作为普通文本。"""
        pos = 0
        for m in re.finditer(r"\[([^\]]+)\]\((https?://[^)]+)\)", text):
            if m.start() > pos:
                paragraph.add_run(text[pos:m.start()])
            append_hyperlink(paragraph, m.group(1), m.group(2))
            pos = m.end()
        if pos < len(text):
            paragraph.add_run(text[pos:])

    def add_markdown(md: str) -> None:
        """把报告正文 Markdown 逐行转成 Word 段落/表格。"""
        lines = (md or "").splitlines()
        i = 0
        while i < len(lines):
            line = lines[i].rstrip()
            stripped = line.strip()
            if not stripped:
                i += 1
                continue
            # Markdown 表格：连续行以 | 开头
            if stripped.startswith("|") and stripped.endswith("|"):
                block = []
                while i < len(lines) and lines[i].strip().startswith("|"):
                    block.append(lines[i].strip())
                    i += 1
                rows = []
                for bl in block:
                    cells = [c.strip() for c in bl.strip("|").split("|")]
                    if all(re.fullmatch(r":?-{2,}:?", c or "") for c in cells):
                        continue  # 分隔行
                    rows.append(cells)
                if rows:
                    ncol = max(len(r) for r in rows)
                    table = doc.add_table(rows=0, cols=ncol)
                    table.style = "Table Grid"
                    for ri, r in enumerate(rows):
                        cells = table.add_row().cells
                        for ci in range(ncol):
                            cells[ci].text = r[ci] if ci < len(r) else ""
                            if ri == 0:
                                for p in cells[ci].paragraphs:
                                    for run in p.runs:
                                        run.bold = True
                continue
            # 标题
            hm = re.match(r"^(#{1,6})\s+(.*)$", stripped)
            if hm:
                level = min(len(hm.group(1)), 4)
                p = doc.add_heading("", level=level)
                add_md_link(p, hm.group(2))
                i += 1
                continue
            # 有序/无序列表
            lm = re.match(r"^([-*+]|\d+[.、])\s+(.*)$", stripped)
            if lm:
                p = doc.add_paragraph(style="List Number" if re.match(r"\d", lm.group(1)) else "List Bullet")
                add_md_link(p, lm.group(2))
                i += 1
                continue
            # 引用
            if stripped.startswith(">"):
                p = doc.add_paragraph()
                run = p.add_run(stripped.lstrip("> ").strip())
                run.italic = True
                run.font.color.rgb = RGBColor(0x66, 0x66, 0x66)
                i += 1
                continue
            # 普通段落
            p = doc.add_paragraph()
            add_md_link(p, stripped)
            i += 1

    # 文档标题与元信息
    doc.add_heading(title or "数据报告", level=0)
    meta_p = doc.add_paragraph()
    meta_p.alignment = WD_ALIGN_PARAGRAPH.LEFT
    meta_run = meta_p.add_run(
        f"生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}    会话 ID：{session_id}"
    )
    meta_run.font.size = Pt(9)
    meta_run.font.color.rgb = RGBColor(0x80, 0x80, 0x80)

    body = (content or "").strip()
    if body:
        doc.add_heading("报告正文", level=1)
        add_markdown(body)

    if sources:
        doc.add_heading("附件数据", level=1)
        for src in sources:
            sname = src.get("name") or src.get("file_name") or "附件"
            doc.add_heading(sname, level=2)
            text = (src.get("text") or "").strip()
            if text:
                for ln in text.splitlines()[:400]:
                    doc.add_paragraph(ln)
            for t in src.get("tables") or []:
                doc.add_heading(f"工作表：{t.get('sheet', 'Sheet')}", level=3)
                headers = t.get("headers") or []
                rows = (t.get("rows") or [])[:500]
                if headers:
                    table = doc.add_table(rows=1, cols=len(headers))
                    table.style = "Table Grid"
                    for ci, h in enumerate(headers):
                        cell = table.rows[0].cells[ci]
                        cell.text = str(h)
                        for p in cell.paragraphs:
                            for run in p.runs:
                                run.bold = True
                    for row in rows:
                        cells = table.add_row().cells
                        for ci in range(len(headers)):
                            cells[ci].text = str(row[ci]) if ci < len(row) else ""

    if sources_list:
        doc.add_heading("参考资料", level=1)
        for idx, s in enumerate(sources_list, 1):
            label = s.get("authority_label") or "普通来源"
            p = doc.add_paragraph(style="List Number")
            p.add_run(f"【{label}】")
            title = (s.get("title") or s.get("url") or "来源").replace("]", "）")
            url = s.get("url") or ""
            # 传成 Markdown 链接，add_md_link 才会生成真正的可点击超链接
            add_md_link(p, f"[{title}]({url})" if url.startswith(("http://", "https://")) else title)

    doc.save(str(path))
    return _report_meta(path, "docx", report_id,
                        note="WPS / Microsoft Word 桌面可直接打开编辑")


# ---------- 用户指定表格的纯净导出 ----------
def extract_markdown_tables(text: str) -> list:
    """从回答正文中提取 Markdown 表格，返回 [{name, headers, rows, ...}]。

    只识别真正的 `| ... |` 表格块并跳过分隔行，天然不含分析过程、推理说明与参考资料。
    表格名取表格前最近的 Markdown 标题；无标题时用「表格N」。
    """
    if not text:
        return []
    lines = text.splitlines()
    tables = []
    last_heading = ""
    pending_note = ""
    i = 0
    while i < len(lines):
        stripped = lines[i].strip()
        hm = re.match(r"^#{1,6}\s+(.+)$", stripped)
        if hm:
            last_heading = hm.group(1).strip()
            i += 1
            continue
        if stripped.startswith("|") and stripped.endswith("|"):
            block = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                block.append(lines[i].strip())
                i += 1
            rows = []
            for bl in block:
                cells = [c.strip() for c in bl.strip("|").split("|")]
                if all(re.fullmatch(r":?-{2,}:?", c or "") for c in cells):
                    continue  # ---- 分隔行
                rows.append(cells)
            if rows:
                headers = rows[0]
                body = rows[1:]
                tables.append({
                    "name": last_heading or f"表格{len(tables) + 1}",
                    "headers": headers,
                    "rows": body,
                    "note": pending_note,
                    "row_count": len(body),
                    "col_count": len(headers),
                })
                last_heading = ""
                pending_note = ""
            continue
        # 表格前紧邻的"说明：/注："行作为该表的说明（渲染为表首说明行）
        if stripped.startswith("说明") or stripped.startswith("注："):
            pending_note = stripped
        elif stripped:
            pending_note = ""
        i += 1
    return tables


# ---------- 专业清单表格渲染样式 ----------
# 参考"政策与企业清单"类成果表的版式：深蓝表头、微软雅黑、多级分组、
# 层级着色、来源链接、置信度着色、汇总行、冻结与筛选。所有样式仅作用于
# 单元格呈现，不改变从 Markdown 提取到的任何文字内容（保证数据准确性）。
_XL_FONT = "微软雅黑"
_C_HEADER_FILL = "2F5496"      # 表头深蓝
_C_HEADER_FONT = "FFFFFF"
_C_GROUP1_FILL = "1F4E79"      # 大类分组：深蓝白字
_C_GROUP2_FILL = "DDEBF7"      # 子类分组：浅蓝深蓝字
_C_LEVEL_FILL = "FCE4D6"       # 层级列：浅橙
_C_TOTAL_FILL = "E2EFDA"       # 汇总行：浅绿
_C_NOTE_FILL = "F2F2F2"        # 说明行：浅灰
_C_LINK = "0563C1"             # 超链接蓝
_C_ACCENT = "1F3864"           # 强调文字深蓝
_C_CONF = {"高": "375623", "中": "BF8F00", "低": "9C0006"}  # 置信度着色

# 层级词（用于第一列着色与识别）
_LEVEL_WORDS = {
    "国家级", "国家", "省级", "省", "市级", "市", "县级", "县", "区",
    "中央", "部委", "设区市", "地级市", "乡镇",
}
# 表头关键词 → (基础宽度下限, 宽度上限)，用于智能列宽
_WIDTH_RULES = [
    (("摘要", "要点", "内容", "备注", "主营", "代表产品", "核心", "说明"), 20, 58),
    (("链接", "网址", "url", "来源", "出处", "原文"), 18, 46),
    (("名称", "政策", "企业", "公司", "文件"), 16, 40),
    (("机关", "归属", "集团", "机构"), 14, 30),
    (("层级", "级别", "分类", "类别", "状态", "置信度", "证据", "城市", "地区", "年份", "文号", "时间"), 8, 20),
]


def _disp_width(value) -> int:
    """按显示宽度估算字符数：中文/全角算 2，其余算 1。"""
    text = "" if value is None else str(value)
    return sum(2 if ord(ch) > 127 else 1 for ch in text)


def _norm_row(row, ncol: int) -> list:
    """把一行补齐/截断到 ncol 列，并把 None 归一为空串。"""
    cells = list(row or [])[:ncol]
    cells += [""] * (ncol - len(cells))
    return ["" if c is None else str(c).strip() for c in cells]


def _classify_row(cells: list, ncol: int) -> str:
    """判定一行在清单表格中的语义角色。

    返回：note（说明行）/ group1（大类）/ group2（子类）/ total（汇总）/ data（数据行）。
    仅当"整行只有第一格有内容"时才可能判为说明/分组/汇总，避免误伤真实数据行。
    """
    nonempty = [(i, c) for i, c in enumerate(cells) if c]
    if not nonempty:
        return "data"
    first = cells[0]
    only_first = len(nonempty) == 1 and nonempty[0][0] == 0
    if only_first:
        if first.startswith("说明") or first.startswith("注："):
            return "note"
        if re.match(r"^[【\[].+[】\]]", first):
            return "group1"
        if re.match(r"^[①②③④⑤⑥⑦⑧⑨⑩]", first):
            return "group2"
        if re.search(r"(合计|小计|总计|共计|共\s*\d+\s*(家|项|条|个)|^\d+\s*(家|项|条|个))", first):
            return "total"
    return "data"


def _is_level_value(text: str) -> bool:
    t = (text or "").strip()
    return t in _LEVEL_WORDS or any(t.endswith(w) for w in ("国家级", "省级", "市级", "县级"))


def _write_styled_excel_sheet(ws, table: dict) -> None:
    """把一张表渲染为带层级与专业排版的 worksheet。"""
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    headers = [str(h).strip() for h in (table.get("headers") or [])]
    raw_rows = table.get("rows") or []
    ncol = max([len(headers)] + [len(r) for r in raw_rows]) if (headers or raw_rows) else 1
    ncol = max(ncol, 1)
    rows = [_norm_row(r, ncol) for r in raw_rows]

    thin = Side(style="thin", color="B4C6E7")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    wrap_top = Alignment(vertical="top", wrap_text=True)
    wrap_center = Alignment(horizontal="center", vertical="center", wrap_text=True)

    # 识别列语义（按表头关键词）
    def col_kind(idx: int) -> str:
        h = headers[idx] if idx < len(headers) else ""
        hl = h.lower()
        if any(k in hl for k in ("链接", "网址", "url", "原文")):
            return "link"
        if any(k in h for k in ("置信度", "证据")):
            return "conf"
        if idx == 0 and any(k in h for k in ("层级", "级别", "分类", "类别")):
            return "level"
        return "text"

    kinds = [col_kind(i) for i in range(ncol)]
    conf_col = next((i for i, k in enumerate(kinds) if k == "conf"), None)

    # 起始行：说明行来自表格前紧邻的"说明："文字，或表格内首列说明行
    cursor = 1
    note_text = (table.get("note") or "").strip()
    if not note_text:
        note_cells = [r for r in rows if _classify_row(r, ncol) == "note"]
        note_text = note_cells[0][0] if note_cells else ""
    if note_text:
        ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=ncol)
        c = _write_cell(ws, 1, 1, note_text)
        c.font = Font(name=_XL_FONT, size=10, bold=True, color="595959")
        c.fill = PatternFill("solid", fgColor=_C_NOTE_FILL)
        c.alignment = Alignment(vertical="center", wrap_text=True)
        ws.row_dimensions[1].height = 44
        cursor = 2

    header_row = cursor
    for ci in range(1, ncol + 1):
        c = _write_cell(ws, header_row, ci, headers[ci - 1] if ci - 1 < len(headers) else "")
        c.font = Font(name=_XL_FONT, size=10, bold=True, color=_C_HEADER_FONT)
        c.fill = PatternFill("solid", fgColor=_C_HEADER_FILL)
        c.alignment = wrap_center
        c.border = border
    ws.row_dimensions[header_row].height = 30

    r = header_row + 1
    for cells in rows:
        role = _classify_row(cells, ncol)
        if role == "note":
            continue  # 说明已在顶部渲染
        if role in ("group1", "group2", "total"):
            fill = (_C_GROUP1_FILL if role == "group1"
                    else _C_GROUP2_FILL if role == "group2" else _C_TOTAL_FILL)
            font_color = _C_HEADER_FONT if role == "group1" else _C_ACCENT
            ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=ncol)
            head = _write_cell(ws, r, 1, cells[0])
            head.font = Font(name=_XL_FONT, size=11 if role == "group1" else 10,
                             bold=True, color=font_color)
            head.fill = PatternFill("solid", fgColor=fill)
            head.alignment = Alignment(horizontal="left", vertical="center")
            for ci in range(1, ncol + 1):
                ws.cell(r, ci).border = border
            ws.row_dimensions[r].height = 24
        else:
            for ci, val in enumerate(cells, 1):
                c = _write_cell(ws, r, ci, val)
                c.border = border
                kind = kinds[ci - 1]
                # 层级列：浅橙底 + 深蓝加粗居中
                if kind == "level" or _is_level_value(val):
                    c.fill = PatternFill("solid", fgColor=_C_LEVEL_FILL)
                    c.font = Font(name=_XL_FONT, size=9, bold=True, color=_C_ACCENT)
                    c.alignment = wrap_center
                elif kind == "link" and (val.startswith("http://") or val.startswith("https://")):
                    c.font = Font(name=_XL_FONT, size=9, color=_C_LINK, underline="single")
                    c.alignment = wrap_top
                    try:
                        c.hyperlink = val
                    except Exception:
                        pass
                elif kind == "conf" and val in _C_CONF:
                    c.font = Font(name=_XL_FONT, size=9, bold=True, color=_C_CONF[val])
                    c.alignment = wrap_center
                else:
                    c.font = Font(name=_XL_FONT, size=9)
                    c.alignment = wrap_top
            ws.row_dimensions[r].height = 20
        r += 1

    # 智能列宽：按表头语义 + 样本显示宽度
    for ci in range(1, ncol + 1):
        header = headers[ci - 1] if ci - 1 < len(headers) else ""
        floor, cap = 10, 40
        for keys, f, cp in _WIDTH_RULES:
            if any(k.lower() in header.lower() for k in keys):
                floor, cap = f, cp
                break
        sample = [header] + [cells[ci - 1] for cells in rows if ci - 1 < len(cells)][:40]
        maxw = max((_disp_width(s) for s in sample), default=floor)
        width = min(max(maxw + 3, floor), cap)
        ws.column_dimensions[get_column_letter(ci)].width = width

    last_row = max(header_row, r - 1)
    if ncol > 1 and last_row >= header_row:
        ws.auto_filter.ref = f"A{header_row}:{get_column_letter(ncol)}{last_row}"
    # 冻结表头（有说明行时冻结到表头下，否则冻结首行）
    ws.freeze_panes = f"A{header_row + 1}"
    # 打印设置：横向、适应页宽、重复标题行
    ws.sheet_view.showGridLines = False
    ws.print_title_rows = f"1:{header_row}"
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToWidth = 1
    ws.sheet_properties.pageSetUpPr.fitToPage = True


def build_tables_file(
    session_id: str,
    content: str,
    title: str = "数据表格",
    mode: str = "excel",
    output_dir: Optional[str] = None,
) -> dict:
    """从回答正文中提取用户指定的表格，生成"只含表格内容"的文件。

    输出形式由用户消息决定：excel(xlsx) / docx(可编辑 Word) / markdown(md)。
    文件内容严格只包含表格本身（表头 + 数据行），不写入分析过程、推理说明、
    参考资料或其他无关内容。表格数量与内容完全跟随回答中出现的表格。
    """
    tables = extract_markdown_tables(content)
    if not tables:
        raise ValueError("回答中未找到可导出的表格（请用 Markdown 表格形式输出）")

    fmt = (mode or "excel").lower()
    if fmt not in ("excel", "docx", "markdown"):
        raise ValueError("不支持的输出格式：仅 excel / docx / markdown")

    out_dir = resolve_output_dir(output_dir)
    report_id = datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:6]
    safe_sid = re.sub(r"[^A-Za-z0-9_-]", "_", session_id)[:24] or "session"
    ext = {"excel": "xlsx", "docx": "docx", "markdown": "md"}[fmt]
    name = f"tables_{safe_sid}_{report_id}.{ext}"
    path = out_dir / name

    if fmt == "excel":
        from openpyxl import Workbook

        wb = Workbook()
        wb.remove(wb.active)
        used = set()
        for t in tables:
            ws = wb.create_sheet(_safe_sheet_title(t["name"], used))
            _write_styled_excel_sheet(ws, t)
        wb.save(path)
    elif fmt == "docx":
        from docx import Document
        from docx.enum.text import WD_ALIGN_PARAGRAPH

        doc = Document()
        for t in tables:
            doc.add_heading(t["name"], level=1)
            headers = t.get("headers") or []
            rows = t.get("rows") or []
            ncol = max([len(headers)] + [len(r) for r in rows]) if (headers or rows) else 1
            table = doc.add_table(rows=1, cols=ncol)
            table.style = "Table Grid"
            for ci in range(ncol):
                cell = table.rows[0].cells[ci]
                cell.text = str(headers[ci]) if ci < len(headers) else ""
                for p in cell.paragraphs:
                    for run in p.runs:
                        run.bold = True
            for row in rows:
                cells = table.add_row().cells
                for ci in range(ncol):
                    cells[ci].text = str(row[ci]) if ci < len(row) else ""
        doc.save(str(path))
    else:  # markdown
        lines = []
        for t in tables:
            lines += [f"## {t['name']}", ""]
            headers = t.get("headers") or []
            if headers:
                lines.append("| " + " | ".join(str(h) for h in headers) + " |")
                lines.append("| " + " | ".join("---" for _ in headers) + " |")
            for row in (t.get("rows") or []):
                lines.append("| " + " | ".join(str(c) for c in row) + " |")
            lines.append("")
        path.write_text("\n".join(lines), encoding="utf-8")

    return _report_meta(
        path, fmt, report_id,
        sheets=[t["name"] for t in tables] if fmt == "excel" else None,
        total_tables=len(tables),
        note="仅包含用户指定表格内容，不含分析/推理/参考资料",
    )


_REPORT_SUFFIXES = {".xlsx", ".docx", ".md", ".txt"}


def _iter_report_files() -> list:
    """列出报告目录内可管理的报告文件（仅允许的扩展名，且为真实文件）。"""
    _ensure_dirs()
    return [p for p in REPORT_DIR.iterdir()
            if p.is_file() and p.suffix.lower() in _REPORT_SUFFIXES]


_REPORT_SESSION_RE = re.compile(
    r"^(?:report|tables)_(?P<sid>.+?)_\d{8}_\d{6}_[0-9a-f]{6}\."
)


def _report_session_of(name: str) -> str:
    m = _REPORT_SESSION_RE.match(name or "")
    return m.group("sid") if m else ""


def _report_belongs(name: str, session_id: str) -> bool:
    return bool(session_id) and _report_session_of(name) == _safe_sid(session_id)[:24]


def cleanup_reports(keep: Optional[int] = None, session_id: Optional[str] = None) -> dict:
    """按修改时间保留最近 keep 个报告，删除更旧的报告。

    session_id 给定时只清理该会话的报告（避免一个用户生成报告删掉别人的）。
    """
    limit = _report_keep_max() if keep is None else max(0, int(keep))
    if limit <= 0:
        return {"kept": 0, "removed": []}
    files = _iter_report_files()
    if session_id:
        files = [p for p in files if _report_belongs(p.name, session_id)]
    files = sorted(files, key=lambda x: x.stat().st_mtime, reverse=True)
    removed = []
    for p in files[limit:]:
        try:
            p.unlink()
            removed.append(p.name)
        except OSError:
            continue
    return {"kept": min(limit, len(files)), "removed": removed}


def delete_report(name: str, session_id: Optional[str] = None) -> bool:
    """删除单个报告文件。name 只能是报告目录内的文件名（禁止路径穿越），返回是否删除成功。"""
    if not name or Path(name).name != name:
        return False
    if session_id is not None and not _report_belongs(name, session_id):
        return False
    target = REPORT_DIR / name
    if target.suffix.lower() not in _REPORT_SUFFIXES:
        return False
    try:
        resolved = target.resolve()
        resolved.relative_to(REPORT_DIR.resolve())  # 越界校验
    except (ValueError, OSError):
        return False
    if not resolved.is_file():
        return False
    try:
        resolved.unlink()
        return True
    except OSError:
        return False


def delete_session_reports(session_id: str) -> int:
    """删除某会话在默认报告目录内的报告，返回删除数量。"""
    if not session_id:
        return 0
    removed = 0
    for p in _iter_report_files():
        if _report_belongs(p.name, session_id):
            try:
                p.unlink()
                removed += 1
            except OSError:
                continue
    return removed


def list_reports(session_id: Optional[str] = None) -> list:
    _ensure_dirs()
    items = []
    files = _iter_report_files()
    if session_id:
        files = [p for p in files if _report_belongs(p.name, session_id)]
    for p in sorted(files, key=lambda x: x.stat().st_mtime, reverse=True):
        items.append({
            "name": p.name,
            "size": p.stat().st_size,
            "path": str(p.resolve()),
            "created_at": datetime.fromtimestamp(p.stat().st_mtime).isoformat(timespec="seconds"),
        })
    return items


def list_uploads(session_id: str) -> list:
    sid = _safe_sid(session_id)
    d = UPLOAD_DIR / sid
    if not d.exists():
        return []
    items = []
    for p in sorted(d.glob("*")):
        if p.is_file():
            items.append({
                "file_id": p.name,
                "name": p.name.split("_", 1)[-1],
                "size": p.stat().st_size,
            })
    return items


def cleanup_uploads(keep_days: int = None) -> dict:
    """删除超过保留期的上传目录，避免磁盘无限增长。"""
    days = UPLOAD_KEEP_DAYS if keep_days is None else max(0, int(keep_days))
    if days <= 0 or not UPLOAD_DIR.exists():
        return {"removed": 0}
    cutoff = time.time() - days * 86400
    removed = 0
    for d in UPLOAD_DIR.iterdir():
        if not d.is_dir():
            continue
        try:
            newest = max((p.stat().st_mtime for p in d.rglob("*") if p.is_file()), default=d.stat().st_mtime)
            if newest < cutoff:
                shutil.rmtree(d, ignore_errors=True)
                try:
                    _dataset_path(d.name).unlink()
                except OSError:
                    pass
                removed += 1
        except OSError:
            continue
    return {"removed": removed}


def resolve_safe_path(rel_path: str, session_id: Optional[str] = None) -> Optional[Path]:
    """把相对路径解析为 BASE_DIR 内的绝对路径；越界返回 None。

    session_id 给定时还要求路径属于该会话（上传目录或报告文件名），防止跨用户下载。
    """
    try:
        target = (BASE_DIR / rel_path).resolve()
        base = BASE_DIR.resolve()
        if base in target.parents or target == base:
            if not target.is_file():
                return None
            if session_id:
                sid = _safe_sid(session_id)
                rel = target.relative_to(base).as_posix()
                if rel.startswith("uploads/"):
                    if not rel.startswith(f"uploads/{sid}/"):
                        return None
                elif rel.startswith("reports/"):
                    if not _report_belongs(target.name, session_id):
                        return None
                elif rel.startswith("datasets/") or rel == "signals.json":
                    # 内部数据文件不允许通过下载接口读取
                    return None
            return target
    except Exception:
        return None
    return None


# ---------- 会话数据集（解析结果缓存） ----------
def _dataset_path(session_id: str) -> Path:
    return DATASET_DIR / f"{_safe_sid(session_id)}.json"


def _persist_dataset(session_id: str) -> None:
    """把会话数据集落盘，使服务重启后仍能读取已上传文件内容。"""
    with _dataset_lock:
        data = dict(_dataset_store.get(session_id, {}))
    path = _dataset_path(session_id)
    if not data:
        try:
            path.unlink()
        except OSError:
            pass
        return
    try:
        payload = json.dumps(data, ensure_ascii=False)
        limit = DATASET_PERSIST_MAX_MB * 1024 * 1024
        if len(payload.encode("utf-8")) > limit:
            # 超限时只保留文字预览与表格结构提示，避免无声无息占满磁盘
            slim = {}
            for fid, src in data.items():
                item = dict(src)
                item["tables"] = [
                    {**t, "rows": (t.get("rows") or [])[:200]}
                    for t in (t.get("tables") or [])
                ]
                item["text"] = (item.get("text") or "")[:8000]
                item["note"] = (item.get("note") or "") + "（持久化时已压缩）"
                slim[fid] = item
            payload = json.dumps(slim, ensure_ascii=False)
        _atomic_write_text(path, payload)
    except Exception:
        # 持久化失败不应影响当前请求
        pass


def _load_dataset(session_id: str) -> None:
    if session_id in _dataset_store:
        return
    path = _dataset_path(session_id)
    if not path.exists():
        return
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            with _dataset_lock:
                _dataset_store.setdefault(session_id, {}).update(data)
    except Exception:
        pass


def put_dataset(session_id: str, file_id: str, source: dict) -> None:
    """把某文件的解析结果登记到会话数据集，供报告生成/对话复用。"""
    with _dataset_lock:
        _dataset_store.setdefault(session_id, {})[file_id] = source
    _persist_dataset(session_id)


def get_dataset(session_id: str, file_ids: Optional[list] = None) -> list:
    """取会话数据集；传入 file_ids 则只返回指定文件（保持给定顺序）。

    file_ids=[] 表示“本次没有引用任何文件”，返回空列表；None 表示取全部。
    """
    _load_dataset(session_id)
    with _dataset_lock:
        store = _dataset_store.get(session_id, {})
        if file_ids is None:
            return list(store.values())
        return [store[fid] for fid in file_ids if fid in store]


def drop_dataset(session_id: str, file_id: Optional[str] = None,
                 delete_files: bool = False) -> None:
    """删除会话数据集；delete_files=True 时同时删除该会话上传的原文件。"""
    with _dataset_lock:
        if file_id is None:
            _dataset_store.pop(session_id, None)
        elif session_id in _dataset_store:
            _dataset_store[session_id].pop(file_id, None)
    _persist_dataset(session_id)
    if delete_files and file_id is None:
        try:
            shutil.rmtree(UPLOAD_DIR / _safe_sid(session_id), ignore_errors=True)
        except OSError:
            pass


def format_dataset_for_chat(session_id: str, file_ids: Optional[list] = None,
                            max_chars: int = 24000) -> str:
    """把会话已解析的附件数据集格式化为可注入对话的纯文本。

    file_ids=None 取全部（兼容旧客户端）；file_ids=[] 不注入任何文件。
    """
    sources = get_dataset(session_id, file_ids)
    if not sources:
        return ""
    blocks = []
    for src in sources:
        name = src.get("name") or src.get("file_name") or "附件"
        kind = src.get("kind", "")
        text = (src.get("text") or "").strip()
        tables = src.get("tables") or []
        parts = [f"【附件：{name}｜类型：{kind}】"]
        note = (src.get("note") or "").strip()
        if note:
            parts.append(f"（解析说明：{note}）")
        if tables:
            parts.append(f"包含 {len(tables)} 张数据表：")
            for t in tables:
                parts.append(f"- 工作表「{t.get('sheet', 'Sheet')}」（{t.get('row_count', len(t.get('rows', [])))} 行）")
            if not text:
                # 兜底：无 text 视图时现拼表格前若干行
                for t in tables:
                    head = "\t".join(str(h) for h in (t.get("headers") or []))
                    parts.append(f"[{t.get('sheet', 'Sheet')}] {head}")
                    for row in (t.get("rows") or [])[:100]:
                        parts.append("\t".join(str(c) for c in row))
        if text:
            parts.append(text)
        blocks.append("\n".join(parts))
    combined = "\n\n".join(blocks)
    if len(combined) > max_chars:
        combined = combined[:max_chars] + "\n…（附件内容过长，已截断）"
    return combined


# ---------- 信号总线 ----------
def _read_signals() -> list:
    if not SIGNAL_FILE.exists():
        return []
    try:
        return json.loads(SIGNAL_FILE.read_text(encoding="utf-8"))
    except Exception:
        return []


def _write_signals(signals: list) -> None:
    _ensure_dirs()
    SIGNAL_FILE.write_text(json.dumps(signals, ensure_ascii=False, indent=2), encoding="utf-8")


def emit_signal(session_id: str, signal: str, payload: Optional[dict] = None) -> dict:
    """接收外部信号并落盘。signal 常见值：generate_report / refresh / stop 等。"""
    with _signal_lock:
        signals = _read_signals()
        item = {
            "id": uuid.uuid4().hex[:12],
            "session_id": session_id,
            "signal": signal,
            "payload": payload or {},
            "status": "received",
            "created_at": datetime.now().isoformat(timespec="seconds"),
        }
        signals.append(item)
        # 仅保留最近 200 条，避免无限增长
        _write_signals(signals[-200:])
        return item


def update_signal(signal_id: str, fields: dict) -> Optional[dict]:
    """更新某条信号（如写入 processing 处理结果），供前端轮询接收。"""
    with _signal_lock:
        signals = _read_signals()
        for s in signals:
            if s.get("id") == signal_id:
                s.update(fields)
                _write_signals(signals)
                return s
    return None


def list_signals(session_id: Optional[str] = None) -> list:
    with _signal_lock:
        signals = _read_signals()
    if session_id:
        signals = [s for s in signals if s.get("session_id") == session_id]
    return signals


def clear_signals(session_id: Optional[str] = None) -> int:
    with _signal_lock:
        signals = _read_signals()
        if session_id:
            kept = [s for s in signals if s.get("session_id") != session_id]
            removed = len(signals) - len(kept)
        else:
            kept, removed = [], len(signals)
        _write_signals(kept)
        return removed

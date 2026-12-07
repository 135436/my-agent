"""
【所属模块】路由层 · 文件与报告（Router / Files）
【文件作用】文件导入、数据读取、Excel 报告生成与保存、外部信号接收的 HTTP 接口。
【核心功能】
  - POST /api/files/upload      上传文件（单次最多 3 个）→ 落盘 + 解析（表格/Word/文字）→ 返回内容预览
  - GET  /api/files/dataset/{sid} 查看某会话已解析的数据集
  - DELETE /api/files/dataset/{sid} 清空某会话数据集
  - POST /api/files/report      根据会话数据集/正文生成 Excel/Markdown/Text/Word(docx) → 保存到指定路径 → 返回文件名与完整路径
  - POST /api/files/export-tables 从回答正文提取 Markdown 表格 → 生成只含表格的 Excel/Word/Markdown 文件 → 保存并返回路径
  - GET  /api/files/reports     已生成报告清单
  - DELETE /api/files/report/{name} 删除单个报告（仅限报告目录内文件）
  - GET  /api/files/download    安全下载报告（path 必须为 data/files 内相对路径）
  - POST /api/signals           接收外部信号；signal=generate_report 时自动触发生成（后续处理）
  - GET  /api/signals           读取信号队列（前端轮询接收外部信号）
  - DELETE /api/signals         清空信号队列
【依赖关系】services.file_service、models（ReportRequest / SignalRequest）
"""
from typing import Optional

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from starlette.concurrency import run_in_threadpool

from .. import auth
from ..models import ReportRequest, SignalRequest, TableExportRequest
from ..services import file_service as fs

router = APIRouter(prefix="/api", tags=["files"])

# 单次上传数量上限（与前端 FILE_MAX_COUNT / FileReceiver.maxCount 保持一致）
MAX_FILES_PER_UPLOAD = 3
# 单次上传总大小上限（服务端硬限制，防止客户端伪造 max_size_mb 绕过）
MAX_TOTAL_BYTES = fs.DEFAULT_MAX_TOTAL_MB * 1024 * 1024
MAX_JSON_CONTENT_CHARS = 2_000_000
_CHUNK = 1024 * 1024


async def _read_limited(uf: UploadFile, limit_bytes: int) -> bytes:
    """分块读取上传内容，超过上限立即中止，避免整文件读入内存造成内存 DoS。"""
    chunks, size = [], 0
    while True:
        chunk = await uf.read(_CHUNK)
        if not chunk:
            break
        size += len(chunk)
        if size > limit_bytes:
            raise ValueError("exceeds limit")
        chunks.append(chunk)
    return b"".join(chunks)


@router.post("/files/upload")
async def upload_files(
    request: Request,
    files: list[UploadFile] = File(..., description="一个或多个待导入文件"),
    session_id: str = Form(..., description="会话 ID，用于隔离数据集"),
    max_size_mb: int = Form(fs.DEFAULT_MAX_SIZE_MB, description="单文件大小上限(MB)"),
):
    """接收文件 → 落盘 → 解析出表格/Word 正文与文字内容 → 登记到会话数据集 → 返回预览。

    单次最多接收 MAX_FILES_PER_UPLOAD 个文件；超出直接返回 400，不落盘、不解析。
    单文件上限不会超过服务端默认值（客户端传入的 max_size_mb 不能放大限制）。
    """
    if len(files) > MAX_FILES_PER_UPLOAD:
        raise HTTPException(
            400,
            f"单次最多只能上传 {MAX_FILES_PER_UPLOAD} 个文件，当前收到 {len(files)} 个，"
            "请减少数量或分批导入。",
        )
    # 请求体预检：超大的 multipart 请求在解析前就拒绝，避免先落盘再报错
    content_length = (request.headers.get("content-length") or "").strip()
    if content_length.isdigit() and int(content_length) > MAX_TOTAL_BYTES + _CHUNK:
        raise HTTPException(413, f"本次上传总大小超过上限 {fs.DEFAULT_MAX_TOTAL_MB} MB")
    # 客户端只能调小、不能调大单文件上限
    max_size_mb = min(max(1, int(max_size_mb)), fs.DEFAULT_MAX_SIZE_MB)
    per_file_bytes = max_size_mb * 1024 * 1024
    results = []
    total = 0
    for uf in files:
        name = uf.filename or "file"
        remaining = MAX_TOTAL_BYTES - total
        if remaining <= 0:
            raise HTTPException(413, f"本次上传总大小超过上限 {fs.DEFAULT_MAX_TOTAL_MB} MB")
        try:
            data = await _read_limited(uf, min(per_file_bytes, remaining))
        except ValueError:
            if remaining < per_file_bytes:
                raise HTTPException(413, f"本次上传总大小超过上限 {fs.DEFAULT_MAX_TOTAL_MB} MB")
            results.append({
                "name": name,
                "ok": False,
                "error": f"文件超过单文件上限 {max_size_mb} MB",
            })
            continue
        total += len(data)
        err = fs.validate_upload(data, name, max_size_mb)
        if err:
            results.append({"name": name, "ok": False, "error": err})
            continue
        budget_err = fs.check_upload_budget(session_id, len(data))
        if budget_err:
            results.append({"name": name, "ok": False, "error": budget_err})
            continue
        # 落盘与解析都是同步/CPU 操作，放到线程池，避免大 Excel/Word 阻塞事件循环
        meta = await run_in_threadpool(fs.save_upload, session_id, name, data)
        parsed = await run_in_threadpool(fs.parse_file, data, name)
        source = {
            "file_id": meta["file_id"],
            "name": meta["name"],
            "ext": meta["ext"],
            "size": meta["size"],
            "path": meta["path"],
            "kind": parsed["kind"],
            "text": parsed.get("text", ""),
            "tables": parsed.get("tables", []),
            "parse_error": parsed.get("parse_error"),
            "note": parsed.get("note"),
        }
        await run_in_threadpool(fs.put_dataset, session_id, meta["file_id"], source)
        parsed_ok = bool(source.get("text") or source.get("tables"))
        results.append({
            "ok": True,
            # parsed=False 表示文件已保存、但没提取到内容（扫描 PDF/空文件等），前端应提示而不是显示“已读取”
            "parsed": parsed_ok,
            **meta,
            "kind": source["kind"],
            "table_count": len(source["tables"]),
            "row_count": sum(t.get("row_count", 0) for t in source["tables"]),
            "text_preview": source["text"][:500],
            "parse_error": source["parse_error"],
            "note": source["note"],
        })
    return {
        "session_id": session_id,
        "files": results,
        "total_bytes": total,
        "dataset_count": len(fs.get_dataset(session_id)),
    }


@router.get("/files/dataset/{session_id}")
def get_dataset(session_id: str):
    """查看会话已解析数据集（表格结构 + 文字内容）。"""
    data = fs.get_dataset(session_id)
    return {
        "session_id": session_id,
        "count": len(data),
        "items": [
            {
                "file_id": s.get("file_id"),
                "name": s.get("name"),
                "kind": s.get("kind"),
                "tables": s.get("tables", []),
                "text": s.get("text", ""),
                "note": s.get("note", ""),
            }
            for s in data
        ],
    }


@router.delete("/files/dataset/{session_id}")
def clear_dataset(session_id: str):
    fs.drop_dataset(session_id, delete_files=True)
    return {"ok": True, "session_id": session_id}


@router.post("/files/report")
def generate_report(req: ReportRequest):
    """通用文件生成：根据数据集/正文生成 Excel 表格或 Markdown/文本文档，保存到本地并返回路径。

    req.mode: excel（表格）/ markdown（完整报告文档）/ text（纯文本）。
    不绑定任何特定行业或主题，完全由用户需求的标题与正文决定内容。
    """
    if len(req.content or "") > MAX_JSON_CONTENT_CHARS:
        raise HTTPException(413, "报告正文过长（上限约 200 万字符）")
    sources = req.sources
    if not sources:
        sources = fs.get_dataset(req.session_id, req.file_ids)

    fmt = (req.mode or "excel").lower()
    if fmt not in ("excel", "markdown", "text", "docx"):
        raise HTTPException(400, "不支持的报告格式：仅 excel / docx / markdown / text")

    # 纯文档且已提供正文时，即使无附件数据也可生成（报告模式生成完整报告）
    if not sources and fmt == "excel":
        raise HTTPException(400, "没有可生成表格的数据：请先导入文件，或传入 sources")
    if not sources and not (req.content or "").strip():
        raise HTTPException(400, "没有可生成的内容：请提供报告正文或导入文件")

    try:
        if fmt == "excel":
            report = fs.build_report(req.session_id, sources or [], req.title, req.output_dir)
        elif fmt == "docx":
            report = fs.build_docx_report(
                req.session_id, sources or [], req.title, req.content or "",
                req.output_dir, req.sources_list,
            )
        else:
            report = fs.build_document_report(
                req.session_id, sources or [], req.title, req.content or "",
                fmt, req.output_dir,
            )
    except ValueError as e:
        raise HTTPException(400, f"保存路径无效：{e}")
    except Exception as e:  # noqa: BLE001
        raise HTTPException(500, f"报告生成失败：{e}")

    # 保存目录在 data/files 内时给出下载链接；保存到外部路径时 download_url 为空并明确提示
    download_url = (
        f"/api/files/download?path={report['rel_path']}" if report.get("rel_path") else ""
    )
    return {
        "status": "success",
        "message": "报告已生成并保存到本地",
        "file_name": report["file_name"],   # 明确返回文件名
        "file_path": report["file_path"],   # 明确返回完整保存路径
        "report": report,
        "download_url": download_url,
    }


@router.post("/files/export-tables")
def export_tables(req: TableExportRequest):
    """用户指定表格导出：从回答正文提取 Markdown 表格，生成只含表格内容的文件。

    输出形式（mode）由用户在消息中说明：excel(xlsx) / docx(可编辑 Word) / markdown。
    文件只包含表格及其内容，不含分析过程、推理说明、参考资料等无关内容。
    """
    if len(req.content or "") > MAX_JSON_CONTENT_CHARS:
        raise HTTPException(413, "待导出内容过长（上限约 200 万字符）")
    fmt = (req.mode or "excel").lower()
    if fmt not in ("excel", "docx", "markdown"):
        raise HTTPException(400, "不支持的输出格式：仅 excel / docx / markdown")
    try:
        report = fs.build_tables_file(
            req.session_id, req.content, req.title, fmt, req.output_dir
        )
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(500, f"表格导出失败：{e}")

    download_url = (
        f"/api/files/download?path={report['rel_path']}" if report.get("rel_path") else ""
    )
    return {
        "status": "success",
        "message": "表格文件已生成并保存到本地",
        "file_name": report["file_name"],
        "file_path": report["file_path"],
        "report": report,
        "download_url": download_url,
    }


@router.get("/files/reports")
def list_reports(request: Request, session_id: Optional[str] = None):
    """报告清单：普通用户只能看自己 session 的报告；管理员可看全部。"""
    if not session_id and not auth.is_admin(request):
        raise HTTPException(403, "查看全部报告需要管理员令牌；请传入 session_id")
    return {"items": fs.list_reports(session_id)}


@router.delete("/files/report/{name}")
def delete_report(name: str, request: Request, session_id: Optional[str] = None):
    """删除单个报告；name 必须是报告目录内的文件名，禁止路径穿越。"""
    if not session_id and not auth.is_admin(request):
        raise HTTPException(403, "删除报告需要 session_id 或管理员令牌")
    if not fs.delete_report(name, session_id):
        raise HTTPException(404, "报告不存在或无权删除")
    return {"ok": True, "name": name}


@router.get("/files/download")
def download_file(path: str, request: Request, session_id: Optional[str] = None):
    """安全下载：仅允许 data/files 目录内、且属于当前会话（或管理员）的文件。"""
    if not session_id and not auth.is_admin(request):
        raise HTTPException(403, "下载文件需要 session_id 或管理员令牌")
    target = fs.resolve_safe_path(path, session_id)
    if not target:
        raise HTTPException(400, "非法、不存在或无权访问的文件路径")
    suffix = target.suffix.lower()
    media_type = {
        ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ".md": "text/markdown; charset=utf-8",
        ".txt": "text/plain; charset=utf-8",
    }.get(suffix, "application/octet-stream")
    return FileResponse(str(target), filename=target.name, media_type=media_type)


# ---------- 外部信号 ----------
@router.post("/signals")
def emit_signal(req: SignalRequest, request: Request):
    """接收外部信号。signal='generate_report' 时自动触发报告生成（后续处理）。"""
    if not auth.is_admin(request):
        raise HTTPException(403, "发送外部信号需要管理员令牌")
    item = fs.emit_signal(req.session_id, req.signal, req.payload)
    result = {"status": "received", "signal": item}

    payload = req.payload or {}
    if req.signal == "generate_report":
        # 外部信号触发后续处理：从会话数据集生成报告
        sources = fs.get_dataset(req.session_id)
        if not sources:
            result["processing"] = {
                "status": "skipped",
                "reason": "会话无已解析数据，请先导入文件",
            }
        else:
            try:
                report = fs.build_report(
                    req.session_id,
                    sources,
                    payload.get("title", "信号触发报告"),
                    payload.get("output_dir"),
                )
                processing = {
                    "status": "success",
                    "message": "外部信号已触发报告生成并保存",
                    "report": report,
                    "download_url": f"/api/files/download?path={report['rel_path']}",
                }
            except Exception as e:  # noqa: BLE001
                processing = {"status": "error", "reason": str(e)}
            result["processing"] = processing
            # 回写处理结果到信号记录，前端轮询 /api/signals 即可收到后续处理结果
            fs.update_signal(item["id"], {
                "status": processing["status"],
                "processing": processing,
            })
    return result


@router.get("/signals")
def list_signals(session_id: Optional[str] = None):
    items = fs.list_signals(session_id)
    return {"items": items, "count": len(items)}


@router.delete("/signals")
def clear_signals(request: Request, session_id: Optional[str] = None):
    if not auth.is_admin(request):
        raise HTTPException(403, "清空外部信号需要管理员令牌")
    removed = fs.clear_signals(session_id)
    return {"ok": True, "removed": removed}

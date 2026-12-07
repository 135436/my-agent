"""
【所属模块】路由层 · 对话（Router / Chat）
【文件作用】对话接口：SSE 流式多轮对话 + 会话历史存取。
【核心功能】
  - POST /api/chat：接收对话请求，校验模型存在/启用/已配置 Key，将用户消息追加到会话，调用 agent.run_agent 产出 SSE 流；结束后持久化会话历史。
  - GET  /api/sessions/{sid}：读取会话历史。
  - DELETE /api/sessions/{sid}：清空会话。
【依赖关系】
  - 依赖：models.ChatRequest、config.get_model、session.*、agent.run_agent / sse
  - 被依赖：main.py 注册本路由
"""
import asyncio
import os
import threading
from datetime import date

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

from .. import auth
from ..models import ChatRequest
from ..config import get_model
from ..session import get_or_create, save, get as session_get, delete as session_delete
from ..agent import run_agent, sse
from ..services import file_service as fs
from ..services import company_kb_service as ks
from ..services import policy_kb_service as pks
from ..services import policy_match_service as pms

router = APIRouter(prefix="/api", tags=["chat"])

# 企业问答强制规则：命中任一知识库时，注入本地权威资料并要求模型结合两张表作答。
# 只基于可验证信息，直接/间接关联严格区分，不得编造。
COMPANY_QA_RULE = (
    "【企业问答强制规则（最高优先级）】\n"
    "当用户询问任何企业时，必须同时结合下方的『企业名录表』与『政策清单表』两张本地权威资料作答：\n"
    "1. 如实说明该企业与相关政策的真实关系：政策正文/落点『明确点名』该企业的，列为直接关联并给出依据；"
    "仅『细分方向/区域』吻合的，必须标注为间接关联（背景参考），严禁表述成政策点名或直接扶持该企业。\n"
    "2. 只基于资料中可验证的信息作答，不得编造政策名称、文号、认定、归属或因果关系；"
    "资料标注『未获取』『需确认』的照实说明，标注『已失效/已到期』的政策不作为现行有效政策引用。\n"
    "3. 若两张表都没有该企业的记录，如实说明依据不足（表内未收录），不要猜测它属于某个政策或产业方向。\n"
)


def _allow_server_key() -> bool:
    """是否允许回落到服务端配置的密钥。

    默认策略：未设置 ACCESS_CODE（本地开发）时允许；一旦配置了口令（公网部署），
    默认禁止，避免访客不填 Key 时悄悄消耗平台方额度。可用 ALLOW_SERVER_KEY 显式覆盖。
    """
    v = (os.environ.get("ALLOW_SERVER_KEY") or "").strip().lower()
    if v in ("1", "true", "yes", "on"):
        return True
    if v in ("0", "false", "no", "off"):
        return False
    return not bool((os.environ.get("ACCESS_CODE") or "").strip())


# 服务端博查 Key 的每日每 IP 配额（0=不限）。用于“平台方承担搜索费用”时的成本控制。
_search_quota_lock = threading.Lock()
_search_quota: dict[str, tuple[str, int]] = {}


def _effective_search_key(request: Request, req: ChatRequest) -> str:
    """决定本次请求使用哪个搜索 Key。

    1) 访客自填的博查 Key 优先（平台零搜索成本）；
    2) 否则仅在 ALLOW_SERVER_SEARCH_KEY=true 时使用服务端 Key，并受每日配额限制；
    3) 不满足则返回空串，搜索自动降级到免费引擎。
    """
    user_key = (req.search_api_key or "").strip()
    if user_key:
        return user_key
    allow = (os.environ.get("ALLOW_SERVER_SEARCH_KEY", "true").strip().lower()
             in ("1", "true", "yes", "on"))
    server_key = (os.environ.get("BOCHA_API_KEY") or "").strip()
    if not allow or not server_key:
        return ""
    try:
        limit = max(0, int(os.environ.get("SERVER_SEARCH_DAILY_QUOTA", "300")))
    except (TypeError, ValueError):
        limit = 300
    if limit <= 0:
        return server_key
    ip = auth._client_ip(request)
    today = date.today().isoformat()
    with _search_quota_lock:
        if len(_search_quota) > 10000:
            for k, (d, _) in list(_search_quota.items()):
                if d != today:
                    _search_quota.pop(k, None)
        day, count = _search_quota.get(ip, (today, 0))
        if day != today:
            day, count = today, 0
        if count >= limit:
            return ""
        _search_quota[ip] = (day, count + 1)
    return server_key


@router.post("/chat")
async def chat(req: ChatRequest, request: Request):
    cfg = get_model(req.model_id)
    if not cfg:
        raise HTTPException(404, "模型不存在")
    if not cfg.enabled:
        raise HTTPException(400, "该模型已禁用")

    # 密钥解析：访客自填优先；公网部署下不回落服务端密钥。
    key = (req.api_key or "").strip()
    if not key and _allow_server_key():
        key = (cfg.api_key or "").strip()
    if not key:
        raise HTTPException(
            400,
            "该模型尚未填写 API Key：请在「模型设置 → 我的 API Key」中填写你自己的密钥（仅保存在本机浏览器）",
        )
    # 仅本次请求生效的临时副本：不写回配置、不持久化
    if key != cfg.api_key:
        cfg = cfg.model_copy(update={"api_key": key})

    # 搜索 Key：访客自填优先；否则按服务端策略 + 每日配额决定是否使用平台 Key
    effective_search_key = _effective_search_key(request, req)

    # 附件随对话提交：只注入「本次消息实际引用」的文件，避免旧附件污染后续对话。
    # - file_ids 明确给出：只取这些文件；
    # - 旧版前端只给 attachments 元信息且没有 file_id：兼容为取全集；
    # - 没带附件：不注入任何文件。
    if req.file_ids is not None:
        dataset_ids = req.file_ids
    elif req.attachments:
        dataset_ids = [str(a.get("file_id")) for a in req.attachments if a.get("file_id")] or None
    else:
        dataset_ids = []
    attachment_text = await asyncio.to_thread(
        fs.format_dataset_for_chat, req.session_id, dataset_ids
    )

    # 本地知识库注入（企业名录表 + 政策清单表）：
    # 用户询问任何企业时，强制把两张表的可核实资料与问答规则注入，模型据此作答、不臆造。
    # 企业名录表：精确/别名命中注入；政策清单表：企业名包含匹配即注入（含直接/间接关联）。
    kb_block = ""
    policy_block = ""
    company_name = None
    raw_q = req.message.strip()
    # 从自然语言问句提取企业全称（如"晶能光电和哪些政策有关"→"晶能光电（江西）有限公司"），
    # 让两表都能命中被嵌在句子里的企业名。提取失败则用原句。
    try:
        extracted = pks.extract_company_name(raw_q, limit=1)
    except Exception:
        extracted = []
    # 名录表：原句优先（全称可能含"集团"等政策库没有的字样），再试提取名
    name_probes = [raw_q] + [e for e in extracted if e != raw_q]
    for probe in name_probes:
        try:
            kb_result = ks.lookup_company(probe, limit=1)
            if kb_result.get("status") in ("exact", "alias"):
                kb_block = ks.format_for_model(kb_result)
                if kb_result.get("matches"):
                    company_name = kb_result["matches"][0].get("名称")
                break
        except Exception:
            kb_block = ""  # 知识库不可用时静默降级，不影响正常对话
    # 政策表：只用「从问句中明确提取到的企业名」，且要求精确/包含级匹配。
    # 这样「江西光电产业有哪些政策」这类泛问题不会因为某个企业核心名刚好是子串
    # 而被误注入成该企业的政策关系。
    pk_probes = extracted
    for probe in pk_probes:
        try:
            pk_result = pks.lookup_company_policies(probe, limit=1)
            if pk_result.get("status") == "exact" and pk_result.get("matches"):
                policy_block = pks.format_company_for_model(pk_result)
                if not company_name and pk_result.get("matches"):
                    company_name = pk_result["matches"][0].get("企业名称")
                break
        except Exception:
            policy_block = ""  # 政策库不可用时静默降级

    # 覆盖 2289 家企业的企业识别；优先用 policy_match_service（它会优先选政策表里的法人，
    # 避免“晶能光电”被解析成另一个同名/关联法人，导致政策直接关联丢失）
    try:
        resolved = pms.resolve_company(raw_q)
        if resolved.get("company"):
            company_name = resolved["company"].get("名称")
    except Exception:
        pass

    requested_mode = (req.mode or "chat").strip().lower() or "chat"
    effective_mode = requested_mode
    auto_company_mode = False
    # 普通对话/报告模式命中企业时自动进入企业模式：
    # 报告模式仍由前端按原逻辑导出文件，但回答本身保证“先数据库、后联网”。
    if company_name and requested_mode in ("chat", "report"):
        effective_mode = "company"
        auto_company_mode = True

    # 企业模式/深度研究由 agent._local_kb_block 统一注入本地两张表，这里不再重复注入
    if effective_mode in ("deep", "company"):
        kb_block = ""
        policy_block = ""

    full_message = req.message
    extra_blocks = []
    if kb_block or policy_block:
        # 命中任一企业库即附加强制问答规则
        extra_blocks.append(COMPANY_QA_RULE)
    if kb_block:
        extra_blocks.append(
            f"===== 本地企业名录表资料（源：江西光电产业企业名录4.xlsx，请据此回答）=====\n"
            f"{kb_block}\n===== 企业名录表资料结束 ====="
        )
    if policy_block:
        extra_blocks.append(
            f"===== 本地政策清单表资料（源：江西光电产业_政策与企业清单.xlsx，请据此回答）=====\n"
            f"{policy_block}\n===== 政策清单表资料结束 ====="
        )
    if attachment_text:
        extra_blocks.append(
            f"===== 用户随消息发送的附件内容（请结合这些文件回答）=====\n"
            f"{attachment_text}\n===== 附件内容结束 ====="
        )
    if extra_blocks:
        full_message = req.message + "\n\n" + "\n\n".join(extra_blocks)

    session = get_or_create(req.session_id)
    # 存入会话历史的消息：正文用用户原始输入（界面展示干净），同时保留附件元信息，
    # 前端据此把这条消息渲染成"带附件的消息"。模型看到的是拼接后的 full_message。
    user_msg = {
        "role": "user",
        "content": req.message,
        "model_content": full_message,  # 拼接附件后的完整内容（供模型读取）
        "topic": req.message,           # 原始问题文本（供报告/深度模式作为研究主题）
    }
    if req.attachments:
        user_msg["attachments"] = req.attachments
    session.append(user_msg)

    async def gen():
        try:
            if auto_company_mode:
                yield sse(
                    "notice",
                    f"检测到企业「{company_name}」：已切换为企业模式，"
                    "第一部分只输出数据库判定，第二部分再联网补充。",
                )
            # 让模型读取拼接了附件正文的内容：临时替换「这条用户消息」的 content。
            # 注意：必须用 user_msg 引用，不能用 session[-1]——run_agent 会向 session 追加助手消息，
            # 结束时 session[-1] 已不是用户消息，否则会误把助手回复覆盖掉。
            user_msg["content"] = full_message
            async for chunk in run_agent(
                session, cfg, req.enable_web, mode=effective_mode,
                search_api_key=effective_search_key,
            ):
                yield chunk
        except Exception as e:
            yield sse("error", str(e))
        finally:
            # 恢复为原始输入再持久化，保证历史里展示的是用户真正打的字（含附件 chips）
            user_msg["content"] = req.message
            # 大文件/长会话的 JSON 序列化放到线程池，避免阻塞事件循环
            await asyncio.to_thread(save, req.session_id, session)

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/sessions/{sid}")
def get_session(sid: str):
    s = session_get(sid)
    if not s:
        raise HTTPException(404, "会话不存在")
    return s


@router.delete("/sessions/{sid}")
def del_session(sid: str):
    session_delete(sid)
    # 清空会话时同时清理该会话的数据集与上传原件，避免旧附件继续被注入/占用磁盘
    try:
        fs.drop_dataset(sid, delete_files=True)
        fs.delete_session_reports(sid)
    except Exception:
        pass
    return {"ok": True}

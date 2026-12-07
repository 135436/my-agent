"""
【所属模块】智能体编排（Agent）
【文件作用】平台的核心智能体：把"模型推理"与"联网检索"编排成流式 SSE 输出，供前端实时展示。
           相比"裸调 API"，本模块补齐了成熟产品才有的三类能力：深度推理、多角度深网检索、可追溯引用。
【核心功能】
  - sse(event, data)：构造 SSE 事件字符串（前端约定事件类型：token / tool / done / error）。
  - run_agent(messages, cfg, enable_web, mode)：统一入口。
      * mode="chat"（默认）：常规多轮对话。模型可自主调用 web_search / web_fetch；当模型发起 web_search 时，
        智能体自动"搜索 + 抓取 Top 结果正文"后回灌，使回答基于真实网页内容而非仅摘要。
      * mode="report"：报告模式，由智能体规划子问题 -> 批量深网检索 -> 整合成结构化报告（附来源清单）。
      * mode="deep"：深度研究模式（最强），在 report 基础上增加"缺口补搜"闭环，产出 Perplexity 式深度报告。
  - _chat_loop(messages, adapter, tools_def)：ReAct 工具循环（带 MAX_ITER 上限，防止模型死循环），并对 web_search 做正文增强。
  - run_report / run_deep_research：两种研究编排（规划 -> 多子问题检索 -> 深读 -> 综合）。
  - _synthesize(...) / plan_queries(...) / _identify_gaps(...) / _augmented_search(...)：编排子过程。
【依赖关系】
  - 依赖：app.llm.build_adapter（按 provider 选择适配器）、app.tools.execute_tool / get_tools_for_provider / search_and_read（联网工具）
  - 被依赖：routers/chat.py（对话接口调用 run_agent 产出 SSE 流）、前端通过 SSE 解析展示
【设计说明】
  - 不依赖任何第三方 Agent 框架（如 langchain），所有编排逻辑自包含，便于测试与维护。
  - 配置只来自 ModelConfig（cfg），不写死密钥，缺失关键信息时以 error 事件阻断，绝不私自套用默认值。
"""

import asyncio
import json
import os
import time
import uuid

from .llm import build_adapter
from .tools import execute_tool, get_tools_for_provider, search_and_read
from .services import source_service as ss
from .services import company_kb_service as ks
from .services import policy_kb_service as pks
from .services import policy_match_service as pms

# 企业问答强制规则（chat 路由与深度模式共用口径）：
# 命中企业时，回答必须结合企业名录表 + 政策清单表，直接/间接关联严格区分，只基于可验证信息。
COMPANY_QA_RULE = (
    "【企业问答强制规则（最高优先级）】\n"
    "当用户询问任何企业时，必须同时结合企业名录表与政策清单表两张本地权威资料作答：\n"
    "1. 如实说明该企业与相关政策的真实关系：政策正文/落点明确点名该企业的列为直接关联并给出依据；"
    "仅细分方向/区域吻合的，必须标注为间接关联（背景参考），严禁表述成政策点名或直接扶持该企业。\n"
    "2. 只基于资料中可验证的信息作答，不得编造政策名称、文号、认定、归属或因果关系；"
    "标注『未获取』『需确认』的照实说明，标注『已失效/已到期』的政策不作为现行有效政策引用。\n"
    "3. 若两张表都没有该企业记录，如实说明依据不足（表内未收录），不要猜测其政策/产业归属。\n"
)

def _env_int(name: str, default: int, minimum: int = 0) -> int:
    try:
        return max(minimum, int(os.environ.get(name, str(default))))
    except (TypeError, ValueError):
        return default


# 单轮对话中模型连续请求工具的最大次数（防止模型陷入反复调用工具的死循环）
MAX_ITER = _env_int("AGENT_MAX_ITER", 6, 1)

# 检索增强参数（可用环境变量调优，默认值已针对"加载时间过长"收敛）
SEARCH_TOP_K = _env_int("SEARCH_TOP_K", 20, 5)
SEARCH_FETCH_N = _env_int("SEARCH_FETCH_N", 6, 0)
SEARCH_MAX_CHARS = _env_int("SEARCH_MAX_CHARS", 6000, 1000)
DEEP_FETCH_N = _env_int("DEEP_FETCH_N", 8, 0)

# 报告/深度研究的总查询预算与资料字符预算（防止一次请求跑十几分钟/撑爆上下文）
REPORT_PLAN_QUERIES = _env_int("REPORT_PLAN_QUERIES", 4, 1)
REPORT_MAX_QUERIES = _env_int("REPORT_MAX_QUERIES", 8, 1)
DEEP_PLAN_QUERIES = _env_int("DEEP_PLAN_QUERIES", 5, 1)
DEEP_MAX_QUERIES = _env_int("DEEP_MAX_QUERIES", 12, 1)
SEARCH_BUDGET_SECONDS = _env_int("SEARCH_BUDGET_SECONDS", 180, 30)
MAX_DOSSIER_CHARS = _env_int("MAX_DOSSIER_CHARS", 120000, 10000)
MAX_HISTORY_MESSAGES = _env_int("MAX_HISTORY_MESSAGES", 60, 6)
MAX_REPORT_SOURCES = _env_int("MAX_REPORT_SOURCES", 80, 5)
TOOL_RESULT_MAX_CHARS = _env_int("TOOL_RESULT_MAX_CHARS", 20000, 1000)
MAX_USER_MESSAGE_CHARS = _env_int("MAX_USER_MESSAGE_CHARS", 60000, 5000)
MAX_CONCURRENT_RESEARCH = _env_int("MAX_CONCURRENT_RESEARCH", 2, 1)
ENTERPRISE_MAX_QUERIES = _env_int("ENTERPRISE_MAX_QUERIES", 8, 0)
_RESEARCH_SEMAPHORE = asyncio.Semaphore(MAX_CONCURRENT_RESEARCH)

# 检索依据不足时的诚实回复（仅在深入检索后仍无可靠依据时使用）。
INSUFFICIENT_REPLY = "现有资料不足以可靠回答：已做深入检索，但未找到可核实的依据。"

# 深度检索约束（注入各模式提示词）：未直接命中不得立即放弃，须继续深入检索并综合判断。
# 规则变更（2026-11-25）：撤销此前"无结果只回一句未搜索到相关信息"的限制。
DEEP_SEARCH_GUIDANCE = (
    "\n【检索与作答要求（重要）】\n"
    "1. 未直接检索到信息时，不得立即回复「没有搜索到」，更不能就此结束。应主动调整策略继续深入检索："
    "更换同义词/别称、补充省市或细分方向等限定词、拆分子问题、换用不同来源或更宽泛/更聚焦的关键词，"
    "并把已收集到的片段资料综合起来做判断。\n"
    "2. 回答时以可核实资料为依据：找到有效信息就据实整理并标注来源；只有部分线索时，"
    "明确哪些是可确认的、哪些仍需进一步核实，给出基于现有证据的审慎判断。\n"
    f"3. 只有在深入检索后仍缺乏可靠依据时，才如实说明「{INSUFFICIENT_REPLY}」，"
    "并简要指出已尝试的方向与缺失的信息类型；绝不凭常识或记忆编造结论、文号、数据或归属。\n"
)

SYSTEM_PROMPT = (
    "你是一个具备强大联网检索与深度推理能力的 AI 研究助手。请遵循以下原则：\n"
    "1. 深度思考：先理解用户真实意图，再决定是否需要检索；对复杂问题先拆解后分步检索。\n"
    "2. 主动联网：当问题涉及时事、最新数据、事实核查或你不确定的信息，务必调用 web_search；"
    "对需要深入细节的问题，进一步用 web_fetch 阅读关键网页。\n"
    "3. 来源优先级（重要）：资料中会标注来源级别——「政府官网」「官方发布」「权威媒体」"
    "为权威来源，「普通来源」为一般网页。涉及政府职能、政策法规、官方数据等事实性信息时，"
    "必须优先引用政府官网/官方发布内容；权威媒体仅作补充；避免依赖未经证实的杂乱报道、"
    "自媒体或问答社区内容。若某结论只有普通来源支撑，需明确说明证据等级较低。\n"
    "4. 严谨引用：回答中涉及外部信息时，使用 [标题](URL) 格式标注来源，确保结论可追溯；"
    "优先标注权威来源链接。\n"
    "5. 交叉验证：关键事实尽量用两个以上独立来源印证，存在冲突时如实指出并说明可信度差异。\n"
    "6. 结构清晰：给出有条理、有依据、可直接使用的回答；绝不编造信息，缺失处写「未检索到」。\n"
    "7. 企业名单穷尽：整理企业/机构名单时，须穷尽检索资料中所有可核实的条目，不得以"
    "「代表性/例如/等」为由缩减；若某细分方向条目偏少，主动更换关键词（加具体市区名、"
    "同义词、上下游方向）做二次补充检索；但绝不编造资料中未出现的企业。\n"
    "若无需联网即可准确回答，则直接回答。"
    + DEEP_SEARCH_GUIDANCE
)

REPORT_SYSTEM_PROMPT = (
    "你是一位严谨的研究分析师。下面提供了围绕某一主题、从互联网多来源收集并整理的资料（含正文与摘要），"
    "每条资料标注了来源级别（政府官网 / 官方发布 / 权威媒体 / 普通来源）。请：\n"
    "- 基于资料撰写结构化、深入的报告，禁止编造未出现的信息；\n"
    "- 在文中使用 [标题](URL) 标注关键论断的来源，优先标注政府官网/官方发布的链接；\n"
    "- 涉及政府职能、政策法规、官方统计等事实时，以官方内容为准，普通来源仅作补充或背景；\n"
    "- 对只有普通来源支撑的说法，明确标注「证据等级较低，待官方证实」，避免把杂乱报道当作事实；\n"
    "- 交叉验证：关键事实尽量用两个以上独立来源印证，存在冲突时如实指出并说明可信度差异；\n"
    "- 结构清晰（可含：摘要、背景、关键发现、数据分析、不同观点、结论与建议等章节）；\n"
    "- 语言专业、客观、有洞察力。"
    + DEEP_SEARCH_GUIDANCE
)

RESEARCH_SYSTEM_PROMPT = (
    "你是一位顶尖的研究分析师与综述作者。下面提供了围绕某一主题、从互联网多来源深度收集的资料（含正文），"
    "每条资料标注了来源级别（政府官网 / 官方发布 / 权威媒体 / 普通来源）。请：\n"
    "- 撰写一份 Perplexity 级别的深度研究报告，覆盖背景、关键发现、数据/事实、不同观点、风险与局限、结论与建议；\n"
    "- 严格基于资料，禁止编造；对关键论断使用 [标题](URL) 标注来源，优先官方来源；\n"
    "- 涉及政府职能与政策事实时，以政府官网/官方发布为最高依据，权威媒体补充，避免依赖未证实报道；\n"
    "- 区分「事实」与「观点」，指出证据强弱与不确定性，低可信来源需显著提示；\n"
    "- 交叉验证：关键事实尽量用两个以上独立来源印证，存在冲突时如实指出并说明可信度差异；\n"
    "- 语言专业、客观、有洞察力，输出可直接使用。"
    + DEEP_SEARCH_GUIDANCE
)

# 结构化输出通用指引：报告/深度模式下，表格的结构与数量由模型依据「用户具体需求」和
# 「资料实际情况」自行决定，平台不预设任何行业、地区或固定表头（保持通用文件生成能力）。
# 仅当用户明确要求表格、或资料天然适合表格化（清单/对比/指标/映射）时才用 Markdown 表格；
# 缺失信息如实标注「未检索到」，严禁编造。
TABLE_OUTPUT_GUIDANCE = (
    "输出形式由用户的需求决定：若用户要求生成表格、清单、对比或字段化数据，"
    "使用 Markdown 表格呈现，表头与行数根据主题和资料自行设计（不要套用固定模板）。\n"
    "若用户要的是叙述性报告，则用清晰的分节正文即可，不必强行表格化。\n"
    "所有内容必须基于检索到的真实资料与用户提供的附件，并标注来源；"
    "资料缺失处如实写「未检索到」，严禁编造数据、名称或归属。\n"
    "【清单类表格的结构化要求】当用户要的是清单/汇总/归集类表格时，尽量按专业成果表的范式组织，"
    "使导出的表格具备清晰层级与一致格式：\n"
    "1) 在表格正上方单独写一行以「说明：」开头的文字，概述收录范围、口径与时间（该行会渲染为表首说明行）；\n"
    "2) 表头字段尽量完整、维度齐全：围绕每个条目的「名称/类别或层级/主体或归属/关键时间或状态/"
    "核心内容摘要/涉及方向/来源链接/置信度」等维度取用，字段数依资料丰富度决定，够用且不冗余；\n"
    "3) 条目较多且可天然分类时，用分组行组织层级：大类单独一行写成「【一、类别名称】共 N 项」"
    "（该行除首格外其余留空，会渲染为深蓝分组行），子类可写成「①子类名称（N 项）」"
    "（同样其余留空，渲染为浅蓝分组行）；\n"
    "4) 表格末行可用「合计：共 N 项」做汇总（其余留空，渲染为汇总行）；\n"
    "5) 每条尽量给出可追溯的来源链接（填入链接列，会渲染为超链接）与置信度（高/中/低，会着色）；"
    "以上分组/汇总/说明均只在确有对应资料时使用，不得为凑结构而编造。"
)

# 企业/机构名单专项指引：消除 report/deep 模式"只有严谨抑制、无数量诉求"的错配。
# 该指引只强调"穷尽资料里所有可核实条目 + 如实说明检索受限"，绝不要求模型凭空补充企业。
ENTERPRISE_LIST_GUIDANCE = (
    "【企业/机构名单专项要求】当用户要求整理企业、机构、单位类清单时：\n"
    "1) 必须穷尽资料中出现的所有可核实主体，逐条列出，不得以「代表性企业」「例如」「等」"
    "为由主动缩减数量；资料里能核实到的每一条都要进入表格；\n"
    "2) 按可核实的细分方向（如不同技术路线、产业链环节、地区）分组呈现，尽量覆盖资料涉及的"
    "每一个方向；同一主体被多条资料提及时合并为一条，避免重复计数；\n"
    "3) 若某方向在资料中条目确实偏少，如实说明「该方向公开可核实资料有限」，"
    "不得因此编造企业名称或把「未检索到」的占位当作真实企业；\n"
    "4) 每条主体尽量附可追溯来源链接与置信度（高/中/低）；宁可少列并标注受限，也不虚构。"
)


def sse(event: str, data) -> str:
    """构造一个 SSE 事件字符串。data 必须可被 json 序列化。

    SSE 格式： "event: <type>\\ndata: <json>\\n\\n"
    """
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def _history_for_model(messages: list) -> list:
    """构造发给模型的上下文副本：限制条数/单条长度，并去掉开头孤立的 tool 消息。"""
    out = []
    for m in list(messages)[-MAX_HISTORY_MESSAGES:]:
        if not isinstance(m, dict):
            continue
        item = dict(m)
        content = item.get("content")
        limit = TOOL_RESULT_MAX_CHARS if item.get("role") == "tool" else MAX_USER_MESSAGE_CHARS
        if isinstance(content, str) and len(content) > limit:
            item["content"] = content[:limit] + "\n…（上下文已截断）"
        out.append(item)
    # 开头不能是 tool / 带 tool_calls 的 assistant（否则部分厂商会报协议错误）
    while out and out[0].get("role") in ("tool",):
        out.pop(0)
    return out


def _trim_dossier(text: str) -> str:
    """限制交给综合模型的资料总长度，避免超出上下文窗口。"""
    if not text:
        return ""
    if len(text) <= MAX_DOSSIER_CHARS:
        return text
    return text[:MAX_DOSSIER_CHARS] + "\n\n…（资料过长，已按预算截断）"


def _finish_notice(adapter) -> str | None:
    reason = getattr(adapter, "last_finish_reason", None)
    if reason in ("length", "max_tokens"):
        return "输出达到模型长度上限，内容可能不完整；可继续提问「接着写」或缩短要求。"
    return None


def _research_topic(messages: list) -> str:
    """取研究主题：优先用原始问题（topic 字段），避免把拼接的附件正文误当主题。"""
    if not messages:
        return ""
    last = messages[-1]
    return (last.get("topic") or last.get("content") or "") if isinstance(last, dict) else ""


def _attachment_dossier(messages: list) -> str:
    """取随对话发送的附件正文（model_content 中 ===== 附件 ==== 区块之后的内容）。"""
    if not messages:
        return ""
    last = messages[-1]
    if not isinstance(last, dict):
        return ""
    model_content = last.get("model_content") or ""
    marker = "===== 用户随消息发送的附件内容（请结合这些文件回答）=====\n"
    if marker in model_content:
        return model_content.split(marker, 1)[1].split("===== 附件内容结束 =====", 1)[0].strip()
    return ""


def _local_kb_block(topic: str) -> str:
    """企业模式第一段：企业档案 + 51 条政策逐条确定性匹配（严格只用数据库）。

    优先使用 policy_match_service（覆盖企业名录 2289 家 + 政策清单 51 条）；
    没有命中企业时退回旧的企业/政策资料罗列；两库均未命中返回空串。
    """
    raw = (topic or "").strip()
    # 1) 新：确定性政策匹配（覆盖 2289 家企业）
    try:
        matched = pms.format_policy_match_for_model(raw)
        if matched:
            return COMPANY_QA_RULE + "\n" + matched
    except Exception:
        pass

    # 2) 兼容旧逻辑：企业名录/政策表原样罗列
    parts = []
    hit = False
    try:
        extracted = pks.extract_company_name(raw, limit=3)
    except Exception:
        extracted = []
    name_probes = [raw] + [e for e in extracted if e != raw]
    for probe in name_probes:
        try:
            result = ks.lookup_company(probe, limit=1)
            if result.get("status") in ("exact", "alias") and result.get("matches"):
                parts.append("【企业名录表 · 完整资料】（源：江西光电产业企业名录4.xlsx）\n"
                             + ks.format_full_for_model(result))
                hit = True
                break
        except Exception:
            pass
    for probe in extracted:
        try:
            pk_result = pks.lookup_company_policies(probe, limit=1)
            if pk_result.get("status") == "exact" and pk_result.get("matches"):
                parts.append("【政策清单表 · 企业与政策关联】（源：江西光电产业_政策与企业清单.xlsx）\n"
                             + pks.format_company_for_model(pk_result))
                hit = True
                break
        except Exception:
            pass
    if not hit:
        return ""
    return COMPANY_QA_RULE + "\n" + "\n\n".join(parts)


async def run_agent(messages: list, cfg, enable_web: bool = True, mode: str = None,
                    search_api_key: str = None):
    """智能体统一入口：产出 SSE 字符串流（token / tool / notice / done / error）。

    Args:
        messages: 会话消息列表（chat 模式下已包含最新的用户消息；会被直接追加历史）。
        cfg: 模型配置（ModelConfig，含 provider / model / api_key / base_url）。
        enable_web: 是否允许联网；report/deep 关闭时退化为基于附件/本地资料生成。
        mode: "report" 报告模式；"deep" 深度研究模式；其余为常规对话。
        search_api_key: 访客自填的博查 Key（可选），只随本次请求使用。
    """
    # 1. 校验配置：缺失关键信息直接以 error 事件阻断，绝不悄悄使用默认值
    if cfg is None:
        yield sse("error", "缺少模型配置（cfg 为空）。")
        return
    api_key = getattr(cfg, "api_key", None) or ""
    base_url = getattr(cfg, "base_url", None) or ""
    model = getattr(cfg, "model", None) or ""
    provider = getattr(cfg, "provider", "openai") or "openai"
    if not api_key:
        yield sse("error", "该模型未配置 API Key，请先在模型管理中填写。")
        return
    if not base_url:
        yield sse("error", "该模型未配置 Base URL。")
        return
    if not model:
        yield sse("error", "该模型未配置 Model。")
        return
    if not messages:
        yield sse("error", "没有可处理的消息（messages 为空）。")
        return

    # 2. 构建适配器（按 provider 选择，对上层屏蔽厂商差异）
    adapter = build_adapter(cfg)

    # 3. 分派到具体流程
    if mode == "report":
        async for ev in run_report(messages, cfg, adapter, enable_web=enable_web,
                                   search_api_key=search_api_key):
            yield ev
        return
    if mode in ("deep", "company"):
        # company 是企业模式：与 deep 相同的两段式，由 chat 路由自动切换
        async for ev in run_deep_research(messages, cfg, adapter, enable_web=enable_web,
                                          search_api_key=search_api_key):
            yield ev
        return

    async for ev in _chat_loop(
        messages, adapter, get_tools_for_provider(provider) if enable_web else None,
        search_api_key=search_api_key,
    ):
        yield ev


async def _chat_loop(messages: list, adapter, tools_def, search_api_key: str = None):
    """常规对话的 ReAct 工具循环：流式输出 token，遇到工具调用则执行并把结果回灌模型。

    关键增强：当模型发起 web_search 时，自动"搜索 + 抓取 Top 结果正文"后再回灌，
    使模型的回答基于真实网页内容，而非仅一行摘要。
    """
    conv = [{"role": "system", "content": SYSTEM_PROMPT}]
    conv.extend(_history_for_model(messages))

    final_content = ""
    iter_content = ""
    for _ in range(MAX_ITER):
        iter_content = ""
        tool_calls_accum = []
        async for ev in adapter.generate_stream(conv, tools_def):
            if ev["type"] == "content":
                iter_content += ev["text"]
                yield sse("token", ev["text"])
            elif ev["type"] == "tool_call":
                tool_calls_accum.append(ev["call"])

        # 模型不再请求工具 -> 本轮即最终回答
        if not tool_calls_accum:
            final_content = iter_content
            break

        # 把本轮 assistant（含 tool_calls）与 tool 结果写回上下文与会话历史
        assistant_msg = {
            "role": "assistant",
            "content": iter_content or None,
            "tool_calls": tool_calls_accum,
        }
        conv.append(assistant_msg)
        messages.append(assistant_msg)

        for tc in tool_calls_accum:
            tc_id = tc.get("id") or f"call_{uuid.uuid4().hex[:8]}"
            yield sse("tool", {"name": tc["name"], "arguments": tc["arguments"]})
            try:
                # web_search 自动增强为正文深读；web_fetch 必须放到线程池，避免阻塞事件循环
                if tc["name"] == "web_search":
                    result = await _augmented_search(tc, search_api_key)
                else:
                    result = await asyncio.to_thread(
                        execute_tool,
                        {"name": tc["name"], "arguments": tc["arguments"]},
                        search_api_key,
                    )
            except Exception as e:
                result = f"工具执行出错: {e}"
            result_text = str(result)
            if len(result_text) > TOOL_RESULT_MAX_CHARS:
                result_text = result_text[:TOOL_RESULT_MAX_CHARS] + "\n…（工具结果已截断）"
            tool_msg = {"role": "tool", "tool_call_id": tc_id, "content": result_text}
            conv.append(tool_msg)
            messages.append(tool_msg)
    else:
        # 达到 MAX_ITER 仍持续请求工具：用最后一轮内容尽力收尾，避免无限循环
        final_content = iter_content

    final_msg = {"role": "assistant", "content": final_content}
    conv.append(final_msg)
    messages.append(final_msg)
    notice = _finish_notice(adapter)
    if notice:
        yield sse("notice", notice)
    yield sse("done", {"messages": messages})


async def _augmented_search(call: dict, search_api_key: str = None) -> str:
    """对 web_search 工具调用做增强：搜索并自动抓取 Top 结果正文。

    规则变更（2026-11-25）：未直接命中时不再让模型只回一句「未搜索到」而结束，
    而是回灌"换个角度继续深入检索"的指令，促使模型调整关键词/拆分子问题继续查，
    并把已得片段综合判断；只有多次深入仍无果才允许如实说明依据不足。
    """
    q = (call.get("arguments", {}) or {}).get("query", "")
    try:
        text, _srcs = await asyncio.to_thread(
            search_and_read, q, SEARCH_TOP_K, SEARCH_FETCH_N, SEARCH_MAX_CHARS,
            ha_key=search_api_key,
        )
        if not text or text.startswith("未找到"):
            # 回退普通搜索再确认一次；仍无结果则提示模型换策略继续深入，而非直接放弃
            fallback = await asyncio.to_thread(execute_tool, call, search_api_key)
            if not fallback or fallback.startswith(("未找到", "检索失败", "页面无")):
                return (
                    f"本次关键词「{q}」未命中有效结果。请不要直接回复『没有搜索到』或结束回答，"
                    "而是换一个检索策略继续深入：使用同义词/别称、补充省市或细分方向限定词、"
                    "或把问题拆成更聚焦的子问题再次调用 web_search/web_fetch；"
                    "综合已收集到的片段做判断。只有多次深入仍无可靠依据时，"
                    f"才如实说明「{INSUFFICIENT_REPLY}」。"
                )
            return fallback
        return text
    except Exception as e:
        return (
            f"本次检索出错：{e}。请换关键词或拆分子问题继续深入检索，"
            "不要仅因这次失败就回复『没有搜索到』；仍无果再如实说明依据不足。"
        )


async def _synthesize(topic: str, dossier: str, sources: list, adapter, system_prompt: str, extra: str = ""):
    """把研究资料交给模型综合成回答/报告，逐 token 流式产出（同时供调用方累加）。"""
    refs_lines = []
    for i, s in enumerate(sources):
        label = s.get("authority_label") or "普通来源"
        tag = f"【{label}】" if s.get("authoritative") else ""
        refs_lines.append(f"{i + 1}. {tag}[{s['title']}]({s['url']})")
    refs = "\n".join(refs_lines)
    conv = [
        {"role": "system", "content": system_prompt},
        {
            "role": "user",
            "content": (
                f"研究主题：{topic}\n\n"
                f"从互联网收集到的资料（每条已标注来源级别：政府官网/官方发布/权威媒体/普通来源）：\n{dossier}\n\n"
                f"已知来源清单（权威来源已标注级别）：\n{refs}\n\n"
                f"{extra}"
                "请基于上述资料撰写回答：涉及政府职能、政策与官方数据时优先引用"
                "政府官网/官方发布内容；使用 [标题](URL) 标注关键论断来源；"
                "低可信的普通来源需谨慎表述或标注证据等级，避免依赖未证实报道。"
            ),
        },
    ]
    async for ev in adapter.generate_stream(conv, None):
        if ev["type"] == "content":
            yield ev["text"]


def _has_usable_search_data(dossier_parts: list, sources: list) -> bool:
    """判断联网检索是否拿到「可用信息」。

    仅当存在真实来源（sources 非空），或资料文本里含有非占位内容时才算有效。
    占位文本：未找到相关结果 / 检索失败 / 空正文等——这些不算可用信息，
    触发确定性兜底，避免模型据此写长篇解释或编造。
    """
    if sources:
        return True
    placeholders = ("未找到相关结果", "检索失败", "页面无内容", "抓取失败", "未搜索到相关信息")
    for part in dossier_parts or []:
        if not isinstance(part, str) or not part.strip():
            continue
        # 去掉标题行后若有实质正文，则视为可用
        body_lines = []
        for line in part.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("###"):
                continue
            body_lines.append(stripped)
        body = "\n".join(body_lines)
        if body and not all(any(p in ln for p in placeholders) for ln in body_lines):
            return True
    return False


async def _deep_retry_no_result(topic: str, adapter, dossier_parts: list,
                                sources: list, seen: set, fetch_n: int,
                                search_api_key: str = None):
    """无结果深度补搜：主检索/缺口补搜均无有效资料时，换角度再检索一轮。

    规则变更（2026-11-25）：不再因首轮无命中就放弃并回一句「未搜索到」。
    这里让模型生成更宽泛、更聚焦、去限定词等不同角度的查询（最多 3 个），各做一次检索；
    命中资料并入 dossier/sources，供后续综合判断。仍无结果则交给模型在提示词约束下
    如实说明依据不足（见 DEEP_SEARCH_GUIDANCE），本函数不直接产出结论。
    """
    retry_prompt = (
        "用户原本想了解：「{topic}」。\n"
        "此前多组关键词检索都没有拿到可用资料。请给出 3 个「换角度」的检索关键词，"
        "用于再次深入检索：一个更宽泛（去掉部分限定词）、一个更聚焦（换成具体子主题/别称/同义词）、"
        "一个换用不同的表述口径。每行一个，只输出关键词本身，不要编号或解释。".format(topic=topic)
    )
    try:
        conv = [
            {"role": "system", "content": "你是检索策略助手，只输出检索关键词。"},
            {"role": "user", "content": retry_prompt},
        ]
        out = ""
        async for ev in adapter.generate_stream(conv, None):
            if ev.get("type") == "content":
                out += ev.get("text", "")
        queries = [ln.strip("- ·") for ln in out.splitlines() if ln.strip()][:3]
    except Exception:
        queries = []
    if not queries:
        # 模型不可用时，用主题本身做一次兜底检索
        queries = [topic]

    for q in queries:
        yield sse("tool", {"name": "web_search_retry", "arguments": {"query": q}})
        try:
            res_text, srcs = await asyncio.to_thread(
                search_and_read, q, SEARCH_TOP_K, fetch_n, SEARCH_MAX_CHARS,
                bocha_key=search_api_key,
            )
        except Exception as e:
            res_text, srcs = f"检索失败: {e}", []
        dossier_parts.append(f"### 深度补搜（换角度）：{q}\n{res_text}")
        for s in srcs:
            if s["url"] not in seen:
                seen.add(s["url"])
                sources.append(s)


def _refs_block(sources: list) -> str:
    if not sources:
        return ""
    items = []
    for i, s in enumerate(sources):
        label = s.get("authority_label") or "普通来源"
        tag = f"【{label}】" if s.get("authoritative") else ""
        items.append(f"{i + 1}. {tag}[{s['title']}]({s['url']})")
    return "\n\n## 参考资料\n" + "\n".join(items)


async def _enterprise_supplement(topic: str, adapter, dossier_parts: list,
                                 sources: list, seen: set, fetch_n: int,
                                 search_api_key: str = None):
    """企业名单专项补搜闭环（report/deep 共用）：按细分方向定向检索，按 URL 全局去重，
    累计到 ENTERPRISE_TARGET 或达 ENTERPRISE_MAX_ROUNDS 轮即止；企业名称只取检索结果，不臆造。
    新增查询数上限 ENTERPRISE_MAX_QUERIES，避免一次报告发起几十次检索。
    """
    if ENTERPRISE_MAX_QUERIES <= 0:
        return
    if not any(k in topic for k in ("企业", "公司", "名单", "名录", "龙头", "厂商", "上市", "集团")):
        return
    ent_queries = await plan_enterprise_queries(topic, adapter)
    if not ent_queries:
        return
    start_count = len(sources)
    used_queries = 0
    for round_idx in range(ENTERPRISE_MAX_ROUNDS):
        round_before = len(sources)
        for q in ent_queries:
            if len(sources) - start_count >= ENTERPRISE_TARGET:
                break
            if used_queries >= ENTERPRISE_MAX_QUERIES:
                break
            used_queries += 1
            yield sse("tool", {"name": "web_search",
                               "arguments": {"query": q, "enterprise_round": round_idx + 1}})
            try:
                res_text, srcs = await asyncio.to_thread(
                    search_and_read, q, SEARCH_TOP_K, fetch_n, SEARCH_MAX_CHARS,
                    bocha_key=search_api_key,
                )
            except Exception as e:
                res_text, srcs = f"检索失败: {e}", []
            dossier_parts.append(f"### 企业专项检索（第{round_idx + 1}轮）：{q}\n{res_text}")
            for s in srcs:
                if s["url"] not in seen:
                    seen.add(s["url"])
                    sources.append(s)
        # 达标、查询预算用完或本轮无任何新增来源：停止，避免无效重复检索
        if (len(sources) - start_count >= ENTERPRISE_TARGET
                or len(sources) == round_before
                or used_queries >= ENTERPRISE_MAX_QUERIES):
            break


async def run_report(messages: list, cfg, adapter, enable_web: bool = True,
                     search_api_key: str = None):
    """报告模式（通用文件生成能力）：规划子问题 -> 批量深网检索 -> 整合生成结构化报告/表格/文档。

    带有查询数、总耗时、资料字符数三重预算，避免一次请求跑十几分钟或撑爆上下文。
    enable_web=False 时只使用附件/本地资料综合。
    """
    async with _RESEARCH_SEMAPHORE:
        topic = _research_topic(messages)
        attachment_dossier = _attachment_dossier(messages)
        yield sse("tool", {"name": "plan", "arguments": {"topic": topic}})

        dossier_parts = []
        sources = []
        seen = set()
        deadline = time.monotonic() + SEARCH_BUDGET_SECONDS

        if enable_web:
            queries = (await plan_queries(topic, adapter, n=REPORT_PLAN_QUERIES))[:REPORT_MAX_QUERIES]
            for q in queries:
                if time.monotonic() > deadline:
                    yield sse("notice", "检索时间预算已用完，将基于已收集资料继续生成。")
                    break
                yield sse("tool", {"name": "web_search", "arguments": {"query": q}})
                try:
                    res_text, srcs = await asyncio.to_thread(
                        search_and_read, q, SEARCH_TOP_K, SEARCH_FETCH_N, SEARCH_MAX_CHARS,
                        bocha_key=search_api_key,
                    )
                except Exception as e:
                    res_text, srcs = f"检索失败: {e}", []
                dossier_parts.append(f"### 检索子问题：{q}\n{res_text}")
                for s in srcs:
                    if s["url"] not in seen:
                        seen.add(s["url"])
                        sources.append(s)

            # 企业名单专项补搜：有独立查询上限，不会无限扩张
            if time.monotonic() <= deadline:
                async for ev in _enterprise_supplement(
                    topic, adapter, dossier_parts, sources, seen, SEARCH_FETCH_N,
                    search_api_key=search_api_key,
                ):
                    yield ev

            # 换角度深度补搜（同样受总预算约束）
            if time.monotonic() <= deadline and not _has_usable_search_data(dossier_parts, sources):
                async for ev in _deep_retry_no_result(
                    topic, adapter, dossier_parts, sources, seen, SEARCH_FETCH_N,
                    search_api_key=search_api_key,
                ):
                    yield ev

        # 用户随对话发送的附件内容并入资料
        if attachment_dossier:
            dossier_parts.insert(0, f"### 用户提供的附件内容\n{attachment_dossier}")

        dossier = _trim_dossier("\n\n".join(dossier_parts))
        no_data = not _has_usable_search_data(dossier_parts, sources) and not attachment_dossier
        extra_report = ("请输出结构化的研究报告（含摘要、背景、关键发现、数据、结论与建议）。\n"
                        + TABLE_OUTPUT_GUIDANCE + "\n" + ENTERPRISE_LIST_GUIDANCE)
        if not enable_web:
            extra_report += "\n注意：用户关闭了联网检索，本报告仅基于附件与本地资料；不要虚构联网来源。\n"
        if no_data:
            extra_report += (
                "\n注意：经过主检索、专项补搜与深度补搜仍未获得可核实资料。"
                "请勿编造报告内容；如确无可靠依据，直接如实说明"
                f"「{INSUFFICIENT_REPLY}」并指出已尝试的检索方向，不要生成结构化的虚构报告。\n"
            )
        report_sources = sources[:MAX_REPORT_SOURCES]
        content = ""
        async for tok in _synthesize(topic, dossier, report_sources, adapter, REPORT_SYSTEM_PROMPT,
                                     extra=extra_report):
            content += tok
            yield sse("token", tok)

        refs = _refs_block(report_sources)
        content += refs
        yield sse("token", refs)

        notice = _finish_notice(adapter)
        if notice:
            yield sse("notice", notice)
        final_msg = {"role": "assistant", "content": content}
        messages.append(final_msg)
        yield sse("done", {"messages": messages})


async def run_deep_research(messages: list, cfg, adapter, enable_web: bool = True,
                            search_api_key: str = None):
    """深度研究模式（最强）：本地知识库优先 -> 规划子问题 -> 多子问题深网检索 -> 缺口补搜 -> 综合。

    两段式输出：第一段本地知识库原样列举；第二段联网检索综合。
    带查询数、总耗时、资料字符数预算；enable_web=False 时只基于本地资料/附件。
    """
    async with _RESEARCH_SEMAPHORE:
        topic = _research_topic(messages)
        attachment_dossier = _attachment_dossier(messages)
        yield sse("tool", {"name": "plan", "arguments": {"topic": topic}})

        # ===== 第一段：本地知识库资料（严格取自知识库，不经过模型改写，绝不编造）=====
        content = ""
        kb_block = _local_kb_block(topic)
        if kb_block:
            part1_header = "## 一、数据库结论（企业档案 + 政策逐条匹配，仅使用本地两张表）\n\n"
            content += part1_header + kb_block + "\n\n"
            yield sse("token", part1_header + kb_block + "\n\n")
            yield sse("tool", {"name": "local_kb", "arguments": {"topic": topic, "hit": True}})
            part2_header = "## 二、联网补充与交叉验证（不改变第一段数据库结论）\n\n"
            content += part2_header
            yield sse("token", part2_header)

        dossier_parts = []
        # 本地知识库内容既展示给用户，也必须交给综合模型，否则第二段会“看不见”第一段资料
        if kb_block:
            dossier_parts.append(f"### 本地知识库资料（企业名录表 + 政策清单表）\n{kb_block}")
        if attachment_dossier:
            dossier_parts.append(f"### 用户提供的附件内容\n{attachment_dossier}")
        sources = []
        seen = set()
        deadline = time.monotonic() + SEARCH_BUDGET_SECONDS

        async def _collect(q):
            yield sse("tool", {"name": "web_search", "arguments": {"query": q}})
            try:
                res_text, srcs = await asyncio.to_thread(
                    search_and_read, q, SEARCH_TOP_K, DEEP_FETCH_N, SEARCH_MAX_CHARS,
                    bocha_key=search_api_key,
                )
            except Exception as e:
                res_text, srcs = f"检索失败: {e}", []
            dossier_parts.append(f"### 子问题：{q}\n{res_text}")
            for s in srcs:
                if s["url"] not in seen:
                    seen.add(s["url"])
                    sources.append(s)

        if enable_web:
            queries = (await plan_queries(topic, adapter, n=DEEP_PLAN_QUERIES))[:DEEP_MAX_QUERIES]
            for q in queries:
                if time.monotonic() > deadline:
                    yield sse("notice", "检索时间预算已用完，将基于已收集资料继续生成。")
                    break
                async for ev in _collect(q):
                    yield ev

            # 缺口补搜闭环（最多 2 个，且受总预算约束）
            if time.monotonic() <= deadline:
                gaps = await _identify_gaps(topic, "\n\n".join(dossier_parts), adapter)
                for g in gaps[:2]:
                    if time.monotonic() > deadline:
                        break
                    async for ev in _collect(g):
                        yield ev

            # 企业名单专项补搜（有独立查询上限）
            if time.monotonic() <= deadline:
                async for ev in _enterprise_supplement(
                    topic, adapter, dossier_parts, sources, seen, DEEP_FETCH_N,
                    search_api_key=search_api_key,
                ):
                    yield ev

            # 换角度深度补搜（只看联网资料，不能被本地知识库误判为“已有可用资料”）
            web_parts = [p for p in dossier_parts if not p.startswith("### 本地知识库资料")]
            if time.monotonic() <= deadline and not _has_usable_search_data(web_parts, sources):
                async for ev in _deep_retry_no_result(
                    topic, adapter, dossier_parts, sources, seen, DEEP_FETCH_N,
                    search_api_key=search_api_key,
                ):
                    yield ev

        dossier = _trim_dossier("\n\n".join(dossier_parts))
        web_parts = [p for p in dossier_parts if not p.startswith("### 本地知识库资料")]
        no_web_data = not _has_usable_search_data(web_parts, sources)
        # 第二段基于联网资料综合；第一段已原样给出两张本地表，明确告知模型避免重复罗列。
        if kb_block:
            extra2 = ("注意：本回答第一部分是系统用本地数据库按四条规则（属地/行业/门槛/证据）确定性生成的结论，"
                      "其中“强关联/候选/不适用/无法判定”不得被你改写。你只能基于下面的互联网资料做补充与交叉验证，"
                      "不要重复照抄第一部分；互联网资料与数据库结论如有出入，必须并列说明并标注“联网来源”；"
                      "不得把“候选/待核实”表述成“已确认有关”，不得编造政策文号、名单或门槛。\n")
        else:
            extra2 = ""
        if not enable_web:
            extra2 += "\n注意：用户关闭了联网检索，本回答仅基于本地知识库与附件，不要虚构联网来源。\n"
        if no_web_data:
            if kb_block:
                extra2 += ("联网部分经过主检索、缺口补搜与深度补搜仍未取得可核实资料；"
                           "请基于第一部分本地两张表回答，并说明联网未找到可补充的信息，不要编造联网结论。\n")
            elif attachment_dossier:
                extra2 += ("联网检索未取得可核实资料；请基于用户附件内容回答，"
                           "并说明哪些结论来自附件、哪些无法核实，不要编造联网结论。\n")
            else:
                extra2 += ("本地两张表与联网检索均未找到可核实资料；"
                           f"请勿编造，直接如实说明「{INSUFFICIENT_REPLY}」并指出已尝试的检索方向。\n")
        extra2 += ("请输出一份结构化的深度研究报告（含摘要、背景、关键发现、数据分析、不同观点、结论与建议）。\n"
                   + TABLE_OUTPUT_GUIDANCE + "\n" + ENTERPRISE_LIST_GUIDANCE)
        report_sources = sources[:MAX_REPORT_SOURCES]
        async for tok in _synthesize(topic, dossier, report_sources, adapter, RESEARCH_SYSTEM_PROMPT, extra=extra2):
            content += tok
            yield sse("token", tok)

        refs = _refs_block(report_sources)
        content += refs
        yield sse("token", refs)

        notice = _finish_notice(adapter)
        if notice:
            yield sse("notice", notice)
        final_msg = {"role": "assistant", "content": content}
        messages.append(final_msg)
        yield sse("done", {"messages": messages})


def _is_policy_topic(topic: str) -> bool:
    """判断主题是否属于"政策/产业/企业"类研究（需要检索真实政策文件与产业-企业映射）。"""
    kw = ["政策", "产业", "规划", "扶持", "条例", "办法", "通知", "印发", "意见",
          "措施", "发展", "企业", "招商", "基地", "园区", "法规", "监管", "标准"]
    return any(k in topic for k in kw)


async def plan_queries(topic: str, adapter, n: int = 5) -> list:
    """把主题拆成若干检索子问题（多角度覆盖）；对"政策/产业"类主题额外追加
    政策文件/企业清单等专门查询，确保检索到真实政策正文与企业名单。
    所有追加查询都基于用户当前主题动态生成，不绑定任何固定行业或地区。
    解析失败时使用基于主题的兜底方案，保证流程不中断。
    """
    plan_conv = [
        {
            "role": "system",
            "content": (
                f"你是一个研究规划助手。给定主题，输出 {n} 个用于联网检索的子问题，"
                "从不同角度（定义/现状、最新进展、关键数据、典型案例、争议/风险）覆盖该主题。"
                "每行一个，不要编号、不要解释、不要使用项目符号。"
            ),
        },
        {"role": "user", "content": topic},
    ]
    text = ""
    async for ev in adapter.generate_stream(plan_conv, None):
        if ev["type"] == "content":
            text += ev["text"]

    queries = []
    for line in text.splitlines():
        cleaned = line.strip().lstrip("-•0123456789.、 ）。)").strip()
        if cleaned:
            queries.append(cleaned)
    queries = queries[:n]

    if not queries:
        queries = [
            topic,
            f"{topic} 最新进展",
            f"{topic} 关键数据",
            f"{topic} 典型案例",
            f"{topic} 争议与风险",
        ]

    # 政策/产业/政府职能类主题：基于「当前主题」动态追加专门查询，确保命中真实政策文件与企业清单。
    # 关键：不写死任何具体行业/地区（光电、江西等），完全跟随用户输入，保持报告能力通用。
    if _is_policy_topic(topic):
        norm = [q.lower() for q in queries]
        extra = [
            f"{topic} 政策 文件 通知",
            f"{topic} 发展规划 扶持 措施",
            f"{topic} 龙头企业 代表企业 名单",
            f"{topic} 产值 规模 数据 统计",
            f"{topic} 产业园 基地 产业链 集群",
        ]
        # 用用户在「权威来源」中配置的政府域名生成 site: 定向查询，
        # 确保政府职能/政策信息优先命中官方发布，而非杂乱报道。
        ss.load_sources_if_needed()
        settings = ss.get_settings()
        if settings.get("prefer_authoritative", True):
            gov_domains = ss.authority_domains(
                categories=["government", "official_release"],
                limit=max(1, int(settings.get("max_site_queries", 3))),
            )
            extra += [f"site:{d} {topic}" for d in gov_domains]
            extra.append(f"{topic} 政府职能 主管部门 官方")
        # 企业/名单类主题：对企业名录/协会与财经媒体域名也做 site: 定向检索，
        # 避免企业名单只靠泛化查询而召回不足（政策类主题不触发，保持纯官方口径）。
        if any(k in topic for k in ("企业", "公司", "名单", "名录", "龙头", "厂商", "上市", "集团")):
            ent_domains = ss.authority_domains(
                categories=["directory", "finance_media"], limit=3,
            )
            extra += [f"site:{d} {topic} 企业名单" for d in ent_domains]
        for q in extra:
            if q.lower() not in norm:
                queries.append(q)
                norm.append(q.lower())
        cap = max(n + len(extra), 14)
        queries = queries[:cap]
    return queries


# 企业名单专项：目标可核实体数与补搜轮次上限（防止 dossier 爆炸与无限检索）
ENTERPRISE_TARGET = 40       # 企业名单期望凑够的可核实主体数（按来源 URL 计）
ENTERPRISE_MAX_ROUNDS = 2    # 专项补搜最多轮次


async def plan_enterprise_queries(topic: str, adapter) -> list:
    """从主题抽取细分方向，为每个方向生成定向企业查询（避开泛词，提高企业命中）。

    由模型按主题动态提取细分方向（如 LED/光伏/光通信/显示/激光等），完全不写死行业；
    解析失败时用基于主题的通用兜底查询。企业名称一律不在此生成，只生成检索词。
    """
    conv = [
        {
            "role": "system",
            "content": (
                "你是产业研究规划助手。给定产业主题，列出该产业最核心的细分方向/技术路线/"
                "产业链环节，每行一个，最多 6 个，不要编号、不要解释、不要写具体企业名。"
                "方向要具体（如某类器件、某类材料、某应用环节），便于据此检索生产企业名单。"
            ),
        },
        {"role": "user", "content": topic},
    ]
    text = ""
    try:
        async for ev in adapter.generate_stream(conv, None):
            if ev["type"] == "content":
                text += ev["text"]
    except Exception:
        text = ""

    directions = []
    for line in text.splitlines():
        cleaned = line.strip().lstrip("-•0123456789.、 ）。)").strip()
        if cleaned and 1 < len(cleaned) <= 24:
            directions.append(cleaned)
    directions = list(dict.fromkeys(directions))[:6]
    if not directions:
        directions = [""]

    queries = []
    for d in directions:
        base = f"{topic} {d}".strip()
        queries.extend([
            f"{base} 生产企业 名单",
            f"{base} 龙头企业 上市公司",
            f"{base} 产业园 入驻企业",
        ])
    # 全局去重保序
    seen, out = set(), []
    for q in queries:
        if q not in seen:
            seen.add(q)
            out.append(q)
    return out


async def _identify_gaps(topic: str, dossier: str, adapter) -> list:
    """让模型基于已有资料指出仍待补充的检索方向（最多返回 3 个），用于"缺口补搜"闭环。"""
    conv = [
        {
            "role": "system",
            "content": (
                "你是研究质量审查员。基于已有资料，列出最多 3 个仍待补充的关键检索方向"
                "（例如缺失的数据、未覆盖的口径、值得验证的说法）。每行一个，不要编号、不要解释。"
                "若资料已较充分，返回空内容即可。"
            ),
        },
        {"role": "user", "content": f"主题：{topic}\n\n已有资料摘要：\n{dossier[:4000]}"},
    ]
    text = ""
    async for ev in adapter.generate_stream(conv, None):
        if ev["type"] == "content":
            text += ev["text"]

    gaps = []
    for line in text.splitlines():
        cleaned = line.strip().lstrip("-•0123456789.、 ）。)").strip()
        if cleaned:
            gaps.append(cleaned)
    return gaps[:3]

"""
【所属模块】数据模型（Models）
【文件作用】使用 Pydantic 定义平台的核心数据结构：大模型接入配置、统一内部消息、对话请求体。
【核心功能】
  - ModelConfig：单个模型接入配置（id/name/provider/base_url/api_key/model/enabled/extra），可在运行时热更新。
  - Message：统一内部消息结构，兼容 OpenAI 与 Anthropic 两种格式之间的转换。
  - ChatRequest：/api/chat 的请求体（session_id / model_id / message / enable_web）。
【依赖关系】
  - 依赖：pydantic（BaseModel / Field / ConfigDict）
  - 被依赖：config.py、session.py、llm/*、agent.py、routers/* 均需引用这些模型
"""
from typing import Optional, List, Literal, Dict, Any
from pydantic import BaseModel, Field, ConfigDict


class ModelConfig(BaseModel):
    """单个大模型接入配置（可在运行时动态增删改，热生效）。"""
    id: str
    name: str
    provider: Literal["openai", "anthropic"] = "openai"
    base_url: str
    api_key: str = ""
    model: str
    enabled: bool = True
    extra: Dict[str, Any] = Field(default_factory=dict)


class Message(BaseModel):
    """统一内部消息结构（兼容 OpenAI / Anthropic 格式转换）。"""
    role: str  # system / user / assistant / tool
    content: Optional[str] = ""
    tool_calls: Optional[List[Dict[str, Any]]] = None
    tool_call_id: Optional[str] = None
    name: Optional[str] = None


class ChatRequest(BaseModel):
    model_config = ConfigDict(protected_namespaces=())
    session_id: str
    model_id: str
    message: str
    enable_web: bool = True
    mode: Optional[str] = None  # "report" 进入报告模式；其余为常规对话
    attachments: Optional[List[Dict[str, Any]]] = None  # 前端导入文件的元信息（可选）
    # 本次消息实际引用的已上传文件；只把这些文件注入上下文，避免旧附件污染后续对话
    file_ids: Optional[List[str]] = None
    # 访客自填的模型密钥（公网部署）：仅随本次请求使用，不落盘、不回显、不写入会话
    api_key: Optional[str] = None
    # 访客自填的搜索密钥（如博查）：仅随本次请求使用，不落盘；留空时由服务端策略决定
    search_api_key: Optional[str] = None


class ReportRequest(BaseModel):
    """报告生成请求体：通用文件生成能力（Excel 表格 / Markdown 文档 / 纯文本）。"""
    model_config = ConfigDict(protected_namespaces=())
    session_id: str
    title: str = "数据报告"
    file_ids: Optional[List[str]] = None  # 仅用指定文件；不传则用会话全部已解析文件
    # 输出格式：excel（表格）/ markdown（文档）/ text（纯文本）；txt/docx 等以 markdown 承载
    mode: str = "excel"
    # 报告正文（可选）：由报告模式大模型生成的结构化内容，保存为文档时作为主体
    content: Optional[str] = None
    # 允许调用方直接传解析后的数据源（无会话缓存时也可生成）
    sources: Optional[List[Dict[str, Any]]] = None
    # 指定保存路径（绝对路径或相对 backend/data/files 的路径）；未指定用默认 reports 目录
    output_dir: Optional[str] = None
    # 检索来源清单，写入文档"参考资料"章节并标注权威级别
    sources_list: Optional[List[Dict[str, Any]]] = None


class TableExportRequest(BaseModel):
    """用户指定表格导出请求体：从回答正文提取 Markdown 表格，生成只含表格的文件。"""
    model_config = ConfigDict(protected_namespaces=())
    session_id: str
    content: str                      # 助手回答正文，从中提取 Markdown 表格
    title: str = "数据表格"
    mode: str = "excel"               # excel / docx / markdown，由用户消息决定
    output_dir: Optional[str] = None  # 指定保存目录


class SignalRequest(BaseModel):
    """外部信号请求体：接收外部系统触发的后续处理。"""
    session_id: str = ""
    signal: str
    payload: Optional[Dict[str, Any]] = None


class SourceEntry(BaseModel):
    """权威来源入口：政府官网 / 官方发布 / 权威新闻媒体，可由用户在前端增删管理。"""
    id: str
    name: str
    domain: str = ""                 # 域名，如 gov.cn / xinhuanet.com；用于 site: 查询与结果识别
    category: str = "government"     # government / official_release / authority_media / custom
    homepage: str = ""               # 可选入口网址
    enabled: bool = True
    priority: int = 50               # 数值越大越优先
    note: str = ""


class SourceSettings(BaseModel):
    """权威来源检索偏好：控制是否优先/仅检索权威来源。"""
    prefer_authoritative: bool = True    # 优先检索权威来源（生成 site: 查询 + 结果加权）
    authoritative_first: bool = True     # 命中权威来源的结果排在前面并标注
    strict_official: bool = False        # 严格模式：仅采信权威来源（谨慎开启，可能漏检）
    max_site_queries: int = 2            # 最多追加多少条 site: 定向查询（过多会拖慢检索且多为门户首页）


class CompanyQueryRequest(BaseModel):
    """企业知识库检索请求体：输入公司名称，返回基本信息 + 政策关联列表。"""
    name: str
    limit: int = 10                      # 模糊匹配时最多返回几家


# ---------- 企业政策匹配 API 响应模型 ----------
class CriterionResult(BaseModel):
    """单条判定维度（属地/行业/门槛/证据）的响应结构。"""
    model_config = ConfigDict(extra="allow")
    status: str = "unknown"
    reason: str = ""


class CompanyProfileResponse(BaseModel):
    model_config = ConfigDict(extra="allow", populate_by_name=True)
    name: Optional[str] = Field(None, alias="名称")
    province: Optional[str] = Field(None, alias="所属省份")
    city: Optional[str] = Field(None, alias="所属城市")
    county: Optional[str] = Field(None, alias="所属区县")
    address: Optional[str] = Field(None, alias="注册地址")
    mobile: Optional[str] = Field(None, alias="有效手机号")
    phones: Optional[str] = Field(None, alias="更多电话")
    email: Optional[str] = Field(None, alias="邮箱")
    website: Optional[str] = Field(None, alias="官网网址")
    registered_capital_wan: Optional[float] = Field(None, alias="注册资本_万元")
    revenue_wan: Optional[float] = Field(None, alias="年营收_万元")
    employees: Optional[int] = Field(None, alias="参保人数")
    enterprise_scale: Optional[str] = Field(None, alias="企业规模")
    enterprise_type: Optional[str] = Field(None, alias="企业类型")
    industry_position: Optional[str] = Field(None, alias="产业链定位")
    is_optoelectronics: Optional[str] = Field(None, alias="是否属于光电产业")
    main_products: Optional[str] = Field(None, alias="主营业务")
    national_industry: Optional[str] = Field(None, alias="国标行业")
    industry_tags: List[str] = Field(default_factory=list, alias="行业标签")
    patents: Optional[int] = Field(None, alias="专利数")
    high_tech: Optional[bool] = Field(None, alias="高新技术企业")
    specialized: Optional[bool] = Field(None, alias="专精特新")
    sme: Optional[bool] = Field(None, alias="科技型中小企业")
    listing_status: Optional[str] = Field(None, alias="上市情况")


class PolicyMatchItem(BaseModel):
    model_config = ConfigDict(extra="allow", populate_by_name=True)
    policy_name: str = Field(alias="政策名称")
    level: str = Field("", alias="层级")
    policy_status: str = Field("", alias="政策状态")
    conclusion: str = Field("", alias="结论")
    jurisdiction: CriterionResult = Field(default_factory=CriterionResult, alias="属地")
    industry: CriterionResult = Field(default_factory=CriterionResult, alias="行业")
    threshold: CriterionResult = Field(default_factory=CriterionResult, alias="门槛")
    evidence: Dict[str, Any] = Field(default_factory=dict, alias="证据")


class MatchSummary(BaseModel):
    model_config = ConfigDict(extra="allow")
    total: int = 0
    strong: int = 0
    eligible: int = 0
    direction_related: int = 0
    candidate: int = 0
    not_applicable: int = 0
    unknown: int = 0
    expired: int = 0


class CompanyPolicyMatchResponse(BaseModel):
    model_config = ConfigDict(extra="allow")
    status: str
    query: str
    company: Optional[CompanyProfileResponse] = None
    policies: List[PolicyMatchItem] = Field(default_factory=list)
    summary: MatchSummary = Field(default_factory=MatchSummary)
    missing: List[str] = Field(default_factory=list)


class CompanyLookupResponse(BaseModel):
    model_config = ConfigDict(extra="allow")
    status: str
    query: str
    matches: List[Dict[str, Any]] = Field(default_factory=list)
    hint: str = ""


class CompanyLookupTextResponse(BaseModel):
    model_config = ConfigDict(extra="allow")
    query: str
    status: str
    text: str
    matches: List[Dict[str, Any]] = Field(default_factory=list)


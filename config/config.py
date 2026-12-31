"""tinycoder 的全部配置：模型默认值、工具限额、联网搜索、OpenSpec 集成、记忆库路径、待办常量、上下文窗口与摘要预算。

上下文预算一律以 **token** 为单位（`engine/tokens.py` 估算），不再用字符数。
改这里就够了——工具实现在 tools.py，引擎在 engine/，主流程与桌面端在 tinycoder.py / desktop/。
本模块只放常量，不在 import 时读取凭据或构造模型（见 config/settings.py）。
"""

# ---------------------------------------------------------------- 模型默认值

MODEL_NAME = "deepseek-flash"  # 设置里未指定模型名时的默认值

# ---------------------------------------------------------------- 工具限额

MAX_READ_CHARS = 20000  # read_file 单次返回的字符上限（工具返回值限额，仍按字符算）
MAX_RESULTS = 200  # grep / glob 的匹配条目上限
# grep / glob 不遍历。context 是引擎自己的落盘目录（工具输出、压缩快照），
# 不加进来模型会把刚落盘的大文件又搜回上下文
IGNORED_DIRS = {".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv", "context"}

DANGEROUS_TOOLS = {"bash", "write_file", "edit_file", "delete"}  # 执行前需要用户审批的工具

# ---------------------------------------------------------------- 联网搜索（web_search）

WEB_SEARCH_PROVIDER = "auto"  # 搜索后端：auto（有 key 用 tavily，否则 duckduckgo）/ duckduckgo / tavily
WEB_SEARCH_ENDPOINTS = {
    "duckduckgo": "https://html.duckduckgo.com/html/",  # 免费、无需密钥
    "tavily": "https://api.tavily.com/search",  # 需要 TAVILY_API_KEY（设置里的 search_api_key）
}
WEB_SEARCH_USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) tinycoder/1.0"
WEB_SEARCH_MAX_RESULTS = 5  # 默认返回条数
WEB_SEARCH_MAX_RESULTS_LIMIT = 10  # 单次返回条数的硬上限（模型要更多也截到这个数）
WEB_SEARCH_SNIPPET_CHARS = 400  # 单条结果摘要的截断长度
WEB_SEARCH_MAX_CHARS = 4000  # 整个 web_search 返回值送给模型的字符上限
WEB_SEARCH_TIMEOUT = 15  # HTTP 请求超时（秒）

# ---------------------------------------------------------------- 记忆库（Markdown）

MEMORY_DIR = ".tinycoder"  # 相对工作区
MEMORY_FILE = ".tinycoder/memory.md"  # 相对工作区
MEMORY_SOFT_LIMIT = 8000  # 全量注入不设硬上限；超过这个字符数就在 prompt 里提醒模型精简

# ---------------------------------------------------------------- 会话与设置

SESSION_DIR_NAME = "sessions"  # <工作区>/.tinycoder/sessions/<id>.json
SESSION_VERSION = 1  # 会话文件格式版本
TITLE_MAX_CHARS = 40  # 会话标题取首条用户消息的截断长度

# ---------------------------------------------------------------- 会话主循环

MAX_ACTIVATION_TURNS = 25  # 单次激活（activation）最多允许的大模型调用轮数；到达后中止并提示，循环保持存活

# ---------------------------------------------------------------- 任务计划（write_todos）

TODO_PENDING = "未完成"
TODO_ACTIVE = "正在进行"
TODO_DONE = "已完成"
TODO_FAILED = "失败"
TODO_STATUSES = (TODO_PENDING, TODO_ACTIVE, TODO_DONE, TODO_FAILED)
# 模型偶尔会写英文状态，统一映射回中文四态（未知值按未完成处理）
TODO_STATUS_ALIASES = {
    "pending": TODO_PENDING,
    "todo": TODO_PENDING,
    "not_started": TODO_PENDING,
    "未开始": TODO_PENDING,
    "in_progress": TODO_ACTIVE,
    "in-progress": TODO_ACTIVE,
    "doing": TODO_ACTIVE,
    "started": TODO_ACTIVE,
    "进行中": TODO_ACTIVE,
    "completed": TODO_DONE,
    "complete": TODO_DONE,
    "done": TODO_DONE,
    "finished": TODO_DONE,
    "完成": TODO_DONE,
    "failed": TODO_FAILED,
    "error": TODO_FAILED,
    "blocked": TODO_FAILED,
    "失败": TODO_FAILED,
}
TODO_MAX_ITEMS = 50

# ---------------------------------------------------------------- 上下文窗口（token 预算）

MAX_INPUT_TOKENS = 1_000_000  # 模型单次请求能接受的最大输入 tokens（DeepSeek 1M 窗口）
CONTEXT_TRIGGER_RATIO = 0.8  # 输入占用达到窗口的这个比例就触发压缩（800_000 tokens）
CONTEXT_TARGET_RATIO = 0.5  # 压缩目标水位：压到这个比例以内，避免「压完立刻又超」（500_000 tokens）

MAX_HISTORY_TOKENS = int(MAX_INPUT_TOKENS * CONTEXT_TARGET_RATIO)  # 窗口裁剪预算（默认取目标水位）
MAX_HISTORY_TURNS = 0  # 轮数硬上限；0 = 不限制，只由 token 阈值触发压缩

# ---------------------------------------------------------------- token 估算（engine/tokens.py 用）

TOKEN_PER_CJK_CHAR = 1.0  # 中文/日文/全角符号：1 字符约 1 token
TOKEN_PER_OTHER_CHAR = 0.25  # ASCII、代码、空白：约 4 字符 1 token
TOKENS_PER_MESSAGE_OVERHEAD = 4  # 每条消息的固定开销（role、分隔符）
TOKEN_ESTIMATE_MARGIN = 1.1  # 全局安全边际：宁可高估，避免真超窗被 API 拒绝

# ---------------------------------------------------------------- 短期记忆（会话窗口 + 自动摘要）

ENABLE_SUMMARY = True  # 总开关：关掉自动摘要（窗口外的旧消息直接丢弃，不再调用模型压缩）

MAX_SUMMARY_TOKENS = 16000  # 摘要本身的上限，每步随 system prompt 注入
MAX_SUMMARY_INPUT_TOKENS = 60000  # 一次摘要调用的输入上限：已有摘要 + 新挤出的对话合计 ≤ 这个 token 数
SUMMARY_OUTPUT_MARGIN_TOKENS = 2000  # prompt 里让模型少写这么多，硬截断只作兜底，免得把要点拦腰切断
SUMMARY_MIN_INPUT_TOKENS = 6000  # 扣掉已有摘要后留给新对话的保底预算，防止摘要越长分给新对话的越少
SUMMARY_PER_MESSAGE_MIN_TOKENS = 400  # 单条消息最少留这么多 tokens（条数极多时不再往下压）
SUMMARY_PER_MESSAGE_MAX_TOKENS = 4000  # 单条消息最多占这么多 tokens（条数很少时也不整条塞进去）

SUMMARY_PROMPT = (
    "你负责把编程助手与用户的历史对话压缩成要点摘要，供后续对话继续使用。\n"
    "必须保留：用户的目标与偏好、已确认的结论与决定、改动或查看过的文件路径、"
    "已经执行过的关键操作与其结果、尚未完成的事项。\n"
    "可以丢弃：寒暄、被推翻的方案、重复的尝试过程。\n"
    "只输出纯文本要点列表，不超过 {limit} tokens，不要编造对话里没出现过的内容。"
)

# ---------------------------------------------------------------- 工具输出落盘（context/tools_context/）

TOOL_OUTPUT_TOKEN_LIMIT = 20_000  # 单个工具输出超过这个 token 数就落盘，上下文只留概述+路径+前几行
TOOL_OUTPUT_PREVIEW_LINES = 10  # 上下文里保留的工具输出前几行
TOOL_OUTPUT_PREVIEW_LINE_CHARS = 200  # 预览行单行最多保留多少字符
TOOL_OUTPUT_HARD_MAX_CHARS = 2_000_000  # 落盘内容的绝对字符上限（防失控命令把磁盘/内存打爆）

# ---------------------------------------------------------------- OpenSpec 集成（只读，走 CLI --json）

OPENSPEC_DIR_NAME = "openspec"  # 项目根下的 openspec/ 目录（含 config.yaml / specs / changes）
OPENSPEC_CLI = "openspec"  # CLI 命令（npm 包 @fission-ai/openspec）；测试里可换成假命令
OPENSPEC_TIMEOUT = 20  # 单次 CLI 调用超时（秒）
OPENSPEC_MAX_CHARS = 6000  # 工具返回值送给模型的字符上限（参考 WEB_SEARCH_MAX_CHARS）
OPENSPEC_CACHE_TTL = 30.0  # 列出变更/规格的结果缓存秒数（CLI 是 node 脚本，一次约 1~2 秒）
OPENSPEC_SCENARIO_LIMIT = 6  # show 渲染时每个需求最多列几个场景
OPENSPEC_SCENARIO_CHARS = 400  # 单个场景文本的截断长度
OPENSPEC_PROMPT_ENABLED = True  # 总开关：关掉后 system prompt 不再注入 OpenSpec 段
OPENSPEC_PROMPT_CHARS = 1200  # system prompt 里 OpenSpec 段的字符上限（越省越好）
OPENSPEC_PROMPT_ITEMS = 4  # prompt 里最多列几个活动变更 / 规格

# ---------------------------------------------------------------- 上下文产物目录（相对工作区根目录）

CONTEXT_DIR_NAME = "context"  # <工作区>/context
TOOLS_CONTEXT_DIR_NAME = "context/tools_context"  # 需求二：超限工具输出原文
LLM_CONTEXT_DIR_NAME = "context/llm_context"  # 需求三：被压缩移出窗口的对话原文快照
CONTEXT_SNAPSHOT_PROMPT_LIMIT = 4  # system prompt 里最多列几条快照路径
CONTEXT_SNAPSHOT_KEEP = 20  # 会话状态里最多保留几条快照路径

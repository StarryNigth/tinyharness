# TinyCoder

一个极简的 AI 编程助手：基于 LangGraph 的 ReAct 风格 Agent，代码按功能分包——`config/`（配置与设置）、
`engine/`（Agent 引擎）、`tools/`（全部工具）、`integrations/`（OpenSpec 集成）、`session/`（会话持久化与界面无关的交互逻辑）、
`cli/`（终端入口，`python -m cli`）、`host/`（桌面端本地 Python Host）与 `desktop/`（Electron + React 桌面端）。
它把大模型（DeepSeek）和 19 个工具（14 个工作工具：9 个本地工具 + 1 个联网搜索 + 4 个 OpenSpec 只读工具；5 个委派管理工具）连接起来，采用**父子 Agent 框架**：
主 Agent 只负责总体规划、任务委派和与用户交流，具体工作交由拥有独立上下文、异步运行的角色子 Agent（`researcher` / `implementer` / `verifier` / `spec-writer`）完成，支持同步等待摘要返回或异步 `<task-notification>` 通知回传；每个打开的会话由一个持久主循环（`engine/loop.py`）驱动，用户消息排队、激活终止与通知唤醒都有明确语义。
用会话窗口支撑多轮对话、用自动摘要控制上下文长度，并用 Markdown 记忆库跨会话记住用户偏好和项目约定。

## 功能特性

- 用 LangGraph 构建 `llm_call` -> `tool_node` 循环，由模型自行决定调用工具还是结束对话
- 会话级持久主循环（`engine/loop.py`）：每个打开的会话由一个 `SessionLoop` 驱动，等待用户消息队列与子 Agent 通知队列；每次事件启动一次**激活**（activation），在模型结束/达到 `MAX_ACTIVATION_TURNS`（默认 25，发出可见 `MaxTurnsReached` 提示）/用户 Stop 时终止并回到等待；激活运行期间用户消息仍可继续提交并按 FIFO 排队，Stop 只取消当前激活保留队列；循环不因委派或激活结束而退出，仅在会话/工作区切换、清空、删除或进程退出时销毁
- 通知队列与上下文保护：每次模型调用前复用压缩/截断/摘要/快照/大输出落盘（80% 触发、50% 目标）；待投递通知持久化在 `SessionState.pending_notifications`，模型调用成功后才确认、失败/取消则释放重试，空闲时通知会自动唤醒主循环产生汇总回复
- 父子 Agent 框架（`engine/subagents.py`）：主 Agent 只绑定 `write_todos`、`remember`、`delegate_task`（同步）/ `start_delegation`（异步）与 `update_delegation` / `cancel_delegation` / `list_delegations`，不直接读写文件或执行命令；4 个内置子 Agent 角色按**最小必要工具**授权：
  - `researcher`：核心 `read_file`、`grep`、`glob`、`web_search`；可选 `openspec_list` / `openspec_show` / `openspec_validate`
  - `implementer`：核心 `read_file`、`grep`、`glob`、`write_file`、`edit_file`；可选 `delete` / `bash` / `write_todos`
  - `verifier`：核心 `bash`、`read_file`、`grep`、`glob`；可选 `write_file` / `edit_file`（补测试）与 `openspec_validate`
  - `spec-writer`：核心 4 个 OpenSpec 工具 + `read_file`/`grep`/`glob`/`write_file`/`edit_file`；可选 `bash`
  - 每个委派是独立子 Agent 实例：独立消息/摘要/上下文预算与状态记录（`queued` / `running` / `waiting_approval` / `completed` / `failed` / `cancelled`）；`delegate_task` 在当前激活内等待并返回结果摘要（status/summary/error），`start_delegation` 立即返回 `task_id` 并在完成时写入 `<task-notification>` 通知队列，主 Agent 看不到子 Agent 内部对话
  - 主 Agent 可随时增加/更新（在子 Agent 下一次模型调用前送达）/取消委派并查询状态；取消激活会取消同步子 Agent 及其挂起审批，异步委派继续运行；取消子 Agent 会停止其模型输出与工具执行并把挂起审批按取消处理；写工具按工作区串行化；委派记录随会话持久化，重启后未结束记录按 `failed(interrupted)` 恢复
- 内置工作工具（全部定义在 `tools/__init__.py`；5 个委派工具由 `engine/subagents.py` 为主 Agent 动态构建）：

  | 工具 | 说明 |
  | --- | --- |
  | `bash` | 执行 shell 命令（30 秒超时） |
  | `read_file` | 按行号读取文本文件，支持 `offset` / `limit`（默认 1 / 300 行） |
  | `write_file` | 创建或覆盖文本文件（自动建目录） |
  | `edit_file` | 精确字符串替换，支持 `replace_all` |
  | `grep` | 正则搜索文件内容，可用 `include` 过滤文件名，最多返回 200 条 |
  | `glob` | 按 glob 模式查找文件，最多返回 200 条 |
  | `delete` | 删除文件，或递归删除目录 |
  | `web_search` | 联网搜索，返回结果的标题 / URL / 摘要（默认 5 条、最多 10 条；后端 DuckDuckGo 免密钥，或配了 Key 的 Tavily） |
  | `openspec_list` | 列出 OpenSpec 活动变更（含任务完成度）；`specs=True` 时列已有规格（含需求条数） |
  | `openspec_show` | 看某个 change / spec 的详情（需求与 WHEN/THEN 场景） |
  | `openspec_validate` | 校验变更与规格格式（不给 `name` 校验全部），返回通过数与问题列表 |
  | `openspec_instructions` | 查看某个 artifact（proposal / specs / design / tasks）该写什么、写到哪 |
  | `remember` | 把一条长期记忆追加到 `.tinycoder/memory.md`（自动去重） |
  | `write_todos` | 制定/更新任务计划（待办清单），整体覆盖写入 |
  | `delegate_task` | 仅主 Agent：同步委派——运行子 Agent 直到完成，把结果摘要（status/summary/error）作为工具结果返回，主模型可在同一激活中继续 |
  | `start_delegation` | 仅主 Agent：异步委派——立即返回 `task_id`，后台执行；完成后通过 `<task-notification>` 通知主循环 |
  | `update_delegation` | 仅主 Agent：更新未结束子任务的指令，在子 Agent 下一次模型调用前送达 |
  | `cancel_delegation` | 仅主 Agent：取消子任务（停止其模型输出与工具执行，挂起审批按取消处理） |
  | `list_delegations` | 仅主 Agent：列出所有子任务的角色、状态、授予工具与结果摘要 |

- 任务计划：模型用 `write_todos` 维护待办清单，存在对话状态里、每轮注入 system prompt，不受窗口裁剪影响
- 短期记忆（会话窗口）：进程内的 `history` 列表支撑多轮会话；预算一律按 **token** 计（`engine/tokens.py` 估算，带 1.1 安全边际），窗口按模型 1M 输入上限（`MAX_INPUT_TOKENS`）标定，**不限制轮数**
- 自动摘要：输入占用达到窗口 80%（`CONTEXT_TRIGGER_RATIO`）时（每轮结束后**以及**一轮内的每次模型调用前）把被挤出去的旧对话压缩到 50% 水位（`CONTEXT_TARGET_RATIO`），摘要随 system prompt 注入
- 压缩留痕：压缩前先把被移出窗口的**原文**写成 Markdown 快照放到 `<工作区>/context/llm_context/`，路径进事件、面板与下一次的 system prompt（模型可以用 `read_file` 回查）
- 大工具输出落盘：单个工具输出超过 20000 tokens（`TOOL_OUTPUT_TOKEN_LIMIT`）时，原文写到 `<工作区>/context/tools_context/`，上下文里只留「路径 + 一句概述 + 前 10 行」，不会一次撑爆窗口
- Markdown 记忆库：`.tinycoder/memory.md` 纯文本，全文注入 system prompt，跨会话长期生效
- 输出解码兼容 Windows 代码页以及 WSL 的 UTF-16 输出
- 联网搜索：`web_search` 只用标准库 `urllib` 实现（不引入新依赖），默认走免密钥的 DuckDuckGo HTML 接口，配置了 `TAVILY_API_KEY`（或在设置里填「搜索 Key」）后自动切到 Tavily；只读操作，**不需要审批**
- OpenSpec 集成（`integrations/openspec.py`）：项目是 OpenSpec 仓库时，自动把「活动变更 + 已有规格」摘要注入 system prompt，并给模型 4 个只读工具（`openspec_list` / `openspec_show` / `openspec_validate` / `openspec_instructions`）读取规格与校验格式；调用的是已安装的 `openspec` CLI 的 `--json` 输出，**零新依赖**、**只读免审批**，CLI 缺失或不是 OpenSpec 项目时静默降级（工具返回 `Error:` 文本，prompt 不提）
- 读取与搜索结果有上限（`MAX_READ_CHARS`、`MAX_RESULTS`，均在 `config/config.py`），避免撑爆模型上下文
- 桌面端（`desktop/` + `host/`）：Electron 外壳 + React/TypeScript 界面 + 本地 Python Host（FastAPI + SSE）——Welcome 窗口（API Key 引导）、三栏主窗口（左侧可展开工作区树：显式「新建工作区」、每个工作区独立的「+」新建会话与会话列表；中间流式 Markdown 聊天、无「你」标签的用户气泡、排队消息标记与子 Agent 委派卡片；右侧四态任务计划面板）、斜杠命令候选浮层、三档权限模式与审批弹窗（diff 预览）、模型配置管理（多模型配置、每个配置独立推理强度 默认/低/中/高、Key 掩码/显示、Base URL）、模型自动生成会话标题（失败/未生成显示「新会话」）、记忆库/上下文三标签对话框、浅/深/跟随系统主题、托盘与关闭到托盘、运行中退出确认、未签名 NSIS 安装包；Host 接口说明见 [`host/README.md`](host/README.md)

## 快速开始

### 环境要求

- Python 3.10 及以上
- 依赖：`langchain`、`langgraph`、`python-dotenv`（开发测试需要 `pytest`，见 `requirements.txt`）；桌面端 Host 需要 `requirements-desktop.txt`（fastapi、uvicorn、httpx、pyinstaller）
- 桌面端开发/打包需要 Node.js 20+ 与 npm
- 可选：OpenSpec 集成需要命令行工具 `openspec`（`npm install -g @fission-ai/openspec`）；不装则只有 OpenSpec 相关功能不可用

### 安装与启动

1. 安装依赖

   ```
   pip install -r requirements.txt        # langchain / langgraph / python-dotenv / pytest
   npm install -g @fission-ai/openspec    # 可选：要用 OpenSpec 集成才装
   ```

2. 配置环境变量：复制根目录的 `.env.example` 为 `.env` 并填写真实值（或设为系统环境变量）。`.env` 已被 `.gitignore` 忽略，**不要提交**

   ```
   DEEPSEEK_API_KEY=你的密钥
   DEEPSEEK_API_URL=https://api.deepseek.com
   TAVILY_API_KEY=可选的联网搜索密钥（不填则用免密钥的 DuckDuckGo）
   ```

   > 仓库只提交占位模板 `.env.example`（已被 `.gitignore` 白名单放行），真实密钥只写在本机 `.env`、环境变量或 `~/.tinycoder/config.json`（仓库外）。提交前可用 `git status` / `git diff --cached` 确认没有 `.env`、会话文件或密钥文件被暂存。

3. 启动终端版

   ```
   python -m cli
   ```

4. 在 `> ` 提示符下输入需求，例如：查看项目结构并解释 `cli/app.py` 的实现

   终端版采用主/子 Agent 分工与持久会话循环：主 Agent 只负责总体任务规划、委派与和用户交流，具体的读写文件、执行命令、调研与规格文档工作委派给子 Agent（`researcher` / `implementer` / `verifier` / `spec-writer`）。子 Agent 创建、更新、完成时会打印 `[子Agent] ...` 生命周期提示（task id、角色、标题、状态）。异步子 Agent 完成时，即使 `> ` 提示符在等待也会自动触发一次主循环激活并打印主 Agent 的汇总回复；激活运行期间输入的消息会排队并在当前激活结束后依次处理；Stop/Ctrl+C 退出会取消当前激活、同步子 Agent 与后台委派并关闭会话循环。`/clear` 清空会话状态与委派记录但保持循环运行。

### 启动桌面端（开发）

1. 安装 Python 桌面端依赖：

   ```
   pip install -r requirements-desktop.txt
   ```

2. 安装前端依赖并启动（Vite 开发服务器 + Electron；Electron 会自动启动 Python Host）：

   ```
   cd desktop
   npm install
   npm run dev
   ```

   - 默认使用 PATH 上的 `python` 启动 Host；需要指定解释器时设置环境变量 `TINYCODER_PYTHON`（例如指向项目 venv 的 `python.exe`）。
   - 首次运行若未配置 API Key，会先显示 Welcome 窗口，填写后进入主窗口。
   - 应用数据：壳设置与日志在 Electron `userData`（`logs/host.log`），业务设置与会话仍在 `~/.tinycoder/config.json` 与 `<工作区>/.tinycoder/sessions/`。

3. 构建与打包（Windows，未签名 NSIS 安装包）：

   ```
   npm run icons        # 重新生成 logo 与 ico 图标（仓库已包含产物）
   npm run build        # 渲染端 + Electron 主进程
   npm run dist:host    # PyInstaller 打包 Host 到 desktop/resources/host
   npm run dist         # 以上全部 + electron-builder 生成 release/TinyCoder-Setup-<version>.exe
   ```

   - `npm test` 运行渲染端/主进程逻辑的 Vitest 单元测试；`npm run typecheck` 做 TypeScript 类型检查。
   - 国内网络下载 Electron 二进制可设置 `ELECTRON_MIRROR=https://npmmirror.com/mirrors/electron/`。

### 斜杠命令

| 命令 | 说明 |
| --- | --- |
| `/help`（或 `/h`、`/?`） | 列出全部斜杠命令 |
| `/exit`（或 `/quit`） | 退出 |
| `/clear` | 清空会话窗口、摘要与任务计划（记忆库保持不变） |
| `/todos` | 打印当前任务计划 |
| `/memory` | 打印当前记忆库内容 |
| `/summary` | 打印当前的旧对话摘要 |
| `/history` | 打印会话窗口的消息条数、估算 tokens、占窗口百分比、触发线、摘要长度与最近一次压缩快照路径 |
| `/openspec` | 打印 OpenSpec 状态：根目录、活动变更（含任务完成度）、规格清单、`validate --all` 校验结果 |

## 代码结构

依赖方向是单向的：`cli/` → `engine/` → `tools/` → `config/`；`engine/` 与 `tools/` 还会引用 `integrations/openspec.py`，`session/` 复用 `engine/` 与 `config/`；配置里不引用工具，工具不引用 UI。

| 文件 | 职责 |
| --- | --- |
| `config/config.py` | 常量配置：模型默认名（`MODEL_NAME`）、工具限额（`MAX_READ_CHARS` / `MAX_RESULTS` / `IGNORED_DIRS`）、危险工具集合（`DANGEROUS_TOOLS`）、记忆库路径（`MEMORY_DIR` / `MEMORY_FILE` / `MEMORY_SOFT_LIMIT`）、会话常量（`SESSION_DIR_NAME` / `SESSION_VERSION` / `TITLE_MAX_CHARS`）、会话主循环上限（`MAX_ACTIVATION_TURNS`）、待办常量（`TODO_*`）、OpenSpec 集成（`OPENSPEC_*`）、上下文窗口与 token 预算（`MAX_INPUT_TOKENS` / `CONTEXT_TRIGGER_RATIO` / `CONTEXT_TARGET_RATIO` / `MAX_HISTORY_*` / `TOKEN_*` / `MAX_SUMMARY_*` / `SUMMARY_*`）、工具输出落盘（`TOOL_OUTPUT_*`）、上下文产物目录（`CONTEXT_*_DIR_NAME`）以及 `SUMMARY_PROMPT`。不在 import 时读取凭据或构造模型 |
| `integrations/openspec.py` | OpenSpec 集成（只读，纯 stdlib + 外部 `openspec` CLI）：`find_root`（向上找最近的 openspec 项目根）、`cli_command`（`shutil.which` 解析 `OPENSPEC_CLI`）、`run_cli`（统一超时 / 非零退出 / 解码 / 错误抠取）、`list_changes` / `list_specs`（带 TTL 缓存）/ `show_item` / `validate_all` / `validate_item` / `change_status` / `instructions`、纯渲染函数 `render_changes` / `render_specs` / `render_show` / `render_validate` / `render_status` / `render_instructions`、组合视图 `render_context`（system prompt 段）/ `render_overview`（`/openspec` 命令），以及 `clear_cache` |
| `config/settings.py` | 用户设置：`ModelProfile`（id / model_name / api_key / base_url / reasoning_effort default/low/medium/high）与 `AppSettings`（models / active_model_id + 搜索/最近工作区/主题/审批模式，旧版 `api_key`/`api_url`/`model_name` 为映射到活动配置的兼容属性）、`load_settings` / `save_settings`（`~/.tinycoder/config.json` 同时写旧版镜像字段，旧单模型配置自动迁移，非法推理强度/主题/权限回退默认）、`resolve_settings`（活动配置空值回退环境变量/.env，未知 active id 回退首个配置）、`resolve_search_key`（设置 > `TAVILY_API_KEY`）、`build_model`（按活动配置构造，缺 key 抛 `MissingCredentialsError`，deepseek 名称用 deepseek provider、其它用 openai 兼容，传 `reasoning_effort`（仅低/中/高）与 `stream_usage=True`） |
| `engine/events.py` | 结构化事件 dataclass（`Token`、`MessageComplete`、`ToolStarted`、`ToolFinished`、`ApprovalRequested`（带 `task_id` 归属）、`TodosUpdated`、`CompactionNotice`、`SummaryUpdated`、`SummaryFailed`、`ErrorEvent`、`MaxTurnsReached`、`TurnCompleted`、`TurnCancelledEvent`、委派生命周期 `DelegationCreated`（含 `call_id` / `mode` / `created_at`）/ `DelegationUpdated` / `DelegationFinished`）、`EventBus`、`Hooks` / `RunHooks`（含 `task_id` / `write_lock` / `steer` / `notices` 与通知确认/释放回调 `on_notices_delivered` / `on_notices_released`）、`Decision` / `ApprovalRequest`（带 `task_id`）/ `TurnCancelled`、`current_tool_call_id` |
| `engine/workspace.py` | 工作区作用域（`ContextVar`）：`workspace_scope` / `get_workspace` / `resolve` / `memory_file` / `sessions_dir` / `context_dir` / `tools_context_dir` / `llm_context_dir`，不依赖进程 CWD |
| `engine/tokens.py` | token 估算（无 tokenizer 依赖）：`estimate_tokens`（CJK 约 1 token/字、其他约 0.25 token/字符、全局 ×1.1 安全边际）、`estimate_message_tokens`、`estimate_messages_tokens`、`estimate_tool_output_tokens`、`estimate_input_tokens`（system prompt + 工具 schema + 摘要 + 窗口消息） |
| `engine/context_store.py` | 上下文产物落盘：`maybe_offload_tool_output`（超 20000 tokens 写 `context/tools_context/`，返回「路径 + 概述 + 前 10 行」）、`dump_llm_context`（压缩原文写 `context/llm_context/` 的 Markdown 快照）、`summarize_tool_output`、`render_offloaded_output`、`render_snapshot_message` |
| `engine/prompt.py` | `build_system_prompt(..., orchestrator=False)`（主 Agent 额外注入编排/委派职责说明）与 `build_role_prompt(profile, workspace, summary, todos)`（子 Agent 角色提示，不注入主 Agent 的记忆/摘要/计划）；注入工作区、记忆库、摘要、压缩快照路径、OpenSpec 段、任务计划 |
| `engine/window.py` | 会话窗口与自动摘要（token 口径）：`_split_history`、`compact`、`summarize`（异步、失败返回错误信息）、`fold_after_turn`、`total_tokens`、`trigger_tokens` / `target_tokens`。达到 80% 才压缩、压到 50% 水位、压缩前落盘快照 |
| `engine/graph.py` | `build_graph(model, workspace, hooks, tool_list=None, tool_map=None, prompt_builder=None)` 工厂：`llm_call`（流式 `astream`、`Token`/`MessageComplete`、`steer` 追加指令、取消检查后取 `notices` 并在成功后确认/失败释放、按 `max_turns` 结束）、`tool_node`（未绑定工具报错、审批门带 `task_id`、按 `write_lock` 串行化写工具、支持异步工具、写入 `current_tool_call_id`、达上限发射 `MaxTurnsReached`）、`ensure_tool_pairs`、`make_preview` |
| `engine/runner.py` | `run_turn` / `run_turn_sync`：事件总线、取消（外部任务取消向上传播）、异常回滚、轮末折叠、最终 `SessionState`；支持 `user_text=None` 恢复/通知激活、`max_turns` 与通知确认/释放；支持传入 `runtime`（主 Agent 用编排工具集）或子 Agent 参数（`tools` / `tools_map` / `prompt_builder` / `write_lock` / `turn_id` / `task_id` / `steer` / `bus`） |
| `engine/loop.py` | `SessionLoop` 与 `Activation`：会话级持久主循环（用户消息 FIFO 队列、通知唤醒、每次一个激活、Stop 取消当前激活保留队列、缺少凭据暂停/恢复、`close()` / `close_now()` 销毁循环并清理队列） |
| `engine/serialization.py` | `SessionState` ↔ JSON（`message_to_dict` / `messages_from_dict`）、`title_from_messages`、`SessionFormatError`、委派记录持久化与 `normalize_delegation`（非终态载入为 `failed/interrupted`、`call_id`/`mode`/`elapsed_ms`/tokens/`steps` 默认值）、`pending_notifications` / `normalize_notification`；标题按原样保存（空串允许，旧版 `新会话` 字面量载入时还原为空以便生成标题）；`context_snapshots` / `delegations` / 通知队列向后兼容（旧文件缺字段按空读） |
| `engine/title.py` | `generate_title(model, first_question, max_chars=16)` / `normalize_title`：模型根据首条用户问题生成简短会话标题，清理空白/引号/标点并截断，异常或空结果返回空串（UI 显示「新会话」） |
| `engine/state.py` | `SessionState`（含 `context_snapshots`、`delegations`、`pending_notifications`）、`TurnResult` 与委派状态常量（`DELEGATION_STATUSES` / 活动/终态/中断错误） |
| `engine/subagents.py` | 父子 Agent 运行时：`RoleProfile` / `ROLE_PROFILES`（researcher / implementer / verifier / spec-writer 与核心/可选工具池）、`validate_grant`、`SubagentRuntime`（`delegate` / `run_and_wait` / `update` / `cancel` / `list_delegations` / `take_notifications` / `ack_notifications` / `release_notifications` / `has_pending_notifications` / `clear_pending_notifications` / `sync_into_state` / `restore_from_state` / `cancel_all` / `close` / `main_tools`）、`<task-notification>` 渲染、同步摘要 `format_result_digest`、按工作区写锁与委派生命周期事件 |
| `tools/__init__.py` | 所有工具：`bash`、`read_file`、`write_file`、`edit_file`、`grep`、`glob`、`delete`、`web_search`、`openspec_list`、`openspec_show`、`openspec_validate`、`openspec_instructions`、`remember`、`write_todos`，以及 `_decode`、`load_memory`、`normalize_todos`、`render_todos`、`run_bash_async`（可取消）、`resolve_search_provider`、`render_search_results`（搜索结果渲染）、注册表 `tools` / `tools_map`。相对路径按当前工作区解析 |
| `cli/app.py`、`cli/__main__.py` | 终端入口（`python -m cli`）：单一持久 asyncio 事件循环上的 `SessionLoop` 与后台输入读取（用户消息入队，通知自动触发激活并打印主回复），每会话一个 `SubagentRuntime`，`TerminalPrinter` 事件适配（含 `MaxTurnsReached` 提示）与 `format_delegation_notice` 生命周期提示，退出时销毁循环并取消活动委派 |
| `session/storage.py` | 会话持久化 `SessionRepository`：`list_sessions` / `load` / `save`（原子写）/ `delete`，文件在 `<工作区>/.tinycoder/sessions/<id>.json`（CLI 与 Host 共用，目录已被 `.gitignore` 忽略） |
| `session/workspaces.py` | 最近工作区列表规范化：`add_workspace`（移到最前、按路径键去重、上限 10）、`normalize_workspaces`（去重、限量、丢弃不存在的目录） |
| `session/permissions.py` | 权限模式：`PERMISSION_LABELS`（每次询问 / 工作区内修改 / 全部自动允许）、`make_auto_approve(mode, workspace)`（`workspace` 模式仅放行工作区内 `write_file`/`edit_file`/`delete`）、`is_within_workspace` |
| `session/commands.py` | 斜杠命令清单与纯逻辑（CLI/Host/桌面端共用，不依赖 GUI 框架）：`SlashCommand`、`DESKTOP_COMMANDS`（/help /clear /todos /summary /history /memory /openspec /settings）、`command_token`、`match_commands`（前缀匹配候选）、`parse_command`（整段正好是命令名）、`render_command_help` |
| `session/context_info.py` | `context_usage(state, workspace)`：与压缩判定同口径的上下文占用估算（基础 system prompt（含 OpenSpec 段）+ 摘要 + 工具 schema + 窗口消息） |
| `host/` | 桌面端本地 Python Host（`python -m host`）：`__main__.py`、`server.py`（路由/认证/SSE）、`service.py`（每会话 `SessionLoop` + `SubagentRuntime`，`/api/turns` 入队、`turn_started` 激活事件、通知触发激活、同步子 Agent 随激活取消、会话/工作区切换与退出时清理循环/委派）、`model.py`（`AppModel` 切片模型）、`broadcast.py`、`serialization.py`、`build.py`；详见 `host/README.md` |
| `desktop/` | Electron + React + TypeScript 桌面端：`electron/`（主进程 main/preload/host/shellSettings）、`src/`（React 界面、store、API、组件与单元测试）、`resources/`（logo 与图标）、`scripts/`（dev/build/render-icons/smoke 脚本）；`package.json` 见 npm 脚本 |
| `tests/` | 引擎、工具与 Host 单元测试（`pytest tests/`），`fake_model.py` 提供 `FakeModel` 与按消息路由的 `RouterModel`；`test_subagents.py` 覆盖角色授权/异步/隔离/更新取消/写锁/持久化，`test_host_api.py` 覆盖 Host 接口与委派透传，`test_cli.py` 覆盖 CLI 提示与退出清理 |

```
tinyharness/
  cli/                    # 终端入口：app.py（斜杠命令 + 事件适配 + 交互循环）、__main__.py（python -m cli）
  engine/                 # Agent 引擎：events / workspace / prompt / tokens / context_store / window / graph / runner / loop / serialization / state / subagents
  tools/                  # 全部工具与注册表（__init__.py，按工作区解析路径）
  integrations/           # 外部集成：openspec.py（只读：调 openspec CLI + 渲染）
  session/                # 界面无关的会话支撑：storage / workspaces / permissions / commands / context_info
  host/                   # 桌面端本地 Python Host：__main__ / server / service / serialization / build.py
  desktop/                # Electron + React 桌面端：electron/（主进程与 preload）、src/（界面）、resources/（logo 与图标）、scripts/
  requirements-desktop.txt # 桌面端 Host 依赖（fastapi / uvicorn / httpx / pyinstaller）
  config/
    config.py             # 常量配置（模型默认名、限额、预算、危险工具、会话/摘要/OpenSpec 常量）
    settings.py           # 用户设置持久化与环境变量回退、模型构造
  tests/                  # pytest 单元测试与假模型
  context/                # 运行期产物（tools_context / llm_context），已在 .gitignore
  openspec/               # OpenSpec 仓库自己的目录（config.yaml / specs / changes）——被集成的对象
  .env.example            # 环境变量占位模板（可提交，不含真实密钥）
  .env                    # 本机环境变量（API 密钥与地址，已被 .gitignore 忽略，不要提交）
  .gitignore              # 忽略密钥、.env、会话文件、上下文产物与构建产物
  .tinycoder/memory.md    # Markdown 记忆库（首次 remember 时自动创建）
  .tinycoder/sessions/    # 会话文件（按工作区存放，由 session/storage.py 读写，已被 .gitignore 忽略）
  README.md
```

## 密钥与隐私安全

- **真实密钥只放本机**：`DEEPSEEK_API_KEY`、`TAVILY_API_KEY` 等只写入 `.env`、系统环境变量或 `~/.tinycoder/config.json`（用户目录，不在仓库内）；桌面端设置里的 API Key 同样只保存在 `~/.tinycoder/config.json`。
- **`.gitignore` 拦截**：`.env` / `.env.*`（仅白名单放行占位模板 `.env.example`）、`*.pem` / `*.key` / `*.p12` / `*.pfx` 等证书、`credentials*.json` / `service-account*.json`、`.netrc` / `.npmrc` / `.pypirc`、`.tinycoder/config.json`、`.tinycoder/sessions/`、`context/`、`*.log`、`node_modules/`、桌面端构建产物与 `.smoke*` 冒烟目录均被忽略。
- **代码侧的密钥约束**：`config/` 不在 import 时读取凭据或构造模型；密钥不写入会话文件、日志或错误提示（错误信息只提示「未配置 API Key」）；Host 的随机访问 token 只经环境变量传入、保存在 Electron 主进程内存中，渲染进程拿不到；本机 Host 只绑定 `127.0.0.1` 并校验 `X-TinyCoder-Desktop-Token`。
- **提交前自检**：首次初始化仓库后执行 `git status --ignored` 或 `git ls-files` 确认 `.env`、`.tinycoder/sessions/`、`context/`、`desktop/.smoke*/`、`desktop/release/`、`desktop/resources/host/` 都不在待提交列表里；如曾误提交密钥，立即在服务商处吊销并轮换，仅删除文件不足以消除 git 历史中的记录。
- 对话内容、工具输出原文（`context/tools_context/`）与压缩快照（`context/llm_context/`）可能包含敏感信息，均已列入 `.gitignore`。

## 任务计划（待办清单）

模型用 `write_todos` 维护一份计划，适合「需要多次工具调用才能做完」的多步骤任务。

| | 说明 |
| --- | --- |
| 存放位置 | 对话状态 `TinyCoderState["todos"]`（不进消息窗口，因此不受裁剪影响） |
| 注入方式 | 每轮通过 `build_system_prompt()` 拼进 system prompt，模型随时知道进度 |
| 写入语义 | **整体覆盖**：每次调用都要传完整列表，不是增量更新 |
| 单项字段 | `name`（唯一，用来标识任务）、`description`、`status`（`未完成` / `正在进行` / `已完成` / `失败`） |
| 校验规则 | `normalize_todos()` 负责规整：非法 JSON、非数组、超过 `TODO_MAX_ITEMS`（50）、缺 `name`、`name` 重复都会返回错误并**保留原计划** |
| 状态别名 | 模型写 `pending` / `in_progress` / `done` / `failed` / `error` / `blocked` 等会被 `TODO_STATUS_ALIASES` 映射回中文四态，未知值按 `未完成` 处理 |
| 渲染 | `render_todos()` 输出带 `✓`（已完成）/ `~`（正在进行）/ `×`（失败）/ `○`（未完成）标记与四类计数汇总的清单，工具返回值、`/todos` 与桌面端面板复用同一状态口径 |
| 生命周期 | 随进程存在；`/clear` 会一并清空 |

`tool_node` 里特殊的处理：只有 `normalize_todos()` 校验通过时，才把规整后的列表写进 `state["todos"]`，所以校验失败时工具返回 `Error:` 且原计划不变。

## 记忆库

| 项目 | 说明 |
| --- | --- |
| 位置 | `.tinycoder/memory.md`（建在**当前工作目录**，因此记忆是按项目隔离的） |
| 写入 | `remember` 工具追加 `- 条目`，整条内容会折叠空白并自动去重；文件第一次创建时自动写 `# Memory` 标题 |
| 读取 | `load_memory()` 每次拼 system prompt 前重新读盘，全文注入、不截断 |
| 清理 | `MEMORY_SOFT_LIMIT = 8000` 字符：只是「超过就在 prompt 里提醒模型用 `edit_file` 精简」，不做硬截断 |
| 维护 | 就是普通 Markdown 文件，可以直接用编辑器看、用 `git` 管、用 `delete` 删 |

## 联网搜索（web_search）

模型需要最新信息（库的当前版本与用法、报错的解决办法、官方文档）时可以自己联网查。工具只用标准库 `urllib` 实现，不引入新依赖。

| 项目 | 说明 |
| --- | --- |
| 入参 | `query`（关键词）、`max_results`（默认 `WEB_SEARCH_MAX_RESULTS = 5`，超过 `WEB_SEARCH_MAX_RESULTS_LIMIT = 10` 会被截到 10） |
| 返回 | 纯文本：序号 + 标题 + URL + 摘要（每条摘要截到 `WEB_SEARCH_SNIPPET_CHARS = 400`，整体截到 `WEB_SEARCH_MAX_CHARS = 4000`） |
| 后端 | `WEB_SEARCH_PROVIDER = "auto"`：有搜索密钥用 Tavily（`https://api.tavily.com/search`），否则用免密钥的 DuckDuckGo HTML 接口（`https://html.duckduckgo.com/html/`）；也可写死成 `duckduckgo` / `tavily` |
| 密钥 | 设置里的「搜索 Key」（`search_api_key`）> 环境变量 `TAVILY_API_KEY`；`config/settings.py` 的 `resolve_search_key()` 解析 |
| 超时 / 失败 | 单次请求 `WEB_SEARCH_TIMEOUT = 15` 秒；网络或解析异常一律返回 `Error: web_search failed (...)` 文本给模型，不中断 Agent 循环 |
| 审批 | 只读操作，不在 `DANGEROUS_TOOLS` 里，**不会弹窗**（但会展示在工具时间线里） |
| 提示词 | `engine/prompt.py` 里已告知模型可以用它，并要求引用结果时给出 URL |

## OpenSpec 集成（规格驱动开发）

[OpenSpec](https://github.com/Fission-AI/OpenSpec) 是「先写规格、再写代码」的 spec-driven 工作流：项目根有 `openspec/`
（`config.yaml`、`specs/<能力>/spec.md` 主规格、`changes/<变更名>/{proposal.md,design.md,tasks.md,specs/*/spec.md}` 变更提案，
已完成的变更进 `changes/archive/`）。TinyCoder 在**工作区是 OpenSpec 仓库**时自动接入，其他项目完全不受影响。

| 项目 | 说明 |
| --- | --- |
| 实现位置 | `integrations/openspec.py`（纯 stdlib + 外部 `openspec` CLI，**不加 Python 依赖**）；工具在 `tools/__init__.py`，注入在 `engine/prompt.py` / `engine/runner.py` |
| 前置条件 | 本机装过 CLI：`npm install -g @fission-ai/openspec`（Windows 上解析到 `openspec.CMD`，`shutil.which` 负责找）；命令名可用 `OPENSPEC_CLI` 改 |
| 根目录发现 | `find_root()` 从工作区**向上**找最近的 `openspec/`（`config.yaml` / `specs` / `changes` 任一存在即算），与 CLI 自己的 `root.source = nearest` 一致；CLI 的 cwd 用这个项目根，所以子目录里的工作区也能用 |
| system prompt | `render_context(workspace)` 生成一段紧凑摘要（根目录、活动变更与任务完成度、规格与需求条数、写变更的流程提示），**每轮开头只算一次**（`engine/runner.py` 的 `openspec_context()`，放进 `TinyCoderState["openspec"]` 由 `llm_call` 传给 `build_system_prompt(..., openspec=...)`），长度上限 `OPENSPEC_PROMPT_CHARS = 1200` |
| 只读工具 | `openspec_list`（活动变更 / `specs=True` 规格）、`openspec_show`（某个 change 或 spec 的需求与 WHEN/THEN 场景）、`openspec_validate`（`validate --all` 或单个）、`openspec_instructions`（artifact 该写什么、写到哪）；都不在 `DANGEROUS_TOOLS` 里，**免审批** |
| 写入怎么办 | **故意不做**写入类工具：写 `proposal.md` / `spec.md` / `tasks.md` 仍走 `write_file` / `edit_file`（照旧受审批、diff 预览与快照约束）；`openspec archive <name> -y` 这类状态变更用 `bash`（危险工具，需要审批）——模型在 prompt 提示下自己选 |
| 终端命令 | `/openspec` 打印根目录、活动变更（含完成度）、规格清单与 `validate --all` 结果（`render_overview()`） |
| 渲染 | 纯函数 `render_changes` / `render_specs` / `render_show` / `render_validate` / `render_status` / `render_instructions`：整体截到 `OPENSPEC_MAX_CHARS = 6000`（提示用 `read_file` 看原文件）；`show` 每个需求最多列 `OPENSPEC_SCENARIO_LIMIT = 6` 个场景，单个场景截到 `OPENSPEC_SCENARIO_CHARS = 400` |
| 缓存 | `list_changes` / `list_specs` 结果按「项目根 + 类型」缓存 `OPENSPEC_CACHE_TTL = 30` 秒（CLI 是 node 脚本，一次 1~2 秒，UI 刷新与每轮 prompt 不该反复起）；`show` / `validate` / `status` / `instructions` 不缓存，`openspec.clear_cache()` 可手动清 |
| 超时 / 失败 | 单次 CLI 调用 `OPENSPEC_TIMEOUT = 20` 秒；CLI 缺失、工作区不是 OpenSpec 项目、超时、非零退出、输出不是 JSON 一律变成**文本**：工具返回 `Error: ...`（模型看得到、可用 `bash` 或 `read_file` 绕开），prompt 里那一段则直接省略（`render_context` 返回空串），**绝不抛异常打断 Agent 循环** |
| 总开关 | `OPENSPEC_PROMPT_ENABLED = False` 可以只关掉 prompt 注入（工具仍可用）；某个项目不想被识别，删掉它的 `openspec/` 目录即可 |
| 上下文开销 | 该段落计入 `estimate_input_tokens`，所以压缩判定与界面上下文计数都算上了它（`session/context_info.py` 同口径） |

典型工作流（模型侧）：

1. `openspec_list` / `openspec_show` 看清现状 → 需要新增能力时先建变更目录
2. `openspec_instructions("proposal", change="<name>")` 拿到章节要求 → 用 `write_file` 写 `openspec/changes/<name>/proposal.md`、`specs/<capability>/spec.md`、`design.md`、`tasks.md`
3. `openspec_validate(name="<name>")` 确认格式合规 → 按 `tasks.md` 实现代码、`write_todos` 跟踪进度
4. 完成后（用户确认）用 `bash` 跑 `openspec archive <name> -y`，delta 合并进 `openspec/specs/`

## 短期记忆（会话窗口 + 自动摘要）

会话窗口与记忆库解决的是不同时间尺度的问题，互不依赖（且不引入任何新依赖）：

| | 短期记忆（会话窗口） | 记忆库 |
| --- | --- | --- |
| 载体 | 进程内的 `history` 列表 | 工作目录下的 `.tinycoder/memory.md` |
| 生命周期 | 本次运行 | 永久，跨进程/跨会话 |
| 内容 | 最近几轮的完整消息（含工具调用与结果）+ 旧对话摘要 + 压缩快照路径 | 模型主动筛出来的长期结论 |
| 上限 | 输入占用达到 `MAX_INPUT_TOKENS`（1M）窗口的 80% 触发压缩、压到 50% 水位；**不限制轮数**（`MAX_HISTORY_TURNS = 0`） | `MEMORY_SOFT_LIMIT = 8000` 字符（超出仅在 prompt 里提醒精简） |

上下文预算一律以 **token** 计（`engine/tokens.py` 估算，不引入 tokenizer 依赖：CJK 约 1 token/字、其他约 0.25 token/字符、每消息 +4、全局 ×1.1 安全边际；宁可高估，避免真超窗被 API 拒绝）：

| 常量 | 值 | 含义 |
| --- | --- | --- |
| `MAX_INPUT_TOKENS` | 1_000_000 | 模型单次请求的输入上限（DeepSeek 1M 窗口），改模型时先改它 |
| `CONTEXT_TRIGGER_RATIO` | 0.8 | 输入占用达到窗口的 80%（800k tokens）才触发压缩 |
| `CONTEXT_TARGET_RATIO` | 0.5 | 压缩目标水位（500k tokens），避免「压完立刻又超」 |
| `MAX_HISTORY_TOKENS` | 500_000 | 窗口裁剪预算（默认取目标水位） |
| `MAX_HISTORY_TURNS` | 0 | 轮数硬上限；`0` = 不限制，只由 token 阈值触发 |
| `MAX_SUMMARY_TOKENS` | 16000 | 摘要本身的上限，每步随 system prompt 注入 |
| `MAX_SUMMARY_INPUT_TOKENS` | 60000 | 一次摘要调用的**输入**上限：已有摘要 + 新挤出的对话合计不超过它（`summarize()` 会先扣掉已有摘要 token） |
| `SUMMARY_MIN_INPUT_TOKENS` | 6000 | 扣掉已有摘要后留给新对话的保底预算，防止摘要越长分给新对话的越少 |
| `per_message` | 自适应 | `_render_for_summary()` 按 `total // 条数` 分配单条预算，夹在 `SUMMARY_PER_MESSAGE_MIN_TOKENS`（400）与 `SUMMARY_PER_MESSAGE_MAX_TOKENS`（4000）之间 |
| `SUMMARY_OUTPUT_MARGIN_TOKENS` | 2000 | prompt 里要求模型写到 `MAX_SUMMARY_TOKENS - 2000` 以内，硬截断只作兜底 |

一次多轮会话的完整链路：

1. 入口（终端 `cli/app.py`，或桌面端 Host `host/service.py`）维护 `SessionState`（`messages` / `summary` / `todos` / `context_snapshots` / 元数据）；每轮调用 `engine.runner.run_turn(state, user_text, model, workspace, hooks)`，把用户输入拼进本轮消息
2. `llm_call` 节点在真正请求模型前调用 `compact()`：估算「system prompt + 工具 schema + 摘要 + 窗口消息」的合计 tokens，**没到 80% 就什么都不做**（不裁剪、不调模型）
3. 到了 80%：`_split_history()` 按目标水位切窗口 → `dump_llm_context()` 把要移出窗口的原文写进 `context/llm_context/` → `summarize()` 把新挤出去的那批消息合并进摘要
4. 一轮结束后 `run_turn` 调用 `fold_after_turn()`，同样按 80% 判定收尾裁剪，`history` 只留窗口内的消息，已经压缩过的消息不再重复摘要（也不重复落盘）；这两个游标只在一轮内有效，不持久化
5. 摘要与最近几条快照路径通过 `build_system_prompt(summary, todos, workspace, snapshots)` 拼进 system prompt，下一轮继续可见

`compact()` 用两个游标避免重复摘要：`summarized` 记录已经压缩过的**连续前缀**条数，`summarized_ids` 记录所有被移出窗口的消息 `id`（含轮内裁剪丢掉的中间块），两者配合保证一轮内多次模型调用也不会重复压缩同一批消息。
若本轮调用抛异常（如网络错误），`main()` 会把刚 `append` 的用户输入 `pop` 掉再打印 `Error:`，避免在窗口里留下半截对话。

### 大工具输出落盘（`context/tools_context/`）

| 项目 | 说明 |
| --- | --- |
| 触发 | 单个工具输出估算超过 `TOOL_OUTPUT_TOKEN_LIMIT = 20000` tokens（**大于**才算，等于不落盘） |
| 拦截点 | `tool_node` 里对**所有**工具统一处理（`maybe_offload_tool_output()`），bash 与普通工具共用一条路径 |
| 落盘位置 | `<工作区>/context/tools_context/<工具名>_<时间>_<call_id 前 8 位>.txt`，头部带工具名 / 参数 / 时间 / 规模，正文是完整原文 |
| 上下文里留什么 | 路径 + 一句确定性概述（工具名、关键参数、行数、tokens、首行与末行）+ 前 10 行（单行截到 200 字符）+ `read_file` 分段读取提示；**原文不进上下文** |
| 兜底 | 落盘内容有绝对上限 `TOOL_OUTPUT_HARD_MAX_CHARS = 2_000_000` 字符；写盘失败（磁盘满/只读）返回 `Error: 工具输出过大…落盘失败` 且同样不回填原文 |
| `ok` 判定顺序 | 先判定成功/失败（`Error:` 前缀、异常、被拒绝），再落盘——否则超长的错误输出被包成摘要后不再以 `Error:` 开头，会被误判成成功 |
| 防回环 | `context` 已加入 `IGNORED_DIRS`，`grep` / `glob` 不会把刚落盘的大文件又搜回上下文 |
| 提示 | 终端打印 `(bash 输出约 29,389 tokens，已落盘：…)`；`ToolFinished` 事件带 `offloaded_path` / `full_output_tokens`（界面可据此追加提示行） |
| 保留策略 | 文件不自动清理，需要时用 `delete` 或手动删（`context/` 建议加进 `.gitignore`） |

### 压缩前原文快照（`context/llm_context/`）

| 项目 | 说明 |
| --- | --- |
| 触发 | 与压缩同一时刻：输入占用到 80%，先把「这次要移出窗口的消息」原文写盘，再调模型压缩（摘要失败也不至于丢原文） |
| 落盘位置 | `<工作区>/context/llm_context/<session_id 前 8 位>-<时间>.md`（同一秒重复写自动加 `-2`、`-3`） |
| 文件内容 | 头部元信息（时间、session_id、turn_id、触发原因、移出条数与 tokens、压缩前输入估算）+ 逐条消息原文（`human` / `ai（tool_calls）` / `tool（tool_call_id=…）`），**不截断** |
| 路径去向 | `CompactionNotice.snapshot_path` 事件 → 终端/对话提示行；`SessionState.context_snapshots`（存最近 `CONTEXT_SNAPSHOT_KEEP = 20` 条，随会话文件持久化）→ `build_system_prompt()` 列最近 `CONTEXT_SNAPSHOT_PROMPT_LIMIT = 4` 条路径给模型，让它需要细节时用 `read_file` 回查 |
| 关掉摘要也落盘 | `ENABLE_SUMMARY = False` 时旧消息被直接丢弃，但快照照写，原文仍可查 |

### 目录布局

```
<工作区>/
  context/
    tools_context/   # 需求二：超限工具输出原文（.txt）
    llm_context/     # 需求三：压缩前被移出窗口的对话原文（.md）
  .tinycoder/        # 记忆库与会话文件
```

### 工具调用的安全性（关键约束）

裁剪的原子单位是**块**而不是单条消息：`_blocks()` 把「带 `tool_calls` 的 `AIMessage`」和紧随其后的所有 `ToolMessage` 结果绑成一块。

- 要么整块丢弃，要么整块保留，所以送进模型的上下文里不会出现「有 `tool_calls` 没有结果」或「孤儿 `ToolMessage`」——这两种残缺组合都会被 API 直接拒绝
- 带 `tool_calls` 的 assistant 消息始终原样保留，不会为了省 token 删改 `tool_calls` 字段
- 窗口裁剪点只落在块边界上；此外最新一轮开头的 `HumanMessage` 与最后一条消息（本轮结论）总是保留
- 若最新一轮自身就超预算（例如超长的工具调用循环），只在**轮内**从旧到新丢块，不会整轮丢弃
- 代价是块内的工具结果无法被单独挤出：宁可多留一点，也不冒 API 报错的风险
- 发送请求前还有一层兜底校验 `ensure_tool_pairs()`：扫描一遍上下文，给悬空的 `tool_calls` 补占位 `ToolMessage`（内容为 `DANGLING_TOOL_RESULT`），并丢弃找不到对应调用的孤儿结果
- `tool_node` 用 `try/except` 包住每次工具调用：工具执行失败时把错误信息作为 `ToolMessage` 回传，不抛异常中断循环，同样不会留下悬空调用

### 实现要点

- 记忆库每次都重新读盘拼进 system prompt（`build_system_prompt()`），所以本轮刚 `remember` 的内容立刻可见
- `summarize()` 失败（网络/接口异常）时原样退回旧摘要，不拖垮主流程
- `summarize()` 先从 `MAX_SUMMARY_INPUT_TOKENS` 里扣掉已有摘要的 tokens，剩余预算才给新挤出的对话，所以摘要变长不会把摘要调用的输入撑超上限
- 估算输入时把 system prompt 与工具 schema 也算进去（`estimate_input_tokens`），`llm_call` 先按当前摘要拼一次 system prompt 供判定，压缩后再按新摘要重建请求
- `_render_for_summary()` 整体超过预算时保留**靠后**的部分（`"..." + rendered[-total:]`），因为越新的对话越重要
- `/clear` 同时清空 `history`、`summary` 与 `todos`

## 桌面端

新版桌面端由 `desktop/`（Electron + React/TypeScript，Vite + Tailwind CSS）与 `host/`（Python 本地 Host，FastAPI + SSE）组成，替代此前的 PySide6 实现。启动与打包见「快速开始 → 启动桌面端（开发）」，完整功能基线见 [`host/README.md`](host/README.md)。

- **进程与安全模型**（参考 DeepSeek Harness 桌面端设计）：Electron 主进程持有单实例锁并 spawn Python Host；Host 只绑定 `127.0.0.1` 随机端口，每次启动生成随机 token 经环境变量传入并只保存在主进程内存，主进程通过 `session.webRequest` 为发往 Host 的渲染请求注入 `X-TinyCoder-Desktop-Token` 头；渲染进程（`contextIsolation`、`sandbox`、无 `nodeIntegration`）只能通过网络接口与最小 preload 桥（窗口信息、原生选目录、打开主窗口、标题栏主题）工作，拿不到 token 与文件系统权限。
- **Welcome / 主窗口**：无 API Key 时先显示 600×700 Welcome 窗口（logo + API Key 表单、保存并继续 / 稍后配置）；主窗口三栏布局、自绘 40px 顶栏、空状态落地页、流式 Markdown（`react-markdown` + GFM + 代码高亮）、可折叠工具条目与耗时/状态、对话内提示（压缩/落盘/摘要失败/错误/已停止）、斜杠命令候选浮层、权限模式、上下文计数、模型选择、发送/停止。
- **审批与设置**：审批弹窗（允许 / 拒绝 / 本轮总是允许 + 参数与 diff 预览，停止联动）；设置对话框三标签（设置 / 记忆库 / 上下文）；浅色 / 深色 / 跟随系统主题实时切换并同步 Windows 标题栏按钮颜色。
- **壳行为**：托盘图标与菜单、首次关闭到托盘确认、运行中退出确认、Host 崩溃恢复对话框（重启 / 查看日志 / 退出）、F12 DevTools、窗口位置记忆（`userData/desktop/settings.json`）。
- **接口**：`host/README.md` 列出全部 `/api/*` 端点；Host 测试见 `tests/test_host_api.py`，渲染端逻辑测试见 `desktop/src/**/*.test.ts`。

## 配置速查（都在 `config/config.py`）

| 分组 | 常量 | 默认值 | 作用 |
| --- | --- | --- | --- |
| 模型 | `MODEL_NAME` | `deepseek-flash` | 设置未指定模型名时的默认值（实际配置见 `config/settings.py`：`AppSettings` 支持多 `ModelProfile`（模型名/API Key/Base URL/推理强度 默认/低/中/高）与 `active_model_id`，保存于 `~/.tinycoder/config.json`，兼容旧版单模型字段与环境变量回退） |
| 设置 | `recent_workspaces`（`AppSettings`） | `[]`（上限 `RECENT_WORKSPACES_MAX = 10`） | 最近使用的工作区列表（最新的在前，去重，不存在的目录自动丢弃；旧配置从 `last_workspace` 初始化） |
| 设置 | `theme`（`AppSettings`） | `system` | 主题：`system` 跟随系统 / `light` 浅色 / `dark` 深色 |
| 设置 | `approval_mode`（`AppSettings`） | `ask` | 权限模式：`ask` 每次询问 / `workspace` 工作区内修改 / `auto` 全部自动允许 |
| 安全 | `DANGEROUS_TOOLS` | `bash`、`write_file`、`edit_file`、`delete` | 执行前需要用户审批的工具集合 |
| 会话 | `SESSION_DIR_NAME` / `SESSION_VERSION` / `TITLE_MAX_CHARS` | `sessions` / `1` / `40` | 会话文件目录、格式版本、标题截断长度 |
| 工具限额 | `MAX_READ_CHARS` | 20000 | `read_file` 单次返回的字符上限 |
| 工具限额 | `MAX_RESULTS` | 200 | `grep` / `glob` 的匹配条目上限 |
| 工具限额 | `IGNORED_DIRS` | `.git`、`node_modules`、`__pycache__`、`.venv`、`context` 等 | `grep` / `glob` 不遍历的目录（含引擎自己的产物目录） |
| 记忆库 | `MEMORY_DIR` / `MEMORY_FILE` | `.tinycoder` / `.tinycoder/memory.md` | 记忆库位置 |
| 记忆库 | `MEMORY_SOFT_LIMIT` | 8000 | 超过就在 prompt 里提醒精简 |
| 待办 | `TODO_PENDING` / `TODO_ACTIVE` / `TODO_DONE` / `TODO_FAILED` | `未完成` / `正在进行` / `已完成` / `失败` | 四态文案 |
| 待办 | `TODO_STATUSES` / `TODO_STATUS_ALIASES` | — | 合法状态集合与英文别名映射 |
| 待办 | `TODO_MAX_ITEMS` | 50 | 一次计划最多几项 |
| 搜索 | `WEB_SEARCH_PROVIDER` | `auto` | 搜索后端：`auto`（有密钥用 tavily，否则 duckduckgo）/ `duckduckgo` / `tavily` |
| 搜索 | `WEB_SEARCH_ENDPOINTS` | — | 两个后端的接口地址 |
| 搜索 | `WEB_SEARCH_MAX_RESULTS` / `WEB_SEARCH_MAX_RESULTS_LIMIT` | 5 / 10 | 默认返回条数 / 单次条数硬上限 |
| 搜索 | `WEB_SEARCH_SNIPPET_CHARS` / `WEB_SEARCH_MAX_CHARS` | 400 / 4000 | 单条摘要截断 / 返回值总字符上限 |
| 搜索 | `WEB_SEARCH_TIMEOUT` / `WEB_SEARCH_USER_AGENT` | 15 / — | 请求超时（秒）/ 请求带的 UA |
| 搜索 | `SEARCH_KEY_ENV`（在 `config/settings.py`） | `TAVILY_API_KEY` | 搜索密钥的环境变量名 |
| OpenSpec | `OPENSPEC_DIR_NAME` | `openspec` | 被识别的目录名（相对项目根） |
| OpenSpec | `OPENSPEC_CLI` | `openspec` | CLI 命令（npm 包 `@fission-ai/openspec`），可带参数，测试里换成假命令 |
| OpenSpec | `OPENSPEC_TIMEOUT` | 20 | 单次 CLI 调用超时（秒） |
| OpenSpec | `OPENSPEC_MAX_CHARS` | 6000 | 工具返回值送给模型的字符上限 |
| OpenSpec | `OPENSPEC_CACHE_TTL` | 30.0 | `list_changes` / `list_specs` 结果缓存秒数 |
| OpenSpec | `OPENSPEC_SCENARIO_LIMIT` / `OPENSPEC_SCENARIO_CHARS` | 6 / 400 | `show` 每个需求最多列几个场景 / 单场景截断长度 |
| OpenSpec | `OPENSPEC_PROMPT_ENABLED` | `True` | 总开关：关掉后 system prompt 不再注入 OpenSpec 段 |
| OpenSpec | `OPENSPEC_PROMPT_CHARS` / `OPENSPEC_PROMPT_ITEMS` | 1200 / 4 | prompt 里该段的字符上限 / 最多列几个变更与规格 |
| 窗口 | `MAX_INPUT_TOKENS` | 1_000_000 | 模型输入窗口（token），改模型时先改它 |
| 窗口 | `CONTEXT_TRIGGER_RATIO` / `CONTEXT_TARGET_RATIO` | 0.8 / 0.5 | 压缩触发线 / 目标水位（占窗口比例） |
| 窗口 | `MAX_HISTORY_TOKENS` / `MAX_HISTORY_TURNS` | 500_000 / 0 | 窗口裁剪预算 / 轮数上限（0 = 不限） |
| 估算 | `TOKEN_PER_CJK_CHAR` / `TOKEN_PER_OTHER_CHAR` / `TOKENS_PER_MESSAGE_OVERHEAD` / `TOKEN_ESTIMATE_MARGIN` | 1.0 / 0.25 / 4 / 1.1 | token 估算参数（`engine/tokens.py`） |
| 落盘 | `TOOL_OUTPUT_TOKEN_LIMIT` | 20_000 | 工具输出超过它就落盘（只留概述 + 路径 + 前 10 行） |
| 落盘 | `TOOL_OUTPUT_PREVIEW_LINES` / `TOOL_OUTPUT_PREVIEW_LINE_CHARS` | 10 / 200 | 上下文里保留几行 / 单行截断 |
| 落盘 | `TOOL_OUTPUT_HARD_MAX_CHARS` | 2_000_000 | 落盘文件正文的绝对字符上限（防失控输出） |
| 落盘 | `CONTEXT_DIR_NAME` / `TOOLS_CONTEXT_DIR_NAME` / `LLM_CONTEXT_DIR_NAME` | `context` / `context/tools_context` / `context/llm_context` | 上下文产物目录（相对工作区） |
| 落盘 | `CONTEXT_SNAPSHOT_PROMPT_LIMIT` / `CONTEXT_SNAPSHOT_KEEP` | 4 / 20 | system prompt 里列几条快照路径 / 会话里保留几条 |
| 摘要 | `ENABLE_SUMMARY` | `True` | 总开关，关掉后旧消息直接丢弃（快照仍落盘）、不再调用模型 |
| 摘要 | `MAX_SUMMARY_TOKENS` | 16000 | 摘要长度上限 |
| 摘要 | `MAX_SUMMARY_INPUT_TOKENS` | 60000 | 摘要调用输入总量上限 |
| 摘要 | `SUMMARY_MIN_INPUT_TOKENS` / `SUMMARY_OUTPUT_MARGIN_TOKENS` / `SUMMARY_PER_MESSAGE_MIN_TOKENS` / `SUMMARY_PER_MESSAGE_MAX_TOKENS` | 6000 / 2000 / 400 / 4000 | 摘要预算细节（见上表） |
| 摘要 | `SUMMARY_PROMPT` | — | 摘要用的 system prompt 模板（含 `{limit}` 占位，单位 tokens） |

## 扩展指南

- **改配置**：常量只动 `config/config.py`，用户可改的设置动 `config/settings.py`，别在 `tools/` / `engine/` / `cli/` 里再写死常量
- **加工具**：在 `tools/__init__.py` 里用 `@tool` 装饰一个函数（docstring 会作为工具说明给模型看），然后加到 `tools` 列表——`tools_map` 与 `bind_tools(tools)` 会自动包含它；需要审批就在 `DANGEROUS_TOOLS` 里登记；联网类工具记得在 README 提到给返回值加字符上限（参考 `web_search` 的 `WEB_SEARCH_MAX_CHARS`）
- **改 system prompt**：在 `engine/prompt.py` 的 `build_system_prompt()` 里改；需要引用新配置时从 `config.config` 导入。注意它是每轮多次重建的纯函数：需要跑子进程 / 读盘一次的段落（如 OpenSpec）要在 `engine/runner.py` 算好再传参数进来
- **扩展 OpenSpec 能力**：新的只读查询加在 `integrations/openspec.py`（取数据函数 + 纯渲染函数各一个），再在 `tools/__init__.py` 里包一层 `@tool` 并加进 `tools` 列表；**不要**用 `build_system_prompt()` 直接调 CLI（会每轮多次触发子进程）
- **加斜杠命令**：终端版在 `cli/app.py` 的 `COMMAND_HELP` 与 `main()` 的分支里各加一处；桌面端命令清单一侧在 `session/commands.py` 的 `DESKTOP_COMMANDS` 里加一条 `SlashCommand`，在 `host/server.py` 的 `/api/commands/run` 与 `desktop/` 界面里加对应执行分支——补全候选、前缀匹配、`/help` 文本都自动跟上

## 说明与注意事项

- 模型名默认 `deepseek-flash`（`config/config.py` 的 `MODEL_NAME`），终端版用环境变量 `DEEPSEEK_API_KEY` / `DEEPSEEK_API_URL`（或 `.env`），缺失 Key 时启动即报错退出；`config/settings.py` 另外支持 `~/.tinycoder/config.json`（优先级：已保存设置 > 环境变量 / `.env` > 默认值），供未来桌面端复用
- 旧版 PySide6 桌面端已移除，现由 `desktop/`（Electron + React）与 `host/`（Python Host）替代，Host 接口见 [`host/README.md`](host/README.md)；会话持久化（`session/storage.py`）按工作区存放在 `.tinycoder/sessions/`，最近工作区与设置保存在 `~/.tinycoder/config.json`；密钥不会写入会话文件或日志/错误提示
- `bash` 工具以 `shell=True` 执行任意命令，`delete` 支持递归删除目录，请在受信任的目录中使用
- `web_search` 需要能访问外网；DuckDuckGo HTML 接口可能限流或被网络环境拦截，此时会返回 `Error: web_search failed (...)` 让模型改走别的办法，配 `TAVILY_API_KEY` 可以更稳
- OpenSpec 集成需要本机装过 CLI（`npm install -g @fission-ai/openspec`）；没装或工作区不是 OpenSpec 项目时，4 个 `openspec_*` 工具返回 `Error:` 文本、system prompt 不加那一段，其余功能照常。CLI 一次调用约 1~2 秒（node 启动），所以列表结果缓存 30 秒，且每轮只取一次
- 上下文跨轮累积，输入占用到 1M 窗口的 80% 时旧对话会被压缩进摘要后移出窗口，**原文快照**留在 `<工作区>/context/llm_context/`；需要长期保留的信息应让模型用 `remember` 写进记忆库
- 自动摘要由 `ENABLE_SUMMARY` 总开关控制（当前为 `True`），设为 `False` 后窗口外的旧消息直接丢弃、不再调用模型压缩（快照仍会落盘）
- 触发摘要时终端会打印 `(上下文占用约 N tokens：K 条旧消息已压缩进摘要，原文快照：context/llm_context/…)`
- 超过 20000 tokens 的工具输出被落盘到 `<工作区>/context/tools_context/`，终端会提示路径；`context/` 是引擎自己的产物目录，建议加进 `.gitignore`，不参与 `grep` / `glob`
- token 数是**估算值**（无 tokenizer，CJK 约 1 token/字、×1.1 安全边际），真实计费与窗口占用以模型返回为准；`MAX_INPUT_TOKENS` 必须与当前模型的真实窗口一致，改模型时先改它
- 会话窗口与任务计划只存在于内存中，重启进程即清空；记忆库落在磁盘上，重启后仍在

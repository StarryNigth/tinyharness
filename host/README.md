# TinyCoder Host（desktop local host）

为 Electron 桌面端提供本地受认证的 HTTP + SSE 接口。只绑定 `127.0.0.1`，复用现有
`engine/`、`session/`、`config/`、`integrations/`，不改变终端入口 `python -m cli`。

## 启动协议

```sh
TINYCODER_HOST_TOKEN=<random> python -m host
```

1. 从环境变量读取 `TINYCODER_HOST_TOKEN`（缺失则退出码 2）。
2. 绑定 `127.0.0.1:0`（操作系统分配端口），然后向 stdout 打印一行 JSON：
   `{"event": "ready", "port": 12345}`。
3. 所有 `/api/*` 请求必须携带 `X-TinyCoder-Desktop-Token: <token>` 头或
   `tinycoder-desktop-session=<token>` Cookie，否则返回 401。
4. 父进程关闭 stdin 管道或发送退出信号时 Host 退出。

## API 摘要

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/health` | 健康检查 |
| GET | `/api/bootstrap` | 启动数据：模型全量快照（设置、工作区、会话含 `delegations`、会话列表、工作区会话树 `workspace_sessions`、记忆库、上下文、状态）+ `revision` + 命令目录、权限文案 |
| GET | `/api/status` | `running` / `turn_id` / `has_api_key` / `workspace` / `session_id`（`running` 表示当前有激活执行） |
| PUT | `/api/settings` | 保存部分设置（`models` 模型配置数组、`active_model_id`、旧版 `api_key`/`api_url`/`model_name`、`search_api_key`、`theme`、`approval_mode`），响应带 `revision`；保存后恢复因缺少凭据暂停的会话循环 |
| POST | `/api/workspaces/open` | 打开工作区（`{path, session_id?}`；规范化最近列表、持久化 `last_workspace`、指定会话 id 时载入该会话否则打开最近会话或新建），响应带完整快照与 `revision`；切换前销毁旧会话循环并取消活动激活/委派 |
| GET/POST | `/api/sessions` | 列出/新建会话（POST 可选 `{workspace}`：在指定工作区新建会话并切换过去；新建会销毁原会话循环并取消活动激活/委派） |
| GET/DELETE | `/api/sessions/{id}` | 打开/删除会话（DELETE 可选 `?workspace=<path>` 删除非活动工作区的会话而不切换当前工作区；响应带完整快照与 `revision`；切换/删除当前会话会销毁其循环并取消活动激活/委派） |
| POST | `/api/sessions/{id}/clear` | 清空当前会话（消息/摘要/任务计划/快照/委派记录/待投递通知，取消活动激活/委派），响应带完整快照与 `revision` |
| GET/PUT | `/api/memory` | 读取/保存工作区 `.tinycoder/memory.md`，PUT 响应带 `revision` |
| GET | `/api/context` | 当前会话上下文占用与摘要状态（兼容保留；渲染端已改为消费 `model_changed` 的 `context` 切片） |
| POST | `/api/commands/run` | 执行斜杠命令（`/help /clear /todos /summary /history /memory /settings /openspec`） |
| POST | `/api/turns` | 提交用户消息到会话主循环队列（`{text, session_id}`），返回 `{session_id, message_id, queued}`；激活运行中也接受（不返回 409），按 FIFO 在当前激活结束后处理；缺少凭据返回 400 |
| POST | `/api/turns/{turn_id}/cancel` | 只取消当前激活（以及同步委派子 Agent 和归属主激活的挂起审批）；排队用户消息、异步委派及其审批、主循环继续保留 |
| POST | `/api/approvals/{request_id}` | 提交审批决定 `allow` / `deny` / `always_allow` / `cancelled`（按 `request_id` 解析，主轮次与子 Agent 共用） |
| GET | `/api/events` | SSE 事件流：`turn_started` + 引擎事件 `{type, turn_id, seq, payload}` + `turn_finished` + `model_changed` + 委派事件（`DelegationCreated` / `DelegationUpdated` / `DelegationFinished`，`turn_id` 为子 Agent 的 `task_id`） |

## 模型变更流（model_changed）

Host 进程内的所有状态变更都经 `host/model.py` 的 `AppModel` 统一发布到 SSE：

```json
{
  "type": "model_changed",
  "revision": 42,
  "changes": {
    "session": {"id": "abc", "todos": [{"name": "x", "description": "", "status": "已完成"}]},
    "context": { "...与 /api/context 同结构..." }
  }
}
```

- 切片：`workspace`、`session`、`sessions`、`workspace_sessions`、`warnings`、`memory`、`context`、`settings`、`status`（`running` / `turn_id` / `session_id`）。
- `workspace_sessions`：`[{workspace, name, sessions: [session_summary...]}]`，按最近工作区顺序列出每个工作区目录下自己的会话（打开/新建/切换/删除/清空/生成标题/保存后推送）；`name` 为路径末段。
- `settings`：包含 `models: [{id, model_name, api_key, base_url, reasoning_effort}]`、`active_model_id` 与指向活动配置的旧版镜像字段 `api_key`/`api_url`/`model_name`。
- `session` 是局部补丁（浅合并进当前会话，始终带 `id`，`id` 变了表示切换会话）；其它切片是完整新值，整体替换。
- `revision` 在 Host 进程内单调递增，每次实际变化（值未变的切片不广播）+1；`bootstrap`、工作区/会话快照与 `PUT /api/settings` / `PUT /api/memory` 响应都带当前 `revision`。
- 轮次中的 `TodosUpdated` / `SummaryUpdated` / `CompactionNotice` 会同步进模型并推送对应切片；`ToolFinished` 后若工作区记忆库内容变化则推送 `memory`（不按工具名特判）。
- 重同步：渲染端记录最后应用的 `revision`，收到 `revision > last + 1` 的帧或 SSE 重连 `open` 时重新 `GET /api/bootstrap` 对账。没有服务端帧缓冲。
- 流式轮次事件 `Token` / `MessageComplete` / `ToolStarted` / `ToolFinished` / `ApprovalRequested` 结构不变，只服务运行中的对话界面。

## 会话主循环与激活（main-agent-loop）

每个打开的会话由 `engine/loop.py` 的 `SessionLoop` 驱动（与 `SubagentRuntime` 一同随会话/工作区创建，在会话切换、清空、删除、工作区切换或进程退出时销毁）：

- **激活（activation）**：每次处理一条排队用户消息或一批待投递通知就是一次激活，内部复用 `run_turn` 跑模型/工具循环，直到显式终止信号：模型不再调用工具、本次激活达到 `MAX_ACTIVATION_TURNS`（默认 25，发出 `MaxTurnsReached` 事件后回到等待）、或用户 Stop 取消。激活结束保存状态并回到等待，循环不会因激活/委派结束而退出。
- **用户消息队列**：`POST /api/turns` 只入队并立即返回 `{session_id, message_id, queued}`（`queued: true` 表示提交时有激活正在运行）。消息按到达顺序 FIFO 逐个成为激活；Stop 只取消当前激活，排队消息保留并在之后处理。
- **通知唤醒**：异步委派完成入队 `<task-notification>` 后，若循环空闲则自动启动 `reason: "delegation_notification"` 的激活（不追加用户消息）；若激活正在运行，则通知在下次模型调用前注入或留给之后的激活。
- **事件**：每次激活以 `turn_started` SSE 帧开始：`{"type":"turn_started","turn_id":...,"seq":0,"payload":{"session_id":...,"reason":"user_message"|"delegation_notification","message_id":...}}`，随后是该激活 `turn_id` 的普通引擎事件，最后是 `turn_finished`（`payload` 含 `state/sessions/warnings/context/revision` 等）。用户消息在对应激活开始时才写入会话历史。
- **取消**：`POST /api/turns/{turn_id}/cancel` 取消当前激活及其同步子 Agent/挂起审批；异步委派及其审批和循环继续运行。
- **缺少凭据**：若激活开始时没有可用凭据，Host 发出 `ErrorEvent`/`turn_finished(error)`、把用户消息放回队首并暂停循环，保留队列与待投递通知；更新设置后自动恢复。
- **持久化**：`SessionState.pending_notifications` 随会话落盘；通知在模型调用成功后才确认移除，模型调用失败/取消会释放回待投递队列（不丢失、不重复）。未确认通知会在重新载入会话后继续投递。

## 父子 Agent 委派（subagent）

Host 为每个会话/工作区持有一个 `engine/subagents.py` 的 `SubagentRuntime`，在多次激活之间持续存活：

- **主 Agent 工具**：主 Agent 绑定 `write_todos`、`remember`、同步委派 `delegate_task`、异步委派 `start_delegation` 与 `update_delegation` / `cancel_delegation` / `list_delegations`；文件/命令/联网/OpenSpec 工作由子 Agent（`researcher` / `implementer` / `verifier` / `spec-writer`）完成，子 Agent 使用最小必要工具集。
- **同步委派**：`delegate_task(role, goal, ...)` 在当前激活内等待子 Agent 结束并把结果摘要（status/summary/error）作为工具结果返回，主模型继续同一激活的下一次迭代；取消当前激活会取消同步子 Agent 并把其挂起审批解析为 cancelled。
- **异步委派**：`start_delegation(role, goal, ...)` 立即返回 `task_id` 并在后台执行；结束时把 `<task-notification>` 写入会话通知队列并唤醒主循环，结果摘要不会进入用户消息历史。
- **SSE 透传**：子 Agent 的轮次事件与委派生命周期事件经同一 `/api/events` 广播；委派事件带 `task_id` 字段并把 `task_id` 作为 `turn_id`、`seq` 单调递增。子 Agent 内部事件不会进入主会话 `messages`。
- **快照与模型流**：`SessionState.delegations` 保存委派记录（`task_id` / `role` / `title` / `goal` / `tools` / `status` / `result` / `error` / `call_id` / `mode`（`sync|async`）/ `elapsed_ms` / `tokens_estimated` / `tokens_input` / `tokens_output` / `tokens_final` / `steps` 工具时间线 / 时间戳）；`serialize_state`、`bootstrap`、会话快照和 `model_changed` 的 `session` 切片都包含 `delegations`，每次时间线/状态变化都会落盘会话并推送更新。
- **进度遥测**：运行期间按约 200ms 节流发出 `DelegationProgress`（`task_id`、`status`、`elapsed_ms`、`tokens_estimated` 等），结束时发 `DelegationFinished`（含最终耗时、估算/校准 tokens 与步骤摘要）；子 Agent 的 `ToolStarted`/`ToolFinished` 携带 `task_id` 便于前端归属到对应委派卡片。
- **审批归属**：`ApprovalRequested` 带 `task_id`（主轮次为空串，子 Agent 为其任务 id）；`POST /api/approvals/{request_id}` 仍按请求 id 决议。取消主激活会取消同步子 Agent 及其挂起审批；异步委派及其挂起审批不受影响。取消某个委派会把它挂起的审批解析为 cancelled 并停止子 Agent。
- **会话/工作区切换与退出**：`open_workspace`、`new_session`、`select_session`、`delete_session`、`clear_session` 与 Host 退出（lifespan 结束时的 `shutdown()`）都会销毁当前会话循环、取消活动激活与委派并持久化 `cancelled` 状态；`clear_session` 还会清空 `delegations` 与待投递通知。
- **持久化恢复**：重新载入会话时，已完成/失败/取消的委派记录保留，未确认的 `<task-notification>` 保留在 `pending_notifications`；上次处于 `queued` / `running` / `waiting_approval` 的记录会按 `failed`（`error: "interrupted"`）恢复，不会自动重启子 Agent。

## 会话标题与工作区隔离

- **标题生成**：首轮成功用户激活结束后，如果会话标题仍为空，Host 在后台调用模型根据用户第一条问题生成简短标题（单飞、按会话 id 防重），成功后更新会话文件并推送 `session` / `sessions` / `workspace_sessions` 切片；失败或未生成时 UI 显示 `新会话`（配置文件/会话文件里保留空标题）。
- **工作区隔离**：打开工作区 B 时只从 B 的 `.tinycoder/sessions/` 读取会话，A 的会话不会成为 B 的活动或列表会话；`POST /api/workspaces/open {path,session_id?}` 可在切换工作区同时指定会话；`POST /api/sessions {workspace}` 可在另一工作区直接新建会话；`DELETE /api/sessions/{id}?workspace=` 可删除非活动工作区的会话并同步更新会话树。

## 测试与打包

```sh
pytest tests/test_host_api.py
python host/build.py   # 生成 desktop/resources/host 下的 PyInstaller 单目录产物
```

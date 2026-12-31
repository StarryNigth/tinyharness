"""系统提示词构造：工作区、记忆库、摘要、压缩快照路径、OpenSpec 上下文、任务计划。"""

from config.config import CONTEXT_SNAPSHOT_PROMPT_LIMIT, MEMORY_FILE, MEMORY_SOFT_LIMIT
from engine.workspace import get_workspace, workspace_scope
from tools import load_memory, render_todos


def build_system_prompt(
    summary: str = "",
    todos: list[dict] | None = None,
    workspace=None,
    snapshots: list[str] | None = None,
    openspec: str = "",
    orchestrator: bool = False,
) -> str:
    """每次调用前重建：记忆库全量注入，本轮 remember / 整理的结果立刻生效。

    openspec 是 openspec.render_context() 算好的段落（每轮只算一次，不由本函数调 CLI）；
    传空串时 prompt 与没有 OpenSpec 集成时逐字一致。
    orchestrator=True 时附加主Agent（总控/委派）职责说明；子Agent 用 build_role_prompt。"""

    ws = workspace if workspace is not None else get_workspace()
    with workspace_scope(ws):
        memory = load_memory()
    todos_block = render_todos(todos)
    prompt = (
        f"你是一个有用的编程助手，协助用户完成编程任务，当前工作目录为：{ws}\n"
        f"长期记忆在 {MEMORY_FILE}，它每次都全文注入在下面：\n"
        "- 用户透露长期有用的信息（偏好、项目约定、已确认的结论）时，用 remember 追加一条；\n"
        "- 因为全文都要占上下文，请保持记忆简短：过时或重复的条目用 edit_file 删改合并；\n"
        "- 一次性的临时细节（中间结果、随手查到的数字）不要写进记忆库。\n"
        "- 需要最新信息（库的当前版本与用法、报错的解决办法、官方文档、新闻）时用 web_search 联网搜索，"
        "引用搜索结果时把来源 URL 一并告诉用户。\n"
        f"当前记忆库（{MEMORY_FILE}）：\n{memory or '（空）'}"
    )
    if orchestrator:
        prompt += (
            "\n\n你是主Agent（总控）：负责理解用户需求、制定总体任务计划（write_todos）、"
            "把具体工作委派给子Agent，并与用户交流、汇总结果。\n"
            "可用工具：write_todos（总体任务计划）、remember（长期记忆）、"
            "delegate_task（创建子Agent任务，立即返回 task_id，子Agent 在后台异步执行）、"
            "update_delegation（更新进行中任务的指令）、cancel_delegation（取消任务）、"
            "list_delegations（查看委派状态与结果摘要）。\n"
            "不要自己直接读写文件、执行命令、联网搜索或写 OpenSpec 文档："
            "这些工作请委派给合适的子Agent（researcher / implementer / verifier / spec-writer）。\n"
            "子Agent 完成后会有结果通知自动加入你的系统提示（待处理通知）；收到后请汇总并回复用户。"
        )
    if memory and len(memory) > MEMORY_SOFT_LIMIT:
        prompt += f"\n（记忆库已有 {len(memory)} 字符，偏长：请用 edit_file 合并或删除过时条目）"
    if summary:
        prompt += f"\n\n更早对话的摘要（原文已移出会话窗口）：\n{summary}"
    recent = [p for p in (snapshots or []) if p][-CONTEXT_SNAPSHOT_PROMPT_LIMIT:]
    if recent:
        prompt += (
            "\n\n更早对话的原文快照（路径相对工作区，需要细节时用 read_file 查阅）：\n"
            + "\n".join(f"- {path}" for path in recent)
        )
    if openspec:
        prompt += f"\n\n{openspec}"
    prompt += (
        "\n\n任务计划（用 write_todos 维护，存在对话状态里、每轮都注入，不受窗口裁剪影响）：\n"
        f"{todos_block}\n"
        "- 多步骤任务（需要多次工具调用才能做完）先用 write_todos 列出计划再动手；\n"
        "- 每完成一步立刻用 write_todos 覆盖更新整个计划：刚做完的标「已完成」，下一项标「正在进行」；\n"
        "- 计划需要新增、拆分、调整顺序或删除任务时，同样重新规划并覆盖写入；\n"
        "- 简单的单步问题不必写计划。"
    )
    return prompt


def build_role_prompt(profile, workspace=None, summary: str = "", todos: list[dict] | None = None) -> str:
    """子Agent 的系统提示：角色说明 + 工作区 + 自己的摘要/局部计划（不注入主Agent的记忆/摘要/计划）"""
    ws = workspace if workspace is not None else get_workspace()
    parts = [
        f"你是 TinyCoder 的子Agent「{profile.name}」：{profile.description}",
        f"当前工作目录为：{ws}",
        profile.system_prompt,
    ]
    if summary:
        parts.append(f"你之前对话的摘要：\n{summary}")
    if todos:
        parts.append(f"你的局部任务计划：\n{render_todos(todos)}")
    parts.append(
        "完成任务后给出简洁、结构化的最终回复（做了什么、关键结论/改动、验证结果、未决问题），"
        "主Agent只会看到这段回复作为结果摘要。"
    )
    return "\n\n".join(parts)

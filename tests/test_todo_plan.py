"""任务计划四态测试：失败状态、别名归一化、文本标记与统计。"""

from config.config import TODO_ACTIVE, TODO_DONE, TODO_FAILED, TODO_PENDING
from tools import normalize_todos, render_todos, write_todos


def test_status_normalization_supports_failed_aliases():
    cases = {
        "failed": TODO_FAILED,
        "error": TODO_FAILED,
        "blocked": TODO_FAILED,
        "失败": TODO_FAILED,
        "pending": TODO_PENDING,
        "in_progress": TODO_ACTIVE,
        "done": TODO_DONE,
        "unknown-status": TODO_PENDING,
    }
    for raw, expected in cases.items():
        todos, error = normalize_todos([{"name": "任务", "status": raw}])
        assert error == ""
        assert todos[0]["status"] == expected, raw


def test_write_todos_accepts_failed_and_validation_rejects_invalid():
    rendered = write_todos.invoke(
        {"todos": [{"name": "步骤", "description": "验证", "status": "失败"}]}
    )
    assert "步骤" in rendered and "失败" in rendered and "×" in rendered

    duplicate, error = normalize_todos([{"name": "a"}, {"name": "a"}])
    assert duplicate == [] and "重复" in error
    empty, error = normalize_todos([{"name": "  "}])
    assert empty == [] and "name" in error
    non_object, error = normalize_todos(["not-an-object"])
    assert non_object == [] and "不是对象" in error
    too_many, error = normalize_todos([{"name": f"t{i}"} for i in range(100)])
    assert too_many == [] and "任务太多" in error


def test_render_todos_markers_and_summary_include_failed():
    todos = [
        {"name": "完成项", "description": "", "status": TODO_DONE},
        {"name": "进行项", "description": "", "status": TODO_ACTIVE},
        {"name": "失败项", "description": "", "status": TODO_FAILED},
        {"name": "待办项", "description": "", "status": TODO_PENDING},
    ]
    text = render_todos(todos)
    assert "✓ 完成项" in text
    assert "~ 进行项" in text
    assert "× 失败项" in text
    assert "○ 待办项" in text
    assert "1 已完成" in text and "1 正在进行" in text and "1 失败" in text and "1 未完成" in text
    assert render_todos([]) == "（当前没有任务计划）"

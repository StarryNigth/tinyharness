from session.workspaces import add_workspace, normalize_workspaces


def _mk(tmp_path, name):
    path = tmp_path / name
    path.mkdir()
    return str(path)


def test_add_workspace_moves_to_front_and_dedupes(tmp_path):
    a = _mk(tmp_path, "a")
    b = _mk(tmp_path, "b")
    items = add_workspace([a, b], b)
    assert items == [b, a]


def test_add_workspace_case_insensitive_on_windows(tmp_path):
    a = _mk(tmp_path, "Proj")
    variant = str(a).upper()
    items = add_workspace([a], variant)
    assert len(items) == 1
    assert items[0] == variant


def test_add_workspace_caps_at_max(tmp_path):
    dirs = [_mk(tmp_path, f"w{i}") for i in range(12)]
    items = []
    for d in dirs:
        items = add_workspace(items, d)
    assert len(items) == 10
    assert items[0] == dirs[-1]
    assert dirs[0] not in items


def test_normalize_prunes_missing_folders(tmp_path):
    a = _mk(tmp_path, "a")
    missing = str(tmp_path / "missing")
    items = normalize_workspaces([missing, a])
    assert items == [a]


def test_normalize_orders_current_first_and_dedupes(tmp_path):
    a = _mk(tmp_path, "a")
    b = _mk(tmp_path, "b")
    items = normalize_workspaces([a, b, a], current=b)
    assert items == [b, a]


def test_normalize_respects_max_entries(tmp_path):
    dirs = [_mk(tmp_path, f"w{i}") for i in range(12)]
    items = normalize_workspaces(dirs, max_entries=10)
    assert items == dirs[:10]

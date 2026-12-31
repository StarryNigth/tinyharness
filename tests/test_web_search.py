"""web_search 工具的单元测试：用假 urlopen 替代真实网络。"""

import json
import urllib.error

import pytest

import tools as tools_mod
from tools import (
    _clean_ddg_url,
    _parse_duckduckgo,
    render_search_results,
    resolve_search_provider,
    web_search,
)

DDG_PAGE = (
    '<div class="result results_links">'
    '<a rel="nofollow" class="result__a" '
    'href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fdocs.python.org%2F3%2Fwhatsnew%2F&amp;rut=abc">'
    "What&rsquo;s <b>New</b> In Python</a>"
    '<a class="result__snippet" href="//duckduckgo.com/l/?uddg=x">Python <b>3.13</b> release notes</a>'
    "</div>"
    '<div class="result results_links">'
    '<a class="result__a" href="https://example.test/second">Second result</a>'
    '<div class="result__snippet">another snippet</div>'
    "</div>"
)


class FakeResponse:
    """够用的 urlopen 返回值替身：只用到 headers.get_content_charset() 和 read()"""

    def __init__(self, body: str):
        self._body = body.encode("utf-8")
        self.headers = self

    def get_content_charset(self):
        return "utf-8"

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def fake_urlopen(body, seen=None):
    def _urlopen(request, timeout=None):
        if seen is not None:
            seen.append(request)
        return FakeResponse(body)

    return _urlopen


@pytest.fixture(autouse=True)
def isolated_search_env(monkeypatch, tmp_path):
    """默认环境里没有搜索密钥：走免密钥的 DuckDuckGo 分支，也不读项目的 .env"""
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("config.settings.DEFAULT_SETTINGS_FILE", tmp_path / "no-such-settings.json")


# ---------------------------------------------------------------- 解析与渲染


def test_parse_duckduckgo_extracts_title_url_snippet():
    results = _parse_duckduckgo(DDG_PAGE, 5)
    assert results[0] == {
        "title": "What’s New In Python",
        "url": "https://docs.python.org/3/whatsnew/",
        "snippet": "Python 3.13 release notes",
    }
    assert results[1]["url"] == "https://example.test/second"
    assert results[1]["snippet"] == "another snippet"


def test_parse_duckduckgo_respects_limit():
    assert len(_parse_duckduckgo(DDG_PAGE, 1)) == 1


def test_clean_ddg_url_unwraps_redirect():
    assert _clean_ddg_url("//duckduckgo.com/l/?uddg=https%3A%2F%2Fa.test%2Fb") == "https://a.test/b"
    assert _clean_ddg_url("https://plain.test/x") == "https://plain.test/x"


def test_render_search_results_lists_title_url_snippet():
    text = render_search_results("python 3.13", "duckduckgo", _parse_duckduckgo(DDG_PAGE, 5))
    assert "1. What’s New In Python" in text
    assert "https://docs.python.org/3/whatsnew/" in text
    assert "Python 3.13 release notes" in text
    assert "duckduckgo" in text


def test_render_search_results_empty_message():
    assert "没有找到" in render_search_results("nope", "duckduckgo", [])


def test_render_search_results_truncates_total(monkeypatch):
    monkeypatch.setattr(tools_mod, "WEB_SEARCH_MAX_CHARS", 120)
    results = [{"title": "T" * 100, "url": "https://a.test", "snippet": "S" * 100}]
    text = render_search_results("q", "duckduckgo", results)
    assert len(text) < 200
    assert "已截断" in text


def test_render_search_results_truncates_snippet(monkeypatch):
    monkeypatch.setattr(tools_mod, "WEB_SEARCH_SNIPPET_CHARS", 10)
    text = render_search_results("q", "duckduckgo", [{"title": "t", "url": "u", "snippet": "x" * 50}])
    assert "x" * 11 not in text
    assert "..." in text


# ---------------------------------------------------------------- 后端选择


def test_provider_auto_prefers_tavily_only_with_key():
    assert resolve_search_provider("") == "duckduckgo"
    assert resolve_search_provider("tvly-key") == "tavily"


def test_provider_can_be_forced_by_config(monkeypatch):
    monkeypatch.setattr(tools_mod, "WEB_SEARCH_PROVIDER", "duckduckgo")
    assert resolve_search_provider("tvly-key") == "duckduckgo"
    monkeypatch.setattr(tools_mod, "WEB_SEARCH_PROVIDER", "unknown-provider")
    assert resolve_search_provider("") == "duckduckgo"


# ---------------------------------------------------------------- 端到端（假网络）


def test_web_search_uses_duckduckgo_by_default(monkeypatch):
    seen = []
    monkeypatch.setattr(tools_mod.urllib.request, "urlopen", fake_urlopen(DDG_PAGE, seen))
    output = web_search.invoke({"query": "python 3.13 release notes", "max_results": 3})
    assert "docs.python.org" in output
    assert "没有找到" not in output
    request = seen[0]
    assert request.full_url == tools_mod.WEB_SEARCH_ENDPOINTS["duckduckgo"]
    assert b"q=python+3.13+release+notes" in request.data
    assert request.get_header("User-agent") == tools_mod.WEB_SEARCH_USER_AGENT


def test_web_search_uses_tavily_when_key_present(monkeypatch):
    payload = json.dumps(
        {"results": [{"title": "Tavily hit", "url": "https://tavily.test/a", "content": "tavily snippet"}]}
    )
    seen = []
    monkeypatch.setattr(tools_mod.urllib.request, "urlopen", fake_urlopen(payload, seen))
    monkeypatch.setattr(tools_mod, "resolve_search_key", lambda path=None: "tvly-secret")
    output = web_search.invoke({"query": "langgraph"})
    assert "Tavily hit" in output
    assert "https://tavily.test/a" in output
    assert "tavily" in output
    request = seen[0]
    assert request.full_url == tools_mod.WEB_SEARCH_ENDPOINTS["tavily"]
    body = json.loads(request.data.decode("utf-8"))
    assert body["api_key"] == "tvly-secret"
    assert body["max_results"] == tools_mod.WEB_SEARCH_MAX_RESULTS


def test_web_search_clamps_max_results(monkeypatch):
    payload = json.dumps({"results": []})
    seen = []
    monkeypatch.setattr(tools_mod.urllib.request, "urlopen", fake_urlopen(payload, seen))
    monkeypatch.setattr(tools_mod, "resolve_search_key", lambda path=None: "tvly-secret")
    web_search.invoke({"query": "x", "max_results": 999})
    assert json.loads(seen[0].data.decode("utf-8"))["max_results"] == tools_mod.WEB_SEARCH_MAX_RESULTS_LIMIT

    web_search.invoke({"query": "x", "max_results": 0})
    assert json.loads(seen[1].data.decode("utf-8"))["max_results"] == 1


def test_web_search_rejects_empty_query():
    assert web_search.invoke({"query": "   "}).startswith("Error:")


def test_web_search_rejects_bad_max_results():
    # .invoke 前 pydantic 会先校验类型，这里直接调底层函数验证兜底分支
    assert web_search.func(query="x", max_results="many").startswith("Error:")


def test_web_search_returns_error_text_on_network_failure(monkeypatch):
    def boom(request, timeout=None):
        raise urllib.error.URLError("timed out")

    monkeypatch.setattr(tools_mod.urllib.request, "urlopen", boom)
    output = web_search.invoke({"query": "python"})
    assert output.startswith("Error: web_search failed")
    assert "timed out" in output


def test_web_search_reports_no_results(monkeypatch):
    monkeypatch.setattr(tools_mod.urllib.request, "urlopen", fake_urlopen("<html><body>nothing</body></html>"))
    assert "没有找到" in web_search.invoke({"query": "zzz"})


def test_web_search_reports_bad_tavily_json(monkeypatch):
    monkeypatch.setattr(tools_mod.urllib.request, "urlopen", fake_urlopen("not json"))
    monkeypatch.setattr(tools_mod, "resolve_search_key", lambda path=None: "tvly-secret")
    assert web_search.invoke({"query": "x"}).startswith("Error: web_search failed (tavily)")


# ---------------------------------------------------------------- 注册表与配置


def test_web_search_is_registered_and_not_dangerous():
    from config.config import DANGEROUS_TOOLS

    assert web_search.name == "web_search"
    assert "web_search" in tools_mod.tools_map
    assert "web_search" not in DANGEROUS_TOOLS


def test_search_key_prefers_saved_over_env(tmp_path, monkeypatch):
    from config.settings import AppSettings, save_settings

    monkeypatch.setattr("config.settings.DEFAULT_SETTINGS_FILE", tmp_path / "config.json")
    assert tools_mod.resolve_search_key() == ""  # 没有密钥 → 走 DuckDuckGo

    monkeypatch.setenv("TAVILY_API_KEY", "env-key")
    assert tools_mod.resolve_search_key() == "env-key"

    save_settings(AppSettings(api_key="sk-x", search_api_key="saved-key"), tmp_path / "config.json")
    assert tools_mod.resolve_search_key() == "saved-key"  # 已保存设置优先于环境变量


def test_prompt_tells_model_it_can_search(tmp_path):
    from engine.prompt import build_system_prompt

    assert "web_search" in build_system_prompt("", [], tmp_path)

"""用户设置：多模型配置（模型名/API Key/Base URL/推理强度）、最近工作区、搜索密钥、主题与审批模式。

读取/保存 ~/.tinycoder/config.json；环境变量（含 .env）作为默认/活动配置的回退。
优先级：已保存的配置 > 环境变量 > 默认值。
"""

import json
import os
import pathlib
import uuid
from dataclasses import dataclass, field
from typing import Any

from dotenv import load_dotenv

from config.config import MODEL_NAME

DEFAULT_SETTINGS_FILE = pathlib.Path.home() / ".tinycoder" / "config.json"

SEARCH_KEY_ENV = "TAVILY_API_KEY"  # 联网搜索密钥的环境变量名

THEME_OPTIONS = ("system", "light", "dark")
DEFAULT_THEME = "system"
APPROVAL_MODES = ("ask", "workspace", "auto")
DEFAULT_APPROVAL_MODE = "ask"
RECENT_WORKSPACES_MAX = 10

REASONING_OPTIONS = ("default", "low", "medium", "high")
DEFAULT_REASONING = "default"
_REASONING_LABELS = {
    "默认": "default",
    "低": "low",
    "中": "medium",
    "高": "high",
}


class MissingCredentialsError(RuntimeError):
    """未配置 API Key 时尝试构造模型"""


def normalize_reasoning(value: Any) -> str:
    """规整推理强度：仅 default / low / medium / high，非法值回退 default（默认不传参数）"""
    text = str(value or "").strip().lower()
    if text in _REASONING_LABELS:
        return _REASONING_LABELS[text]
    if text in REASONING_OPTIONS:
        return text
    return DEFAULT_REASONING


@dataclass
class ModelProfile:
    """一条模型配置（用户在设置中可添加多个并选择活动配置）"""

    id: str = "default"
    model_name: str = MODEL_NAME
    api_key: str = ""
    base_url: str = ""
    reasoning_effort: str = DEFAULT_REASONING  # default / low / medium / high

    def normalized(self) -> "ModelProfile":
        return ModelProfile(
            id=str(self.id or uuid.uuid4().hex),
            model_name=str(self.model_name or MODEL_NAME),
            api_key=str(self.api_key or ""),
            base_url=str(self.base_url or ""),
            reasoning_effort=normalize_reasoning(self.reasoning_effort),
        )


@dataclass(init=False)
class AppSettings:
    models: list[ModelProfile] = field(default_factory=list)
    active_model_id: str = ""
    last_workspace: str = ""
    search_api_key: str = ""  # 联网搜索（Tavily）密钥，留空则用免密钥的 DuckDuckGo
    recent_workspaces: list[str] = field(default_factory=list)  # 最近使用的工作区，最新的在前
    theme: str = DEFAULT_THEME  # system / light / dark
    approval_mode: str = DEFAULT_APPROVAL_MODE  # ask / workspace / auto

    def __init__(
        self,
        *,
        models: list[ModelProfile] | None = None,
        active_model_id: str = "",
        api_key: str = "",
        api_url: str = "",
        model_name: str = "",
        last_workspace: str = "",
        search_api_key: str = "",
        recent_workspaces: list[str] | None = None,
        theme: str = DEFAULT_THEME,
        approval_mode: str = DEFAULT_APPROVAL_MODE,
    ):
        if models is None and (api_key or api_url or model_name):
            # 兼容旧式构造：AppSettings(api_key=..., api_url=..., model_name=...)
            models = [
                ModelProfile(
                    id="default",
                    model_name=model_name or MODEL_NAME,
                    api_key=str(api_key or ""),
                    base_url=str(api_url or ""),
                )
            ]
            active_model_id = active_model_id or "default"
        self.models = [profile.normalized() for profile in (models or [])]
        ids = {profile.id for profile in self.models}
        if active_model_id and active_model_id in ids:
            self.active_model_id = active_model_id
        elif self.models:
            self.active_model_id = self.models[0].id
        else:
            self.active_model_id = ""
        self.last_workspace = str(last_workspace or "")
        self.search_api_key = str(search_api_key or "")
        self.recent_workspaces = [str(w) for w in (recent_workspaces or [])]
        self.theme = _choice(theme, THEME_OPTIONS, DEFAULT_THEME)
        self.approval_mode = _choice(approval_mode, APPROVAL_MODES, DEFAULT_APPROVAL_MODE)

    # ------------------------------------------------------------ 兼容属性（映射到活动配置）
    @property
    def active_profile(self) -> ModelProfile | None:
        for profile in self.models:
            if profile.id == self.active_model_id:
                return profile
        return self.models[0] if self.models else None

    @property
    def api_key(self) -> str:
        profile = self.active_profile
        return profile.api_key if profile is not None else ""

    @property
    def api_url(self) -> str:
        profile = self.active_profile
        return profile.base_url if profile is not None else ""

    @property
    def model_name(self) -> str:
        profile = self.active_profile
        return profile.model_name if profile is not None else MODEL_NAME


def settings_path(path=None) -> pathlib.Path:
    return pathlib.Path(path) if path else DEFAULT_SETTINGS_FILE


def _choice(value, options, default):
    text = str(value or "").strip().lower()
    return text if text in options else default


def _recent_workspaces(data: dict, last_workspace: str) -> list[str]:
    raw = data.get("recent_workspaces")
    if isinstance(raw, list):
        return [entry.strip() for entry in raw if isinstance(entry, str) and entry.strip()]
    if last_workspace:
        # 旧配置文件只有 last_workspace：用最近一次工作区初始化列表
        return [last_workspace]
    return []


def _profile_from_dict(item: dict) -> ModelProfile | None:
    if not isinstance(item, dict):
        return None
    model_name = str(item.get("model_name") or "").strip()
    api_key = str(item.get("api_key") or "")
    base_url = str(item.get("base_url") or item.get("api_url") or "")
    profile = ModelProfile(
        id=str(item.get("id") or uuid.uuid4().hex),
        model_name=model_name or MODEL_NAME,
        api_key=api_key,
        base_url=base_url,
        reasoning_effort=normalize_reasoning(item.get("reasoning_effort")),
    )
    return profile


def load_settings(path=None) -> AppSettings:
    """读取本地设置文件；文件不存在、损坏或无法读取时返回默认值。

    - 含 models 数组：按配置解析（非法项丢弃、缺 id 自动补齐、推理强度非法回退 default）
    - 只有旧字段 api_key/api_url/model_name：迁移为一条活动模型配置（id=default）
    """
    target = settings_path(path)
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return AppSettings()
    if not isinstance(data, dict):
        return AppSettings()
    last_workspace = str(data.get("last_workspace") or "")
    raw_models = data.get("models")
    models: list[ModelProfile] = []
    if isinstance(raw_models, list):
        seen: set[str] = set()
        for raw in raw_models:
            profile = _profile_from_dict(raw)
            if profile is None:
                continue
            if profile.id in seen:
                profile.id = uuid.uuid4().hex
            seen.add(profile.id)
            models.append(profile)
    if not models:
        legacy_key = str(data.get("api_key") or "")
        legacy_url = str(data.get("api_url") or "")
        legacy_model = str(data.get("model_name") or "")
        if legacy_key or legacy_url or legacy_model:
            models = [
                ModelProfile(
                    id="default",
                    model_name=legacy_model or MODEL_NAME,
                    api_key=legacy_key,
                    base_url=legacy_url,
                    reasoning_effort=DEFAULT_REASONING,
                )
            ]
    active_model_id = str(data.get("active_model_id") or "")
    return AppSettings(
        models=models,
        active_model_id=active_model_id,
        last_workspace=last_workspace,
        search_api_key=str(data.get("search_api_key") or ""),
        recent_workspaces=_recent_workspaces(data, last_workspace),
        theme=_choice(data.get("theme"), THEME_OPTIONS, DEFAULT_THEME),
        approval_mode=_choice(data.get("approval_mode"), APPROVAL_MODES, DEFAULT_APPROVAL_MODE),
    )


def save_settings(settings: AppSettings, path=None) -> None:
    """原子写入本地设置文件（临时文件 + os.replace），并写入旧版镜像字段供旧读者读取"""
    target = settings_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    active = settings.active_profile
    data = {
        "models": [
            {
                "id": p.id,
                "model_name": p.model_name,
                "api_key": p.api_key,
                "base_url": p.base_url,
                "reasoning_effort": normalize_reasoning(p.reasoning_effort),
            }
            for p in settings.models
        ],
        "active_model_id": settings.active_model_id,
        # 旧版单模型字段镜像（读旧配置的代码仍可工作）
        "api_key": active.api_key if active is not None else "",
        "api_url": active.base_url if active is not None else "",
        "model_name": active.model_name if active is not None else MODEL_NAME,
        "last_workspace": settings.last_workspace,
        "search_api_key": settings.search_api_key,
        "recent_workspaces": list(settings.recent_workspaces),
        "theme": _choice(settings.theme, THEME_OPTIONS, DEFAULT_THEME),
        "approval_mode": _choice(settings.approval_mode, APPROVAL_MODES, DEFAULT_APPROVAL_MODE),
    }
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, target)


def resolve_settings(path=None) -> AppSettings:
    """合并已保存设置与环境变量：已保存的非空值优先，其次环境变量（含 .env）

    保证至少有一条模型配置；当前活动配置的空 api_key/base_url/model_name 回退环境变量/默认值，
    推理强度非法值回退 default。
    """
    load_dotenv()
    saved = load_settings(path)
    env_key = os.environ.get("DEEPSEEK_API_KEY", "")
    env_url = os.environ.get("DEEPSEEK_API_URL", "")
    models = [
        ModelProfile(
            id=p.id,
            model_name=p.model_name,
            api_key=p.api_key,
            base_url=p.base_url,
            reasoning_effort=normalize_reasoning(p.reasoning_effort),
        )
        for p in saved.models
    ]
    if not models:
        models = [ModelProfile(id="default", model_name=MODEL_NAME)]
    active_id = saved.active_model_id if any(p.id == saved.active_model_id for p in models) else models[0].id
    for profile in models:
        if profile.id == active_id:
            if not profile.api_key:
                profile.api_key = env_key
            if not profile.base_url:
                profile.base_url = env_url
            if not profile.model_name:
                profile.model_name = MODEL_NAME
        elif not profile.model_name:
            profile.model_name = MODEL_NAME
    return AppSettings(
        models=models,
        active_model_id=active_id,
        last_workspace=saved.last_workspace,
        search_api_key=saved.search_api_key or os.environ.get(SEARCH_KEY_ENV, ""),
        recent_workspaces=list(saved.recent_workspaces),
        theme=saved.theme if saved.theme in THEME_OPTIONS else DEFAULT_THEME,
        approval_mode=saved.approval_mode if saved.approval_mode in APPROVAL_MODES else DEFAULT_APPROVAL_MODE,
    )


def resolve_search_key(path=None) -> str:
    """联网搜索密钥：已保存的非空设置 > 环境变量 TAVILY_API_KEY；都没有时返回空串"""
    load_dotenv()
    return (load_settings(path).search_api_key or os.environ.get(SEARCH_KEY_ENV, "")).strip()


def profile_payload(profile: ModelProfile) -> dict:
    return {
        "id": profile.id,
        "model_name": profile.model_name,
        "api_key": profile.api_key,
        "base_url": profile.base_url,
        "reasoning_effort": normalize_reasoning(profile.reasoning_effort),
    }


def build_model(settings: AppSettings):
    """按设置的活动模型配置构造聊天模型；缺 API Key 时抛出 MissingCredentialsError"""
    profile = settings.active_profile
    api_key = profile.api_key if profile is not None else settings.api_key
    model_name = (profile.model_name if profile is not None else settings.model_name) or MODEL_NAME
    base_url = (profile.base_url if profile is not None else settings.api_url) or ""
    reasoning = normalize_reasoning(profile.reasoning_effort if profile is not None else DEFAULT_REASONING)
    if not api_key:
        raise MissingCredentialsError(
            "未配置 API Key：请在设置中填写模型配置的 API Key（或设置环境变量 DEEPSEEK_API_KEY）"
        )
    from langchain.chat_models import init_chat_model

    provider = "deepseek" if "deepseek" in model_name.lower() else "openai"
    kwargs: dict[str, Any] = {
        "model": model_name,
        "model_provider": provider,
        "api_key": api_key,
        "stream_usage": True,
    }
    if base_url:
        kwargs["base_url"] = base_url
    if reasoning in ("low", "medium", "high"):
        kwargs["reasoning_effort"] = reasoning
    return init_chat_model(**kwargs)

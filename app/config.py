"""설정 로딩: config.yaml + .env + 대시보드에서 입력한 런타임 값."""
from __future__ import annotations

import copy
import os
import sys
import threading
from pathlib import Path
from typing import Any

import yaml

RESOURCE_DIR = Path(__file__).resolve().parent.parent
BASE_DIR = (Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "JGCommentStudio"
            if getattr(sys, "frozen", False) else RESOURCE_DIR)
CONFIG_PATH = BASE_DIR / "config.yaml"
EXAMPLE_PATH = RESOURCE_DIR / "config.example.yaml"
ENV_PATH = BASE_DIR / ".env"

DEFAULTS: dict[str, Any] = {
    "server": {"host": "127.0.0.1", "port": 8765},
    "search": {
        "keyword": "연애",
        "queries": ["연애", "연애 상담", "연애 고민", "썸"],
        "limit": 12,
        "region": "KR",
        "lang": "ko",
        "days": 30,
    },
    "fresh": {
        "min_views": 1000,
        "max_views": 5000,
        "min_views_per_hour": 150,
        "max_age_hours": 72,
        "max_candidates": 4,
        "drafts": True,
    },
    "comment": {"min_chars": 40, "max_chars": 120, "brand": "운명원", "tone": "", "extra_forbidden": []},
    "profiles": {
        "auto_rotate": True,
        "chrome_channel": "chrome",
        "chrome_path": "",
        "headless": False,
        "typing_delay_ms": 90,
        "slow_mo": 60,
        "items": [
            {"name": "유튜브1", "source_dir": ""},
            {"name": "유튜브2", "source_dir": ""},
            {"name": "유튜브3", "source_dir": ""},
        ],
    },
    "limits": {"daily_max_comments": 10},
    "youtube": {"api_key": "", "cookies_from_browser": "", "timeout": 30},
    "ai": {"provider": "", "openai_model": "gpt-4o-mini", "gemini_model": "gemini-2.5-flash"},
    "paths": {"db": "data/agent.db", "screenshots": "logs/screenshots", "profiles": "profiles"},
}

SECRET_ENV_KEYS = ("OPENAI_API_KEY", "GEMINI_API_KEY", "YOUTUBE_API_KEY")


def _deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def parse_env_file(path: Path) -> dict[str, str]:
    """아주 단순한 .env 파서 (KEY=VALUE, # 주석, 따옴표 허용)."""
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key:
            values[key] = value
    return values


class Config:
    """설정 접근자. yaml 값 → 환경변수/런타임 시크릿 순으로 읽는다."""

    def __init__(self, data: dict[str, Any], path: Path = CONFIG_PATH):
        self.data = data
        self.path = path
        self.runtime_secrets: dict[str, str] = {}
        self._lock = threading.Lock()

    # ── 조회 ──────────────────────────────────────────────
    def get(self, dotted: str, default: Any = None) -> Any:
        node: Any = self.data
        for part in dotted.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return default if node is None else node

    def section(self, name: str) -> dict:
        value = self.data.get(name)
        return value if isinstance(value, dict) else {}

    def path_of(self, key: str) -> Path:
        raw = str(self.get(f"paths.{key}", ""))
        path = Path(raw)
        return path if path.is_absolute() else (BASE_DIR / path)

    # ── 비밀값 ────────────────────────────────────────────
    def secret(self, env_key: str) -> str:
        with self._lock:
            if self.runtime_secrets.get(env_key):
                return self.runtime_secrets[env_key]
        env_file = parse_env_file(ENV_PATH)
        return os.environ.get(env_key) or env_file.get(env_key, "")

    def set_secret(self, env_key: str, value: str, persist: bool = False) -> None:
        with self._lock:
            if value:
                self.runtime_secrets[env_key] = value.strip()
            else:
                self.runtime_secrets.pop(env_key, None)
        if persist:
            self._write_env_file(env_key, value.strip())

    def _write_env_file(self, env_key: str, value: str) -> None:
        current = parse_env_file(ENV_PATH)
        current[env_key] = value
        lines = ["# 대시보드 '설정'에서 저장한 값입니다. Git에는 올라가지 않습니다."]
        for key in SECRET_ENV_KEYS:
            if current.get(key):
                lines.append(f"{key}={current[key]}")
        ENV_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")
        try:
            ENV_PATH.chmod(0o600)
        except Exception:
            pass

    def secret_status(self) -> dict[str, bool]:
        return {key: bool(self.secret(key)) for key in SECRET_ENV_KEYS}

    def youtube_api_key(self) -> str:
        return self.secret("YOUTUBE_API_KEY") or str(self.get("youtube.api_key", "") or "")

    # ── 변경 ──────────────────────────────────────────────
    def set(self, dotted: str, value: Any, persist: bool = False) -> None:
        parts = dotted.split(".")
        node = self.data
        for part in parts[:-1]:
            node = node.setdefault(part, {})
        node[parts[-1]] = value
        if persist:
            self.save()

    def update(self, patch: dict[str, Any], persist: bool = False) -> None:
        self.data = _deep_merge(self.data, patch)
        if persist:
            self.save()

    def save(self) -> None:
        payload = copy.deepcopy(self.data)
        self.path.write_text(
            yaml.safe_dump(payload, allow_unicode=True, sort_keys=False, default_flow_style=False),
            encoding="utf-8",
        )


_config: Config | None = None
_config_lock = threading.Lock()


def load_config(force: bool = False) -> Config:
    global _config
    with _config_lock:
        if _config is not None and not force:
            return _config
        raw: dict[str, Any] = {}
        if CONFIG_PATH.exists():
            try:
                raw = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8")) or {}
            except yaml.YAMLError:
                raw = {}
        elif EXAMPLE_PATH.exists():
            try:
                raw = yaml.safe_load(EXAMPLE_PATH.read_text(encoding="utf-8")) or {}
            except yaml.YAMLError:
                raw = {}
            # 최초 실행 시 config.yaml 을 만들어 둔다 (설정 화면 저장 대비)
            try:
                CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
                CONFIG_PATH.write_text(EXAMPLE_PATH.read_text(encoding="utf-8"), encoding="utf-8")
            except Exception:
                pass
        data = _deep_merge(DEFAULTS, raw)
        # 테스트·이중 실행을 위한 경로 덮어쓰기
        if os.environ.get("JG_DB_PATH"):
            data.setdefault("paths", {})["db"] = os.environ["JG_DB_PATH"]
        if os.environ.get("JG_SCREENSHOT_DIR"):
            data.setdefault("paths", {})["screenshots"] = os.environ["JG_SCREENSHOT_DIR"]
        if os.environ.get("JG_PROFILE_DIR"):
            data.setdefault("paths", {})["profiles"] = os.environ["JG_PROFILE_DIR"]
        _config = Config(data)
        return _config


def reset_config_cache() -> None:
    """테스트용."""
    global _config
    with _config_lock:
        _config = None

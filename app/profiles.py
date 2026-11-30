"""크롬 프로필 연결.

평소 쓰는 크롬 '기본 프로필'은 자동 제어(원격 디버깅)가 막혀 있습니다(Chrome 136+).
그래서 이 앱은 크롬에서 쓰는 프로필(유튜브1·2·3)을 **앱 폴더(profiles/)로 복사**해
그 복사본을 `--user-data-dir` 로 열어 제어합니다.

- 원본 프로필은 건드리지 않습니다.
- 복사본에는 쿠키 암호화 키(Local State)도 함께 복사해 로그인 상태가 유지됩니다.
- 실제 크롬 실행 파일(channel="chrome")로 열기 때문에 쿠키 복호화(앱 바인드 암호화)도 유지됩니다.
"""
from __future__ import annotations

import functools
import json
import os
import platform
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

COPY_IGNORE_DIRS = {
    "Cache",
    "Code Cache",
    "GPUCache",
    "DawnCache",
    "DawnGraphiteCache",
    "DawnWebGPUCache",
    "GrShaderCache",
    "ShaderCache",
    "GraphiteDawnCache",
    "CacheStorage",
    "ScriptCache",
    "Media Cache",
    "Crashpad",
    "optimization_guide_model_store",
    "Segmentation Platform",
    "Safe Browsing",
    "Safe Browsing Network",
    "component_crx_cache",
    "extensions_crx_cache",
}
COPY_IGNORE_FILES = {
    "SingletonLock",
    "SingletonSocket",
    "SingletonCookie",
    "lockfile",
    # LevelDB 잠금 파일("Extension Rules\\LOCK" 등). 복사할 필요가 없고
    # 크롬이 켜져 있으면 항상 잠겨 있어 PermissionError가 난다.
    "LOCK",
}
# Windows 는 파일 이름 대소문자를 구분하지 않으므로 소문자로 비교한다.
_IGNORE_DIRS_LOWER = {name.lower() for name in COPY_IGNORE_DIRS}
_IGNORE_FILES_LOWER = {name.lower() for name in COPY_IGNORE_FILES}


class ProfileCopyLockedError(RuntimeError):
    """크롬이 핵심 파일(쿠키 DB)을 잠그고 있어 복사를 이어갈 수 없을 때."""


_COOKIE_DB_NAMES = {"cookies", "cookies-wal", "cookies-shm", "cookies-journal"}


def _is_cookie_db(path: str | os.PathLike[str]) -> bool:
    return Path(path).name.lower() in _COOKIE_DB_NAMES


def _safe_copy(
    src: str | os.PathLike[str],
    dst: str | os.PathLike[str],
    *,
    follow_symlinks: bool = True,
    skipped: list[str] | None = None,
) -> str:
    """copytree 용 복사 함수.

    크롬이 켜져 있으면 잠금/로그 파일 일부가 Windows 에서 열린 채로 남아
    `PermissionError`(또는 `OSError`)가 난다. 그런 비핵심 파일은 건너뛰고
    복사를 끝까지 진행한다. 다만 쿠키 DB(`Cookies`)는 로그인 유지에
    반드시 필요하므로 잠겨 있으면 그대로 알린다(크롬을 닫으라고 안내).
    """
    try:
        return shutil.copy2(src, dst, follow_symlinks=follow_symlinks)
    except (PermissionError, OSError) as exc:
        if _is_cookie_db(src):
            raise ProfileCopyLockedError(str(src)) from exc
        if skipped is not None:
            skipped.append(Path(src).name)
        return str(dst)


@dataclass
class ProfileStatus:
    name: str
    working_dir: str
    source_dir: str
    ready: bool
    logged_in: bool | None
    message: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "working_dir": self.working_dir,
            "source_dir": self.source_dir,
            "ready": self.ready,
            "logged_in": self.logged_in,
            "message": self.message,
        }


def chrome_user_data_dir() -> Path | None:
    system = platform.system()
    home = Path.home()
    candidates: list[Path] = []
    if system == "Windows":
        local = os.environ.get("LOCALAPPDATA")
        if local:
            candidates.append(Path(local) / "Google" / "Chrome" / "User Data")
    elif system == "Darwin":
        candidates.append(home / "Library" / "Application Support" / "Google" / "Chrome")
    else:
        candidates.append(home / ".config" / "google-chrome")
        candidates.append(home / ".config" / "chromium")
    for path in candidates:
        if (path / "Local State").exists():
            return path
    return None


def read_chrome_profiles(root: Path) -> dict[str, str]:
    """크롬 'Local State' 에서 {프로필 표시 이름: 폴더 이름} 을 읽는다."""
    local_state = root / "Local State"
    if not local_state.exists():
        return {}
    try:
        data = json.loads(local_state.read_text(encoding="utf-8", errors="ignore"))
    except (json.JSONDecodeError, OSError):
        return {}
    info = (data.get("profile") or {}).get("info_cache") or {}
    out: dict[str, str] = {}
    for dir_name, meta in info.items():
        name = (meta or {}).get("name") or dir_name
        out[str(name).strip()] = dir_name
    return out


def find_source_profile(name: str, cfg: Any) -> Path | None:
    """config 의 source_dir 이 있으면 그 경로, 없으면 크롬 프로필 이름으로 자동 탐색."""
    for item in cfg.get("profiles.items", []) or []:
        if str(item.get("name", "")).strip() != name:
            continue
        configured = str(item.get("source_dir") or "").strip().strip('"')
        if configured:
            path = Path(configured).expanduser()
            if path.exists():
                return path
    root = chrome_user_data_dir()
    if not root:
        return None
    mapping = read_chrome_profiles(root)
    dir_name = mapping.get(name)
    if dir_name:
        return root / dir_name
    # 폴더 이름이 곧 'Profile 1' 처럼 되어 있는 경우도 허용
    direct = root / name
    return direct if direct.exists() else None


def working_dir(name: str, cfg: Any) -> Path:
    return cfg.path_of("profiles") / name


def _cookies_db(profile_dir: Path) -> Path | None:
    for candidate in (profile_dir / "Network" / "Cookies", profile_dir / "Cookies"):
        if candidate.exists():
            return candidate
    return None


def login_hint(profile_dir: Path) -> bool | None:
    """쿠키 DB 에 로그인 쿠키가 있는지만 확인한다(값은 읽지 않는다)."""
    db = _cookies_db(profile_dir)
    if not db:
        return None
    tmp = Path(tempfile.mkdtemp(prefix="jgcookie-")) / "Cookies"
    try:
        shutil.copy2(db, tmp)
        for suffix in ("-wal", "-shm"):
            extra = db.with_name(db.name + suffix)
            if extra.exists():
                shutil.copy2(extra, tmp.with_name(tmp.name + suffix))
        conn = sqlite3.connect(tmp)
        try:
            rows = conn.execute(
                "SELECT name FROM cookies WHERE host_key LIKE '%youtube.com%'"
                " OR host_key LIKE '%google.com%'"
            ).fetchall()
        finally:
            conn.close()
        names = {r[0] for r in rows}
        if names & {"SID", "SAPISID", "__Secure-3PSID", "LOGIN_INFO", "SIDCC"}:
            return True
        return False
    except Exception:
        return None
    finally:
        shutil.rmtree(tmp.parent, ignore_errors=True)


def profile_status(cfg: Any, name: str) -> ProfileStatus:
    wdir = working_dir(name, cfg)
    source = find_source_profile(name, cfg)
    if wdir.exists():
        ready = (wdir / "Default").exists() or any(wdir.iterdir())
        logged = login_hint(wdir / "Default") if (wdir / "Default").exists() else None
        if ready and logged is False:
            message = "복사본은 있지만 유튜브 로그인이 확인되지 않습니다. 크롬에서 로그인 후 다시 복사하세요."
        elif ready:
            message = "사용 가능 (앱 전용 복사본)"
        else:
            message = "폴더가 비어 있습니다. '프로필 복사'를 눌러 주세요."
        return ProfileStatus(name, str(wdir), str(source or ""), bool(ready), logged, message)

    if source:
        logged = login_hint(source)
        return ProfileStatus(
            name,
            str(wdir),
            str(source),
            False,
            logged,
            "크롬 프로필을 찾았습니다. '프로필 복사'를 누르면 앱 전용 복사본이 만들어집니다.",
        )
    return ProfileStatus(
        name,
        str(wdir),
        "",
        False,
        None,
        f"크롬에 '{name}' 프로필이 없습니다. 크롬 오른쪽 위 프로필 아이콘 → '추가' 로 만들고 이름을 '{name}'으로 지정하세요.",
    )


def all_status(cfg: Any) -> list[dict[str, Any]]:
    names = [str(item.get("name", "")).strip() for item in (cfg.get("profiles.items", []) or [])]
    names = [n for n in names if n]
    if not names:
        names = ["유튜브1", "유튜브2", "유튜브3"]
    return [profile_status(cfg, name).as_dict() for name in names]


def _ignore(_dir: str, names: list[str]) -> set[str]:
    ignored = set()
    for name in names:
        key = name.lower()
        if key in _IGNORE_DIRS_LOWER or key in _IGNORE_FILES_LOWER:
            ignored.add(name)
    return ignored


def sync_profile(cfg: Any, name: str, *, force: bool = False) -> dict[str, Any]:
    """크롬 프로필 → 앱 전용 복사본(profiles/<name>)."""
    source = find_source_profile(name, cfg)
    if not source:
        return {
            "ok": False,
            "message": f"크롬에서 '{name}' 프로필을 찾지 못했습니다. 크롬에 해당 이름의 프로필을 먼저 만들어 주세요.",
        }
    wdir = working_dir(name, cfg)
    if wdir.exists() and not force:
        return {"ok": True, "message": "이미 앱 전용 복사본이 있습니다. 최신 상태로 다시 복사하려면 '다시 복사'를 누르세요."}

    tmp = wdir.with_name(wdir.name + ".tmp")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True, exist_ok=True)
    skipped: list[str] = []
    try:
        # 1) 프로필 본문 → tmp/Default
        shutil.copytree(
            source,
            tmp / "Default",
            ignore=_ignore,
            dirs_exist_ok=True,
            copy_function=functools.partial(_safe_copy, skipped=skipped),
        )
        # 2) 쿠키 복호화 키가 든 Local State → tmp/Local State
        root = chrome_user_data_dir()
        if root and (root / "Local State").exists():
            shutil.copy2(root / "Local State", tmp / "Local State")
            _force_default_profile(tmp / "Local State")
        # 3) 기존 복사본 교체
        shutil.rmtree(wdir, ignore_errors=True)
        tmp.rename(wdir)
    except ProfileCopyLockedError:
        shutil.rmtree(tmp, ignore_errors=True)
        return {
            "ok": False,
            "message": (
                "크롬이 켜져 있어 쿠키 파일(Cookies)을 복사하지 못했습니다. "
                "로그인 상태를 유지하려면 쿠키가 필요하니, 크롬 창을 모두 닫고 다시 '프로필 복사'를 눌러 주세요."
            ),
        }
    except Exception as exc:  # noqa: BLE001
        shutil.rmtree(tmp, ignore_errors=True)
        return {"ok": False, "message": f"프로필 복사에 실패했습니다: {str(exc)[:200]}"}

    logged = login_hint(wdir / "Default")
    if logged is False:
        return {
            "ok": True,
            "message": "복사는 끝났지만 유튜브 로그인 쿠키가 보이지 않습니다. 크롬에서 이 프로필로 유튜브에 로그인한 뒤 다시 복사해 주세요.",
        }
    note = f" (크롬이 잠근 파일 {len(skipped)}개는 건너뜀)" if skipped else ""
    return {"ok": True, "message": f"'{name}' 프로필을 앱 전용으로 복사했습니다.{note}"}


def _force_default_profile(local_state_path: Path) -> None:
    try:
        data = json.loads(local_state_path.read_text(encoding="utf-8", errors="ignore"))
    except Exception:
        return
    profile = data.setdefault("profile", {})
    profile["last_used"] = "Default"
    profile["last_active_profiles"] = ["Default"]
    info = profile.get("info_cache") or {}
    if "Default" not in info:
        info["Default"] = {"name": "유튜브"}
    profile["info_cache"] = info
    try:
        local_state_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def is_chrome_running() -> bool:
    """복사 단계에서 크롬이 켜져 있으면 안내하기 위한 확인."""
    try:
        if platform.system() == "Windows":
            out = subprocess.run(
                ["tasklist", "/FI", "IMAGENAME eq chrome.exe"],
                capture_output=True,
                text=True,
                timeout=8,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            ).stdout
            return "chrome.exe" in out.lower()
        out = subprocess.run(["pgrep", "-f", "Google Chrome"], capture_output=True, text=True, timeout=8)
        return out.returncode == 0
    except Exception:
        return False


def launch_kwargs(cfg: Any, name: str) -> dict[str, Any]:
    """Playwright launch_persistent_context 인자."""
    wdir = working_dir(name, cfg)
    channel = str(cfg.get("profiles.chrome_channel", "chrome") or "").strip()
    kwargs: dict[str, Any] = {
        "user_data_dir": str(wdir),
        "headless": bool(cfg.get("profiles.headless", False)),
        "locale": "ko-KR",
        "timezone_id": "Asia/Seoul",
        "slow_mo": int(cfg.get("profiles.slow_mo", 60) or 0),
        "args": [
            "--profile-directory=Default",
            "--lang=ko-KR",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-session-crashed-bubble",
            "--hide-crash-restore-bubble",
            "--disable-blink-features=AutomationControlled",
        ],
        "ignore_default_args": ["--enable-automation"],
    }
    if channel:
        kwargs["channel"] = channel
    return kwargs


def assert_ready(cfg: Any, name: str) -> tuple[bool, str]:
    status = profile_status(cfg, name)
    wdir = Path(status.working_dir)
    if not status.ready:
        return False, status.message
    if not (wdir / "Default").exists():
        return False, "앱 전용 복사본 구조가 올바르지 않습니다. '프로필 복사'를 다시 실행해 주세요."
    return True, status.message


def env_note() -> str:
    if sys.platform.startswith("win"):
        return "Windows: 크롬이 켜져 있어도 복사본은 별도 폴더라 함께 실행할 수 있습니다."
    return "복사본은 별도 폴더라 크롬과 함께 실행할 수 있습니다."

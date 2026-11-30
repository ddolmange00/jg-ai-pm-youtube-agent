"""크롬 프로필 연결.

평소 쓰는 크롬 '기본 프로필'은 자동 제어(원격 디버깅)가 막혀 있습니다(Chrome 136+).
그래서 이 앱은 자동화도, 사용자 로그인도 **앱 전용 프로필 폴더(profiles/유튜브1)** 하나에서 합니다.

두 가지 방법이 있습니다.

1. **창 열기(로그인) — 권장**
   실제 크롬(chrome.exe)을 `--user-data-dir=profiles/<name>` 으로 띄워(자동화 플래그 없음)
   그 창에서 한 번만 유튜브에 로그인하면, 이후 Playwright(`channel="chrome"`)가 **같은 폴더**로
   열기 때문에 로그인이 그대로 유지됩니다. Windows Chrome 127+ 의 App-Bound Encryption 과
   경로가 달라 쿠키가 안 풀리는 문제도 없습니다(처음부터 이 폴더의 쿠키라서).
2. **프로필 복사 — 보조**
   기존 크롬 프로필(유튜브1·2·3)을 이 폴더로 복사해 옵니다. 원본은 건드리지 않지만,
   Windows 에서는 복사해 온 쿠키가 복호화되지 않아 로그아웃 상태로 열릴 수 있습니다.
   그래서 이제는 '창 열기(로그인)'이 기본 동작입니다.
"""
from __future__ import annotations

import functools
import json
import os
import platform
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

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
    in_use: bool = False
    persona: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "working_dir": self.working_dir,
            "source_dir": self.source_dir,
            "ready": self.ready,
            "logged_in": self.logged_in,
            "message": self.message,
            "in_use": self.in_use,
            "persona": self.persona,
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


def _profile_initialized(profile_dir: Path) -> bool:
    """크롬이 이 폴더를 실제 프로필로 한 번이라도 초기화했는지.

    '창 열기(로그인)'로 만들기만 한 빈 폴더를 '사용 가능'으로 속이지 않기 위한 검사다.
    """
    if not profile_dir.exists():
        return False
    return (profile_dir / "Preferences").exists() or _cookies_db(profile_dir) is not None


def is_profile_in_use(wdir: Path) -> bool:
    """그 프로필 폴더로 크롬이 실행 중인지(힌트).

    크롬은 실행 중에 user-data-dir 에 잠금 파일을 만든다. 크래시 뒤 남을 수 있어
    '쓰는 중'으로 단정하지 않고 안내 문구에만 쓴다.
    """
    return any((wdir / name).exists() for name in ("lockfile", "SingletonLock", "SingletonCookie"))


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


def profile_persona(cfg: Any, name: str) -> str:
    for item in cfg.get("profiles.items", []) or []:
        if str(item.get("name", "")).strip() == name:
            return str(item.get("persona", "") or "").strip()
    return ""


def profile_status(cfg: Any, name: str) -> ProfileStatus:
    wdir = working_dir(name, cfg)
    source = find_source_profile(name, cfg)
    persona = profile_persona(cfg, name)
    if wdir.exists():
        pdir = wdir / "Default"
        ready = _profile_initialized(pdir)
        logged = login_hint(pdir) if pdir.exists() else None
        in_use = is_profile_in_use(wdir)
        if not ready:
            message = (
                "아직 빈 폴더입니다. '창 열기(로그인)'을 눌러 뜬 크롬 창에서 유튜브에 로그인하세요."
            )
        elif logged is False:
            message = (
                "유튜브 로그인이 확인되지 않습니다. '창 열기(로그인)'으로 크롬을 열어 로그인한 뒤 "
                "창을 닫고 '새로고침'을 누르세요."
            )
        else:
            message = "사용 가능 (앱 전용 프로필)"
        return ProfileStatus(
            name, str(wdir), str(source or ""), bool(ready), logged, message, in_use, persona
        )

    if source:
        logged = login_hint(source)
        return ProfileStatus(
            name,
            str(wdir),
            str(source),
            False,
            logged,
            f"'창 열기(로그인)'으로 이 프로필 폴더를 열어 유튜브에 로그인하거나, "
            f"기존 크롬 '{name}' 프로필을 '복사'할 수 있습니다.",
            False,
            persona,
        )
    return ProfileStatus(
        name,
        str(wdir),
        "",
        False,
        None,
        f"크롬에 '{name}' 프로필이 없습니다. '창 열기(로그인)'을 누르면 새 프로필 폴더로 크롬이 열리고, "
        f"거기서 유튜브에 로그인하면 바로 쓸 수 있습니다.",
        False,
        persona,
    )


def profile_names(cfg: Any) -> list[str]:
    names = [str(item.get("name", "")).strip() for item in (cfg.get("profiles.items", []) or [])]
    names = [n for n in names if n]
    if not names:
        names = ["유튜브1", "유튜브2", "유튜브3"]
    return names


# ── 프로필 추가·수정·삭제 (설정 화면) ───────────────────────
PROFILE_NAME_RE = re.compile(r"^[가-힣A-Za-z0-9 _-]{1,20}$")


def _clean_persona(persona: str) -> str:
    return " ".join(str(persona or "").split())[:120]


def add_profile(cfg: Any, name: str, persona: str = "") -> dict[str, Any]:
    name = str(name or "").strip()
    if not PROFILE_NAME_RE.match(name):
        return {
            "ok": False,
            "message": "프로필 이름은 한글·영문·숫자·공백·-·_ 로 1~20자까지 쓸 수 있습니다.",
        }
    names = profile_names(cfg)
    if name in names:
        return {"ok": False, "message": f"'{name}' 프로필이 이미 있습니다."}
    items = [dict(item) for item in (cfg.get("profiles.items", []) or [])]
    items.append({"name": name, "source_dir": "", "persona": _clean_persona(persona)})
    cfg.set("profiles.items", items, persist=True)
    return {"ok": True, "message": f"'{name}' 프로필을 추가했습니다.", "name": name}


def update_profile(cfg: Any, name: str, *, persona: str | None = None) -> dict[str, Any]:
    items = [dict(item) for item in (cfg.get("profiles.items", []) or [])]
    found = False
    for item in items:
        if str(item.get("name", "")).strip() == name:
            if persona is not None:
                item["persona"] = _clean_persona(persona)
            found = True
            break
    if not found:
        return {"ok": False, "message": f"'{name}' 프로필이 설정에 없습니다."}
    cfg.set("profiles.items", items, persist=True)
    return {"ok": True, "message": f"'{name}' 프로필 설정을 저장했습니다."}


def remove_profile(cfg: Any, name: str, *, delete_folder: bool = False) -> dict[str, Any]:
    items = [dict(item) for item in (cfg.get("profiles.items", []) or [])]
    remaining = [item for item in items if str(item.get("name", "")).strip() != name]
    if len(remaining) == len(items):
        return {"ok": False, "message": f"'{name}' 프로필이 설정에 없습니다."}
    wdir = working_dir(name, cfg)
    if delete_folder:
        if is_profile_in_use(wdir):
            return {
                "ok": False,
                "message": f"'{name}' 크롬 창이 열려 있어 폴더를 지울 수 없습니다. 창을 닫고 다시 시도하세요.",
            }
        shutil.rmtree(wdir, ignore_errors=True)
    cfg.set("profiles.items", remaining, persist=True)
    message = f"'{name}' 프로필을 목록에서 뺐습니다."
    if not delete_folder and wdir.exists():
        message += " 로그인 폴더는 남겨 두었습니다(다시 추가하면 그대로 씁니다)."
    return {"ok": True, "message": message}


def all_status(cfg: Any) -> list[dict[str, Any]]:
    return [profile_status(cfg, name).as_dict() for name in profile_names(cfg)]


def _ignore(_dir: str, names: list[str]) -> set[str]:
    ignored = set()
    for name in names:
        key = name.lower()
        if key in _IGNORE_DIRS_LOWER or key in _IGNORE_FILES_LOWER:
            ignored.add(name)
    return ignored


def sync_profile(cfg: Any, name: str, *, force: bool = False) -> dict[str, Any]:
    """크롬 프로필 → 앱 전용 복사본(profiles/<name>). (보조 기능, 권장은 '창 열기(로그인)')"""
    source = find_source_profile(name, cfg)
    if not source:
        return {
            "ok": False,
            "message": (
                f"크롬에서 '{name}' 프로필을 찾지 못했습니다. 그럴 때는 '창 열기(로그인)'을 누르세요. "
                "앱 전용 새 창이 열리고, 거기서 유튜브에 로그인하면 이 프로필로 바로 쓸 수 있습니다."
            ),
        }
    wdir = working_dir(name, cfg)
    if wdir.exists() and not force and _profile_initialized(wdir / "Default"):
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


def chrome_executable(cfg: Any = None) -> Path | None:
    """실제 크롬 실행 파일 경로.

    Playwright 의 `channel="chrome"` 과 같은 설치본을 써야 쿠키 복호화(앱 바인드 암호화)가 맞는다.
    설정에 `profiles.chrome_path` 가 있으면 그 경로를 먼저 쓴다.
    """
    if cfg is not None:
        configured = str(cfg.get("profiles.chrome_path", "") or "").strip().strip('"')
        if configured:
            path = Path(configured).expanduser()
            if path.exists():
                return path
    system = platform.system()
    candidates: list[Path] = []
    if system == "Windows":
        for env_key in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
            base = os.environ.get(env_key)
            if base:
                candidates.append(Path(base) / "Google" / "Chrome" / "Application" / "chrome.exe")
    elif system == "Darwin":
        candidates.append(Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"))
        candidates.append(
            Path.home() / "Applications" / "Google Chrome.app" / "Contents" / "MacOS" / "Google Chrome"
        )
    else:
        for exe_name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser"):
            found = shutil.which(exe_name)
            if found:
                candidates.append(Path(found))
    for path in candidates:
        if path.exists():
            return path
    return None


def prepare_working_dir(cfg: Any, name: str) -> Path:
    """앱 전용 프로필 폴더를 만든다(없으면). 크롬이 그대로 쓸 수 있게 Default 까지."""
    wdir = working_dir(name, cfg)
    (wdir / "Default").mkdir(parents=True, exist_ok=True)
    return wdir


def open_command(chrome_path: Path, wdir: Path, url: str) -> list[str]:
    """Pure Chrome 창 열기 명령. 자동화 플래그는 절대 넣지 않는다.

    `--enable-automation`/`--remote-debugging-*` 가 붙으면 구글 로그인이
    '이 브라우저 또는 앱은 안전하지 않을 수 있습니다'로 막힌다.
    """
    return [
        str(chrome_path),
        f"--user-data-dir={wdir}",
        "--profile-directory=Default",
        "--lang=ko-KR",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-session-crashed-bubble",
        "--hide-crash-restore-bubble",
        url,
    ]


def _spawn(cmd: list[str], cwd: Path) -> subprocess.Popen:
    """대시보드(서버)와 분리해서 크롬을 띄운다. 서버를 꺼도 창은 남는다."""
    kwargs: dict[str, Any] = {
        "cwd": str(cwd),
        "close_fds": True,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if platform.system() == "Windows":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(
            subprocess, "DETACHED_PROCESS", 0
        )
    else:
        kwargs["start_new_session"] = True
    return subprocess.Popen(cmd, **kwargs)


LOGIN_URL = "https://www.youtube.com"


def open_login_window(
    cfg: Any,
    name: str,
    *,
    url: str = LOGIN_URL,
    launcher: Callable[[list[str], Path], Any] | None = None,
) -> dict[str, Any]:
    """`[창 열기(로그인)]` — 앱 전용 프로필 폴더로 실제 크롬을 연다.

    이 창에서 한 번 로그인해 두면, 이후 Playwright 가 같은 폴더를 열기 때문에
    로그인 세션이 그대로 유지된다(복사해 온 쿠키의 복호화 문제 없음).
    """
    if name not in profile_names(cfg):
        return {"ok": False, "message": f"'{name}' 프로필은 설정(config.yaml profiles.items)에 없습니다."}
    chrome = chrome_executable(cfg)
    if not chrome:
        return {
            "ok": False,
            "message": (
                "크롬 실행 파일을 찾지 못했습니다. 크롬을 설치했는지 확인하거나, "
                "config.yaml 의 profiles.chrome_path 에 chrome.exe 전체 경로를 적어 주세요."
            ),
        }
    wdir = prepare_working_dir(cfg, name)
    cmd = open_command(chrome, wdir, url)
    spawn = launcher or _spawn
    try:
        process = spawn(cmd, wdir)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "message": f"크롬 창을 열지 못했습니다: {str(exc)[:200]}"}
    return {
        "ok": True,
        "message": (
            f"'{name}' 크롬 창을 열었습니다. 뜬 창에서 유튜브에 로그인한 뒤, "
            "창을 닫고 '새로고침'을 누르면 이 프로필이 '로그인됨'으로 바뀝니다."
        ),
        "command": cmd,
        "working_dir": str(wdir),
        "chrome": str(chrome),
        "pid": getattr(process, "pid", None),
    }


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
        return False, "프로필 폴더 구조가 올바르지 않습니다. '창 열기(로그인)'로 다시 열어 주세요."
    if status.logged_in is False:
        return False, status.message
    return True, status.message


def env_note() -> str:
    if sys.platform.startswith("win"):
        return "Windows: 크롬이 켜져 있어도 복사본은 별도 폴더라 함께 실행할 수 있습니다."
    return "복사본은 별도 폴더라 크롬과 함께 실행할 수 있습니다."

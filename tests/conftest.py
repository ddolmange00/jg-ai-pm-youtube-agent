"""테스트 공통 설정: 임시 DB/스크린샷 경로, 앱 임포트 준비."""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

TMP_ROOT = Path(tempfile.mkdtemp(prefix="jgtest-"))
os.environ["JG_DB_PATH"] = str(TMP_ROOT / "data" / "test.db")
os.environ["JG_SCREENSHOT_DIR"] = str(TMP_ROOT / "logs" / "screenshots")
os.environ["JG_PROFILE_DIR"] = str(TMP_ROOT / "profiles")

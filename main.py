"""진입점. 계층을 조립하는 곳(composition root)이라 계층 규칙의 대상이 아니다."""
import sys
from pathlib import Path

FROZEN = getattr(sys, "frozen", False)
if not FROZEN:
    sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from tunekeeper.app.logging_setup import configure_logging  # noqa: E402
from tunekeeper.app.settings_service import app_data_dir  # noqa: E402
from tunekeeper.ui.main_window import run  # noqa: E402

# exe 로 실행하면 포함된 파일은 임시 압축 해제 폴더(sys._MEIPASS)에 있다
ASSETS = (Path(sys._MEIPASS) if FROZEN else Path(__file__).resolve().parent) / "assets"

if __name__ == "__main__":
    configure_logging(app_data_dir() / "logs")
    run(icon_dir=ASSETS)

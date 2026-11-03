"""Downloads ffmpeg into a folder, for a copy of ClipShot shared from a server (install-linux.sh
--shared), so that each person doesn't need their own."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtWidgets import QApplication  # noqa: E402

from clipshot.app import _keep_none_alive  # noqa: E402
from clipshot.ffmpeg_setup import DownloadDialog  # noqa: E402

_keep_none_alive()
app = QApplication(sys.argv[:1])
dialog = DownloadDialog(folder=Path(sys.argv[1]))
dialog.exec()
if dialog.error:
    print(dialog.error)
sys.exit(0 if dialog.result_path else 1)

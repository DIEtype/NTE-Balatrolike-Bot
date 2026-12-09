"""Find local or installed trainer data without depending on the working directory."""
from functools import lru_cache
import json
import os
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
INSTALLED = ROOT.name == "app" and ROOT.parent.name == "NTE-Balatrolike-Bot"
HOME = Path(os.environ.get("BALATRO_TRAINING_HOME", ROOT.parent if INSTALLED else ROOT / ".local"))
SESSIONS = HOME / "sessions"
ANOMALY_ROOT = Path(os.environ.get("ANOMALY_ROOT", ROOT.parents[2] if INSTALLED else ROOT))
LOCAL_INPUTS = Path(os.environ.get("NTE_BOT_LOCAL_INPUTS", HOME / "local-inputs"))
PET_ROOT = Path(os.environ.get("ELYMS_PET_ROOT", ROOT / "live2d/pet"))
VISUAL_HELPER = Path(os.environ.get("CITYPAVER_BOARD_HELPER", LOCAL_INPUTS / "board-helper"))
VISION_ASSETS = LOCAL_INPUTS / "vision"


def visual_helper_ready(helper=None):
    """The board helper (nte-board-bot) is an optional screenshot add-on.

    Core play, shop binding and pack selection run on the Anomaly SDK alone.
    Only the image-only routes (targeted effect gestures, shop calibration and
    on-screen card names) need this directory.
    """
    helper = VISUAL_HELPER if helper is None else Path(helper)
    try:
        return (helper / "chapter_read.py").is_file()
    except OSError:
        return False


@lru_cache(maxsize=1)
def citypaver_installed():
    """Whether b1ank.city-paver is installed, taken from the plugin manifests.

    The collector only proves that Anomaly's IPC service exists; that is true
    even when CityPaver is absent. The installed manifest is the honest signal.
    """
    try:
        manifests = list((ANOMALY_ROOT / "Anomaly/plugins").glob("*/manifest.json"))
    except OSError:
        return False
    for path in manifests:
        try:
            document = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        if isinstance(document, dict) and document.get("id") == "b1ank.city-paver":
            return True
    return False

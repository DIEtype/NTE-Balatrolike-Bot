"""Find local or installed trainer data without depending on the working directory."""
import os
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
INSTALLED = ROOT.name == "app" and ROOT.parent.name == "NTE-Balatrolike-Bot"
HOME = Path(os.environ.get("BALATRO_TRAINING_HOME", ROOT.parent if INSTALLED else ROOT / ".local"))
SESSIONS = HOME / "sessions"
ANOMALY_ROOT = Path(os.environ.get("ANOMALY_ROOT", ROOT.parents[2] if INSTALLED else "D:/Anomaly"))
LOCAL_INPUTS = Path(os.environ.get("NTE_BOT_LOCAL_INPUTS", HOME / "local-inputs"))
PET_ROOT = Path(os.environ.get("ELYMS_PET_ROOT", ROOT / "live2d/pet"))
VISUAL_HELPER = Path(os.environ.get("CITYPAVER_BOARD_HELPER", LOCAL_INPUTS / "board-helper"))
VISION_ASSETS = LOCAL_INPUTS / "vision"

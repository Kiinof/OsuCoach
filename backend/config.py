"""Configuration centrale d'OsuCoach."""

from pathlib import Path
import os
import sys

APP_VERSION = "0.2"
GITHUB_REPO = os.getenv("OSUCOACH_GITHUB_REPO", "Kiinof/OsuCoach")

try:
    from . import _build_info  # type: ignore[attr-defined]
    BUILD_VERSION: str = str(getattr(_build_info, "BUILD_VERSION", APP_VERSION))
    BUILD_COMMIT: str = str(getattr(_build_info, "BUILD_COMMIT", ""))
except Exception:
    BUILD_VERSION = APP_VERSION
    BUILD_COMMIT = ""

if getattr(sys, "frozen", False):
    # En mode exécutable (.exe PyInstaller) :
    # - les fichiers statiques (frontend) sont dans le bundle _MEIPASS
    # - les données persistantes vont dans Documents\OsuCoach\ (propre, ne salit pas le Bureau)
    #   (ou dans .\data si une base locale existe déjà à côté de l'exe, ou via OSUCOACH_DATA_DIR)
    PROJECT_ROOT = Path(sys.executable).resolve().parent
    BUNDLE_ROOT = Path(getattr(sys, "_MEIPASS", PROJECT_ROOT))
    _env_data = os.getenv("OSUCOACH_DATA_DIR", "").strip()
    _portable_data = PROJECT_ROOT / "data"
    if _env_data:
        DATA_DIR = Path(_env_data)
    elif (_portable_data / "osucoach.db").is_file():
        DATA_DIR = _portable_data
    else:
        DATA_DIR = Path.home() / "Documents" / "OsuCoach"
else:
    PROJECT_ROOT = Path(__file__).resolve().parent.parent
    BUNDLE_ROOT = PROJECT_ROOT
    _env_data = os.getenv("OSUCOACH_DATA_DIR", "").strip()
    DATA_DIR = Path(_env_data) if _env_data else (PROJECT_ROOT / "data")

FRONTEND_DIR = BUNDLE_ROOT / "frontend"
DB_PATH = DATA_DIR / "osucoach.db"

TOSU_HOST = os.getenv("OSUCOACH_TOSU_HOST", "127.0.0.1")
TOSU_PORT = int(os.getenv("OSUCOACH_TOSU_PORT", "24050"))
TOSU_HTTP_BASE = f"http://{TOSU_HOST}:{TOSU_PORT}"
TOSU_WS_V2 = f"ws://{TOSU_HOST}:{TOSU_PORT}/websocket/v2"
TOSU_WS_PRECISE = f"ws://{TOSU_HOST}:{TOSU_PORT}/websocket/v2/precise"

APP_HOST = os.getenv("OSUCOACH_HOST", "127.0.0.1")
APP_PORT = int(os.getenv("OSUCOACH_PORT", "8765"))

# Paramètres d'analyse temps réel
ROLLING_UR_WINDOW = 30
DRIFT_MIN_SAMPLES = 12
DRIFT_WINDOW_SIZE = 24
DRIFT_THRESHOLD_MS = 7.5
DRIFT_SLOPE_THRESHOLD = 0.45  # ms par note vers le retard

# Fréquence d'envoi vers le frontend (Hz)
UI_BROADCAST_HZ = 20
CURSOR_SAMPLE_HZ = 60

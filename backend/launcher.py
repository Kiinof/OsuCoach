"""Lanceur silencieux OsuCoach (0 console) : démarre tosu en arrière-plan + serveur OsuCoach + icône System Tray."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import logging
import os
import re
import socket
import subprocess
import sys
import threading
import time
import webbrowser
import zipfile
from pathlib import Path
from typing import Optional

import httpx
import uvicorn

from .config import APP_HOST, APP_PORT, BUILD_VERSION, DATA_DIR, PROJECT_ROOT, TOSU_HOST, TOSU_PORT
from .updater import updater

DEFAULT_TOSU_DIR = Path(
    os.getenv("OSUCOACH_TOSU_DIR") or (Path.home() / "Documents" / "tosu")
)
LOCAL_TOSU_DIR = DATA_DIR / "tosu"
TOSU_LATEST_RELEASE_API = "https://api.github.com/repos/tosuapp/tosu/releases/latest"
LOG_DIR = DATA_DIR / "logs"
PID_FILE = DATA_DIR / "osucoach.pid"
DASHBOARD_URL = f"http://{APP_HOST}:{APP_PORT}/"
OVERLAY_URL = f"http://{APP_HOST}:{APP_PORT}/overlay?bg=black"

# Constantes Win32 System Tray
_WM_DESTROY = 0x0002
_WM_CLOSE = 0x0010
_WM_COMMAND = 0x0111
_WM_USER = 0x0400
_WM_TRAY = _WM_USER + 20
_WM_LBUTTONDBLCLK = 0x0203
_WM_RBUTTONUP = 0x0205
_WM_CONTEXTMENU = 0x007B

_NIM_ADD = 0x00000000
_NIM_MODIFY = 0x00000001
_NIM_DELETE = 0x00000002
_NIF_MESSAGE = 0x00000001
_NIF_ICON = 0x00000002
_NIF_TIP = 0x00000004
_MF_STRING = 0x00000000
_MF_SEPARATOR = 0x00000800
_TPM_RIGHTBUTTON = 0x0002

_CMD_OPEN_DASH = 1001
_CMD_OPEN_OVERLAY = 1002
_CMD_OPEN_DATA = 1006
_CMD_OPEN_LOGS = 1003
_CMD_CHECK_UPDATE = 1007
_CMD_RESTART = 1004
_CMD_QUIT = 1005


def _is_port_open(host: str, port: int, timeout: float = 0.25) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def ensure_tosu_no_auto_browser(tosu_dir: Path = DEFAULT_TOSU_DIR) -> bool:
    """S'assure que OPEN_DASHBOARD_ON_STARTUP=false dans tosu.env pour éviter l'ouverture de :24050."""
    env_path = tosu_dir / "tosu.env"
    try:
        tosu_dir.mkdir(parents=True, exist_ok=True)
        if not env_path.is_file():
            env_path.write_text("OPEN_DASHBOARD_ON_STARTUP=false\n", encoding="utf-8")
            return True
        text = env_path.read_text(encoding="utf-8", errors="ignore")
        if re.search(r"(?m)^OPEN_DASHBOARD_ON_STARTUP\s*=\s*false\s*$", text, re.IGNORECASE):
            return True
        if re.search(r"(?m)^OPEN_DASHBOARD_ON_STARTUP\s*=", text, re.IGNORECASE):
            updated = re.sub(
                r"(?m)^OPEN_DASHBOARD_ON_STARTUP\s*=.*$",
                "OPEN_DASHBOARD_ON_STARTUP=false",
                text,
                flags=re.IGNORECASE,
            )
        else:
            sep = "" if text.endswith("\n") or not text else "\n"
            updated = f"{text}{sep}OPEN_DASHBOARD_ON_STARTUP=false\n"
        env_path.write_text(updated, encoding="utf-8")
        return True
    except Exception:
        return False


def resolve_tosu_dir(
    default_dir: Path = DEFAULT_TOSU_DIR,
    local_dir: Path = LOCAL_TOSU_DIR,
) -> Optional[Path]:
    """Trouve un dossier existant contenant tosu.exe (env -> Documents/tosu -> data/tosu)."""
    candidates: list[Path] = []
    env_custom = os.getenv("OSUCOACH_TOSU_DIR", "").strip()
    if env_custom:
        candidates.append(Path(env_custom))
    candidates.extend([default_dir, local_dir])

    seen: set[str] = set()
    for cand in candidates:
        key = str(cand).lower()
        if key in seen:
            continue
        seen.add(key)
        if (cand / "tosu.exe").is_file():
            return cand
    return None


def _select_windows_tosu_asset(release_json: dict) -> Optional[tuple[str, str]]:
    """Sélectionne l'archive Windows standard (tosu-windows-*.zip, hors tosu-overlay)."""
    assets = release_json.get("assets") or []
    for asset in assets:
        name = str(asset.get("name") or "")
        url = str(asset.get("browser_download_url") or "")
        low = name.lower()
        if low.startswith("tosu-windows") and low.endswith(".zip") and "overlay" not in low and url:
            return name, url
    return None


def _safe_extract_zip(zip_path: Path, dest_dir: Path) -> None:
    """Extrait une archive zip dans dest_dir en bloquant toute traversée de chemin (ZipSlip)."""
    dest_resolved = dest_dir.resolve()
    with zipfile.ZipFile(zip_path, "r") as zf:
        for member in zf.infolist():
            member_path = (dest_resolved / member.filename).resolve()
            if not str(member_path).startswith(str(dest_resolved)):
                raise ValueError(f"Chemin zip invalide ignoré : {member.filename}")
        zf.extractall(dest_resolved)


def download_latest_tosu(target_dir: Path = LOCAL_TOSU_DIR) -> Optional[Path]:
    """Télécharge automatiquement la dernière release Windows de tosu depuis GitHub dans data/tosu/."""
    logger = logging.getLogger("osucoach.launcher")
    if sys.platform != "win32":
        return None

    target_dir.mkdir(parents=True, exist_ok=True)
    tmp_zip = target_dir / "_tosu_download.zip.part"
    headers = {
        "User-Agent": "OsuCoach-AutoSetup",
        "Accept": "application/vnd.github+json",
    }

    try:
        with httpx.Client(headers=headers, follow_redirects=True, timeout=30.0) as client:
            rel_resp = client.get(TOSU_LATEST_RELEASE_API)
            rel_resp.raise_for_status()
            picked = _select_windows_tosu_asset(rel_resp.json())
            if not picked:
                logger.warning("Aucun asset Windows trouvé dans la dernière release tosu.")
                return None
            asset_name, download_url = picked
            logger.info("Téléchargement automatique de %s...", asset_name)

            with client.stream("GET", download_url, timeout=120.0) as dl:
                dl.raise_for_status()
                with tmp_zip.open("wb") as out_fh:
                    for chunk in dl.iter_bytes(chunk_size=131072):
                        if chunk:
                            out_fh.write(chunk)

        _safe_extract_zip(tmp_zip, target_dir)
        tmp_zip.unlink(missing_ok=True)

        # Certains zips peuvent extraire dans un sous-dossier : localise tosu.exe
        if (target_dir / "tosu.exe").is_file():
            resolved_dir = target_dir
        else:
            found_exe = next(target_dir.rglob("tosu.exe"), None)
            if not found_exe:
                logger.warning("tosu.exe introuvable après extraction de l'archive.")
                return None
            resolved_dir = found_exe.parent

        ensure_tosu_no_auto_browser(resolved_dir)
        logger.info("tosu installé automatiquement dans %s", resolved_dir)
        return resolved_dir
    except Exception as exc:
        logger.warning("Téléchargement automatique de tosu impossible (%s) — mode Simulation reste dispo.", exc)
        try:
            tmp_zip.unlink(missing_ok=True)
        except Exception:
            pass
        return None


def _is_tosu_running() -> bool:
    if _is_port_open(TOSU_HOST, TOSU_PORT, timeout=0.2):
        return True
    if sys.platform != "win32":
        return False
    try:
        out = subprocess.check_output(
            ["tasklist", "/NH", "/FI", "IMAGENAME eq tosu.exe"],
            creationflags=subprocess.CREATE_NO_WINDOW,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=2.0,
        )
        return "tosu.exe" in out.lower()
    except Exception:
        return False


def start_tosu_hidden(
    tosu_dir: Optional[Path] = None,
    *,
    auto_download: bool = True,
) -> Optional[subprocess.Popen]:
    """Démarre tosu.exe sans AUCUNE console visible et sans ouvrir sa page web (télécharge si absent)."""
    if _is_tosu_running():
        return None

    chosen_dir = tosu_dir if (tosu_dir and (tosu_dir / "tosu.exe").is_file()) else resolve_tosu_dir()
    if chosen_dir is None and auto_download:
        chosen_dir = download_latest_tosu(LOCAL_TOSU_DIR)
    if chosen_dir is None:
        return None

    ensure_tosu_no_auto_browser(chosen_dir)
    tosu_exe = chosen_dir / "tosu.exe"
    if not tosu_exe.is_file():
        return None

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    tosu_log = (LOG_DIR / "tosu.log").open("wb")
    creationflags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    try:
        proc = subprocess.Popen(
            [str(tosu_exe)],
            cwd=str(chosen_dir),
            stdin=subprocess.DEVNULL,
            stdout=tosu_log,
            stderr=subprocess.STDOUT,
            creationflags=creationflags,
        )
        # Attente brève (max 2.5s) que tosu écoute sur 24050
        for _ in range(10):
            if _is_port_open(TOSU_HOST, TOSU_PORT, timeout=0.15):
                break
            time.sleep(0.2)
        return proc
    except Exception:
        try:
            tosu_log.close()
        except Exception:
            pass
        return None


def _setup_file_logging() -> None:
    """Redirige proprement les logs Python/Uvicorn vers data/logs/osucoach.log (vital sous pythonw.exe)."""
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log_path = LOG_DIR / "osucoach.log"
    # Tronque si le log dépasse 2 Mo
    try:
        if log_path.is_file() and log_path.stat().st_size > 2 * 1024 * 1024:
            log_path.write_text("", encoding="utf-8")
    except Exception:
        pass

    fh = open(log_path, "a", encoding="utf-8", buffering=1)
    if sys.stdout is None:
        sys.stdout = fh  # type: ignore[assignment]
    if sys.stderr is None:
        sys.stderr = fh  # type: ignore[assignment]

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=[logging.FileHandler(log_path, encoding="utf-8")],
        force=True,
    )


def _create_osu_tray_icon() -> int:
    """Crée une icône Windows 16x16 (cercle rose osu! blanc) en mémoire via GDI, fallback icône app."""
    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    try:
        class _BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [
                ("biSize", wt.DWORD), ("biWidth", ctypes.c_long), ("biHeight", ctypes.c_long),
                ("biPlanes", wt.WORD), ("biBitCount", wt.WORD), ("biCompression", wt.DWORD),
                ("biSizeImage", wt.DWORD), ("biXPelsPerMeter", ctypes.c_long),
                ("biYPelsPerMeter", ctypes.c_long), ("biClrUsed", wt.DWORD), ("biClrImportant", wt.DWORD),
            ]

        class _ICONINFO(ctypes.Structure):
            _fields_ = [
                ("fIcon", wt.BOOL), ("xHotspot", wt.DWORD), ("yHotspot", wt.DWORD),
                ("hbmMask", wt.HBITMAP), ("hbmColor", wt.HBITMAP),
            ]

        gdi32.CreateDIBSection.argtypes = [
            wt.HDC, ctypes.POINTER(_BITMAPINFOHEADER), wt.UINT,
            ctypes.POINTER(ctypes.c_void_p), wt.HANDLE, wt.DWORD,
        ]
        gdi32.CreateDIBSection.restype = wt.HBITMAP
        gdi32.CreateBitmap.argtypes = [ctypes.c_int, ctypes.c_int, wt.UINT, wt.UINT, wt.LPVOID]
        gdi32.CreateBitmap.restype = wt.HBITMAP
        gdi32.DeleteObject.argtypes = [wt.HGDIOBJ]
        gdi32.DeleteObject.restype = wt.BOOL
        user32.CreateIconIndirect.argtypes = [ctypes.POINTER(_ICONINFO)]
        user32.CreateIconIndirect.restype = wt.HICON

        size = 32
        bmi = _BITMAPINFOHEADER()
        bmi.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.biWidth = size
        bmi.biHeight = -size  # top-down BGRA
        bmi.biPlanes = 1
        bmi.biBitCount = 32
        bmi.biCompression = 0  # BI_RGB

        bits = ctypes.c_void_p()
        hbm_color = gdi32.CreateDIBSection(None, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
        if not hbm_color or not bits.value:
            raise RuntimeError("CreateDIBSection failed")

        # Dessine un cercle osu! rose vif (#FF66AA) avec anneau blanc
        buf = (ctypes.c_ubyte * (size * size * 4))()
        cx = cy = (size - 1) / 2.0
        for y in range(size):
            for x in range(size):
                d = ((x - cx) ** 2 + (y - cy) ** 2) ** 0.5
                idx = (y * size + x) * 4
                if d <= 14.8:
                    if d >= 11.4:
                        # Anneau extérieur blanc pur
                        b, g, r, a = 255, 255, 255, 255
                    elif d <= 5.2:
                        # Point central blanc translucide
                        b, g, r, a = 255, 255, 255, 235
                    else:
                        # Rose osu! #FF66AA (BGRA)
                        b, g, r, a = 170, 102, 255, 255
                    buf[idx] = b
                    buf[idx + 1] = g
                    buf[idx + 2] = r
                    buf[idx + 3] = a

        ctypes.memmove(bits.value, buf, len(buf))
        hbm_mask = gdi32.CreateBitmap(size, size, 1, 1, None)

        ii = _ICONINFO()
        ii.fIcon = True
        ii.hbmMask = hbm_mask
        ii.hbmColor = hbm_color
        hicon = user32.CreateIconIndirect(ctypes.byref(ii))
        gdi32.DeleteObject(hbm_color)
        gdi32.DeleteObject(hbm_mask)
        if hicon:
            return int(hicon)
    except Exception:
        pass

    # Fallback icône Windows standard
    user32.LoadIconW.argtypes = [wt.HINSTANCE, wt.LPCWSTR]
    user32.LoadIconW.restype = wt.HICON
    return int(user32.LoadIconW(None, ctypes.cast(32512, wt.LPCWSTR)) or 0)


class _TrayController:
    """Icône discrète dans la zone de notification Windows pour ouvrir/redémarrer/quitter OsuCoach."""

    def __init__(self, on_quit, on_restart, on_check_update=None) -> None:
        self._on_quit = on_quit
        self._on_restart = on_restart
        self._on_check_update = on_check_update
        self._hwnd: Optional[int] = None
        self._wndproc_ref = None
        self._hicon: int = 0

    def run_blocking(self) -> None:
        if sys.platform != "win32":
            return

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        shell32 = ctypes.windll.shell32

        class _WNDCLASSEXW(ctypes.Structure):
            _fields_ = [
                ("cbSize", ctypes.c_uint), ("style", ctypes.c_uint), ("lpfnWndProc", ctypes.c_void_p),
                ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int), ("hInstance", wt.HINSTANCE),
                ("hIcon", wt.HICON), ("hCursor", wt.HANDLE), ("hbrBackground", wt.HBRUSH),
                ("lpszMenuName", wt.LPCWSTR), ("lpszClassName", wt.LPCWSTR), ("hIconSm", wt.HICON),
            ]

        class _NOTIFYICONDATAW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wt.DWORD), ("hWnd", wt.HWND), ("uID", wt.UINT), ("uFlags", wt.UINT),
                ("uCallbackMessage", wt.UINT), ("hIcon", wt.HICON), ("szTip", wt.WCHAR * 128),
            ]

        # Signatures 64-bit strictes
        kernel32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
        kernel32.GetModuleHandleW.restype = wt.HMODULE
        user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
        user32.DefWindowProcW.restype = ctypes.c_ssize_t
        user32.RegisterClassExW.argtypes = [ctypes.POINTER(_WNDCLASSEXW)]
        user32.RegisterClassExW.restype = wt.ATOM
        user32.CreateWindowExW.argtypes = [
            wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID,
        ]
        user32.CreateWindowExW.restype = wt.HWND
        user32.DestroyWindow.argtypes = [wt.HWND]
        user32.DestroyWindow.restype = wt.BOOL
        user32.DestroyIcon.argtypes = [wt.HICON]
        user32.DestroyIcon.restype = wt.BOOL
        user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
        user32.PostMessageW.restype = wt.BOOL
        user32.PostQuitMessage.argtypes = [ctypes.c_int]
        user32.CreatePopupMenu.restype = wt.HMENU
        user32.AppendMenuW.argtypes = [wt.HMENU, wt.UINT, wt.WPARAM, wt.LPCWSTR]
        user32.AppendMenuW.restype = wt.BOOL
        user32.TrackPopupMenu.argtypes = [
            wt.HMENU, wt.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.HWND, wt.LPVOID,
        ]
        user32.TrackPopupMenu.restype = wt.BOOL
        user32.DestroyMenu.argtypes = [wt.HMENU]
        user32.DestroyMenu.restype = wt.BOOL
        user32.SetForegroundWindow.argtypes = [wt.HWND]
        user32.SetForegroundWindow.restype = wt.BOOL
        user32.GetCursorPos.argtypes = [ctypes.POINTER(wt.POINT)]
        user32.GetCursorPos.restype = wt.BOOL
        user32.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT]
        user32.GetMessageW.restype = wt.BOOL
        user32.TranslateMessage.argtypes = [ctypes.POINTER(wt.MSG)]
        user32.DispatchMessageW.argtypes = [ctypes.POINTER(wt.MSG)]
        shell32.Shell_NotifyIconW.argtypes = [wt.DWORD, ctypes.POINTER(_NOTIFYICONDATAW)]
        shell32.Shell_NotifyIconW.restype = wt.BOOL

        def _show_menu(hwnd: int) -> None:
            menu = user32.CreatePopupMenu()
            user32.AppendMenuW(menu, _MF_STRING, _CMD_OPEN_DASH, "Ouvrir le Dashboard OsuCoach")
            user32.AppendMenuW(menu, _MF_STRING, _CMD_OPEN_OVERLAY, "Ouvrir l'Overlay OBS")
            user32.AppendMenuW(menu, _MF_STRING, _CMD_OPEN_DATA, "Ouvrir le dossier des données")
            user32.AppendMenuW(menu, _MF_STRING, _CMD_OPEN_LOGS, "Ouvrir les logs")
            user32.AppendMenuW(menu, _MF_SEPARATOR, 0, None)
            user32.AppendMenuW(menu, _MF_STRING, _CMD_CHECK_UPDATE, f"Vérifier les mises à jour (v{BUILD_VERSION})")
            user32.AppendMenuW(menu, _MF_STRING, _CMD_RESTART, "Redémarrer OsuCoach")
            user32.AppendMenuW(menu, _MF_STRING, _CMD_QUIT, "Quitter OsuCoach (+ tosu)")
            pt = wt.POINT()
            user32.GetCursorPos(ctypes.byref(pt))
            user32.SetForegroundWindow(hwnd)
            user32.TrackPopupMenu(menu, _TPM_RIGHTBUTTON, pt.x, pt.y, 0, hwnd, None)
            user32.DestroyMenu(menu)

        wndproc_type = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)

        def _wndproc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
            if msg == _WM_TRAY:
                ev = lparam & 0xFFFF
                if ev == _WM_LBUTTONDBLCLK:
                    webbrowser.open(DASHBOARD_URL)
                elif ev in (_WM_RBUTTONUP, _WM_CONTEXTMENU):
                    _show_menu(hwnd)
                return 0
            if msg == _WM_COMMAND:
                cmd = wparam & 0xFFFF
                if cmd == _CMD_OPEN_DASH:
                    webbrowser.open(DASHBOARD_URL)
                elif cmd == _CMD_OPEN_OVERLAY:
                    webbrowser.open(OVERLAY_URL)
                elif cmd == _CMD_OPEN_DATA:
                    DATA_DIR.mkdir(parents=True, exist_ok=True)
                    os.startfile(str(DATA_DIR))
                elif cmd == _CMD_OPEN_LOGS:
                    LOG_DIR.mkdir(parents=True, exist_ok=True)
                    os.startfile(str(LOG_DIR))
                elif cmd == _CMD_CHECK_UPDATE:
                    if self._on_check_update is not None:
                        self._on_check_update()
                elif cmd == _CMD_RESTART:
                    self._on_restart()
                    user32.DestroyWindow(hwnd)
                elif cmd == _CMD_QUIT:
                    self._on_quit()
                    user32.DestroyWindow(hwnd)
                return 0
            if msg == _WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        self._wndproc_ref = wndproc_type(_wndproc)
        hinst = kernel32.GetModuleHandleW(None)
        cls_name = f"OsuCoachTray_{os.getpid()}"
        wc = _WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
        wc.lpfnWndProc = ctypes.cast(self._wndproc_ref, ctypes.c_void_p).value
        wc.hInstance = hinst
        wc.lpszClassName = cls_name
        user32.RegisterClassExW(ctypes.byref(wc))

        hwnd = user32.CreateWindowExW(0, cls_name, "OsuCoach", 0, 0, 0, 0, 0, None, None, hinst, None)
        if not hwnd:
            return
        self._hwnd = int(hwnd)
        self._hicon = _create_osu_tray_icon()

        nid = _NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(_NOTIFYICONDATAW)
        nid.hWnd = hwnd
        nid.uID = 1
        nid.uFlags = _NIF_MESSAGE | _NIF_ICON | _NIF_TIP
        nid.uCallbackMessage = _WM_TRAY
        nid.hIcon = self._hicon
        nid.szTip = f"OsuCoach v{BUILD_VERSION} — Actif ({APP_HOST}:{APP_PORT}) · Clic droit pour options"
        shell32.Shell_NotifyIconW(_NIM_ADD, ctypes.byref(nid))

        try:
            msg = wt.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            shell32.Shell_NotifyIconW(_NIM_DELETE, ctypes.byref(nid))
            if self._hicon:
                try:
                    user32.DestroyIcon(wt.HICON(self._hicon))
                except Exception:
                    pass


def main() -> None:
    _setup_file_logging()
    logger = logging.getLogger("osucoach.launcher")

    # Si OsuCoach tourne déjà sur le port 8765, ouvre simplement le dashboard sans doublon
    if _is_port_open(APP_HOST, APP_PORT, timeout=0.25):
        logger.info("OsuCoach est déjà actif sur %s — ouverture du navigateur.", DASHBOARD_URL)
        webbrowser.open(DASHBOARD_URL)
        return

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    PID_FILE.write_text(str(os.getpid()), encoding="utf-8")

    # 1) Lance tosu en arrière-plan (silencieux ; télécharge automatiquement si absent sans bloquer le dashboard)
    tosu_holder: dict[str, Optional[subprocess.Popen]] = {"proc": None}

    def _boot_tosu() -> None:
        proc = start_tosu_hidden(auto_download=True)
        tosu_holder["proc"] = proc
        if proc is not None:
            logger.info("tosu démarré silencieusement (PID %d).", proc.pid)
        else:
            logger.info("tosu déjà actif ou non démarré (reconnexion auto active).")

    if resolve_tosu_dir() is not None:
        # Déjà installé en local : démarrage direct avant Uvicorn (~0.3s)
        _boot_tosu()
    else:
        # Premier lancement sur un nouveau PC : télécharge et lance tosu en arrière-plan
        threading.Thread(target=_boot_tosu, name="osucoach-tosu-setup", daemon=True).start()

    # 2) Démarre Uvicorn dans un thread dédié (0 console) — import direct compatible PyInstaller (.exe)
    from .main import app as fastapi_app, engine as live_engine, simulator as live_simulator

    config = uvicorn.Config(
        fastapi_app,
        host=APP_HOST,
        port=APP_PORT,
        reload=False,
        log_config=None,
        access_log=False,
    )
    server = uvicorn.Server(config)
    server.install_signal_handlers = lambda: None  # type: ignore[method-assign]

    srv_thread = threading.Thread(target=server.run, name="osucoach-uvicorn", daemon=True)
    srv_thread.start()

    # 3) Ouvre uniquement le Dashboard OsuCoach dès que le serveur répond
    def _open_when_ready() -> None:
        if os.getenv("OSUCOACH_NO_BROWSER", "").strip().lower() in ("1", "true", "yes"):
            return
        for _ in range(30):
            if _is_port_open(APP_HOST, APP_PORT, timeout=0.2):
                webbrowser.open(DASHBOARD_URL)
                return
            time.sleep(0.2)

    threading.Thread(target=_open_when_ready, name="osucoach-browser", daemon=True).start()

    restart_requested = False
    tray_holder: dict[str, Optional[_TrayController]] = {"tray": None}

    def _stop_all() -> None:
        logger.info("Arrêt d'OsuCoach demandé.")
        updater.stop()
        server.should_exit = True
        proc = tosu_holder.get("proc")
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=2.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    def _exit_for_update() -> None:
        logger.info("Arrêt propre pour appliquer la mise à jour automatique...")
        _stop_all()
        tray_ref = tray_holder.get("tray")
        if tray_ref is not None and tray_ref._hwnd:
            try:
                ctypes.windll.user32.PostMessageW(wt.HWND(tray_ref._hwnd), _WM_CLOSE, 0, 0)
            except Exception:
                pass

    def _is_player_busy() -> bool:
        try:
            return live_engine.game_state_name == "Playing" or live_simulator.is_running
        except Exception:
            return False

    def _request_check_update() -> None:
        threading.Thread(
            target=lambda: updater.check_now(auto_apply=True),
            name="osucoach-manual-update",
            daemon=True,
        ).start()

    def _request_restart() -> None:
        nonlocal restart_requested
        restart_requested = True
        _stop_all()

    updater.configure(on_request_exit=_exit_for_update, is_busy_fn=_is_player_busy)
    updater.start_background_loop(initial_delay=2.5, interval_sec=1800.0)

    try:
        if sys.platform == "win32":
            tray = _TrayController(
                on_quit=_stop_all,
                on_restart=_request_restart,
                on_check_update=_request_check_update,
            )
            tray_holder["tray"] = tray

            def _watch_server() -> None:
                srv_thread.join()
                if tray._hwnd:
                    try:
                        ctypes.windll.user32.PostMessageW(wt.HWND(tray._hwnd), _WM_CLOSE, 0, 0)
                    except Exception:
                        pass

            threading.Thread(target=_watch_server, name="osucoach-watchdog", daemon=True).start()
            tray.run_blocking()
        else:
            srv_thread.join()
    finally:
        _stop_all()
        srv_thread.join(timeout=3.0)
        try:
            PID_FILE.unlink(missing_ok=True)
        except Exception:
            pass

    if restart_requested:
        creationflags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        if getattr(sys, "frozen", False):
            subprocess.Popen(
                [sys.executable],
                cwd=str(PROJECT_ROOT),
                creationflags=creationflags,
            )
        else:
            pythonw = PROJECT_ROOT / ".venv" / "Scripts" / "pythonw.exe"
            exe = str(pythonw if pythonw.is_file() else Path(sys.executable))
            subprocess.Popen(
                [exe, "-m", "backend.launcher"],
                cwd=str(PROJECT_ROOT),
                creationflags=creationflags,
            )


if __name__ == "__main__":
    import multiprocessing
    multiprocessing.freeze_support()
    main()

"""Capture adaptative de la position du curseur Windows projetée dans le playfield osu! (512x384).

S'adapte automatiquement :
- à la résolution physique du moniteur (1080p, 1440p, 4K, multi-écrans y compris coordonnées négatives),
- à la mise à l'échelle Windows (100%, 125%, 150%, 175%, 200%, DPI mixte par moniteur via Per-Monitor DPI v2),
- au format et mode d'affichage du jeu (Fullscreen, Borderless, Fenêtré, 4:3, 5:4, 16:10, 16:9, 21:9, 32:9),
- au mode Raw Input d'osu!lazer (écoute passive Win32 WM_INPUT RIDEV_INPUTSINK + sensibilité exacte)
  avec bascule automatique sur GetCursorPos DPI-aware pour les tablettes / périphériques absolus.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import sys
import threading
import time
from typing import Any, Optional, Tuple


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_uint32),
        ("rcMonitor", _RECT),
        ("rcWork", _RECT),
        ("dwFlags", ctypes.c_uint32),
    ]


# Structures Win32 Raw Input (WM_INPUT = 0x00FF, RIDEV_INPUTSINK = 0x00000100)
_WM_INPUT = 0x00FF
_RIDEV_INPUTSINK = 0x00000100
_RID_INPUT = 0x10000003
_RIM_TYPEMOUSE = 0
_MOUSE_MOVE_ABSOLUTE = 0x01


class _RAWINPUTDEVICE(ctypes.Structure):
    _fields_ = [
        ("usUsagePage", ctypes.c_ushort),
        ("usUsage", ctypes.c_ushort),
        ("dwFlags", ctypes.c_uint32),
        ("hwndTarget", wt.HWND),
    ]


class _RAWINPUTHEADER(ctypes.Structure):
    _fields_ = [
        ("dwType", ctypes.c_uint32),
        ("dwSize", ctypes.c_uint32),
        ("hDevice", wt.HANDLE),
        ("wParam", wt.WPARAM),
    ]


class _RAWMOUSE(ctypes.Structure):
    _fields_ = [
        ("usFlags", ctypes.c_ushort),
        ("usButtonFlags", ctypes.c_ushort),
        ("usButtonData", ctypes.c_ushort),
        ("ulRawButtons", ctypes.c_uint32),
        ("lLastX", ctypes.c_long),
        ("lLastY", ctypes.c_long),
        ("ulExtraInformation", ctypes.c_uint32),
    ]


class _RAWINPUT_MOUSE(ctypes.Structure):
    _fields_ = [
        ("header", _RAWINPUTHEADER),
        ("mouse", _RAWMOUSE),
    ]


class _WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_uint),
        ("style", ctypes.c_uint),
        ("lpfnWndProc", ctypes.c_void_p),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wt.HINSTANCE),
        ("hIcon", wt.HICON),
        ("hCursor", wt.HANDLE),
        ("hbrBackground", wt.HBRUSH),
        ("lpszMenuName", wt.LPCWSTR),
        ("lpszClassName", wt.LPCWSTR),
        ("hIconSm", wt.HICON),
    ]


class _RawMouseListener:
    """Thread passif Win32 WM_INPUT qui accumule les deltas matériels exacts (lLastX, lLastY)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._dx: float = 0.0
        self._dy: float = 0.0
        self._is_absolute: bool = False
        self._last_event_wall: float = 0.0
        self._active: bool = False
        self._started: bool = False
        self._wndproc_ref = None

    def ensure_started(self) -> None:
        if self._started or sys.platform != "win32":
            return
        self._started = True
        t = threading.Thread(target=self._run, name="osucoach-rawinput", daemon=True)
        t.start()

    def consume_deltas(self) -> tuple[float, float, bool, bool]:
        """Retourne (dx, dy, is_absolute, recently_active)."""
        now = time.monotonic()
        with self._lock:
            dx, dy = self._dx, self._dy
            self._dx = 0.0
            self._dy = 0.0
            is_abs = self._is_absolute
            recent = self._active and (now - self._last_event_wall) <= 3.0
        return dx, dy, is_abs, recent

    def clear_deltas(self) -> None:
        with self._lock:
            self._dx = 0.0
            self._dy = 0.0

    def _run(self) -> None:
        try:
            user32 = ctypes.windll.user32
            kernel32 = ctypes.windll.kernel32

            # Déclarations 64-bit strictes pour éviter toute troncature de pointeurs/handles sous Windows x64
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

            user32.RegisterRawInputDevices.argtypes = [
                ctypes.POINTER(_RAWINPUTDEVICE), wt.UINT, wt.UINT,
            ]
            user32.RegisterRawInputDevices.restype = wt.BOOL

            user32.GetRawInputData.argtypes = [
                wt.HANDLE, wt.UINT, wt.LPVOID, ctypes.POINTER(wt.UINT), wt.UINT,
            ]
            user32.GetRawInputData.restype = wt.UINT

            user32.GetMessageW.argtypes = [
                ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT,
            ]
            user32.GetMessageW.restype = wt.BOOL
            user32.TranslateMessage.argtypes = [ctypes.POINTER(wt.MSG)]
            user32.TranslateMessage.restype = wt.BOOL
            user32.DispatchMessageW.argtypes = [ctypes.POINTER(wt.MSG)]
            user32.DispatchMessageW.restype = ctypes.c_ssize_t

            wndproc_type = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)

            def _wndproc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
                if msg == _WM_INPUT:
                    size = wt.UINT(0)
                    user32.GetRawInputData(
                        wt.HANDLE(lparam),
                        _RID_INPUT,
                        None,
                        ctypes.byref(size),
                        ctypes.sizeof(_RAWINPUTHEADER),
                    )
                    if 0 < size.value <= 256:
                        buf = ctypes.create_string_buffer(size.value)
                        got = user32.GetRawInputData(
                            wt.HANDLE(lparam),
                            _RID_INPUT,
                            buf,
                            ctypes.byref(size),
                            ctypes.sizeof(_RAWINPUTHEADER),
                        )
                        if got >= ctypes.sizeof(_RAWINPUT_MOUSE):
                            ri = _RAWINPUT_MOUSE.from_buffer_copy(buf)
                            if ri.header.dwType == _RIM_TYPEMOUSE:
                                is_abs = bool(ri.mouse.usFlags & _MOUSE_MOVE_ABSOLUTE)
                                now = time.monotonic()
                                with self._lock:
                                    self._is_absolute = is_abs
                                    self._last_event_wall = now
                                    if not is_abs:
                                        self._dx += float(ri.mouse.lLastX)
                                        self._dy += float(ri.mouse.lLastY)
                    return 0
                return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

            self._wndproc_ref = wndproc_type(_wndproc)
            hinst = kernel32.GetModuleHandleW(None)
            cls_name = f"OsuCoachRawInput_{id(self)}"
            wc = _WNDCLASSEXW()
            wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
            wc.lpfnWndProc = ctypes.cast(self._wndproc_ref, ctypes.c_void_p).value
            wc.hInstance = hinst
            wc.lpszClassName = cls_name
            user32.RegisterClassExW(ctypes.byref(wc))

            # HWND_MESSAGE = (HWND)-3 (fenêtre invisible sans UI dédiée aux messages)
            hwnd_message = wt.HWND(-3)
            hwnd = user32.CreateWindowExW(
                0, cls_name, "", 0, 0, 0, 0, 0, hwnd_message, None, hinst, None
            )
            if not hwnd:
                return

            rid = _RAWINPUTDEVICE()
            rid.usUsagePage = 0x01  # Generic Desktop Controls
            rid.usUsage = 0x02      # Mouse
            rid.dwFlags = _RIDEV_INPUTSINK
            rid.hwndTarget = hwnd
            if not user32.RegisterRawInputDevices(ctypes.byref(rid), 1, ctypes.sizeof(_RAWINPUTDEVICE)):
                return

            self._active = True
            msg = wt.MSG()
            while user32.GetMessageW(ctypes.byref(msg), hwnd, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        except Exception:
            self._active = False


def compute_playfield_projection(
    viewport_w: float,
    viewport_h: float,
) -> tuple[float, float, float, float, float]:
    """Calcule (scale, playfield_w, playfield_h, offset_x, offset_y) pour N'IMPORTE QUEL ratio d'écran osu!."""
    vw = max(1.0, float(viewport_w))
    vh = max(1.0, float(viewport_h))
    # OsuPlayfieldAdjustmentContainer : le 512x384 occupe 80% de la dimension limitante (4:3, 5:4, 16:10, 16:9, 21:9, 32:9...)
    scale = min((vw * 0.8) / 512.0, (vh * 0.8) / 384.0)
    playfield_w = 512.0 * scale
    playfield_h = 384.0 * scale
    offset_x = (vw - playfield_w) * 0.5
    # Décalage vertical natif osu!standard (+8 osu!px sous le centre exact)
    offset_y = (vh - playfield_h) * 0.5 + 8.0 * scale
    return scale, playfield_w, playfield_h, offset_x, offset_y


def project_screen_to_osu(
    cursor_x: float,
    cursor_y: float,
    client_left: float,
    client_top: float,
    client_w: float,
    client_h: float,
) -> tuple[float, float]:
    """Projette une coordonnée écran physique Windows dans le playfield osu! (512x384)."""
    cx = float(cursor_x) - float(client_left)
    cy = float(cursor_y) - float(client_top)
    _, playfield_w, playfield_h, offset_x, offset_y = compute_playfield_projection(client_w, client_h)
    osu_x = ((cx - offset_x) / max(1.0, playfield_w)) * 512.0
    osu_y = ((cy - offset_y) / max(1.0, playfield_h)) * 384.0
    return osu_x, osu_y


def _format_aspect_ratio(w: int, h: int) -> str:
    if h <= 0 or w <= 0:
        return "—"
    r = w / float(h)
    for label, target in (
        ("32:9", 32.0 / 9.0),
        ("21:9", 21.0 / 9.0),
        ("16:9", 16.0 / 9.0),
        ("16:10", 16.0 / 10.0),
        ("4:3", 4.0 / 3.0),
        ("5:4", 5.0 / 4.0),
    ):
        if abs(r - target) <= 0.08:
            return label
    return f"{r:.2f}:1"


class CursorTracker:
    """Lit la position curseur en pixels physiques (Raw Input / DPI-aware) et la projette en 512x384."""

    _dpi_initialized: bool = False
    _dpi_mode: str = "uninitialized"
    _raw_listener: Optional[_RawMouseListener] = None

    def __init__(self) -> None:
        self._is_windows = sys.platform == "win32"
        self._user32 = ctypes.windll.user32 if self._is_windows else None
        if self._is_windows and not CursorTracker._dpi_initialized:
            CursorTracker._dpi_mode = self._enable_dpi_awareness()
            CursorTracker._dpi_initialized = True
        if self._is_windows and CursorTracker._raw_listener is None:
            CursorTracker._raw_listener = _RawMouseListener()
            CursorTracker._raw_listener.ensure_started()

        self._last_pos: Optional[Tuple[float, float]] = None
        self._movement_samples: int = 0
        self._total_samples: int = 0
        self._override_pos: Optional[Tuple[float, float]] = None

        # État virtuel Raw Input (identique à RawInputHandler d'osu!lazer)
        self._raw_cx: Optional[float] = None
        self._raw_cy: Optional[float] = None
        self._capture_source: str = "os_cursor"

        # Cache léger de la fenêtre osu! + télémétrie d'affichage détectée
        self._cached_osu_hwnd: Optional[int] = None
        self._last_hwnd_scan_wall: float = 0.0
        self._display_info: dict[str, Any] = {
            "dpi_mode": CursorTracker._dpi_mode,
            "dpi_scale_pct": 100,
            "client_w": 0,
            "client_h": 0,
            "client_left": 0,
            "client_top": 0,
            "monitor_w": 0,
            "monitor_h": 0,
            "aspect": "—",
            "window_mode": "unknown",
            "capture_source": "os_cursor",
        }

    @staticmethod
    def _enable_dpi_awareness() -> str:
        """Active Per-Monitor DPI Awareness v2 pour lire les vrais pixels physiques quel que soit le zoom Windows."""
        try:
            if ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
                return "per_monitor_v2"
        except Exception:
            pass
        try:
            res = ctypes.windll.shcore.SetProcessDpiAwareness(2)
            if res in (0, -2147024891):
                return "per_monitor_v1"
        except Exception:
            pass
        try:
            if ctypes.windll.user32.SetProcessDPIAware():
                return "system_dpi"
        except Exception:
            pass
        return "unaware"

    def reset(self) -> None:
        self._last_pos = None
        self._movement_samples = 0
        self._total_samples = 0
        self._override_pos = None
        self._raw_cx = None
        self._raw_cy = None
        if CursorTracker._raw_listener is not None:
            CursorTracker._raw_listener.clear_deltas()

    def inject_position(self, x: float, y: float) -> None:
        """Utilisé par le mode simulation ou si tosu fournit directement cursor.position."""
        self._override_pos = (float(x), float(y))
        self._total_samples += 1
        self._movement_samples += 1

    def get_display_info(self) -> dict[str, Any]:
        return dict(self._display_info)

    def _get_window_title(self, hwnd: int) -> str:
        if not self._user32 or not hwnd:
            return ""
        try:
            length = int(self._user32.GetWindowTextLengthW(hwnd))
            if length <= 0 or length > 256:
                return ""
            buf = ctypes.create_unicode_buffer(length + 1)
            self._user32.GetWindowTextW(hwnd, buf, length + 1)
            return buf.value
        except Exception:
            return ""

    @staticmethod
    def _is_osu_title(title: str) -> bool:
        low = title.strip().lower()
        return low == "osu!" or low.startswith("osu! ") or low.startswith("osu!lazer")

    def _find_osu_hwnd(self) -> Optional[int]:
        """Localise précisément la fenêtre du jeu osu! (évite de mesurer un navigateur ou un overlay)."""
        if not self._user32:
            return None

        fg = int(self._user32.GetForegroundWindow() or 0)
        if fg and self._is_osu_title(self._get_window_title(fg)):
            self._cached_osu_hwnd = fg
            return fg

        if self._cached_osu_hwnd:
            if self._user32.IsWindow(self._cached_osu_hwnd) and self._user32.IsWindowVisible(self._cached_osu_hwnd):
                if self._is_osu_title(self._get_window_title(self._cached_osu_hwnd)):
                    return self._cached_osu_hwnd
            self._cached_osu_hwnd = None

        now = time.monotonic()
        if (now - self._last_hwnd_scan_wall) < 1.5:
            return fg or None
        self._last_hwnd_scan_wall = now

        found: list[int] = []
        enum_proc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

        def _cb(hwnd: int, _lp: int) -> bool:
            if not self._user32.IsWindowVisible(hwnd):
                return True
            if self._is_osu_title(self._get_window_title(hwnd)):
                rc = _RECT()
                if self._user32.GetClientRect(hwnd, ctypes.byref(rc)):
                    if (rc.right - rc.left) >= 320 and (rc.bottom - rc.top) >= 240:
                        found.append(int(hwnd))
                        return False
            return True

        try:
            self._user32.EnumWindows(enum_proc(_cb), 0)
        except Exception:
            pass

        if found:
            self._cached_osu_hwnd = found[0]
            return found[0]
        return fg or None

    def _get_window_dpi_scale_pct(self, hwnd: Optional[int]) -> int:
        if not self._user32 or not hwnd:
            return 100
        try:
            dpi = int(self._user32.GetDpiForWindow(hwnd))
            if 72 <= dpi <= 480:
                return int(round((dpi / 96.0) * 100.0))
        except Exception:
            pass
        return 100

    def _resolve_game_rect(
        self,
        res_width: int,
        res_height: int,
        is_fullscreen: bool = False,
        fullscreen_w: int = 0,
        fullscreen_h: int = 0,
    ) -> tuple[int, int, int, int]:
        """Résout (left, top, width, height) réels du canvas osu! en pixels physiques."""
        hwnd = self._find_osu_hwnd()
        mon_left, mon_top = 0, 0
        mon_w = max(320, int(res_width or 1920))
        mon_h = max(240, int(res_height or 1080))
        client_left, client_top = 0, 0
        client_w, client_h = mon_w, mon_h
        has_client = False

        if hwnd and self._user32:
            try:
                hmon = self._user32.MonitorFromWindow(hwnd, 2)
                if hmon:
                    mi = _MONITORINFO()
                    mi.cbSize = ctypes.sizeof(_MONITORINFO)
                    if self._user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
                        mon_left = int(mi.rcMonitor.left)
                        mon_top = int(mi.rcMonitor.top)
                        mon_w = max(320, int(mi.rcMonitor.right - mi.rcMonitor.left))
                        mon_h = max(240, int(mi.rcMonitor.bottom - mi.rcMonitor.top))
            except Exception:
                pass

            rect = _RECT()
            if self._user32.GetClientRect(hwnd, ctypes.byref(rect)):
                w = int(rect.right - rect.left)
                h = int(rect.bottom - rect.top)
                if w >= 320 and h >= 240:
                    origin = _POINT(0, 0)
                    if self._user32.ClientToScreen(hwnd, ctypes.byref(origin)):
                        client_left, client_top = int(origin.x), int(origin.y)
                        client_w, client_h = w, h
                        has_client = True

        if not has_client:
            client_left, client_top = mon_left, mon_top
            if is_fullscreen and fullscreen_w >= 320 and fullscreen_h >= 240:
                client_w, client_h = int(fullscreen_w), int(fullscreen_h)
            else:
                client_w, client_h = mon_w, mon_h

        if abs(client_w - mon_w) <= 2 and abs(client_h - mon_h) <= 2:
            win_mode = "fullscreen" if is_fullscreen else "borderless"
        else:
            win_mode = "windowed"

        self._display_info = {
            "dpi_mode": CursorTracker._dpi_mode,
            "dpi_scale_pct": self._get_window_dpi_scale_pct(hwnd),
            "client_w": client_w,
            "client_h": client_h,
            "client_left": client_left,
            "client_top": client_top,
            "monitor_w": mon_w,
            "monitor_h": mon_h,
            "aspect": _format_aspect_ratio(client_w, client_h),
            "window_mode": win_mode,
            "capture_source": self._capture_source,
        }
        return client_left, client_top, client_w, client_h

    def sample(
        self,
        res_width: int = 1920,
        res_height: int = 1080,
        game_focused: bool = True,
        tablet_driver_enabled: bool = False,
        is_fullscreen: bool = False,
        fullscreen_w: int = 0,
        fullscreen_h: int = 0,
        raw_input: bool = False,
        mouse_sensitivity: float = 1.0,
    ) -> Tuple[Optional[float], Optional[float], bool]:
        """Retourne (osu_x, osu_y, valid) dans l'espace 512x384."""
        if self._override_pos is not None:
            return self._override_pos[0], self._override_pos[1], True

        if not self._is_windows or self._user32 is None or not game_focused:
            return None, None, False

        if tablet_driver_enabled:
            return None, None, False

        try:
            pt = _POINT()
            if not self._user32.GetCursorPos(ctypes.byref(pt)):
                return None, None, False

            client_left, client_top, client_w, client_h = self._resolve_game_rect(
                res_width=res_width,
                res_height=res_height,
                is_fullscreen=is_fullscreen,
                fullscreen_w=fullscreen_w,
                fullscreen_h=fullscreen_h,
            )

            # Si osu!lazer utilise Raw Input souris (relatif), intègre les vrais deltas matériels WM_INPUT
            # (immunisé contre le blocage au bord d'écran, le multi-écran et l'accélération Windows !)
            used_raw = False
            if raw_input and CursorTracker._raw_listener is not None:
                dx, dy, is_abs, recent = CursorTracker._raw_listener.consume_deltas()
                if recent and not is_abs:
                    sens = max(0.1, min(10.0, float(mouse_sensitivity or 1.0)))
                    if self._raw_cx is None or self._raw_cy is None:
                        init_x = float(pt.x - client_left)
                        init_y = float(pt.y - client_top)
                        if 0.0 <= init_x <= client_w and 0.0 <= init_y <= client_h:
                            self._raw_cx, self._raw_cy = init_x, init_y
                        else:
                            self._raw_cx, self._raw_cy = client_w * 0.5, client_h * 0.5
                    self._raw_cx = max(0.0, min(float(client_w), self._raw_cx + dx * sens))
                    self._raw_cy = max(0.0, min(float(client_h), self._raw_cy + dy * sens))
                    osu_x, osu_y = project_screen_to_osu(
                        self._raw_cx, self._raw_cy, 0.0, 0.0, client_w, client_h
                    )
                    used_raw = True
                    self._capture_source = "raw_input"
                elif is_abs:
                    self._raw_cx = None
                    self._raw_cy = None

            if not used_raw:
                self._capture_source = "os_cursor"
                osu_x, osu_y = project_screen_to_osu(
                    pt.x, pt.y, client_left, client_top, client_w, client_h
                )
            self._display_info["capture_source"] = self._capture_source

            self._total_samples += 1
            if self._last_pos is not None:
                if abs(osu_x - self._last_pos[0]) > 0.25 or abs(osu_y - self._last_pos[1]) > 0.25:
                    self._movement_samples += 1
            self._last_pos = (osu_x, osu_y)

            in_extended_bounds = (-240.0 <= osu_x <= 752.0) and (-160.0 <= osu_y <= 544.0)
            return round(osu_x, 2), round(osu_y, 2), in_extended_bounds
        except Exception:
            return None, None, False

    @property
    def has_reliable_movement(self) -> bool:
        if self._override_pos is not None:
            return True
        if self._total_samples < 5:
            return False
        return (self._movement_samples / max(1, self._total_samples)) >= 0.08

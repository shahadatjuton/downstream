"""Small Windows shell touches that Qt 6 does not offer: a dark title bar that matches the dark
theme, and download progress on the taskbar button. Everything here is best effort: on another
platform, or if Windows refuses, nothing happens."""

from __future__ import annotations

import sys

from PySide6.QtCore import QEvent, QObject
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication, QWidget


def _on_windows() -> bool:
    return sys.platform == "win32" and QGuiApplication.platformName() == "windows"


# ----------------------------------------------------------- dark title bars
def set_title_bar_dark(widget: QWidget, dark: bool) -> None:
    """Ask Windows to draw this window's title bar dark (or light again)."""
    if not _on_windows() or not widget.isWindow():
        return
    try:
        import ctypes

        hwnd = int(widget.winId())
        value = ctypes.c_int(1 if dark else 0)
        dwm = ctypes.windll.dwmapi
        # 20 = DWMWA_USE_IMMERSIVE_DARK_MODE (Windows 10 2004 and later); 19 was its number before that.
        if dwm.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(value), ctypes.sizeof(value)) != 0:
            dwm.DwmSetWindowAttribute(hwnd, 19, ctypes.byref(value), ctypes.sizeof(value))
    except Exception:  # noqa: BLE001 - cosmetic only
        pass


class _TitleBars(QObject):
    """Keeps the title bar of every window in step with the theme, including windows opened later."""

    def __init__(self, app: QApplication) -> None:
        super().__init__(app)
        self.dark = False

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        if event.type() == QEvent.Type.Show and isinstance(obj, QWidget) and obj.isWindow():
            set_title_bar_dark(obj, self.dark)
        return False


_title_bars: _TitleBars | None = None


def follow_theme(app: QApplication, dark: bool) -> None:
    """Call whenever the theme is applied: title bars of open and future windows match it."""
    global _title_bars
    if not _on_windows():
        return
    if _title_bars is None:
        _title_bars = _TitleBars(app)
        app.installEventFilter(_title_bars)
    _title_bars.dark = dark
    for widget in app.topLevelWidgets():
        if widget.isVisible():
            set_title_bar_dark(widget, dark)


# ---------------------------------------------------------- taskbar progress
TBPF_NOPROGRESS, TBPF_NORMAL, TBPF_ERROR, TBPF_PAUSED = 0, 2, 4, 8


class TaskbarProgress:
    """The green bar inside the app's taskbar button (ITaskbarList3), like browsers show for
    their downloads. `set(None)` removes it."""

    def __init__(self) -> None:
        self._ptr = None
        self._set_value = None
        self._set_state = None
        self._last: tuple[int, int] | None = None
        if not _on_windows():
            return
        try:
            import ctypes
            from ctypes import wintypes

            class GUID(ctypes.Structure):
                _fields_ = [
                    ("a", wintypes.DWORD),
                    ("b", wintypes.WORD),
                    ("c", wintypes.WORD),
                    ("d", ctypes.c_ubyte * 8),
                ]

            def guid(a: int, b: int, c: int, *d: int) -> GUID:
                return GUID(a, b, c, (ctypes.c_ubyte * 8)(*d))

            clsid = guid(0x56FDF344, 0xFD6D, 0x11D0, 0x95, 0x8A, 0x00, 0x60, 0x97, 0xC9, 0xA0, 0x90)
            iid = guid(0xEA1AFB91, 0x9E28, 0x4B86, 0x90, 0xE9, 0x9E, 0x9F, 0x8A, 0x5E, 0xEF, 0xAF)
            ptr = ctypes.c_void_p()
            ole32 = ctypes.windll.ole32
            ole32.CoCreateInstance.argtypes = [
                ctypes.POINTER(GUID), ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p),
            ]  # fmt: skip
            ole32.CoCreateInstance.restype = ctypes.c_long
            if ole32.CoCreateInstance(ctypes.byref(clsid), None, 1, ctypes.byref(iid), ctypes.byref(ptr)) != 0:
                return
            if not ptr.value:
                return
            vtable = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
            # IUnknown 0-2, ITaskbarList 3-7 (HrInit = 3), ITaskbarList2 8, then SetProgressValue 9, SetProgressState 10.
            hr_init = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p)(vtable[3])
            if hr_init(ptr) != 0:
                return
            self._set_value = ctypes.WINFUNCTYPE(
                ctypes.c_long, ctypes.c_void_p, wintypes.HWND, ctypes.c_ulonglong, ctypes.c_ulonglong
            )(vtable[9])
            self._set_state = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, wintypes.HWND, ctypes.c_int)(
                vtable[10]
            )
            self._ptr = ptr
        except Exception:  # noqa: BLE001 - cosmetic only
            self._ptr = None

    @property
    def available(self) -> bool:
        return self._ptr is not None

    def set(self, window: QWidget, fraction: float | None, state: int = TBPF_NORMAL) -> None:
        """fraction 0..1 shows the bar; None hides it. Repeated identical values cost nothing."""
        if self._ptr is None or self._set_value is None or self._set_state is None:
            return
        value = (-1, TBPF_NOPROGRESS) if fraction is None else (int(max(0.0, min(1.0, fraction)) * 1000), state)
        if value == self._last:
            return
        self._last = value
        try:
            hwnd = int(window.winId())
            if fraction is None:
                self._set_state(self._ptr, hwnd, TBPF_NOPROGRESS)
            else:
                self._set_state(self._ptr, hwnd, state)
                self._set_value(self._ptr, hwnd, value[0], 1000)
        except Exception:  # noqa: BLE001
            self._ptr = None

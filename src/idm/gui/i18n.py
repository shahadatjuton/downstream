"""Interface languages.

The interface is written in English. A translation is a plain dict of English text -> translated
text (see the `locales` package); adding a language means adding one file there and one line to
LANGUAGES. Two things apply it:

* `tr(text)` for strings built at run time (status words, column headers, button labels that
  change), and
* a watcher that translates every window, dialog and menu when it is shown: labels, buttons,
  tabs, tool tips, menu entries, column headers. Text that has no translation stays English.

Keys are stored without the '&' shortcut marker, the trailing '…' and the '\\tShortcut' part of
menu entries; `tr` puts those back.
"""

from __future__ import annotations

import re

from PySide6.QtCore import QEvent, QLocale, QObject
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QComboBox,
    QGroupBox,
    QLabel,
    QLineEdit,
    QMenu,
    QTableWidget,
    QTabWidget,
    QTreeWidget,
    QWidget,
)

from .locales import bn

LANGUAGES = {"en": "English", "bn": "বাংলা (Bengali)"}
_TABLES = {"bn": bn.STRINGS}  # imported by name so a packaged exe always contains them

_current: dict[str, str] = {}
_code = "en"
_SHORTCUT_NOTE = re.compile(r"^(.*?)(  \([^()]*\))$", re.DOTALL)  # 'Add one link  (Ctrl+N)'


def resolve_language(setting: str) -> str:
    """'auto' follows the Windows display language; anything unknown falls back to English."""
    code = (setting or "auto").lower()
    if code == "auto":
        code = QLocale.system().name().split("_")[0].lower()
    return code if code in LANGUAGES else "en"


def set_language(code: str) -> str:
    """Load the table for `code` ('en' clears it). Returns the code actually in use."""
    global _current, _code
    code = code if code in LANGUAGES else "en"
    if code == "en":
        _current = {}
    else:
        _current = dict(_TABLES[code])
    _code = code
    return code


def language() -> str:
    return _code


def tr(text: str) -> str:
    """The translation of `text` in the current language, or `text` itself."""
    if not _current or not text:
        return text
    hit = _current.get(text)
    if hit is not None:
        return hit
    core, tab, shortcut = text.partition("\t")
    clean = core.replace("&", "")
    dots = clean.endswith("…")
    hit = _current.get(clean[:-1] if dots else clean) or _current.get(clean)
    if hit is None:
        noted = _SHORTCUT_NOTE.match(text)
        if noted and noted.group(1) in _current:
            return _current[noted.group(1)] + noted.group(2)
        return text
    return hit + ("…" if dots and not hit.endswith("…") else "") + tab + shortcut


def clean_key(text: str) -> str:
    """How a piece of interface text is looked up: no '&', no trailing '…', no shortcut."""
    core = text.partition("\t")[0].replace("&", "")
    return core[:-1] if core.endswith("…") else core


# ------------------------------------------------------------- applying it
def _apply(get, put) -> None:
    text = get()
    if text:
        new = tr(text)
        if new != text:
            put(new)


def translate_action(action: QAction) -> None:
    _apply(action.text, action.setText)
    _apply(action.toolTip, action.setToolTip)
    _apply(action.iconText, action.setIconText)
    _apply(action.statusTip, action.setStatusTip)


def translate_widget(w: QWidget) -> None:
    _apply(w.toolTip, w.setToolTip)
    if w.isWindow():
        _apply(w.windowTitle, w.setWindowTitle)
    if isinstance(w, QLabel | QAbstractButton):
        _apply(w.text, w.setText)
    elif isinstance(w, QLineEdit):
        _apply(w.placeholderText, w.setPlaceholderText)
    elif isinstance(w, QGroupBox | QMenu):
        _apply(w.title, w.setTitle)
    elif isinstance(w, QTabWidget):
        for i in range(w.count()):
            _apply(lambda i=i: w.tabText(i), lambda t, i=i: w.setTabText(i, t))
    elif isinstance(w, QComboBox):
        for i in range(w.count()):
            _apply(lambda i=i: w.itemText(i), lambda t, i=i: w.setItemText(i, t))
    elif isinstance(w, QTreeWidget):
        head = w.headerItem()
        if head is not None:
            for col in range(w.columnCount()):
                _apply(lambda c=col: head.text(c), lambda t, c=col: head.setText(c, t))
    elif isinstance(w, QTableWidget):
        for col in range(w.columnCount()):
            item = w.horizontalHeaderItem(col)
            if item is not None:
                _apply(item.text, item.setText)


def translate_tree(root: QWidget) -> None:
    """Translate a window (or menu) and everything inside it. Safe to call again: text that is
    already translated is not a key any more."""
    if not _current:
        return
    for w in (root, *root.findChildren(QWidget)):
        translate_widget(w)
    seen: set[int] = set()
    for action in (*root.actions(), *root.findChildren(QAction)):
        if id(action) not in seen:
            seen.add(id(action))
            translate_action(action)


class _Watcher(QObject):
    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        if event.type() == QEvent.Type.Show and isinstance(obj, QWidget) and obj.isWindow():
            translate_tree(obj)
        return False


_watcher: _Watcher | None = None


def install(app: QApplication, setting: str = "auto") -> str:
    """Choose the language and start translating windows as they appear. Returns the code in use."""
    global _watcher
    code = set_language(resolve_language(setting))
    if _watcher is not None:
        app.removeEventFilter(_watcher)
        _watcher = None
    if code != "en":
        _watcher = _Watcher(app)
        app.installEventFilter(_watcher)
    return code

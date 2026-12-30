"""'Add batch download' (IDM: Tasks › Add batch download): a link with a * wildcard that is
replaced by a run of numbers or letters, e.g. https://site/img*.jpg with 001 … 120."""

from __future__ import annotations

from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

MAX_BATCH = 5000


def expand_numbers(template: str, first: int, last: int, width: int = 1) -> list[str]:
    """Replace every * in `template` with first..last (inclusive), zero-padded to `width` digits."""
    if "*" not in template or last < first:
        return []
    return [
        template.replace("*", str(n).zfill(max(1, width))) for n in range(first, min(last, first + MAX_BATCH - 1) + 1)
    ]


def expand_letters(template: str, first: str, last: str) -> list[str]:
    """Replace every * with the letters first..last (a..f, or A..F)."""
    if "*" not in template or len(first) != 1 or len(last) != 1 or ord(last) < ord(first):
        return []
    return [template.replace("*", chr(c)) for c in range(ord(first), ord(last) + 1)]


class BatchDownloadDialog(QDialog):
    def __init__(self, template: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Add batch download")
        self.setMinimumWidth(620)

        intro = QLabel(
            "Download a run of files whose names differ only by a counter. Put an asterisk (*) where "
            "the counter is: <b>https://example.com/photos/img*.jpg</b>"
        )
        intro.setWordWrap(True)
        self.template = QLineEdit(template)
        self.template.setPlaceholderText("https://example.com/photos/img*.jpg")
        self.template.setClearButtonEnabled(True)
        self.kind = QComboBox()
        self.kind.addItem("Numbers", "numbers")
        self.kind.addItem("Letters", "letters")
        self.kind.setFixedWidth(130)

        self.first = QSpinBox()
        self.first.setRange(0, 9_999_999)
        self.first.setValue(1)
        self.last = QSpinBox()
        self.last.setRange(0, 9_999_999)
        self.last.setValue(10)
        self.digits = QSpinBox()
        self.digits.setRange(1, 8)
        self.digits.setToolTip("3 turns 7 into 007")
        for w in (self.first, self.last, self.digits):
            w.setFixedWidth(110)
        self.first_letter = QLineEdit("a")
        self.last_letter = QLineEdit("z")
        for e in (self.first_letter, self.last_letter):
            e.setMaxLength(1)
            e.setFixedWidth(60)

        self.numbers_row = QWidget()
        nr = QHBoxLayout(self.numbers_row)
        nr.setContentsMargins(0, 0, 0, 0)
        for text, w in (("From", self.first), ("to", self.last), ("digits", self.digits)):
            nr.addWidget(QLabel(text))
            nr.addWidget(w)
        nr.addStretch(1)
        self.letters_row = QWidget()
        lr = QHBoxLayout(self.letters_row)
        lr.setContentsMargins(0, 0, 0, 0)
        for text, e in (("From", self.first_letter), ("to", self.last_letter)):
            lr.addWidget(QLabel(text))
            lr.addWidget(e)
        lr.addStretch(1)

        self.preview = QLabel()
        self.preview.setObjectName("muted")
        self.preview.setWordWrap(True)

        form = QFormLayout()
        form.setVerticalSpacing(10)
        form.addRow("Address", self.template)
        form.addRow("Replace * with", self.kind)
        form.addRow("", self.numbers_row)
        form.addRow("", self.letters_row)
        form.addRow("Result", self.preview)

        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.ok = self.buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.ok.setText("Continue")
        self.ok.setObjectName("primary")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 16)
        root.setSpacing(14)
        root.addWidget(intro)
        root.addLayout(form)
        root.addWidget(self.buttons)

        self.template.textChanged.connect(self._update)
        self.kind.currentIndexChanged.connect(self._update)
        for w in (self.first, self.last, self.digits):
            w.valueChanged.connect(self._update)
        for e in (self.first_letter, self.last_letter):
            e.textChanged.connect(self._update)
        self._update()

    def urls(self) -> list[str]:
        template = self.template.text().strip()
        if not template.lower().startswith(("http://", "https://", "ftp://")):
            return []
        if self.kind.currentData() == "letters":
            return expand_letters(template, self.first_letter.text(), self.last_letter.text())
        return expand_numbers(template, self.first.value(), self.last.value(), self.digits.value())

    def _update(self, *_args: object) -> None:
        letters = self.kind.currentData() == "letters"
        self.numbers_row.setVisible(not letters)
        self.letters_row.setVisible(letters)
        urls = self.urls()
        template = self.template.text().strip()
        if urls:
            shown = f"{urls[0]}\n…\n{urls[-1]}" if len(urls) > 2 else "\n".join(urls)
            self.preview.setText(f"{len(urls)} file{'s' if len(urls) != 1 else ''}:\n{shown}")
        elif template and "*" not in template:
            self.preview.setText("Add an asterisk (*) where the counter goes.")
        elif template:
            self.preview.setText("Nothing to download with this range.")
        else:
            self.preview.setText("")
        self.ok.setEnabled(bool(urls))

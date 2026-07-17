#
# ABOUT
# Command Palette for Artisan  (prototype — see docs/07-ui-ux-improvements.md idea #3)
#
# A VS-Code-style "fuzzy find & run any menu action" popup, opened with Ctrl+Shift+P.
# It walks the LIVE menu bar (so it always reflects the current UI mode) and lets the
# user filter actions by typing, then triggers the selected action on Enter.
#
# Design note: the *ranking* of results is deliberately factored into a single function,
# score_match(), so the matching behaviour is easy to shape independently of the widget
# code. That function is the intended place for a contributor to experiment (see the
# clearly-marked CONTRIBUTION section below).
#
# LICENSE
# This program or module is free software: you can redistribute it and/or
# modify it under the terms of the GNU General Public License as published
# by the Free Software Foundation, either version 2 of the License, or
# version 3 of the License, or (at your option) any later version. It is
# provided for educational purposes and is distributed in the hope that
# it will be useful, but WITHOUT ANY WARRANTY; without even the implied
# warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See
# the GNU General Public License for more details.

from typing import TYPE_CHECKING, override

from PyQt6.QtCore import Qt, QEvent
from PyQt6.QtGui import QAction
from PyQt6.QtWidgets import (QDialog, QVBoxLayout, QLineEdit, QListWidget,
                             QListWidgetItem, QMenu, QMenuBar)

if TYPE_CHECKING:
    from PyQt6.QtCore import QObject
    from PyQt6.QtGui import QKeyEvent
    from artisanlib.main import ApplicationWindow

# separator used to render a menu path, e.g.  "File › Import › Cropster"
_PATH_SEP = ' › '
# cap the number of rows we render so a blank query doesn't build a giant list
_MAX_RESULTS = 200


def collect_actions(aw:'ApplicationWindow') -> list[tuple[str, QAction]]:
    """Return (label, action) for every triggerable action in the live menu bar.

    - label carries the full menu path (e.g. "Roast › Properties") so identically
      named leaf actions stay distinguishable.
    - Submenus are recursed into; separators, empty, disabled and hidden actions are skipped.
    - Because we read the *current* menu bar, the result already respects the active UI mode.
    """
    results: list[tuple[str, QAction]] = []

    def walk(menu: QMenu, path: list[str]) -> None:
        for act in menu.actions():
            if act.isSeparator():
                continue
            text = act.text().replace('&', '').strip()
            if not text:
                continue
            submenu = act.menu()
            new_path = [*path, text]
            if submenu is not None:
                walk(submenu, new_path)
            elif act.isEnabled() and act.isVisible():
                results.append((_PATH_SEP.join(new_path), act))

    menubar: QMenuBar | None = aw.menuBar()
    if menubar is not None:
        for act in menubar.actions():
            submenu = act.menu()
            top = act.text().replace('&', '').strip()
            if submenu is not None:
                walk(submenu, [top] if top else [])
    return results


# ============================================================================
# CONTRIBUTION POINT — the ranking algorithm
# ----------------------------------------------------------------------------
# score_match(query, text) decides (a) whether `text` matches `query` at all and
# (b) how good the match is. The palette keeps every action with a non-None score
# and shows them best-score-first. This one function shapes how the palette *feels*.
#
# The starter below is intentionally the simplest thing that works: a case-
# insensitive SUBSTRING test. Run the palette, type a few queries, and notice its
# limits — e.g. "opre" will NOT find "Open Recent", and there's no notion of a
# better vs. worse match.
#
# YOUR TASK (≈5-10 lines): replace the body with a *subsequence fuzzy* matcher that
#   1. matches when every character of `query` appears in `text` in order
#      (not necessarily adjacent) — so "opre" -> "Open Recent" works;
#   2. returns a higher score for better matches, so the list ranks sensibly.
# Ranking ideas to weigh (pick what feels right — this is a real design choice):
#   - reward matches at a word start (after a space/separator) or at position 0
#   - reward runs of adjacent matched characters (contiguous > scattered)
#   - penalise large gaps / very long text so short exact-ish hits float to the top
# Return None when there is no match; a query of "" should match everything.
# ============================================================================
def score_match(query: str, text: str) -> int | None:
    """Score how well `text` matches `query`. Higher is better; None means no match."""
    q = query.strip().lower()
    if not q:
        return 0                      # empty query matches everything, all equal
    # --- STARTER (replace me): plain case-insensitive substring match ---
    idx = text.lower().find(q)
    if idx == -1:
        return None
    # earlier match ranks slightly higher; nothing smarter yet
    return 1000 - idx
# ============================================================================


class CommandPalette(QDialog):
    """A lightweight fuzzy action finder. Create fresh each time and .show() it."""

    def __init__(self, aw:'ApplicationWindow') -> None:
        super().__init__(aw, Qt.WindowType.Popup)
        self.aw = aw
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.setMinimumWidth(560)

        self._actions: list[tuple[str, QAction]] = collect_actions(aw)

        self.search = QLineEdit(self)
        self.search.setPlaceholderText(
            QApplication.translate('Message', 'Type a command…'))
        self.search.setClearButtonEnabled(True)
        self.search.installEventFilter(self)

        self.results = QListWidget(self)
        self.results.setUniformItemSizes(True)
        self.results.itemActivated.connect(self._run_item)
        self.results.itemClicked.connect(self._run_item)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)
        layout.addWidget(self.search)
        layout.addWidget(self.results)

        self.search.textChanged.connect(self.refresh)
        self.refresh('')
        self._position_over_parent()
        self.search.setFocus()

    def _position_over_parent(self) -> None:
        # place the palette near the top-centre of the main window
        geo = self.aw.frameGeometry()
        self.adjustSize()
        x = geo.center().x() - self.width() // 2
        y = geo.top() + max(60, geo.height() // 8)
        self.move(x, y)

    def refresh(self, _text: str = '') -> None:
        query = self.search.text()
        self.results.clear()
        scored: list[tuple[int, str, QAction]] = []
        for label, action in self._actions:
            s = score_match(query, label)
            if s is not None:
                scored.append((s, label, action))
        # best score first; ties broken alphabetically for stable, readable order
        scored.sort(key=lambda t: (-t[0], t[1].lower()))
        for _s, label, action in scored[:_MAX_RESULTS]:
            shortcut = action.shortcut().toString()
            item = QListWidgetItem(f'{label}    [{shortcut}]' if shortcut else label)
            item.setData(Qt.ItemDataRole.UserRole, action)
            self.results.addItem(item)
        if self.results.count():
            self.results.setCurrentRow(0)

    def _move_selection(self, delta: int) -> None:
        count = self.results.count()
        if not count:
            return
        row = (self.results.currentRow() + delta) % count
        self.results.setCurrentRow(row)

    def _run_item(self, item: QListWidgetItem | None) -> None:
        if item is None:
            item = self.results.currentItem()
        action = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        self.close()  # close first so the palette never lingers over a dialog the action opens
        if isinstance(action, QAction) and action.isEnabled():
            action.trigger()

    @override
    def eventFilter(self, a0:'QObject|None', a1:QEvent|None) -> bool:
        # let arrow keys drive the list and Enter/Esc act, while typing stays in the search box
        if a0 is self.search and a1 is not None and a1.type() == QEvent.Type.KeyPress:
            key_event: QKeyEvent = a1  # type: ignore[assignment]
            key = key_event.key()
            if key == Qt.Key.Key_Down:
                self._move_selection(1)
                return True
            if key == Qt.Key.Key_Up:
                self._move_selection(-1)
                return True
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self._run_item(None)
                return True
            if key == Qt.Key.Key_Escape:
                self.close()
                return True
        return super().eventFilter(a0, a1)


# imported late to keep the module import cheap and avoid a cycle with main.py
from PyQt6.QtWidgets import QApplication  # noqa: E402

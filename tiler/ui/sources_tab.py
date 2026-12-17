"""The Sources tab: everything in the app's Sources folder, for all projects at once. Each dataset a project lists, with the projects that use it,
its size and state (also of downloads under way, in any process, with their speed), and the files no project lists. A folder opens up to show its
files, each with its own size, users and state. It only looks: the stages download what they
need when they run, and say how to get by hand what a program can't."""
import html
import re
import shutil

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QAbstractItemView, QHBoxLayout, QHeaderView, QLabel, QPushButton, QSplitter, QTextBrowser, QTreeWidget, QTreeWidgetItem,
                               QVBoxLayout, QWidget)

from tiler.core import archive, fetch
from tiler.core.sources import shared_folder
from tiler.ui.prep_tab import COLOURS, _dot

ABOUT = (("what", "What"), ("licence", "Licence"), ("cite", "Cite"), ("downloaded", "Listed version"), ("note", "Note"))
LOOK_EVERY_MS = 2000
FILE = Qt.ItemDataRole.UserRole + 1                                 # a file's path, on its row
RUNNING = Qt.ItemDataRole.UserRole + 2                              # on a file's row: it is being downloaded


def _linked(text):
    """As HTML, with its addresses as links."""
    parts = re.split(r"(https?://\S+)", text)
    return "".join(f'<a href="{html.escape(p)}">{html.escape(p)}</a>' if i % 2 else html.escape(p) for i, p in enumerate(parts))


class SourcesTab(QWidget):
    def __init__(self, window):
        """window: the main window, for the Projects folder and its messages."""
        super().__init__()
        self.window_ = window
        self.entries, self.status, self.sizes, self.items = {}, {}, {}, {}
        self.parts, self.rows = {}, {}                              # {dataset: [file]}, {dataset: {file: its row}}
        self.rates = archive.Rates()

        self.list = QTreeWidget()
        self.list.setHeaderLabels(["Dataset", "Size", "Used by", "Status"])
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        for column in (0, 1, 2):
            self.list.header().setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        self.list.currentItemChanged.connect(lambda: self._show_details())
        self.list.itemExpanded.connect(lambda item: self._show_files(item.data(0, Qt.ItemDataRole.UserRole)))
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        self.folder_button = QPushButton("Open its folder")
        self.folder_button.clicked.connect(self.open_folder)
        buttons = QHBoxLayout()
        buttons.addWidget(self.folder_button)
        buttons.addStretch(1)
        self.details = QTextBrowser()
        self.details.setOpenExternalLinks(True)

        upper = QWidget()
        column = QVBoxLayout(upper)
        column.setContentsMargins(0, 0, 0, 0)
        column.addWidget(self.list, 1)
        column.addWidget(self.summary)
        column.addLayout(buttons)
        split = QSplitter(Qt.Orientation.Vertical)
        for part in (upper, self.details):
            split.addWidget(part)
        split.setSizes([400, 220])
        split.setChildrenCollapsible(False)
        QVBoxLayout(self).addWidget(split)
        self.timer = QTimer(self, interval=LOOK_EVERY_MS)
        self.timer.timeout.connect(self.refresh)

    @property
    def root(self):
        return shared_folder()

    @property
    def current(self):
        item = self.list.currentItem()
        return item.data(0, Qt.ItemDataRole.UserRole) if item else None

    @property
    def current_file(self):
        """The file picked in the list; None if a dataset is."""
        item = self.list.currentItem()
        return item.data(0, FILE) if item else None

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()
        self.timer.start()

    def hideEvent(self, event):
        super().hideEvent(event)
        self.timer.stop()

    def refresh(self):
        """Look at the folder and the projects' lists again. Quick: names and sizes only."""
        root = self.root
        self.entries = {e.path: e for e in archive.inventory(root, self.window_.projects_folder)}
        self.status = {p: archive.status(root, e) for p, e in self.entries.items()}
        self.sizes = {p: archive.size_on_disk(root, e) for p, e in self.entries.items()}
        parts = {p: archive.parts(root, e) for p, e in self.entries.items()}
        if list(self.items) != list(self.entries) or parts != self.parts:
            self.parts = parts
            self._fill()
        for path in self.entries:
            self._show_row(path)
            if self.items[path].isExpanded():
                self._show_files(path)
        self.rates.forget([k for k, v in self.status.items() if v["state"] == "running"] + self._running_files)
        total = sum(self.sizes.values())
        try:
            free = f", {fetch.size_text(shutil.disk_usage(root).free)} free on that disk" if root.is_dir() else ""
        except OSError:
            free = ""
        listed = sum(e.listed for e in self.entries.values())
        self.summary.setText(f"{root}: {fetch.size_text(total)} in {listed} dataset{'s' if listed != 1 else ''} the projects in "
                             f"{self.window_.projects_folder} list{free}. The prep stages download what they need when they run."
                             if self.entries else f"Nothing in {root} yet. The prep stages download what they need when they run.")
        self._show_details()

    def _fill(self):
        """The rows again: datasets, and below those of a folder its files (closed at first; what was open stays open)."""
        selected, selected_file = self.current, self.current_file
        opened = {path for path, item in self.items.items() if item.isExpanded()}
        self.list.clear()
        self.items, self.rows = {}, {}
        grey = self.palette().placeholderText()
        for path, e in self.entries.items():
            item = self.items[path] = QTreeWidgetItem([path, "", "", ""])
            item.setData(0, Qt.ItemDataRole.UserRole, path)
            item.setToolTip(0, e.info.get("what", ""))
            if not e.listed:
                item.setForeground(0, grey)
            self.list.addTopLevelItem(item)
            rows = self.rows[path] = {}
            for name in self.parts.get(path, []):
                row = rows[name] = QTreeWidgetItem(item, [name.removeprefix(e.path), "", "", ""])
                row.setData(0, Qt.ItemDataRole.UserRole, path)
                row.setData(0, FILE, name)
                row.setToolTip(0, name)
                if name not in e.files and (e.files or not e.listed):        # on no project's list
                    row.setForeground(0, grey)
            item.setExpanded(path in opened)
        if self.items:
            self.list.setCurrentItem(self.rows.get(selected, {}).get(selected_file) or self.items.get(selected) or next(iter(self.items.values())))

    @property
    def _running_files(self):
        return [name for rows in self.rows.values() for name, row in rows.items() if row.data(0, RUNNING)]

    def _show_row(self, path):
        item, e, s = self.items[path], self.entries[path], self.status[path]
        size = self.sizes[path]
        item.setText(1, fetch.size_text(size) if size else "")
        item.setText(2, ", ".join(e.used_by))
        state, text = s["state"], s["text"]
        if state == "running":
            text = archive.progress_text(s, self.rates.rate(path, s["done"]))
        item.setIcon(3, _dot(COLOURS.get("new" if state == "manual" else state)))
        item.setText(3, text)
        item.setToolTip(3, text)

    def _show_files(self, path):
        """The rows of a dataset's files; only while they can be seen (a folder of tiles may have thousands)."""
        e, rows = self.entries.get(path), self.rows.get(path, {})
        if e is None:
            return
        for name, row in rows.items():
            s = archive.file_status(self.root, e, name)
            state, text = s["state"], s["text"]
            if state == "running":
                text = archive.progress_text(s, self.rates.rate(name, s["done"]))
            row.setData(0, RUNNING, state == "running")
            row.setText(1, fetch.size_text(s["size"]) if s.get("size") else "")
            users = e.file_users.get(name, [])
            row.setText(2, ", ".join(users) if users != e.used_by else "")      # only where it differs from the dataset's
            row.setIcon(3, _dot(COLOURS.get("new" if state == "manual" else state)))
            row.setText(3, text)
            row.setToolTip(3, text)

    def _show_details(self):
        e = self.entries.get(self.current)
        self.folder_button.setEnabled(e is not None)
        if e is None:
            self.details.clear()
            return
        out = [f"<h3>{html.escape(e.path)}</h3>"]
        if (name := self.current_file) is not None:
            s = archive.file_status(self.root, e, name)
            f = e.files.get(name)
            out.append(f"<p><b>{html.escape(name)}</b>: {html.escape(archive.progress_text(s) if s['state'] == 'running' else s['text'])}"
                       + (f"<br>Used by: {html.escape(', '.join(e.file_users.get(name, [])))}" if f else "")
                       + (f"<br>From: {_linked(f.info['url'])}" if f and f.info.get("url") else "")
                       + (f"<br>To be got by hand: {html.escape(f.by_hand)}" if f and f.by_hand and s["state"] == "manual" else "") + "</p>")
        if not e.listed:
            out.append(f"<p>No project in {html.escape(str(self.window_.projects_folder))} lists these files:</p><ul>"
                       + "".join(f"<li>{html.escape(p)}</li>" for p in e.unlisted[:30]) + ("<li>...</li>" if len(e.unlisted) > 30 else "") + "</ul>")
        else:
            out.append(f"<p><b>Used by:</b> {html.escape(', '.join(e.used_by))}</p>")
            if self.status[e.path]["state"] == "problem":
                out.append(f"<p><b>{html.escape(self.status[e.path]['text'])}.</b> It may be an unfinished download or another version.</p>")
            gone = fetch.missing(self.root, e.dataset())
            if not e.files and self.status[e.path]["state"] == "manual":
                out.append("<p><b>Not there yet</b>, and to be got by hand: the stage's panel in the Prep tab says how.</p>")
            if gone:
                by_hand = [f for f in gone if f.by_hand]
                out.append(f"<p><b>Not there yet:</b> {len(gone)} of {len(e.files)} file{'s' if len(e.files) > 1 else ''}. "
                           + ("The stages that use them download them when they run. " if len(by_hand) < len(gone) else "")
                           + (f"{len(by_hand)} {'has' if len(by_hand) == 1 else 'have'} to be got by hand: the stage's panel in the Prep tab says how." if by_hand else "")
                           + "</p>")
            if e.unlisted:
                out.append(f"<p><b>Also in its folder</b>, on no project's list: {html.escape(', '.join(p.rsplit('/', 1)[-1] for p in e.unlisted[:10]))}"
                           + (f" and {len(e.unlisted) - 10} more" if len(e.unlisted) > 10 else "") + "</p>")
            out += [f"<p><b>{label}:</b> {_linked(e.info[key])}</p>" for key, label in ABOUT if e.info.get(key)]
            if e.info.get("page"):
                out.append(f"<p><b>Page:</b> {_linked(e.info['page'])}</p>")
        new = "".join(out)
        if new != getattr(self, "_details", None) or not self.details.toPlainText():       # else it would scroll back up every few seconds
            self._details = new
            self.details.setHtml(new)

    def open_folder(self):
        e = self.entries.get(self.current)
        if e is None:
            return
        first = self.current_file or (e.unlisted or list(e.files) or [e.path])[0]
        folder = self.root / (e.path if e.path.endswith("/") and e.listed and not self.current_file else first.rsplit("/", 1)[0] if "/" in first else "")
        if not folder.is_dir():
            folder = self.root
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

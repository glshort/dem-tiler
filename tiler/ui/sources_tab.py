"""The Sources tab: everything in the app's Sources folder, for all projects at once. Each dataset a project lists, with the projects that use it,
its size and state (also of downloads under way, in any process, with their speed), and the files no project lists. A folder opens up to show its
files, each with its own size, users and state. The stages download what they need when they run, and say how to get by hand what a
program can't. Here files can be checked against their sha256, and taken away (into the Recycle Bin where there is one): those no project lists,
or a dataset a project still uses, which its stage then downloads again."""
import html
import re
import shutil
import time

from PySide6.QtCore import QFile, QObject, Qt, QThread, QTimer, QUrl, Signal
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
        self.check_button = QPushButton("Check sha256")
        self.check_button.setToolTip("Read the picked file, or all files of the picked dataset, and compare them with the sha256 on the projects' lists")
        self.check_button.clicked.connect(lambda: self.check(all_=False))
        self.remove_button = QPushButton("Remove...")
        self.remove_button.setToolTip("Put the picked file or dataset into the Recycle Bin")
        self.remove_button.clicked.connect(self.remove)
        self.check_all_button = QPushButton("Check all")
        self.check_all_button.setToolTip("Check every file that has a sha256 listed and wasn't checked since it last changed")
        self.check_all_button.clicked.connect(lambda: self.check(all_=True))
        self.unused_button = QPushButton("Remove unused...")
        self.unused_button.setToolTip("Put every file no project lists into the Recycle Bin")
        self.unused_button.clicked.connect(self.remove_unused)
        buttons = QHBoxLayout()
        for b in (self.folder_button, self.check_button, self.remove_button):
            buttons.addWidget(b)
        buttons.addStretch(1)
        for b in (self.check_all_button, self.unused_button):
            buttons.addWidget(b)
        self.checker = None                                          # (thread, worker) while files are being checked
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
        self.trash = lambda path: QFile.moveToTrash(str(path))      # the tests put their own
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
        self.done = archive.checks(root)
        self.status = {p: archive.status(root, e, self.done) for p, e in self.entries.items()}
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
        spare = sum(archive.removal_size(archive.removal(root, e, unused_only=True)) for e in archive.unused(self.entries.values()))
        self.summary.setText((f"{root}: {fetch.size_text(total)} in {listed} dataset{'s' if listed != 1 else ''} the projects in "
                              f"{self.window_.projects_folder} list{free}. The prep stages download what they need when they run."
                              if self.entries else f"Nothing in {root} yet. The prep stages download what they need when they run.")
                             + (f" {fetch.size_text(spare)} in files no project lists." if spare else "") + self._checking_text())
        self.unused_button.setEnabled(bool(spare))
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
            s = archive.file_status(self.root, e, name, done=getattr(self, "done", None))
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
        for b in (self.folder_button, self.remove_button):
            b.setEnabled(e is not None)
        self.check_button.setEnabled(e is not None and self.checker is None and bool(self._checkable(e, self.current_file)))
        self.check_all_button.setText("Stop checking" if self.checker else "Check all")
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
                out.append(f"<p><b>{html.escape(self.status[e.path]['text'])}.</b> It may be an unfinished or broken download, or another version. "
                           "Remove it and the stage that uses it downloads it again.</p>")
            gone = fetch.missing(self.root, e.dataset())
            if not e.files and self.status[e.path]["state"] == "manual":
                out.append("<p><b>Not there yet</b>, and to be got by hand: the stage's panel in the Prep tab says how.</p>")
            if gone:
                by_hand = [f for f in gone if f.by_hand]
                out.append(f"<p><b>Not there yet:</b> {len(gone)}/{len(e.files)} file{'s' if len(e.files) > 1 else ''} remaining. "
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

    # --- Checking files against their sha256 ---

    def _checkable(self, e, name=None):
        """[fetch.File] of a dataset (or one file of it) that can be checked: there, with a sha256 listed. Checked ones again too."""
        files = [e.files[name]] if name in e.files else [] if name else list(e.files.values())
        return [f for f in files if f.sha256 and (self.root / f.path).is_file()]

    def check(self, all_):
        """Check the picked file or dataset (all_: every file not checked since it changed) in a thread; all_ while checking stops it."""
        if self.checker:
            if all_:
                self.checker[1].stopped = True
            return
        if all_:
            files = archive.to_check(self.root, self.entries.values())
            if not files:
                self.window_.error("Nothing to check", "Every file with a sha256 on a project's list has been checked since it last changed.")
                return
        else:
            e = self.entries.get(self.current)
            files = self._checkable(e, self.current_file) if e else []
        if files:
            self._start_check(files)

    def _start_check(self, files):
        thread, worker = QThread(self), Checker(self.root, files)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.progress.connect(self._checked_so_far)
        worker.finished.connect(self._check_done)
        worker.finished.connect(thread.quit)
        thread.finished.connect(thread.deleteLater)
        self.checker, self.check_progress = (thread, worker), (0, sum(fetch._size(self.root / f.path) or 0 for f in files))
        thread.start()
        self.refresh()

    def _checked_so_far(self, done, total):
        self.check_progress = (done, total)

    def _checking_text(self):
        if not self.checker:
            return ""
        done, total = self.check_progress
        return f" Checking sha256: {fetch.size_text(done)} of {fetch.size_text(total)}" + (f" ({100 * done // total}%)." if total else ".")

    def _check_done(self, found):
        self.checker = None
        self.refresh()
        bad = [p for p, ok in found.items() if not ok]
        if bad:
            self.window_.error(f"{len(bad)} file{'s are' if len(bad) > 1 else ' is'} not the listed one",
                               "Another sha256 than the projects' lists say:\n" + "\n".join(bad[:15]) + ("\n..." if len(bad) > 15 else "")
                               + "\n\nRemove them (Remove...) and the stages that use them download them again.")

    def stop(self):
        """Stops a check under way and waits for it (the window is closing)."""
        if self.checker:
            thread, worker = self.checker
            worker.stopped = True
            thread.quit()
            thread.wait()

    # --- Taking files away ---

    def remove(self):
        e = self.entries.get(self.current)
        if e is None:
            return
        name = self.current_file
        paths = archive.removal(self.root, e, name)
        if not paths:
            self.window_.error("Nothing to remove", "It isn't there.")
            return
        what = name or e.path
        users = (e.file_users.get(name, []) if name else e.used_by) if e.listed else []
        if name and name in e.unlisted:
            users = []
        files = [e.files[name]] if name in e.files else [] if name else list(e.files.values())
        by_hand = [f for f in files if f.by_hand]
        notes = []
        if users:
            notes.append(f"{', '.join(users)} still use{'s' if len(users) == 1 else ''} it: the stages that read it download it again when they run, "
                         "and their results are out of date after that.")
        if by_hand:
            notes.append(f"{'It has' if len(by_hand) == len(files) else f'{len(by_hand)} of its files have'} to be got by hand again: "
                         f"{by_hand[0].by_hand}.")
        self._take_away(paths, f"Remove {what}?", notes)

    def remove_unused(self):
        paths = [p for e in archive.unused(self.entries.values()) for p in archive.removal(self.root, e, unused_only=True)]
        if paths:
            self._take_away(paths, f"Remove the files no project lists ({len(paths)} item{'s' if len(paths) > 1 else ''})?", [])

    def _take_away(self, paths, text, notes):
        if self.checker:
            self.window_.error("Files are being checked", "Wait until the check is done, or stop it.")
            return
        now = time.time()

        def live(p):                                                # an unfinished download in it that grew a moment ago
            for q in ([p] if p.is_file() else p.rglob("*.part")):
                try:
                    if q.name.endswith(".part") and now - q.stat().st_mtime < archive.LIVE_S:
                        return True
                except OSError:
                    pass
            return False

        if any(live(p) for p in paths):
            self.window_.error("It is being downloaded", "Stop the stage that downloads it first, or wait until it is done.")
            return
        size = archive.removal_size(paths)
        shown = [str(p.relative_to(self.root)).replace("\\", "/") + ("/" if p.is_dir() else "") for p in paths]
        outside = ("Only the projects in " + str(self.window_.projects_folder) + " are counted: one somewhere else may use it too.")
        question = ("\n\n".join(notes + [outside]) + f"\n\n{fetch.size_text(size)} go into the Recycle Bin:\n"
                    + "\n".join(shown[:12]) + (f"\n... and {len(shown) - 12} more" if len(shown) > 12 else ""))
        if not self.window_.ask(text, question, "Move to Recycle Bin"):
            return
        failed = [p for p in paths if p.exists() and not self.trash(p)]
        if failed:
            self.window_.error("Not all of it could be removed",
                               "These are still there (open in another program, being used by a running stage, or there is no Recycle Bin on that "
                               "disk; then delete them yourself):\n" + "\n".join(str(p) for p in failed[:12]))
        self.refresh()


class Checker(QObject):
    """Works out sha256 in a thread of its own; archive.check does the work."""
    progress = Signal(object, object)          # bytes done, bytes in all (object: may pass 2**31)
    finished = Signal(dict)

    def __init__(self, root, files):
        super().__init__()
        self.root, self.files, self.stopped, self.last = root, files, False, 0

    def run(self):
        def progress(done, total):
            if time.monotonic() - self.last > 0.25 or done == total:
                self.last = time.monotonic()
                self.progress.emit(done, total)
        self.finished.emit(archive.check(self.root, self.files, progress, lambda: self.stopped))

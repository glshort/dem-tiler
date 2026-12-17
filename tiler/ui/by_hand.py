"""Source files a program can't download (a browser only, an account, a map's export page): what the stage's panel shows about them, and how they
come in. Three ways, all through take_in.py: "Pick file...", dropped onto the panel, or spotted in the Downloads folder while a stage waits for them.
Always copied, never moved: the Downloads folder is the user's."""
import os
import time
from pathlib import Path

from PySide6.QtCore import QObject, QStandardPaths, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QFileDialog, QGroupBox, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from tiler.core import fetch
from tiler.core.sources import shared_folder
from tiler.core.take_in import missing, plain_name, take_in, unfinished

LOOK_EVERY_MS = 2000


def downloads_folder():
    return Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DownloadLocation) or Path.home() / "Downloads")


def datasets_needing(project, paths):
    """[(dataset, [its files among these that aren't there])], in the list's order."""
    want, root = set(paths), shared_folder(project)
    out = []
    for ds in fetch.read(project) or []:
        files = [f for f in fetch.missing(root, ds) if f.path in want]
        if files:
            out.append((ds, files))
    return out


class DropPage(QWidget):
    """A stage's panel: files dropped on it are handed to `dropped`."""
    dropped = Signal(list)

    def __init__(self):
        super().__init__()
        self.setAcceptDrops(True)

    def _files(self, event):
        urls = event.mimeData().urls() if event.mimeData().hasUrls() else []
        return [u.toLocalFile() for u in urls if u.isLocalFile()]

    def dragEnterEvent(self, event):
        if self._files(event):
            event.acceptProposedAction()

    def dropEvent(self, event):
        files = self._files(event)
        if files:
            event.acceptProposedAction()
            self.dropped.emit(files)


class ByHandBox(QGroupBox):
    """What to get by hand for one stage, with a button to open each page and one to pick the files."""
    picked = Signal(list)
    opened = Signal()

    def __init__(self, project, paths):
        super().__init__("Files to get by hand")
        column = QVBoxLayout(self)
        root = shared_folder(project)
        for ds, files in datasets_needing(project, paths):
            why, steps = fetch.instructions(root, fetch.Dataset(ds.path, ds.info, files)) or ("", [])
            head = QLabel(f"<b>{ds.path}</b>" + (f": {why}" if why else ""))
            head.setWordWrap(True)
            column.addWidget(head)
            text = QLabel("\n".join(f"{i}. {s}" for i, s in enumerate(steps, 1)))
            text.setWordWrap(True)
            text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            column.addWidget(text)
            page = fetch.split_page(files[0].get("page"))[0] or files[0].info.get("url", "")
            if page:
                row = QHBoxLayout()
                button = QPushButton("Open page")
                button.setToolTip(page)
                button.clicked.connect(lambda _=False, page=page: self._open(page))
                row.addWidget(button)
                row.addStretch(1)
                column.addLayout(row)
        row = QHBoxLayout()
        pick = QPushButton("Pick file...")
        pick.clicked.connect(self._pick)
        row.addWidget(pick)
        row.addStretch(1)
        column.addLayout(row)
        note = QLabel(f"Or drop the files onto this panel. Files that arrive in {downloads_folder()} are taken by themselves, as copies.")
        note.setWordWrap(True)
        column.addWidget(note)

    def _open(self, page):
        QDesktopServices.openUrl(QUrl(page))
        self.opened.emit()

    def _pick(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "The downloaded files", str(downloads_folder()))
        if paths:
            self.picked.emit(paths)


class DownloadsWatch(QObject):
    """Looks in the Downloads folder every few seconds while files are needed. A file is taken once its size stayed the same between two looks;
    one the list has no sha256 for only if it came after the app first saw it was needed (see take_in.match)."""
    taken = Signal(list, list)                    # [paths below the shared folder], [problems]

    def __init__(self, parent=None, folder=None):
        super().__init__(parent)
        self.folder = folder
        self.project, self.wanted, self.since = None, {}, {}    # wanted: {path below the shared folder: File}; since: {path: when first needed}
        self._sizes, self._tried = {}, set()
        self.timer = QTimer(self, interval=LOOK_EVERY_MS)
        self.timer.timeout.connect(self.look)

    def want(self, project, paths):
        """The files needed now; none = stop looking."""
        if project != self.project:
            self.since, self._tried = {}, set()
        self.project = project
        files = {f.path: f for f in missing(project)} if project and paths else {}
        self.wanted = {p: files[p] for p in paths if p in files}
        now = time.time()
        self.since = {p: self.since.get(p, now) for p in self.wanted}
        if self.wanted and not self.timer.isActive():
            self.timer.start()
        elif not self.wanted:
            self.timer.stop()

    def look(self):
        folder = Path(self.folder or downloads_folder())
        names = {f.path.rsplit("/", 1)[-1].lower() for f in self.wanted.values()}
        sizes = {f.size for f in self.wanted.values() if f.sha256 and f.size is not None}
        try:
            entries = [e for e in os.scandir(folder) if e.is_file()]
        except OSError:
            return
        sizes_now, ready = {}, []
        for e in entries:
            if unfinished(e.name):
                continue
            st = e.stat()
            if plain_name(e.name).lower() not in names and st.st_size not in sizes:
                continue
            key = (e.path, st.st_size, st.st_mtime)
            sizes_now[e.path] = key
            if self._sizes.get(e.path) == key and key not in self._tried:
                ready.append(e.path)
                self._tried.add(key)
        self._sizes = sizes_now
        if ready:
            taken, problems = take_in(self.project, ready, since=min(self.since.values()) - 1)
            if taken or problems:
                self.taken.emit(taken, problems)

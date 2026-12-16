"""The Sources tab: the source data listed in the project's SOURCES.md, what is there (in the folder all projects share), a download of the rest with its progress, and instructions for
what has to be got by hand.

Every click on a download button starts a run of its own (a process), also while others are going on. Each brings several files at a time."""
import html
import re

from PySide6.QtCore import QEvent, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QAbstractItemView, QHBoxLayout, QHeaderView, QLabel, QPlainTextEdit, QProgressBar, QPushButton, QSpinBox, QSplitter, QTextBrowser,
                               QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from tiler.core import fetch
from tiler.core.sources import shared_folder
from tiler.ui.prep_process import PrepProcess
from tiler.ui.prep_tab import COLOURS, _dot, add_text

AT_ONCE_KEY, AT_ONCE_MOST = "downloads_at_once", 10                  # in the app's settings; more would be rude to the servers
ABOUT = (("what", "What"), ("used by", "Used by"), ("licence", "Licence"), ("cite", "Cite"), ("downloaded", "Listed version"), ("note", "Note"))


class FetchProcess(PrepProcess):
    module = "tiler.core.fetch"


def _linked(text):
    """As HTML, with its addresses as links."""
    parts = re.split(r"(https?://\S+)", text)
    return "".join(f'<a href="{html.escape(p)}">{html.escape(p)}</a>' if i % 2 else html.escape(p) for i, p in enumerate(parts))


class SourcesTab(QWidget):
    arrived = Signal()                                              # a dataset is complete

    def __init__(self, window):
        """window: the main window, for its messages."""
        super().__init__()
        self.window_, self.project = window, None
        self.datasets, self.status = {}, {}                         # by heading
        self.errors = {}                                            # {dataset: why its download failed}
        self.items, self.bars = {}, {}
        self._runs, self._heard_last = {}, {}                       # {process: datasets it still has to bring}, {process: its last progress}

        self.list = QTreeWidget()
        self.list.setHeaderLabels(["Dataset", "Size", "Progress", "Status"])
        self.list.setRootIsDecorated(False)
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        for column in (0, 1):
            self.list.header().setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        self.list.setColumnWidth(2, 160)
        self.list.currentItemChanged.connect(lambda: self._show_details())
        self.note = QLabel()
        self.note.setWordWrap(True)

        self.all_button, self.one_button = QPushButton("Download everything missing"), QPushButton("Download this one")
        self.stop_button, self.folder_button = QPushButton("Stop"), QPushButton("Open its folder")
        self.all_button.clicked.connect(lambda: self.download())
        self.one_button.clicked.connect(lambda: self.download(self.current))
        self.stop_button.clicked.connect(self.stop_clicked)
        self.folder_button.clicked.connect(self.open_folder)
        buttons = QHBoxLayout()
        for b in (self.all_button, self.one_button, self.stop_button, self.folder_button):
            buttons.addWidget(b)
        buttons.addStretch(1)
        self.at_once = QSpinBox(minimum=1, maximum=AT_ONCE_MOST, prefix="Up to ", suffix=" files at a time")
        self.at_once.setToolTip("How many files a download brings side by side. Downloads you start while others are running come on top.\n"
                                "Counts from the next download you start.")
        self.at_once.setValue(int(window.settings.value(AT_ONCE_KEY, fetch.AT_ONCE)))
        self.at_once.valueChanged.connect(lambda n: window.settings.setValue(AT_ONCE_KEY, n))
        buttons.addWidget(self.at_once)

        self.total_text, self.total = QLabel(), QProgressBar()
        self.details = QTextBrowser()
        self.details.setOpenExternalLinks(True)
        self.log = QPlainTextEdit(readOnly=True, maximumBlockCount=10_000)
        self.log.setPlaceholderText("What the download says appears here.")

        upper = QWidget()
        column = QVBoxLayout(upper)
        column.setContentsMargins(0, 0, 0, 0)
        column.addWidget(self.list, 1)
        column.addWidget(self.note)
        column.addLayout(buttons)
        row = QHBoxLayout()
        row.addWidget(self.total_text)
        row.addWidget(self.total, 1)
        column.addLayout(row)
        split = QSplitter(Qt.Orientation.Vertical)
        for part, size in ((upper, 300), (self.details, 220), (self.log, 110)):
            split.addWidget(part)
            split.setStretchFactor(split.count() - 1, size)
        split.setSizes([300, 220, 110])
        split.setChildrenCollapsible(False)
        QVBoxLayout(self).addWidget(split)
        self._show_running()

    # ---------------------------------------------------------------- project
    def show_project(self, project):
        self.stop()
        self.project = project
        self.datasets, self.status, self.errors = {}, {}, {}
        self.log.clear()
        self.refresh()

    @property
    def root(self):
        return shared_folder()

    @property
    def current(self):
        item = self.list.currentItem()
        return item.data(0, Qt.ItemDataRole.UserRole) if item else None

    def refresh(self):
        """Read the list again and look at what is there. Quick: only names and sizes."""
        datasets, note = None, ""
        if self.project:
            try:
                datasets = fetch.read(self.project.folder)
                if datasets is None:
                    note = (f"This project has no list of its source data. With one, {self.project.folder / fetch.LIST}, the data can be downloaded here; the "
                            f"lists of the projects Alaska and Iowa show how it is written. Without it, put your files anywhere and pick them in the Prep tab.")
            except fetch.Problem as e:
                note = str(e)
        self.note.setText(note)
        self.note.setVisible(bool(note))
        self.datasets = {ds.path: ds for ds in datasets or ()}
        self.status = {path: fetch.status(self.root, ds) for path, ds in self.datasets.items()}
        if list(self.items) != list(self.datasets):
            self._fill()
        for path in self.datasets:
            if self.status[path]["state"] == "current":
                self.errors.pop(path, None)
            self._show_state(path)
        self._show_details()
        self._show_running()

    def _fill(self):
        selected = self.current
        self.list.clear()                                           # takes the bars with it
        self.items, self.bars = {}, {}
        for path, ds in self.datasets.items():
            size = self.status[path]["size"]
            item = self.items[path] = QTreeWidgetItem([path, fetch.size_text(size) if size else "", "", ""])
            item.setData(0, Qt.ItemDataRole.UserRole, path)
            item.setToolTip(0, ds.info.get("what", ""))
            self.list.addTopLevelItem(item)
            bar = self.bars[path] = QProgressBar()
            bar.setRange(0, 1000)
            policy = bar.sizePolicy()
            policy.setRetainSizeWhenHidden(True)                    # all rows the same height
            bar.setSizePolicy(policy)
            place = QWidget()                                       # the list shows what is right in a cell again after it was hidden
            QVBoxLayout(place).setContentsMargins(0, 0, 0, 0)
            place.layout().addWidget(bar)
            self.list.setItemWidget(item, 2, place)
            bar.hide()
        if self.items:
            self.list.setCurrentItem(self.items.get(selected) or next(iter(self.items.values())))

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.ActivationChange and self.isActiveWindow() and self.isVisible():
            self.refresh()                                          # back from the browser, maybe with a file

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()

    # ---------------------------------------------------------------- what is on screen
    def _show_state(self, path):
        item, status = self.items[path], self.status[path]
        state, text = status["state"], status["text"]
        if state != "problem":                                      # that one starts with a file name
            text = text[:1].upper() + text[1:]
        if path in self._loading:
            state, text = "running", item.text(3) if item.text(3).startswith(("Downloading", "Checking", "Waiting")) else "Downloading"
        elif path in self.errors:
            state, text = "problem", self.errors[path]
        item.setIcon(3, _dot(COLOURS.get("new" if state == "manual" else state)))
        item.setText(3, text)
        item.setToolTip(3, text)
        self.bars[path].setVisible(path in self._loading)

    def _show_details(self):
        ds = self.datasets.get(self.current)
        if ds is None:
            self.details.clear()
            return
        out = [f"<h3>{html.escape(ds.path)}</h3>"]
        failed = ds.path in self.errors and ds.path not in self._loading
        if failed:
            out.append(f"<p><b>The download failed:</b> {_linked(self.errors[ds.path])}</p>")
        elif self.status[ds.path]["state"] == "problem":
            out.append(f"<p><b>{html.escape(self.status[ds.path]['text'])}.</b> It may be an unfinished download or another version. Move it away to "
                       f"have it downloaded again (other projects may use it, too), or correct its size in {fetch.LIST} if it is the right one.</p>")
        if todo := fetch.instructions(self.root, ds, failed):
            why, steps = todo
            head = "Or get it by hand:" if failed else f"To get by hand, because {why}:"
            out.append(f"<p><b>{html.escape(head)}</b></p><ol>" + "".join(f"<li>{_linked(s)}</li>" for s in steps) + "</ol>")
        out += [f"<p><b>{label}:</b> {_linked(ds.info[key])}</p>" for key, label in ABOUT if ds.info.get(key) and not (todo and key in ("what", "note"))]
        if ds.info.get("page") and not todo:
            out.append(f"<p><b>Page:</b> {_linked(ds.info['page'])}</p>")
        new = "".join(out)
        if new != getattr(self, "_details", None) or not self.details.toPlainText():       # else it would scroll back up
            self._details = new
            self.details.setHtml(new)
        self._show_running()

    def _show_running(self):
        busy, loading = self.running, self._loading
        ds = self.datasets.get(self.current)
        self.all_button.setEnabled(any(path not in loading and fetch.to_load(self.root, d) for path, d in self.datasets.items()))
        self.one_button.setEnabled(ds is not None and ds.path not in loading and bool(fetch.to_load(self.root, ds)))
        self.stop_button.setEnabled(busy)
        self.folder_button.setEnabled(ds is not None)
        self.total.setVisible(busy)
        self.total_text.setVisible(busy)

    def open_folder(self):
        """Where the files of the dataset on screen go; made if it isn't there yet."""
        path = self.root / self.current
        folder = path if self.current.endswith("/") else path.parent
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            self.window_.error("The folder can't be created", str(e))
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    # ---------------------------------------------------------------- download
    @property
    def running(self):
        return bool(self._runs)

    @property
    def _loading(self):
        """The datasets that are being downloaded."""
        return set().union(*self._runs.values())

    def download(self, only=None):
        """One dataset, or all that is missing and can be downloaded; those that are coming already aren't started twice."""
        self.refresh()                                              # files may have come or gone
        load = {path for path, ds in self.datasets.items() if only in (None, path) and path not in self._loading and fetch.to_load(self.root, ds)}
        if not load:
            return
        for path in load:
            self.errors.pop(path, None)
            self.bars[path].setRange(0, 1000)
            self.bars[path].setValue(0)
            self.items[path].setText(3, "")
        p = FetchProcess(self.project.folder, ["--at-once", str(self.at_once.value()), "--only", *(ds for ds in self.datasets if ds in load)], self)
        self._runs[p] = load
        p.text.connect(lambda text: add_text(self.log, text))
        p.event.connect(lambda event: self._heard(p, event))
        p.ended.connect(lambda ok: self._ended(p, ok))
        if len(self._runs) == 1:
            self.total.setRange(0, 0)
            self.total_text.setText("All: starting")
        self.refresh()
        p.start()

    def _heard(self, run, event):
        if event["event"] == "progress":
            for path, p in event["datasets"].items():
                if path in self._runs[run] and path in self.items:
                    self._show_bar(self.bars[path], p)
                    text = "Checking" if p["checking"] else "Waiting for another download" if p["waiting"] else "Downloading"
                    self.items[path].setText(3, f"{text}, {fetch.size_text(p['done'])}" + (f" of {fetch.size_text(p['total'])}" if p["total"] else "")
                                             + (f", {fetch.size_text(int(p['rate']))}/s" if p["rate"] and not p["checking"] else ""))
            self._heard_last[run] = event
            self._show_total()
        elif event["event"] == "fetched":
            self._runs[run].discard(event["dataset"])
            if event["error"]:
                self.errors[event["dataset"]] = event["error"]
            self.refresh()
            if not event["error"]:
                self.arrived.emit()

    def _show_total(self):
        """Of all runs together."""
        every = list(self._heard_last.values())
        if every:
            totals, rates = [e["total"] for e in every], [e["rate"] for e in every if e["rate"]]
            p = {"done": sum(e["done"] for e in every), "total": None if None in totals else sum(totals), "rate": sum(rates) if rates else None}
            self._show_bar(self.total, p)
            self.total_text.setText(f"All: {fetch.progress_text(p)}")

    def _show_bar(self, bar, p):
        bar.setRange(0, 1000 if p["total"] else 0)                  # 0 to 0: moving, no telling how long
        if p["total"]:
            bar.setValue(min(1000 if p["done"] == p["total"] else 999, 1000 * p["done"] // p["total"]))     # 1000 steps: sizes don't fit Qt's numbers

    def _ended(self, run, ok):
        output, unfinished = run.output, self._runs.pop(run)
        self._heard_last.pop(run, None)
        run.deleteLater()
        if not ok and unfinished:                                   # it didn't get to them: no room on the disk, for instance
            last = (output.strip().splitlines() or ["it ended without a word"])[-1]
            self.errors.update(dict.fromkeys(unfinished, last))
        self.refresh()
        self._show_total()
        if self.running:
            return
        todo = [path for path in self.items if path in self.errors or self.status[path]["state"] == "manual"]
        if todo and self.current not in todo:
            self.list.setCurrentItem(self.items[todo[0]])           # its instructions
        left = [path for path in todo if path not in self.errors]
        if left:
            add_text(self.log, f"Still to get by hand: {', '.join(left)}. Pick one in the list to see how.\n")

    def stop_clicked(self):
        self.stop()
        add_text(self.log, "Stopped. What is here already is kept: the next download goes on from there.\n")
        self.refresh()

    def stop(self):
        """End all downloads, without a word."""
        for run in self._runs:
            run.stop()
            run.deleteLater()
        self._runs, self._heard_last = {}, {}

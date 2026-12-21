"""Runs the prep or the build command as a separate process, the same one as on the command line, and passes on what it says while it runs."""
import codecs
import json
import os
import signal
import sys

from PySide6.QtCore import QObject, QProcess, Signal

from tiler.ui.project import ROOT


class PrepProcess(QObject):
    module = "tiler.core.prep_inputs"
    mode = QProcess.OpenModeFlag.ReadOnly
    text = Signal(str)             # output as it comes, also half lines ("Reading ..." now, " done (3s)" later)
    event = Signal(dict)           # what --events adds, see event() in prep_inputs.py
    ended = Signal(bool)           # True if it ran to the end without an error; not sent after stop()

    def __init__(self, config, args, parent=None):
        super().__init__(parent)
        self.output = ""                                  # everything sent as text
        self._buffer, self._decoder = "", codecs.getincrementaldecoder("utf-8")("replace")
        self._stopped = False
        self._process = p = QProcess(self)
        p.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        p.setWorkingDirectory(str(ROOT))
        p.setProgram(sys.executable)
        p.setArguments(["-m", self.module, str(config), "--events", *args])
        p.readyReadStandardOutput.connect(self._read)
        p.finished.connect(self._finished)
        p.errorOccurred.connect(self._error)

    def start(self):
        self._process.start(self.mode)

    def tell(self, line):
        """A line for its stdin."""
        if self.running:
            self._process.write(f"{line}\n".encode("utf-8"))

    @property
    def running(self):
        return self._process.state() != QProcess.ProcessState.NotRunning

    def stop(self):
        """End it at once. Safe at any moment: results are written under another name and put in place when finished."""
        self._stopped = True
        if self.running:
            self._process.kill()
            self._process.waitForFinished(10_000)

    def _read(self):
        new = self._decoder.decode(self._process.readAllStandardOutput().data())
        self._buffer += new.replace("\r", "")
        while self._buffer:
            if self._buffer.startswith("\x1e"):
                line, end, rest = self._buffer.partition("\n")
                if not end:
                    return                                # the rest of the line is still to come
                self._buffer = rest
                self._got(json.loads(line[1:]))
            else:
                text, mark, rest = self._buffer.partition("\x1e")
                self._buffer = mark + rest
                self.output += text
                if not self._stopped:
                    self.text.emit(text)

    def _got(self, event):
        if not self._stopped:
            self.event.emit(event)

    def _finished(self, code, status):
        self._read()
        if not self._stopped:
            self.ended.emit(status == QProcess.ExitStatus.NormalExit and code == 0)

    def _error(self, error):
        if error == QProcess.ProcessError.FailedToStart and not self._stopped:       # the only one without a finished signal
            self.output += f"{sys.executable} can't be started: {self._process.errorString()}\n"
            self.text.emit(self.output)
            self.ended.emit(False)


class BuildProcess(PrepProcess):
    """The tiler. It has worker processes of its own, which have to end with it."""
    module = "tiler.core.build_tiles"

    def __init__(self, config, args, parent=None):
        self._workers = []
        super().__init__(config, args, parent)

    def _got(self, event):
        if event["event"] == "worker":
            self._workers.append(event["pid"])
        elif event["event"] == "workers_gone":             # their numbers may go to other programs
            self._workers.clear()
        else:
            super()._got(event)

    def stop(self):
        was_running = self.running
        super().stop()
        for pid in self._workers if was_running else ():   # they also notice by themselves (_end_with_parent), but that can take a while
            try:
                os.kill(pid, getattr(signal, "SIGKILL", signal.SIGTERM))      # on Windows, SIGTERM ends it at once, too
            except OSError:
                pass                                      # gone already

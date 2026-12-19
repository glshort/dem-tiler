"""The App settings tab: what goes for all projects on this computer. Kept in the app's own settings (QSettings), not in the projects."""
import html
import os
import threading
from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (QFileDialog, QFormLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QPushButton, QRadioButton, QSpinBox,
                               QVBoxLayout, QWidget)

from tiler.core import accounts, fetch
from tiler.core.sources import home_folder, projects_in, shared_folder
from tiler.ui.stages import STAGES

FOLDER_KEY = "storage_folder"
DOWNLOADS_KEY, DOWNLOADS_MOST = "downloads_at_once", 10             # more would be rude to the servers
STAGES_KEY, STAGES_AT_ONCE = "stages_at_once", 3                    # the biggest stages take several GB of memory each
USE_KEY = "login_use_"                                              # + the account's key: "token" (at first) or "login"
TILES_KEY, TILES_AT_ONCE = "tiles_at_once", 3                      # since a69bd21 all of Alaska builds with 6 in 32 GB (at most 5.6 GB together); an Iowa preview takes about 4 GB


def default_folder():
    """The user's own folder, on every system. Not Documents: OneDrive (Windows) and iCloud (macOS) often copy that to the cloud, and the sources
    are tens of GB. Not the hidden folder for the data of apps either: people open the tiles from here."""
    return Path.home()


class LoginRow(QWidget):
    """One account: a token (if the account has them), and user name and password; each with Save and Remove, the password with Check.
    Neither is shown again once stored, nor written anywhere but the keychain."""
    changed = Signal()                                              # stored or removed: what can be downloaded is not the same
    checked = Signal(object, str)                                   # from the checking thread: (True / False / None, text)

    def __init__(self, account, window):
        super().__init__()
        self.account, self.window_ = account, window
        self.user = QLineEdit(placeholderText="user name")
        self.password = QLineEdit(placeholderText="password", echoMode=QLineEdit.EchoMode.Password)
        self.save_button, self.check_button, self.remove_button = QPushButton("Save"), QPushButton("Check"), QPushButton("Remove")
        self.save_button.clicked.connect(self.save)
        self.check_button.clicked.connect(self.check)
        self.remove_button.clicked.connect(self.remove)
        self.password.returnPressed.connect(self.save)
        for field in (self.user, self.password):
            field.textChanged.connect(lambda: self.check_button.setEnabled(
                not self._busy and bool((self.user.text() and self.password.text()) or accounts.stored(self.account))))
        self.token = QLineEdit(placeholderText="paste a token here", echoMode=QLineEdit.EchoMode.Password)
        self.save_token_button, self.remove_token_button = QPushButton("Save"), QPushButton("Remove")
        self.save_token_button.clicked.connect(self.save_token)
        self.remove_token_button.clicked.connect(self.remove_token)
        self.token.returnPressed.connect(self.save_token)
        self.token_state = QLabel()
        self.token_state.setWordWrap(True)
        self.state = QLabel()
        self.state.setWordWrap(True)
        links = [f"<a href='{account.signup}'>Make an account</a>"] + ([f"<a href='{account.token_page}'>Make a token</a>"] if account.token_page else [])
        title = QLabel(f"<b>{html.escape(account.name)}</b> &nbsp;" + " &nbsp;".join(links))
        title.setOpenExternalLinks(True)
        note = QLabel(account.note)
        note.setWordWrap(True)
        self.token_part, self.login_part = QWidget(), QWidget()
        form = QFormLayout(self.token_part)
        form.setContentsMargins(0, 0, 0, 0)
        line = QHBoxLayout()
        line.addWidget(self.token, 1)
        for w in (self.save_token_button, self.remove_token_button):
            line.addWidget(w)
        form.addRow("Token", line)
        form.addRow("", self.token_state)
        form = QFormLayout(self.login_part)
        form.setContentsMargins(0, 0, 0, 0)
        line = QHBoxLayout()
        for w in (self.user, self.password):
            line.addWidget(w, 1)
        for w in (self.save_button, self.check_button, self.remove_button):
            line.addWidget(w)
        form.addRow("Login", line)
        form.addRow("", self.state)
        rows = QVBoxLayout(self)
        rows.setContentsMargins(0, 6, 0, 0)
        for w in (title, note):
            rows.addWidget(w)
        self.use_token, self.use_login = QRadioButton("Token"), QRadioButton(f"{account.short or account.name} credentials")
        if account.token_hosts:
            line = QHBoxLayout()
            line.addWidget(QLabel("Authenticate with:"))
            for w in (self.use_token, self.use_login):
                line.addWidget(w)
                w.toggled.connect(self._use_changed)
            line.addStretch(1)
            rows.addLayout(line)
        rows.addWidget(self.token_part)
        rows.addWidget(self.login_part)
        self.checked.connect(self._show_check)
        self._busy = False
        (self.use_token if self.uses == "token" else self.use_login).setChecked(True)
        self._use_changed()

    @property
    def uses(self):
        """'token' or 'login': the switch, kept in the app's settings; token at first. Login only for accounts without tokens."""
        if not self.account.token_hosts:
            return "login"
        found = self.window_.settings.value(USE_KEY + self.account.key, "token")
        return found if found in ("token", "login") else "token"

    def _use_changed(self):
        """The switch: kept, shown, and passed on to the core and the processes started from here (accounts.use)."""
        if self.account.token_hosts:
            self.window_.settings.setValue(USE_KEY + self.account.key, "token" if self.use_token.isChecked() else "login")
        uses = self.uses
        os.environ[accounts.USE_ENV + self.account.key.upper()] = uses
        self.token_part.setVisible(uses == "token")
        self.login_part.setVisible(uses == "login")
        self.show_state()
        self.changed.emit()

    def show_token_state(self):
        found = accounts.token(self.account)
        self.remove_token_button.setEnabled(bool(found))
        if not found:
            self.token_state.setText("Not set: token-only files are manual downloads.")
            return
        facts, state = accounts.token_facts(found), accounts.token_state(found)
        when = facts["expires"].astimezone().strftime("%Y-%m-%d") if facts["expires"] else None
        who = f" for {facts['user']}" if facts["user"] else ""
        self.token_state.setText(
            {"expired": f"Expired {when}{who}: renew.",
             "soon": f"Stored{who}; expires {when}: renew soon.",
             "valid": f"Stored{who}" + (f"; expires {when}." if when else ".")}[state]
            + f" Encrypted, {accounts.keychain_name() or 'system keychain'}.")

    def save_token(self):
        try:
            accounts.store_token(self.account, self.token.text())
        except accounts.NotAToken as e:
            self.window_.error("Not saved", str(e)[0].upper() + str(e)[1:])
            return
        except accounts.NoKeychain as e:
            self.window_.error("Can't store token", str(e))
            return
        self.token.clear()
        self.changed.emit()
        self.show_state()

    def remove_token(self):
        accounts.remove_token(self.account)
        self.token.clear()
        self.changed.emit()
        self.show_state()

    def show_state(self, text=None):
        self.show_token_state()
        found = accounts.stored(self.account)
        where = accounts.where(self.account) if found else None
        if found and not self.user.hasFocus() and not self.password.text():
            self.user.setText(found[0])
        self.remove_button.setEnabled(where == "keychain")
        self.check_button.setEnabled(not self._busy and bool(found or (self.user.text() and self.password.text())))
        keychain = accounts.keychain_name() or "system keychain"
        self.state.setText(text or ({"keychain": f"Stored (encrypted, {keychain})",
                                     "netrc": f"From .netrc (plain text). Save moves it to {keychain}; then remove it from .netrc."}.get(where)
                                    or "Not set: login-only files are manual downloads."))

    def save(self):
        user, password = self.user.text().strip(), self.password.text()
        if not user or not password:
            self.window_.error("Not saved", "User name and password required.")
            return
        try:
            accounts.store(self.account, user, password)
        except accounts.NoKeychain as e:
            self.window_.error("Can't store login", str(e))
            return
        self.password.clear()
        self.changed.emit()
        self.check()

    def remove(self):
        accounts.remove(self.account)
        self.user.clear()
        self.password.clear()
        self.changed.emit()
        self.show_state()

    def check(self):
        """Asks the account itself, in a thread: it may take a few seconds. What is typed in counts before what is stored."""
        login = (self.user.text().strip(), self.password.text()) if self.password.text() else accounts.stored(self.account)
        if not login or self._busy:
            return
        self._busy = True
        self.show_state("Checking...")
        threading.Thread(target=lambda: self.checked.emit(*accounts.check(self.account, *login)), daemon=True).start()

    def _show_check(self, ok, text):
        self._busy = False
        self.show_state(("OK: " if ok else "Failed: " if ok is False else "") + text + ".")


class AppTab(QWidget):
    moved = Signal()                                                # projects and sources have another place
    logins_changed = Signal()                                       # a login was stored or removed

    def __init__(self, window):
        """window: the main window, for its settings and messages."""
        super().__init__()
        self.window_ = window

        self.folder_text = QLineEdit(readOnly=True)
        browse, self.default_button = QPushButton("Browse..."), QPushButton("Default")
        browse.clicked.connect(self.browse)
        self.default_button.clicked.connect(lambda: self.set_folder(default_folder()))
        self.default_button.setToolTip(str(default_folder()))
        line = QHBoxLayout()
        line.addWidget(self.folder_text, 1)
        line.addWidget(browse)
        line.addWidget(self.default_button)
        self.places = QLabel()
        self.places.setWordWrap(True)
        about = QLabel("Existing files are not moved. Projects elsewhere: File > Open folder.")
        about.setWordWrap(True)

        self.downloads = self._number(DOWNLOADS_KEY, fetch.AT_ONCE, DOWNLOADS_MOST, "Per stage. Applies from the next stage started.")
        self.stages = self._number(STAGES_KEY, STAGES_AT_ONCE, len(STAGES), "Lower if memory runs out.")
        self.tiles = self._number(TILES_KEY, TILES_AT_ONCE, max(16, os.cpu_count() or 1), "Tile builds and preview renders. Big tiles: up to 20 GB each "
                                  "(Alaska-size map), previews up to 4 GB. Lower if memory runs out.\nApplies from the next build started.")

        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        form.addRow("Storage folder", line)
        form.addRow("", self.places)
        form.addRow("", about)
        for label, field in (("Parallel downloads", self.downloads), ("Parallel prep stages", self.stages),
                             ("Parallel tiles / previews", self.tiles)):
            line = QHBoxLayout()                                    # else the field is as wide as the window
            line.addWidget(field)
            line.addStretch(1)
            form.addRow(label, line)
        page = QVBoxLayout(self)
        page.addLayout(form)
        logins = QGroupBox("Logins")
        rows = QVBoxLayout(logins)
        store = accounts.keychain_name()
        about = QLabel("For sources that require an account. "
                       + (f"Stored encrypted in {store}, never in project files. " if store else
                          "No usable keychain on this system: nothing can be stored; ~/.netrc (plain text) still works. ")
                       + "Sent over https only: password to the sign-in page, token to the data hosts. Not shown again once saved.")
        about.setWordWrap(True)
        rows.addWidget(about)
        self.logins = {}
        for account in accounts.ACCOUNTS.values():
            self.logins[account.key] = row = LoginRow(account, window)
            row.changed.connect(self.logins_changed)
            rows.addWidget(row)
        page.addWidget(logins)
        page.addStretch(1)
        self._show_folder()

    def _number(self, key, default, most, tip):
        settings = self.window_.settings
        field = QSpinBox(minimum=1, maximum=most)
        field.setToolTip(tip)
        field.setValue(int(settings.value(key, default)))
        field.valueChanged.connect(lambda n: settings.setValue(key, n))
        return field

    # ---------------------------------------------------------------- folder
    @property
    def folder(self):
        """What the user picked; the DEM-Tiler folder is made in there."""
        return Path(self.window_.settings.value(FOLDER_KEY) or default_folder())

    @property
    def projects_folder(self):
        return projects_in(home_folder(self.folder))

    def browse(self):
        folder = QFileDialog.getExistingDirectory(self, "Storage folder", str(self.folder))
        if folder:
            self.set_folder(folder)

    def set_folder(self, folder):
        if self.window_.running:
            self.window_.error("Can't change folder", "Prep or build running. Wait or stop it.")
            return
        if Path(folder) == default_folder():
            self.window_.settings.remove(FOLDER_KEY)
        else:
            self.window_.settings.setValue(FOLDER_KEY, str(Path(folder)))
        self._show_folder()
        self.moved.emit()

    def _show_folder(self):
        """On screen, and to the core, also in the processes started from here."""
        os.environ["DEM_TILER_STORAGE"] = str(home_folder(self.folder))
        self.folder_text.setText(str(self.folder))
        self.default_button.setEnabled(self.folder != default_folder())
        self.places.setText(f"Projects: {self.projects_folder}\nSources: {shared_folder()}")

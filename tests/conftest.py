"""On GitHub Actions, failed tests are also written as annotations: those can be read on the run's page without opening the log.
No test touches the real folder of source data: each has one of its own."""
import os

import pytest


@pytest.fixture(autouse=True)
def shared_sources(tmp_path, monkeypatch):
    monkeypatch.setenv("DEM_TILER_STORAGE", str(tmp_path / "DEM-Tiler"))             # the app sets it; put back after each test
    monkeypatch.setenv("DEM_TILER_SOURCES", str(tmp_path / "sources"))
    return tmp_path / "sources"


@pytest.fixture(autouse=True)
def no_real_logins(tmp_path, monkeypatch):
    """No test reads or writes the user's keychain or .netrc: a keychain in memory here, none at all in the processes a test starts."""
    import keyring
    from keyring.backend import KeyringBackend
    from keyring.errors import PasswordDeleteError

    from tiler.core import accounts

    class Memory(KeyringBackend):
        priority = 1

        def __init__(self):
            super().__init__()
            self.kept = {}

        def get_password(self, service, user):
            return self.kept.get((service, user))

        def set_password(self, service, user, password):
            self.kept[(service, user)] = password

        def delete_password(self, service, user):
            if self.kept.pop((service, user), None) is None:
                raise PasswordDeleteError(user)

    monkeypatch.setenv("PYTHON_KEYRING_BACKEND", "keyring.backends.null.Keyring")
    monkeypatch.setenv("NETRC", str(tmp_path / "no.netrc"))
    for key in accounts.ACCOUNTS:                                   # the app's Token / login switch, set by a window of an earlier test
        monkeypatch.delenv(accounts.USE_ENV + key.upper(), raising=False)
    before = keyring.get_keyring()
    keyring.set_keyring(Memory())
    accounts.forget_remembered()
    yield
    keyring.set_keyring(before)
    accounts.forget_remembered()


def pytest_terminal_summary(terminalreporter):
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return
    for report in terminalreporter.stats.get("failed", []) + terminalreporter.stats.get("error", []):
        text = report.longreprtext[-3000:].replace("%", "%25").replace("\r", "").replace("\n", "%0A")
        terminalreporter.write_line(f"::error title={report.nodeid.replace('::', ' ').replace(',', ' ')}::{text}")

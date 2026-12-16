"""On GitHub Actions, failed tests are also written as annotations: those can be read on the run's page without opening the log.
No test touches the real folder of source data: each has one of its own."""
import os

import pytest


@pytest.fixture(autouse=True)
def shared_sources(tmp_path, monkeypatch):
    monkeypatch.setenv("DEM_TILER_STORAGE", str(tmp_path / "DEM-Tiler"))             # the app sets it; put back after each test
    monkeypatch.setenv("DEM_TILER_SOURCES", str(tmp_path / "sources"))
    return tmp_path / "sources"


def pytest_terminal_summary(terminalreporter):
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return
    for report in terminalreporter.stats.get("failed", []) + terminalreporter.stats.get("error", []):
        text = report.longreprtext[-3000:].replace("%", "%25").replace("\r", "").replace("\n", "%0A")
        terminalreporter.write_line(f"::error title={report.nodeid.replace('::', ' ').replace(',', ' ')}::{text}")

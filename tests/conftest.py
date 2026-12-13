"""On GitHub Actions, failed tests are also written as annotations: those can be read on the run's page without opening the log."""
import os


def pytest_terminal_summary(terminalreporter):
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return
    for report in terminalreporter.stats.get("failed", []) + terminalreporter.stats.get("error", []):
        text = report.longreprtext[-3000:].replace("%", "%25").replace("\r", "").replace("\n", "%0A")
        terminalreporter.write_line(f"::error title={report.nodeid.replace('::', ' ').replace(',', ' ')}::{text}")

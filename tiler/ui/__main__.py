"""Start the app: python -m tiler.ui [project folder]"""
import sys
import traceback

from PySide6.QtWidgets import QApplication, QMessageBox

from tiler.ui.main_window import APP_NAME, MainWindow


def show_error(*error):
    """For the app without a terminal (started with a double click on Windows), where errors would go unseen."""
    box = QMessageBox(QMessageBox.Icon.Critical, APP_NAME, f"Something went wrong: {error[1]}")
    box.setDetailedText("".join(traceback.format_exception(*error)))
    box.exec()


def main():
    app = QApplication(sys.argv)
    if sys.stderr is None:
        sys.excepthook = show_error
    app.setOrganizationName("dem-tiler")
    app.setApplicationName(APP_NAME)
    window = MainWindow()
    window.show()
    if len(app.arguments()) > 1:
        window.open_project(app.arguments()[1])
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())

"""Start the app: python -m tiler.ui [project folder]"""
import sys

from PySide6.QtWidgets import QApplication

from tiler.ui.main_window import APP_NAME, MainWindow


def main():
    app = QApplication(sys.argv)
    app.setOrganizationName("dem-tiler")
    app.setApplicationName(APP_NAME)
    window = MainWindow()
    window.show()
    if len(app.arguments()) > 1:
        window.open_project(app.arguments()[1])
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())

"""Earlier tests leave whole app windows open, each with its own timers.

After a few hundred tests there are about 200 of them. Setting a style then
restyles every one, and on a slow machine one turn of the event loop takes over
a second. Tests that do either call this first.
"""
from PySide6.QtCore import QCoreApplication, QEvent, QThreadPool
from PySide6.QtWidgets import QApplication


def close_leftover_windows() -> None:
    app = QApplication.instance()
    if app is None:
        return
    QThreadPool.globalInstance().waitForDone(10_000)
    for window in app.topLevelWidgets():
        window.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

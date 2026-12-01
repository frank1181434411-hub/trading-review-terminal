from PySide6.QtCore import Qt
from PySide6.QtGui import QPainter, QPixmap
from PySide6.QtWidgets import QDialog, QGraphicsScene, QGraphicsView, QVBoxLayout


class ScreenshotView(QGraphicsView):
    def __init__(self, path, parent):
        super().__init__(parent)
        self.picture = QPixmap(str(path))
        self.setScene(QGraphicsScene(self))
        self.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.scene().addPixmap(self.picture)

    def wheelEvent(self, event):
        factor = 1.25 if event.angleDelta().y() > 0 else 0.8
        current = self.transform().m11()
        if 0.04 <= current * factor <= 12:
            self.scale(factor, factor)
        event.accept()


def preview(parent, path):
    dialog = QDialog(parent)
    dialog.setWindowTitle("截图预览 · 滚轮缩放")
    dialog.resize(900, 660)
    layout = QVBoxLayout(dialog)
    view = ScreenshotView(path, dialog)
    layout.addWidget(view)
    if not view.picture.isNull():
        scale = min(1, 820 / view.picture.width(), 580 / view.picture.height())
        view.scale(scale, scale)
    dialog.exec()

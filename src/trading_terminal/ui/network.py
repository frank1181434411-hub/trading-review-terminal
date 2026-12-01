from PySide6.QtCore import QObject, QTimer, QUrl, Signal
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest

from ..ai import decode


class NetworkRequest(QObject):
    completed = Signal(str)
    failed = Signal(str)

    def __init__(self, parent, request, timeout):
        super().__init__(parent)
        self.manager = QNetworkAccessManager(self)
        self.cancelled = self.timed_out = self.too_large = False
        self.timeout = QTimer(self, singleShot=True, interval=int(float(timeout) * 1000))
        self.timeout.timeout.connect(self.expire)
        qt_request = QNetworkRequest(QUrl(request.full_url))
        qt_request.setAttribute(
            QNetworkRequest.Attribute.RedirectPolicyAttribute,
            QNetworkRequest.RedirectPolicy.ManualRedirectPolicy,
        )
        for name, value in request.header_items():
            qt_request.setRawHeader(name.encode("ascii"), value.encode("utf-8"))
        self.reply = self.manager.post(qt_request, request.data)
        self.reply.finished.connect(self.finish)
        self.reply.downloadProgress.connect(self.limit)
        self.timeout.start()

    def cancel(self):
        self.cancelled = True
        self.reply.abort()

    def expire(self):
        self.timed_out = True
        self.reply.abort()

    def limit(self, received, _):
        if received > 12 * 1024**2:
            self.too_large = True
            self.reply.abort()

    def finish(self):
        self.timeout.stop()
        status = self.reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
        try:
            if self.cancelled:
                return
            if self.timed_out:
                raise ValueError("AI 请求已超时")
            if self.too_large:
                raise ValueError("AI 响应超过大小限制")
            if status is not None and not 200 <= status < 300:
                raise ValueError(f"AI 服务返回 HTTP {status}")
            if self.reply.error() != QNetworkReply.NetworkError.NoError:
                raise ValueError("AI 服务连接失败，请检查网络和地址")
            self.completed.emit(decode(bytes(self.reply.readAll())))
        except ValueError as exc:
            self.failed.emit(str(exc))
        finally:
            self.reply.deleteLater()
            self.deleteLater()

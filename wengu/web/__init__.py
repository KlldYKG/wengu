"""本地校对 Web 界面与 HTTP API（仅绑定 127.0.0.1，不加载任何外部资源）。"""

from .server import WenGuHTTPServer, create_server, serve, server_url

__all__ = ["WenGuHTTPServer", "create_server", "serve", "server_url"]

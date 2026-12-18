"""Localhost socket listener that runs inside Maya.

Each connection carries one request. Requests are read on a background thread and
executed on Maya's main thread (maya.cmds is not thread-safe).
"""
import socket
import threading
import traceback

import maya.utils

from . import protocol

_server = None


def _run_request(req):
    """Executed on Maya's main thread."""
    from . import tools
    try:
        result = tools.dispatch(req.get("tool"), req.get("args") or {})
        return {"ok": True, "result": result}
    except ValueError as exc:
        # Tools raise ValueError for expected problems (a missing node, a bad argument):
        # the message says it all, a traceback would only cost tokens.
        return {"ok": False, "error": str(exc)}
    except Exception as exc:
        return {
            "ok": False,
            "error": "{}: {}".format(type(exc).__name__, exc),
            "traceback": traceback.format_exc(),
        }


class _Server(object):
    def __init__(self, port):
        self.port = port
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):  # Windows: refuse to share the port
            self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        self.sock.bind((protocol.HOST, port))
        self.sock.listen(8)
        self.sock.settimeout(0.5)
        self.running = True
        self.thread = threading.Thread(target=self._loop, name="bifrost_mcp_listener", daemon=True)
        self.thread.start()

    def _loop(self):
        while self.running:
            try:
                conn, _addr = self.sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    def _handle(self, conn):
        with conn:
            try:
                conn.settimeout(30)
                req = protocol.recv_msg(conn)
                conn.settimeout(None)
                resp = maya.utils.executeInMainThreadWithResult(_run_request, req)
            except Exception as exc:
                resp = {"ok": False, "error": "listener error: {}".format(exc),
                        "traceback": traceback.format_exc()}
            try:
                protocol.send_msg(conn, resp)
            except OSError:
                pass

    def close(self):
        self.running = False
        try:
            self.sock.close()
        except OSError:
            pass
        self.thread.join(2)


def start(port=None):
    global _server
    if _server is not None and _server.running:
        return _server.port
    _server = _Server(protocol.get_port(port))
    return _server.port


def stop():
    global _server
    if _server is not None:
        _server.close()
    _server = None


def running_port():
    if _server is not None and _server.running:
        return _server.port
    return None

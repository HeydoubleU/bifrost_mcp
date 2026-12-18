"""Wire format between the MCP server process and the listener inside Maya.

Both directions: 4-byte big-endian length, then UTF-8 JSON.
Request:  {"tool": "<name>", "args": {...}}
Response: {"ok": true, "result": ...}  or  {"ok": false, "error": "...", "traceback": "..."}

Standard library only: this module is imported on both sides.
"""
import json
import os
import struct

HOST = "127.0.0.1"
DEFAULT_PORT = 7877
PORT_ENV = "BIFROST_MCP_PORT"


def get_port(port=None):
    """Explicit port, else $BIFROST_MCP_PORT, else the default."""
    if port:
        return int(port)
    return int(os.environ.get(PORT_ENV) or DEFAULT_PORT)


def _recv_exact(sock, n):
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("connection closed")
        buf += chunk
    return bytes(buf)


def recv_msg(sock):
    (size,) = struct.unpack(">I", _recv_exact(sock, 4))
    return json.loads(_recv_exact(sock, size).decode("utf-8"))


def send_msg(sock, obj):
    data = json.dumps(obj, default=str).encode("utf-8")
    sock.sendall(struct.pack(">I", len(data)) + data)

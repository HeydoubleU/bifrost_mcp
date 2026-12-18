"""MCP server process (stdio). The AI client launches it; it forwards tool calls to Maya.

Standard library only, so it runs under mayapy (or any Python 3.9+) with nothing to install.
Launch it as a script:

    mayapy path/to/bifrost_mcp/server.py           # what the AI client runs
    mayapy path/to/bifrost_mcp/server.py --check   # test the connection to Maya by hand

Implements the MCP lifecycle, ping, tools/list and tools/call over newline-delimited
JSON-RPC on stdin/stdout. Logs go to stderr (stdout belongs to the protocol).
"""
import json
import os
import socket
import sys
import threading
import traceback

if __name__ == "__main__" and not __package__:
    # Run as a script: make the package importable and keep this folder off sys.path,
    # so module names in here can never shadow anything.
    _pkg_dir = os.path.dirname(os.path.abspath(__file__))
    if os.path.basename(_pkg_dir) != "bifrost_mcp":
        sys.exit("[bifrost_mcp] this folder must be named 'bifrost_mcp' (it is '{}'). Rename it, "
                 "then update the path in your AI client's config.".format(os.path.basename(_pkg_dir)))
    sys.path[:] = [p for p in sys.path if os.path.abspath(p or os.curdir) != _pkg_dir]
    sys.path.insert(0, os.path.dirname(_pkg_dir))

import bifrost_mcp  # noqa: E402
from bifrost_mcp import protocol, tools  # noqa: E402

SUPPORTED_PROTOCOL_VERSIONS = ["2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05"]
CALL_TIMEOUT = 600  # seconds a single tool call may run in Maya

INSTRUCTIONS = """\
Tools for working with Bifrost graphs in the user's live Maya session (the user may be
watching). Tools run in Maya's main thread; if Maya is unreachable, ask the user to run
`import bifrost_mcp; bifrost_mcp.start()` in Maya's Script Editor (Python tab).

Graphs are read and written as code, one compound level at a time: get_graph prints a
level in the syntax edit_graph takes. Library (referenced) compounds stay closed unless
you open them with a path.

Workflow:
- Look: list_graphs, get_graph (start at "/", go deeper by path), find_in_graph to
  search a whole graph. The user's Graph Editor view decides the default graph.
- Learn nodes before using them: find_nodes (the library), get_node_signature (exact
  ports and types), get_node_docs. Don't guess port names.
- Change: edit_graph, a batch of lines as one undo step. create_graph for a new graph.
  Results reach the viewport through terminals or graph outputs (set_graph_output,
  create_maya_geometry).
- Check: edit_graph reports compile messages; get_compile_errors for more. Then
  watch_values to read real values, capture_viewport to see the result.
- Graphs that simulate (solvers, feedback ports) must be stepped: run_simulation, not
  frame jumps.

Your view of a graph isn't refreshed by itself. When the user says they changed it,
get_graph(changes=True) shows what changed since you last read it.

Conventions:
- Keep each compound level readable, about 30-40 nodes at most: group related nodes
  into compounds with clear names. Every read is one level, so this keeps work cheap.
- Explain a compound with a sticky note inside it (cd in first), if its not trival; group
  its ports with @group so its node reads well. Notes elsewhere are general comments.
- To reuse a compound across graphs, publish it (publish_compound): namespaces in
  PascalCase, node names in snake_case.
- Ask before deleting things the user made, and before turning their library
  compounds into local copies (make_editable).
- use make_editable to turn library compounds into local copies, for making small tweaks
  or as a foundation for a compound
"""

_write_lock = threading.Lock()
_calls = []  # in-flight tools/call threads


def log(*parts):
    print("[bifrost_mcp]", *parts, file=sys.stderr, flush=True)


# --------------------------------------------------------------------------- Maya bridge

class MayaError(Exception):
    pass


def call_maya(tool_name, args, timeout=CALL_TIMEOUT):
    port = protocol.get_port()
    try:
        sock = socket.create_connection((protocol.HOST, port), timeout=5)
    except OSError:
        raise MayaError(
            "Can't reach Maya on {}:{}. Ask the user to open Maya and run, in the Script Editor "
            "(Python tab): import bifrost_mcp; bifrost_mcp.start()".format(protocol.HOST, port))
    try:
        with sock:
            sock.settimeout(timeout)
            protocol.send_msg(sock, {"tool": tool_name, "args": args})
            resp = protocol.recv_msg(sock)
    except (OSError, ValueError) as exc:
        raise MayaError("Lost the connection to Maya: {}".format(exc))
    if not resp.get("ok"):
        raise MayaError(("Maya error: {}\n{}".format(resp["error"], resp["traceback"])) if resp.get("traceback") else resp.get("error"))
    return resp.get("result")


def to_content(result):
    if isinstance(result, dict) and isinstance(result.get("_content"), list):
        return result["_content"]
    if isinstance(result, str):
        text = result
    else:
        text = json.dumps(result, ensure_ascii=False, default=str)
    return [{"type": "text", "text": text}]


# --------------------------------------------------------------------------- JSON-RPC

def send(obj):
    data = json.dumps(obj, ensure_ascii=False).encode("utf-8") + b"\n"
    with _write_lock:
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()


def reply(req_id, result):
    send({"jsonrpc": "2.0", "id": req_id, "result": result})


def reply_error(req_id, code, message):
    send({"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}})


def handle_initialize(req_id, params):
    requested = params.get("protocolVersion")
    version = requested if requested in SUPPORTED_PROTOCOL_VERSIONS else SUPPORTED_PROTOCOL_VERSIONS[0]
    reply(req_id, {
        "protocolVersion": version,
        "capabilities": {"tools": {"listChanged": False}},
        "serverInfo": {"name": bifrost_mcp.SERVER_NAME, "version": bifrost_mcp.__version__},
        "instructions": INSTRUCTIONS,
    })


def handle_tools_call(req_id, params):
    name = params.get("name")
    if name not in tools.REGISTRY:
        reply_error(req_id, -32602, "Unknown tool: {}".format(name))
        return
    try:
        result = call_maya(name, params.get("arguments") or {})
        reply(req_id, {"content": to_content(result), "isError": False})
    except MayaError as exc:
        reply(req_id, {"content": [{"type": "text", "text": str(exc)}], "isError": True})
    except Exception as exc:
        log(traceback.format_exc())
        reply(req_id, {"content": [{"type": "text", "text": "{}: {}".format(type(exc).__name__, exc)}],
                       "isError": True})


def handle(msg):
    if not isinstance(msg, dict):
        return
    method = msg.get("method")
    req_id = msg.get("id")
    params = msg.get("params") or {}
    if method is None or req_id is None:
        return  # a response or a notification (initialized, cancelled, ...): nothing to do

    if method == "initialize":
        handle_initialize(req_id, params)
    elif method == "ping":
        reply(req_id, {})
    elif method == "tools/list":
        reply(req_id, {"tools": tools.definitions()})
    elif method == "tools/call":
        # Off the read loop, so pings and other requests are answered while Maya works.
        t = threading.Thread(target=handle_tools_call, args=(req_id, params), daemon=True)
        _calls.append(t)
        t.start()
    else:
        reply_error(req_id, -32601, "Method not found: {}".format(method))


def serve():
    log("server {} started (Maya port {})".format(bifrost_mcp.__version__, protocol.get_port()))
    for line in sys.stdin.buffer:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line.decode("utf-8"))
        except ValueError as exc:
            reply_error(None, -32700, "Parse error: {}".format(exc))
            continue
        for item in (msg if isinstance(msg, list) else [msg]):
            try:
                handle(item)
            except Exception as exc:
                log(traceback.format_exc())
                if isinstance(item, dict) and item.get("id") is not None:
                    reply_error(item["id"], -32603, "Internal error: {}".format(exc))
    for t in _calls:  # stdin closed: let calls already in Maya finish answering
        t.join(10)


def check():
    """Manual connection test: mayapy server.py --check"""
    print("bifrost_mcp {} - {} tools: {}".format(
        bifrost_mcp.__version__, len(tools.REGISTRY), ", ".join(tools.REGISTRY)))
    try:
        print(json.dumps(call_maya("maya_status", {}, timeout=30), indent=2))
        return 0
    except MayaError as exc:
        print(exc)
        return 1


if __name__ == "__main__":
    if "--check" in sys.argv[1:]:
        sys.exit(check())
    serve()

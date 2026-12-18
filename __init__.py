"""Bifrost MCP: lets an AI client (Claude Code, Claude Desktop, ...) work with Bifrost in a
live Maya session.

In Maya's Script Editor (Python tab):

    import bifrost_mcp
    bifrost_mcp.start()

start() prints the command that registers the server with your AI client.

This package is imported both inside Maya and by the MCP server process (server.py), so
nothing at module level here may import maya.
"""
import json
import os
import sys

__version__ = "0.1.0"

SERVER_NAME = "bifrost"
_PREFIX = "[bifrost_mcp]"


def start(port=None, quiet=False):
    """Start listening for the MCP server inside this Maya session."""
    from . import listener, protocol
    if listener.running_port() is not None:
        print("{} already listening on {}:{}".format(_PREFIX, protocol.HOST, listener.running_port()))
        return listener.running_port()
    port = listener.start(port)
    _ensure_bifrost_loaded()
    print("{} listening on {}:{}".format(_PREFIX, protocol.HOST, port))
    if not quiet:
        print_setup(port)
    return port


def stop():
    """Stop listening. Tools called from the AI client fail until start() runs again."""
    from . import listener
    listener.stop()
    print("{} stopped".format(_PREFIX))


def status():
    from . import listener, protocol
    port = listener.running_port()
    msg = "listening on {}:{}".format(protocol.HOST, port) if port else "stopped"
    print("{} {}".format(_PREFIX, msg))
    return msg


def reload():
    """Reload every bifrost_mcp module and restart the listener. Use while writing tools.

    Changes to a tool's name, description or parameters also need the MCP server restarted
    (in Claude Code: /mcp, then reconnect), since the client reads the tool list at startup.
    """
    import importlib
    from . import listener
    port = listener.running_port()
    listener.stop()
    # Drop every module and import fresh, so the tool registry is rebuilt from scratch.
    for name in [n for n in sys.modules if n == __name__ or n.startswith(__name__ + ".")]:
        del sys.modules[name]
    pkg = importlib.import_module(__name__)
    if port is not None:
        pkg.start(port, quiet=True)
    else:
        print("{} reloaded".format(_PREFIX))
    return pkg


# --------------------------------------------------------------------------- client setup

def mayapy_path():
    """The mayapy interpreter that ships with this Maya. It runs the MCP server process."""
    location = os.environ.get("MAYA_LOCATION") or os.path.dirname(os.path.dirname(sys.executable))
    exe = "mayapy.exe" if os.name == "nt" else "mayapy"
    return os.path.normpath(os.path.join(location, "bin", exe))


def server_script():
    return os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "server.py"))


def client_config(port=None):
    """The JSON entry for clients configured by file (Claude Desktop, Cursor, ...)."""
    from . import protocol
    entry = {"command": mayapy_path(), "args": [server_script()]}
    port = protocol.get_port(port)
    if port != protocol.DEFAULT_PORT:
        entry["env"] = {protocol.PORT_ENV: str(port)}
    return {"mcpServers": {SERVER_NAME: entry}}


def claude_code_command(port=None):
    from . import protocol
    port = protocol.get_port(port)
    env = ""
    if port != protocol.DEFAULT_PORT:
        env = " -e {}={}".format(protocol.PORT_ENV, port)
    return 'claude mcp add --scope user{} {} -- "{}" "{}"'.format(
        env, SERVER_NAME, mayapy_path(), server_script())


def chatgpt_command(port=None):
    """Registers the server in ~/.codex/config.toml, which the ChatGPT desktop app and Codex share."""
    from . import protocol
    port = protocol.get_port(port)
    env = ""
    if port != protocol.DEFAULT_PORT:
        env = " --env {}={}".format(protocol.PORT_ENV, port)
    return 'codex mcp add{} {} -- "{}" "{}"'.format(
        env, SERVER_NAME, mayapy_path(), server_script())


def print_setup(port=None):
    """Print how to add this server to an AI client. Only needed once per machine."""
    lines = [
        "",
        "{} To connect an AI client:".format(_PREFIX),
        "",
        "  Claude Code:",
        "    " + claude_code_command(port),
        "",
        "  Codex:",
        "    " + chatgpt_command(port),
        "",
        "  Generic MCP config - add to the client's MCP config file:",
    ]
    cfg = json.dumps(client_config(port), indent=2)
    lines += ["    " + line for line in cfg.splitlines()]
    lines.append("")
    print("\n".join(lines))


def _ensure_bifrost_loaded():
    try:
        from maya import cmds
        if not cmds.pluginInfo("bifrostGraph", q=True, loaded=True):
            cmds.loadPlugin("bifrostGraph", quiet=True)
    except Exception as exc:  # Bifrost not installed: the server still runs
        print("{} warning: could not load the bifrostGraph plugin: {}".format(_PREFIX, exc))

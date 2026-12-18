import contextlib
import io
import traceback
from typing import Annotated

from . import tool

MAX_OUTPUT = 20000  # characters of captured output returned to the model

# Globals shared by run_python calls, so the model can build on earlier calls.
_session_globals = {"__name__": "__bifrost_mcp__"}


@tool
def run_python(code: Annotated[str, "Python source to execute inside Maya."]):
    """Execute Python in Maya's main thread and return what it printed.

    maya.cmds is available as `cmds`. Assign to a variable named `result` to return a
    value (must be JSON-serializable, else it is converted with str()). Globals persist between
    calls. The whole call is one undo step. Prefer a dedicated tool when one exists."""
    from maya import cmds

    g = _session_globals
    g["cmds"] = cmds
    g.pop("result", None)
    out = io.StringIO()
    error = None
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            exec(compile(code, "<run_python>", "exec"), g)
    except Exception:
        error = traceback.format_exc()

    text = out.getvalue()
    if len(text) > MAX_OUTPUT:
        text = text[:MAX_OUTPUT] + "\n... [truncated {} chars]".format(len(text) - MAX_OUTPUT)
    response = {"output": text}
    if "result" in g:
        response["result"] = g["result"]
    if error:
        response["error"] = error
    return response

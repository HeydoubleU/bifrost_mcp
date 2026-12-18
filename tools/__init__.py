"""Tool registry.

One tool per file in this folder, named after the tool (list_graphs.py -> list_graphs).
Every .py file here is imported automatically; files starting with "_" are skipped, so
put shared helpers in files like _util.py. A file that fails to import is skipped and
its error printed; the other tools still load.

A tool is a plain function decorated with @tool. Its name, docstring and type-hinted
parameters become the MCP tool definition; its body runs inside Maya on the main thread.

    # tools/list_nodes.py
    from typing import Annotated, Literal
    from . import tool

    @tool
    def list_nodes(graph: Annotated[str, "bifrostGraphShape node"],
                   depth: int = 1,
                   kind: Literal["all", "compound"] = "all"):
        '''One-line summary the model sees.'''
        from maya import cmds  # import maya inside the body, never at module level
        ...
        return {...}  # anything JSON-serializable

This registry is imported by both the MCP server process (to list tools, no Maya there)
and Maya (to run them). Tool modules must therefore not import maya at module level.

Supported parameter types: str, int, float, bool, list, dict, list[X], dict[str, X],
Optional[X], Literal[...], and Annotated[X, "description"]. Parameters with no default
are required.

Return value: anything JSON-serializable (sent to the model as JSON text; a str is sent
as-is). To return other MCP content (e.g. images), return {"_content": [<content blocks>]}.
"""
import importlib
import inspect
import pkgutil
import sys
import traceback
import typing

REGISTRY = {}
LOAD_ERRORS = {}  # module name -> traceback, for tool files that failed to import
NOTICES = []      # things a tool did on the side that the user should hear about (see dispatch)

_JSON_TYPES = {str: "string", int: "integer", float: "number", bool: "boolean",
               list: "array", dict: "object"}


class Tool(object):
    def __init__(self, func, name, description, read_only):
        self.func = func
        self.name = name
        self.description = description
        self.read_only = read_only
        self.input_schema = _input_schema(func)

    def definition(self):
        d = {"name": self.name, "description": self.description, "inputSchema": self.input_schema}
        if self.read_only is not None:
            d["annotations"] = {"readOnlyHint": bool(self.read_only)}
        return d


def tool(func=None, name=None, read_only=None):
    """Register a function as an MCP tool. Use as @tool or @tool(name=..., read_only=True)."""
    def register(f):
        tool_name = name or f.__name__
        if tool_name in REGISTRY:
            raise ValueError("duplicate tool name: " + tool_name)
        REGISTRY[tool_name] = Tool(f, tool_name, inspect.cleandoc(f.__doc__ or ""), read_only)
        return f
    return register(func) if func is not None else register


def definitions():
    return [t.definition() for t in REGISTRY.values()]


_calls = 0


def dispatch(name, args):
    """Run a tool. Called inside Maya, on the main thread.

    A tool that changes the scene runs as one undo step. A read_only tool runs with undo
    recording off, so it leaves nothing in the undo queue; it must restore anything it
    changes temporarily (see viewport.capture_viewport)."""
    t = REGISTRY.get(name)
    if t is None:
        raise KeyError("unknown tool: {}".format(name))
    from maya import cmds
    del NOTICES[:]
    if t.read_only:
        was_on = cmds.undoInfo(q=True, state=True)
        cmds.undoInfo(stateWithoutFlush=False)
        try:
            return _with_notices(t.func(**args))
        finally:
            cmds.undoInfo(stateWithoutFlush=was_on)
    # Numbered: a call that fails before changing anything leaves an empty chunk, so the
    # last undo entry is still the previous call's, and with the same name it would be
    # undone instead.
    global _calls
    _calls += 1
    chunk = "bifrost_mcp.{} #{}".format(name, _calls)
    before = cmds.undoInfo(q=True, undoName=True)  # the count restarts on reload
    cmds.undoInfo(openChunk=True, chunkName=chunk)
    try:
        result = t.func(**args)
    except Exception:
        # A failed edit takes back what it did, so the scene is as before the call. Only
        # this tool's own chunk is undone, never the user's previous action.
        cmds.undoInfo(closeChunk=True)
        if cmds.undoInfo(q=True, undoName=True) == chunk != before:
            cmds.undo()
        raise
    cmds.undoInfo(closeChunk=True)
    if name not in KEEPS_SNAPSHOTS:
        # The graph may have changed in ways the last get_graph didn't show: these are the
        # model's own changes, not the user's, so they must not show up as a diff later.
        from . import _snapshots
        _snapshots.forget()
    return _with_notices(result)


# Editing tools that leave what get_graph shows alone, or keep the snapshots current
# themselves (see _snapshots).
KEEPS_SNAPSHOTS = {"edit_graph", "set_graph_async", "set_camera", "tidy_layout"}


def _with_notices(result):
    """Append NOTICES (side effects worth telling the user) to a tool's result."""
    if not NOTICES:
        return result
    text = "\n".join("NOTICE: " + n for n in NOTICES)
    del NOTICES[:]
    if isinstance(result, str):
        return result + "\n\n" + text
    if isinstance(result, dict) and "_content" in result:
        result["_content"].append({"type": "text", "text": text})
        return result
    if isinstance(result, dict):
        result["notices"] = text
        return result
    return {"result": result, "notices": text}


# --------------------------------------------------------------------------- schema

def _input_schema(func):
    hints = typing.get_type_hints(func, include_extras=True)
    props, required = {}, []
    for pname, param in inspect.signature(func).parameters.items():
        if param.kind in (param.VAR_POSITIONAL, param.VAR_KEYWORD):
            continue
        schema = _type_schema(hints.get(pname, typing.Any))
        if param.default is param.empty:
            required.append(pname)
        elif param.default is not None:
            schema["default"] = param.default
        props[pname] = schema
    schema = {"type": "object", "properties": props}
    if required:
        schema["required"] = required
    return schema


def _type_schema(tp):
    origin = typing.get_origin(tp)
    args = typing.get_args(tp)

    if origin is typing.Annotated:
        schema = _type_schema(args[0])
        for extra in args[1:]:
            if isinstance(extra, str):
                schema["description"] = extra
        return schema
    if origin is typing.Literal:
        schema = {"enum": list(args)}
        kinds = {type(a) for a in args}
        if len(kinds) == 1 and kinds.pop() in _JSON_TYPES:
            schema["type"] = _JSON_TYPES[type(args[0])]
        return schema
    if origin is typing.Union:
        non_none = [a for a in args if a is not type(None)]
        if len(non_none) == 1:  # Optional[X]
            return _type_schema(non_none[0])
        return {"anyOf": [_type_schema(a) for a in non_none]}
    if origin in (list, tuple, set):
        schema = {"type": "array"}
        if args and args[0] is not Ellipsis:
            schema["items"] = _type_schema(args[0])
        return schema
    if origin is dict:
        schema = {"type": "object"}
        if len(args) == 2:
            schema["additionalProperties"] = _type_schema(args[1])
        return schema
    if tp in _JSON_TYPES:
        return {"type": _JSON_TYPES[tp]}
    return {}  # typing.Any or unknown: accept anything


# --------------------------------------------------------------------------- discovery

def _discover():
    for info in sorted(pkgutil.iter_modules(__path__), key=lambda m: m.name):
        if info.name.startswith("_"):
            continue
        try:
            importlib.import_module("{}.{}".format(__name__, info.name))
        except Exception:
            LOAD_ERRORS[info.name] = traceback.format_exc()
            sys.stderr.write("[bifrost_mcp] skipped tools/{}.py, it failed to import:\n{}".format(
                info.name, LOAD_ERRORS[info.name]))


_discover()

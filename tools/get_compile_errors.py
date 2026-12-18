"""Bifrost compile errors, read from Maya's Output Window.

Bifrost prints compile errors and warnings only when Maya was started with the
environment variable AMINO_ALWAYS_PRINT_ERRORS=1, and it prints them to Maya's Output
Window (Windows), not the Script Editor. The window has no timestamps, so each read ends
by printing a marker line into the same stream; the next read takes only what follows
the last marker.

While the Output Window is hidden Maya holds new output back and adds it when the
window next paints; sending it a paint message releases that output without showing it.
"""
import os
import re
import sys
from typing import Annotated, Optional

from . import tool

ENV_VAR = "AMINO_ALWAYS_PRINT_ERRORS"
MARKER = "[bifrost_mcp] ---- compile messages read up to here ----"
MAX_ITEMS = 30

_HEADER = re.compile(r"^\s*(Error|Warning|Info):\s*(.*?):?\s*$")
_CONTEXT = re.compile(r"while compiling top level compound '([^']*)'"
                      r"(?:, around the (\w+) '([^']*)')?")


# ---------------------------------------------------------------- Output Window access

def _window():
    """(console window, edit control) of Maya's Output Window, or (None, None)."""
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    pid = os.getpid()
    found = []
    enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def class_name(hwnd):
        buf = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, buf, 256)
        return buf.value

    def on_window(hwnd, _):
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid and class_name(hwnd) == "mayaConsole":
            found.append(hwnd)
            return False
        return True

    user32.EnumWindows(enum_proc(on_window), 0)
    if not found:
        return None, None
    edits = []

    def on_child(hwnd, _):
        if class_name(hwnd) == "Edit":
            edits.append(hwnd)
            return False
        return True

    user32.EnumChildWindows(found[0], enum_proc(on_child), 0)
    return found[0], (edits[0] if edits else None)


def _send(hwnd, msg, wparam=0, lparam=0):
    import ctypes
    from ctypes import wintypes
    send = ctypes.windll.user32.SendMessageW
    send.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    send.restype = ctypes.c_ssize_t
    return send(hwnd, msg, wparam, lparam)


def _flush(console):
    """Make Maya add held-back output to the window, even while it is hidden."""
    import maya.utils
    _send(console, 0x000F)  # WM_PAINT
    maya.utils.processIdleEvents()


def _text(edit):
    import ctypes
    length = _send(edit, 0x000E)  # WM_GETTEXTLENGTH
    buf = ctypes.create_unicode_buffer(length + 1)
    _send(edit, 0x000D, length + 1, ctypes.cast(buf, ctypes.c_void_p).value)  # WM_GETTEXT
    return buf.value


def _mark(console):
    """Print the marker through stdout, so it lands in order with Bifrost's output."""
    sys.__stdout__.write(MARKER + "\n")
    sys.__stdout__.flush()
    _flush(console)


# ---------------------------------------------------------------- parsing

def _where(graph, kind, name):
    """A node path inside the graph as get_graph writes it; library types unchanged."""
    if name.startswith(graph + "::"):  # nodes and ports alike
        return "/" + name[len(graph) + 2:].replace("::", "/")
    return name


def parse(text):
    """Bifrost compile messages in text, merged: a message repeated (Bifrost prints each
    several times, as a warning and then as an error) appears once, at its worst level,
    with a count. Info lines that follow a message are its notes."""
    items, by_key, current = [], {}, None
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        m = _HEADER.match(lines[i])
        i += 1
        if not m:
            continue
        level, context = m.groups()
        body = []
        while i < len(lines) and lines[i].strip() and lines[i][:1] in " \t" \
                and not _HEADER.match(lines[i]):
            body.append(lines[i].strip())
            i += 1
        ctx = _CONTEXT.search(context)
        if not ctx:
            if level == "Info":  # e.g. "required by: <graph>::compound", about the last message
                if current is not None and current["graph"]:
                    g = current["graph"]
                    note = re.sub(r"\b%s((?:::\w+)+)" % re.escape(g),
                                  lambda n: n.group(1).replace("::", "/"), context)
                    note = " ".join([note] + body)
                    if note not in current["notes"]:
                        current["notes"].append(note)
                continue
            # some other Error/Warning line Maya printed
            message = " ".join([context] + body)
            graph, at = None, None
        else:
            graph, kind, name = ctx.groups()
            at = _where(graph, kind, name) if name else None
            message = " ".join(body) or context
        if level == "Info":
            if current is not None and message not in current["notes"]:
                current["notes"].append(message)
            continue
        key = (graph, at, message)
        item = by_key.get(key)
        if item is None:
            item = {"level": level, "graph": graph, "at": at, "message": message,
                    "notes": [], "count": 0}
            by_key[key] = item
            items.append(item)
        item["count"] += 1
        if level == "Error":
            item["level"] = "Error"
        current = item
    return items


def _format(items):
    out = []
    for it in items[:MAX_ITEMS]:
        where = ""
        if it["graph"]:
            where = " in %s" % it["graph"] + (" at %s" % it["at"] if it["at"] else "")
        line = "%s%s: %s" % (it["level"].upper(), where, it["message"])
        if it["count"] > 1:
            line += "  (x%d)" % it["count"]
        out.append(line)
        out.extend("  - " + n for n in it["notes"])
    if len(items) > MAX_ITEMS:
        out.append("... and %d more" % (len(items) - MAX_ITEMS))
    return out


def read_new(everything=False):
    """(items, note) for Bifrost messages printed since the last read; sets a new marker.
    For edit tools that want to check their result. note is None or a caveat string."""
    if sys.platform != "win32":
        return None, "Reading compile errors needs Maya's Output Window, which exists only on Windows."
    if os.environ.get(ENV_VAR) != "1":
        return None, ("Bifrost only prints compile errors when Maya is started with the "
                      "environment variable %s=1 (e.g. in Maya.env). It is not set." % ENV_VAR)
    console, edit = _window()
    if edit is None:
        return None, "Maya's Output Window was not found."
    _flush(console)
    text = _text(edit)
    note = None
    if not everything:
        pos = text.rfind(MARKER)
        if pos >= 0:
            text = text[pos + len(MARKER):]
        else:
            note = ("No earlier check found (first check, or the Output Window was cleared): "
                    "showing all compile messages, some may be out of date.")
    items = parse(text)
    # Graphs that no longer exist, like the throwaway graphs other tools use to look up a
    # node type, can't be fixed: skip their messages.
    # Messages name a graph by its top-level compound: say which graph shape that is.
    from . import _graph as G
    by_compound = {}
    for t in G.GRAPH_TYPES:
        for shape in G.ls_type(t):
            by_compound.setdefault(G.compound_name(shape), []).append(G.short(shape))
    kept = []
    for it in items:
        if it["graph"] is None:
            kept.append(it)
        elif it["graph"] in by_compound:
            shapes = by_compound[it["graph"]]
            it["graph"] = shapes[0] if len(shapes) == 1 else "{} (one of {})".format(
                it["graph"], ", ".join(shapes))
            kept.append(it)
    # Library loading prints type-registry warnings about no graph (e.g. Vulkan types):
    # they come up whenever the library reloads, and nothing can be done about them.
    items = [it for it in kept if not (it["graph"] is None and it["level"] == "Warning"
                                       and "to type registry" in it["message"])]
    if note or everything:
        # Older text holds Maya's startup output, where library loading prints hundreds
        # of warnings unrelated to any graph: keep only compile messages there.
        items = [it for it in items if it["graph"]]
    items.sort(key=lambda it: (it["graph"] is None, it["level"] != "Error"))
    _mark(console)
    return items, note


@tool(read_only=True)
def get_compile_errors(
        everything: Annotated[bool, "Include messages from before the last check too."] = False,
        graph: Annotated[Optional[str], "Only messages for this graph (shape name)."] = None):
    """Bifrost compile errors and warnings printed since the last call.

    Check this after changing a graph: a graph that fails to compile shows nothing in the
    viewport. Each message names the node it happened around (as a get_graph path) and
    is listed once, with a count of how often Bifrost repeated it and the notes that
    explain it (e.g. which overloads were rejected and why). Value changes don't
    recompile; connection and type changes do."""
    items, note = read_new(everything)
    if items is None:
        return note
    if graph:
        short = graph.split("|")[-1]
        items = [it for it in items if it["graph"] in (None, short)]
    errors = sum(it["level"] == "Error" for it in items)
    head = "%d error(s), %d warning(s) %s" % (
        errors, len(items) - errors, "in the Output Window" if everything else "since the last check")
    lines = [head + ("." if items else ". No new messages.")]
    if note:
        lines.append(note)
    lines.extend(_format(items))
    return "\n".join(lines)

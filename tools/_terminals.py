"""Terminal nodes, their display channels, and the graph shape's display settings.

A terminal node (Core::Graph::terminal) shows geometry without wiring it to the top level,
on three channels: final, proxy, diagnostic. Terminals work inside compounds, and any node
that contains terminals gets in-graph toggles (the F/P/D badge). They are stored as node
metadata (terminal_node_disabled_flags) and set with vnnNode(..., setStateFlag=["D", on]).
A node that contains no terminals has no such metadata.
"""
import json
import re

from . import _graph as G

TERMINAL_TYPE = "Core::Graph::terminal"
CHANNELS = ("final", "proxy", "diagnostic")
LETTER = {"final": "F", "proxy": "P", "diagnostic": "D"}
DISPLAY_SLOTS = ("final", "proxy", "diagnostic", "outputs")

_FLAGS_RX = re.compile(r'terminal_node_disabled_flags="(\[.*?\])\s*"', re.S)
_provided_cache = {}  # referenced type -> channels its insides provide


def display_attr(slot, where):
    """displayFinalInViewport, displayOutputsInRenderer, ..."""
    return "display{}In{}".format(slot.capitalize(), "Viewport" if where == "viewport" else "Renderer")


def display_state(graph):
    """{"viewport": [slots shown], "renderer": [slots shown]} from the graph shape."""
    from maya import cmds
    out = {}
    for where in ("viewport", "renderer"):
        out[where] = [s for s in DISPLAY_SLOTS
                      if G._try(cmds.getAttr, "{}.{}".format(graph, display_attr(s, where)))]
    return out


def flags(graph, node_path):
    """{"final": bool, "proxy": bool, "diagnostic": bool} toggles of a node, or None when
    the node has none (it contains no terminals)."""
    from maya import cmds
    text = G._try(cmds.vnnNode, graph, node_path, queryMetaDataAsString=True) or ""
    m = _FLAGS_RX.search(text)
    if not m:
        return None
    try:
        items = json.loads(m.group(1).replace('\\"', '"'))
    except ValueError:
        return None
    state = {c: True for c in CHANNELS}
    for item in items:
        channel = item.get("name", "").rsplit("::", 1)[-1]
        if channel in state:
            state[channel] = bool(item.get("enabled", True))
    return state


def set_flag(graph, node_path, channel, on):
    from maya import cmds
    cmds.vnnNode(graph, node_path, setStateFlag=[LETTER[channel], bool(on)])


def entries(graph, terminal_path, channel):
    """Fan-in entries of a terminal channel, with their sources: [(entry, source or None)]."""
    return [(e, (G.sources(graph, terminal_path, channel + "." + e) or [None])[0])
            for e in G.port_children(graph, terminal_path, channel)]


def find_terminal(graph, compound_path):
    """Name of the terminal node directly in a compound, or None."""
    for name in G.list_nodes(graph, compound_path):
        if G.node_type(graph, G.join_path(compound_path, name)) == TERMINAL_TYPE:
            return name
    return None


def provided(graph, node_path):
    """Channels a node shows something on: for a terminal, its channels that have entries
    and are enabled; for a compound, the union of what the terminals inside provide.
    Only children carrying terminal metadata are searched, so this stays cheap."""
    node_type = G.node_type(graph, node_path)
    if node_type == TERMINAL_TYPE:
        own = flags(graph, node_path) or {c: True for c in CHANNELS}
        return [c for c in CHANNELS if own[c] and G.port_children(graph, node_path, c)]
    referenced = G.is_referenced(graph, node_path)
    from . import _library as L
    if referenced and node_type in _provided_cache:
        cached, version = _provided_cache[node_type]
        if version == L.version(node_type):
            return cached
    found = set()
    for name in G.list_nodes(graph, node_path) if G.compound_definition(graph, node_path) else []:
        child = G.join_path(node_path, name)
        child_type = G.node_type(graph, child)
        if child_type == TERMINAL_TYPE:
            found.update(provided(graph, child))
            continue
        child_flags = flags(graph, child)
        if child_flags is None and not _is_local(graph, child):
            continue  # library node without terminal toggles: no terminals inside
        found.update(c for c in provided(graph, child) if child_flags is None or child_flags[c])
    result = [c for c in CHANNELS if c in found]
    if referenced:
        _provided_cache[node_type] = (result, L.version(node_type))
    return result


def _is_local(graph, node_path):
    """A compound built in this scene. Its terminal toggles only get stored once one is set,
    so it has to be searched; library nodes carry them from the start."""
    return (G.compound_definition(graph, node_path) is not None
            and not G.is_referenced(graph, node_path)
            and not G.inside_referenced(graph, node_path))


def note(graph, node_path):
    """'terminals: D' / 'terminals: F, D (D toggled off)' for a node containing terminals."""
    state = flags(graph, node_path)
    if state is None:
        if G.node_type(graph, node_path) == TERMINAL_TYPE or not _is_local(graph, node_path):
            return ""
        state = {c: True for c in CHANNELS}
    channels = provided(graph, node_path)
    if not channels:
        return ""
    off = [LETTER[c] for c in channels if not state[c]]
    return "terminals: {}{}".format(", ".join(LETTER[c] for c in channels),
                                    " ({} toggled off)".format(", ".join(off)) if off else "")

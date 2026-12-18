"""Which graphs simulate: hold feedback ports (a value carried from one evaluation to the
next), directly or inside library compounds such as solvers."""
import json

from . import _graph as G
from . import _library as L

_feedback = {}   # type name -> (version, bool)
_entries = {}    # library file -> (mtime-ish version, {type: compound entry})


def _entry(type_name):
    path = L.file_of(type_name)
    if not path:
        return None
    version = L.version(type_name)
    cached = _entries.get(path)
    if cached is None or cached[0] != version:
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            data = {}
        cached = (version, {c.get("name"): c for c in data.get("compounds", []) if c.get("name")})
        _entries[path] = cached
    return cached[1].get(type_name)


def _node_types(obj, out):
    if isinstance(obj, dict):
        t = obj.get("nodeType")
        if isinstance(t, str):
            out.add(t)
        for v in obj.values():
            _node_types(v, out)
    elif isinstance(obj, list):
        for v in obj:
            _node_types(v, out)
    return out


def type_has_feedback(type_name, _seen=None):
    """A library compound with a feedback port anywhere inside it."""
    version = L.version(type_name)
    cached = _feedback.get(type_name)
    if cached and cached[0] == version:
        return cached[1]
    seen = _seen if _seen is not None else set()
    if type_name in seen:
        return False
    seen.add(type_name)
    entry = _entry(type_name)
    found = False
    if entry is not None:
        found = "linkedFeedbackPort" in json.dumps(entry)
        if not found:
            found = any("::" in t and type_has_feedback(t, seen) for t in _node_types(entry, set()))
    _feedback[type_name] = (version, found)
    return found


def stateful_nodes(graph, path="/", limit=5):
    """Paths of nodes that carry state between evaluations: local compounds with a
    feedback port, and library compounds (solvers...) with one inside. Stops at `limit`."""
    found = []

    def walk(compound):
        for name in G.list_nodes(graph, compound):
            if len(found) >= limit:
                return
            node = G.join_path(compound, name)
            if G.node_type(graph, node) == G.IO_TYPE or G.compound_definition(graph, node) is None:
                continue
            if G.is_referenced(graph, node):
                if type_has_feedback(G.node_type(graph, node)):
                    found.append(node)
                continue
            flags = G.port_flags(graph, node, G.list_ports(graph, node, True))
            if any("@feedback" in f for f in flags.values()):
                found.append(node)
            else:
                walk(node)

    walk(path)
    return found


def jump_warning(graph):
    """For tools that jump between frames: a line warning that this graph simulates."""
    nodes = stateful_nodes(graph, limit=3)
    if not nodes:
        return None
    return ("{} simulates ({} carry state from frame to frame): values at frames reached "
            "by jumping aren't what playback gives. Use run_simulation to step from the "
            "start frame.".format(G.short(graph), ", ".join(nodes)))

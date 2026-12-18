import fnmatch
from typing import Annotated, Optional

from . import tool
from . import _graph as G
from . import _ui as UI

MAX_RESULTS = 100


@tool(read_only=True)
def find_in_graph(
        text: Annotated[Optional[str], "Text to look for, case-insensitive, * as wildcard: "
                                       "matched against node names, node types, input "
                                       "values (e.g. a property name) and sticky notes."] = None,
        type: Annotated[Optional[str], "Only nodes of this type: 'Core::Math::add', or just "
                                       "'add' for every library type named so."] = None,
        path: Annotated[str, "Compound to search, with everything inside it."] = "/",
        inside_library: Annotated[bool, "Also search inside referenced (library) compounds. "
                                        "Off: they are matched themselves but not entered."] = False,
        graph: Annotated[Optional[str], "Graph node. Default: the graph open in the Graph "
                                        "Editor."] = None):
    """Search a whole graph, every compound level at once: where a node type is used, where
    a property or value is set, which notes mention something. Each result is a node path
    (read its level with get_graph) and what matched. Give text, type or both."""
    if not text and not type:
        raise ValueError("give text, type or both")
    g = G.resolve_graph(graph)
    path = G.resolve_path(g, path)
    types = _types(type) if type else None
    pattern = None
    if text:
        pattern = text.lower()
        if "*" not in pattern and "?" not in pattern:
            pattern = "*" + pattern + "*"

    if types and not pattern:
        hits = [(p, t, "type") for t in types for p in _find_type(g, t, path, inside_library)]
    else:
        hits = []
        _walk(g, path, pattern, types, inside_library, hits)
    hits.sort(key=lambda h: h[0])
    if not hits:
        return "Nothing found in {} {}.".format(G.short(g), path)
    lines = ["{} match{} in {} {}{}:".format(
        len(hits), "" if len(hits) == 1 else "es", G.short(g), path,
        " (inside library compounds too)" if inside_library else "")]
    for node_path, node_type, why in hits[:MAX_RESULTS]:
        lines.append("{}  {}{}".format(node_path, node_type, "" if why == "type" else "  " + why))
    if len(hits) > MAX_RESULTS:
        lines.append("... {} more: narrow with path, type or text.".format(len(hits) - MAX_RESULTS))
    return "\n".join(lines)


def _types(type_name):
    if "::" in type_name:
        return [type_name]
    from .find_nodes import all_types
    found = [t for t in all_types(include_internal=True) if t.split("::")[-1] == type_name]
    if not found:
        raise ValueError("no node type named '{}' (find_nodes searches the library)".format(type_name))
    return found


def _find_type(g, type_name, path, inside_library):
    """bifrostGraph -findNodes: fast, every level. Its first call in a session can come
    back empty, so an empty answer is asked again once."""
    from maya import cmds
    found = None
    for _ in range(2):
        found = cmds.bifrostGraph(g, findNodes=type_name,
                                  skipReferencedCompounds=not inside_library) or []
        if found:
            break
    prefix = path.rstrip("/") + "/"
    return [p for p in found if path == "/" or p.startswith(prefix)]


def _walk(g, path, pattern, types, inside_library, hits):
    if pattern:
        for name, text, _near in UI.notes(g, path):
            if fnmatch.fnmatch(text.lower(), pattern):
                hits.append((G.join_path(path, name), "sticky note", _clip('note "{}"'.format(text))))
    for name in G.list_nodes(g, path):
        node_path = G.join_path(path, name)
        node_type = G.node_type(g, node_path)
        if node_type == G.IO_TYPE:
            continue
        is_compound = G.compound_definition(g, node_path) is not None
        referenced = is_compound and G.is_referenced(g, node_path)
        shown_type = node_type if not is_compound or referenced else "compound"
        if types is None or node_type in types:
            why = _match(g, node_path, name, shown_type, pattern) if pattern else "type"
            if why:
                hits.append((node_path, shown_type, why))
        if is_compound and (inside_library or not referenced):
            _walk(g, node_path, pattern, types, inside_library, hits)


def _match(g, node_path, name, node_type, pattern):
    """What matched: name, type and/or the values that did, or None."""
    why = []
    if fnmatch.fnmatch(name.lower(), pattern):
        why.append("name")
    if fnmatch.fnmatch(node_type.lower(), pattern):
        why.append("type")
    for port in G.list_ports(g, node_path, True):
        if G.sources(g, node_path, port):
            continue
        value = G.port_value(g, node_path, port)
        text = " ".join(value) if isinstance(value, list) else str(value or "")
        if text and fnmatch.fnmatch(text.lower(), pattern):
            why.append("{}={}".format(port, text))
    return _clip(", ".join(why)) if why else None


def _clip(text, n=80):
    text = text.replace("\n", " ")
    return text if len(text) <= n else text[:n - 3] + "..."

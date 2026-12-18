"""What a fresh node of a given type looks like: its ports, their types and default values.

Bifrost knows this best, so instead of reading the library JSON we add the node to a
throwaway graph, read it with the vnn commands, and delete the graph. Port names then match
what the Graph Editor shows (associative operators like add name theirs differently in the
library), and built-in nodes that no library JSON defines work too.

Results are cached per type until bifrost_mcp.reload(), or until the library file defining
the type changes (a compound re-published). The scene is left as it was: no
undo entries, selection untouched, and the scene's modified flag restored.
"""

_cache = {}  # type name -> {"inputs": [(port, type, default)], "outputs": [(port, type)]} or None
_versions = {}  # type name -> _library.version() when cached


def signatures(type_names):
    """{type name: signature or None (not a node type Bifrost can create)}."""
    from . import _library as L
    for t in dict.fromkeys(type_names):
        if t in _cache and _versions.get(t) != L.version(t):
            del _cache[t]
    missing = [t for t in dict.fromkeys(type_names) if t and t not in _cache]
    if missing:
        _instantiate(missing)
        for t in missing:
            _versions[t] = L.version(t)
    return {t: _cache.get(t) for t in type_names}


def signature(type_name):
    return signatures([type_name])[type_name]


def _instantiate(type_names):
    from maya import cmds
    from . import _graph as G

    for t in type_names:
        if "::" not in t:
            _cache[t] = None
    type_names = [t for t in type_names if "::" in t]
    if not type_names:
        return

    modified = cmds.file(q=True, modified=True)
    undo = cmds.undoInfo(q=True, state=True)
    if undo:
        cmds.undoInfo(stateWithoutFlush=False)
    transform = None
    try:
        shape = G.create_graph("bifrost_mcp_temp")
        transform = (cmds.listRelatives(shape, parent=True, fullPath=True) or [shape])[0]
        if cmds.attributeQuery("enableAsync", node=shape, exists=True):
            cmds.setAttr(shape + ".enableAsync", False)  # no background evaluation while editing
        for t in type_names:
            ns, _, name = t.rpartition("::")
            before = set(cmds.vnnCompound(shape, "/", listNodes=True) or [])
            try:
                cmds.vnnCompound(shape, "/", addNode="BifrostGraph,{},{}".format(ns, name))
            except RuntimeError:
                _cache[t] = None
                continue
            new = [n for n in cmds.vnnCompound(shape, "/", listNodes=True) or [] if n not in before]
            if not new:
                _cache[t] = None
                continue
            path = "/" + new[0]
            _cache[t] = {
                "inputs": [(p, G.port_type(shape, path, p), G.port_value(shape, path, p))
                           for p in G.list_ports(shape, path, True)],
                "outputs": [(p, G.port_type(shape, path, p))
                            for p in G.list_ports(shape, path, False)],
            }
    finally:
        if transform and cmds.objExists(transform):
            cmds.delete(transform)
        if undo:
            cmds.undoInfo(stateWithoutFlush=True)
        if not modified:
            cmds.file(modified=False)

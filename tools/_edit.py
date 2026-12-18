"""Shared by the tools that edit graphs.

Every edit runs inside a vnn change bracket: Bifrost postpones change notifications and
graph validation until the bracket closes, so several changes cost one recompile and only
the errors of the finished graph are printed. After closing, the compile messages since
the last check are read back so the tool can report them.
"""
from contextlib import contextmanager


@contextmanager
def bracket(graph):
    from maya import cmds
    from ._evaluate import ensure_sync
    ensure_sync(graph)
    cmds.vnnChangeBracket(graph, open=True)
    try:
        yield
    finally:
        cmds.vnnChangeBracket(graph, close=True)


def compile_report(graph):
    """Lines about the compile messages printed since the last check, for this graph."""
    from maya import cmds
    from . import _graph as G
    from .get_compile_errors import read_new, _format
    cmds.refresh()  # let Maya evaluate, which is when Bifrost compiles and reports
    items, note = read_new()
    if items is None:
        return ["(compile errors not checked: {})".format(note)]
    items = [it for it in items if it["graph"] is None or it["graph"] == G.short(graph)
             or it["graph"].startswith(G.compound_name(graph) + " (one of")]
    if not items:
        return ["Compiles without errors or warnings."]
    errors = sum(it["level"] == "Error" for it in items)
    return ["Compile messages ({} error(s), {} warning(s)):".format(errors, len(items) - errors)] \
        + _format(items)


def take_messages(graph):
    """Read (and so drop) the compile messages printed so far. True when they held errors
    for this graph, which the edits about to be made may have fixed."""
    from . import _graph as G
    from .get_compile_errors import read_new
    items, _note = read_new()
    return any(it["level"] == "Error" and it["graph"] is not None and (
        it["graph"] == G.short(graph) or it["graph"].startswith(G.compound_name(graph) + " ("))
        for it in items or [])


def recompile(graph):
    """Drop the compile messages printed so far and make Bifrost compile the graph again
    at the next evaluation: after a batch during which Maya compiled a half-edited graph.
    A value change doesn't recompile; adding and removing a node does."""
    from maya import cmds
    from . import _graph as G
    from .get_compile_errors import read_new
    cmds.refresh()
    read_new()
    before = set(G.list_nodes(graph, "/"))
    cmds.vnnCompound(graph, "/", addNode="BifrostGraph,Core::Constants,float")
    for n in set(G.list_nodes(graph, "/")) - before:
        cmds.vnnCompound(graph, "/", removeNode=n)


def name_clash(graph, compound_path, name, list_nodes=None):
    """A compound's ports and the nodes inside it share one namespace in Bifrost: a port
    named like a node (or the reverse) fails to compile ("multiply defined"). Returns a
    reason, or None when the name is free."""
    from . import _graph as G
    nodes = set((list_nodes or (lambda c: G.list_nodes(graph, c)))(compound_path))
    ports = set()
    for n in nodes:
        p = G.join_path(compound_path, n)
        if G.node_type(graph, p) == G.IO_TYPE:
            ports |= set(G.list_ports(graph, p, True)) | set(G.list_ports(graph, p, False))
    if name in ports:
        return "'{}' is already a port of {}".format(name, compound_path)
    if name in nodes:
        return "'{}' is already a node in {}".format(name, compound_path)
    return None


def unique(name, taken):
    if name not in taken:
        return name
    i = 1
    while "{}{}".format(name, i) in taken:
        i += 1
    return "{}{}".format(name, i)


def add_node(graph, compound_path, type_name):
    """Add a library node; returns its name."""
    from maya import cmds
    from . import _graph as G
    ns, _, name = type_name.rpartition("::")
    before = set(G.list_nodes(graph, compound_path))
    cmds.vnnCompound(graph, compound_path, addNode="BifrostGraph,{},{}".format(ns, name))
    new = [n for n in G.list_nodes(graph, compound_path) if n not in before]
    if not new:
        raise ValueError("could not add a {} node".format(type_name))
    return new[0]


def port_ref(compound_path, node, port):
    """'/a/node.port' as vnnConnect wants it."""
    from . import _graph as G
    return "{}.{}".format(G.join_path(compound_path, node), port)

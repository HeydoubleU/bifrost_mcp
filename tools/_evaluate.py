"""Seeing the values that flow through a graph: watchpoints, evaluation, and probes.

A watchpoint sits on a connection (an input port that has a source) and records what
flows through it when the graph runs: "last" (or "size" for arrays) and, for math types,
"min"/"max" over the watchpoint's lifetime. Objects aren't recorded; they are dumped with
Diagnostic::IO::dump_object instead.

Bifrost only runs what something consumes. A value nothing consumes is made to run with a
probe: a Core::Graph::force_eval spliced into a connection that does run, with the value
plugged into its `discard` port.
"""
from . import _edit as E
from . import _graph as G

FORCE_EVAL = "Core::Graph::force_eval"
DUMP = "Diagnostic::IO::dump_object"
SET_PROPERTY = "Core::Object::set_property"


# --------------------------------------------------------------------------- evaluation

ASYNC_OPTION_VAR = "bifrost_mcp_async_disabled"  # graphs this bridge turned async off for


def ensure_sync(graph):
    """Turn off a graph's async evaluation (its enableAsync attribute) before editing or
    reading it. With async on, Bifrost evaluates in the background: values arrive late and
    edits made meanwhile have crashed Maya. Done outside undo, so undoing an edit doesn't
    turn it back on; the user hears about it once (NOTICES), and set_graph_async restores."""
    from maya import cmds
    from . import NOTICES
    if not cmds.attributeQuery("enableAsync", node=graph, exists=True):
        return
    if not cmds.getAttr(graph + ".enableAsync"):
        return
    undo = cmds.undoInfo(q=True, state=True)
    cmds.undoInfo(stateWithoutFlush=False)
    try:
        cmds.setAttr(graph + ".enableAsync", False)
    finally:
        cmds.undoInfo(stateWithoutFlush=undo)
    if graph not in async_disabled():
        cmds.optionVar(stringValueAppend=(ASYNC_OPTION_VAR, graph))
    NOTICES.append(
        "Turned off async evaluation on {} (its enableAsync attribute) so edits and value "
        "reads are reliable. Tell the user; set_graph_async turns it back on when they're "
        "done working with the graph through this bridge.".format(G.short(graph)))


def async_disabled():
    from maya import cmds
    if not cmds.optionVar(exists=ASYNC_OPTION_VAR):
        return []
    return list(cmds.optionVar(q=ASYNC_OPTION_VAR) or [])


def forget_async(graph):
    from maya import cmds
    remaining = [g for g in async_disabled() if g != graph]
    cmds.optionVar(remove=ASYNC_OPTION_VAR)
    for g in remaining:
        cmds.optionVar(stringValueAppend=(ASYNC_OPTION_VAR, g))


def execution_count(graph):
    from maya import cmds
    return cmds.bifrostGraph(graph, executionCounter=graph)


VIEWPORT_STREAM = "outputBifrostViewportDataStream"


def output_plugs(graph):
    """Plugs that make the graph evaluate as playback would: what the viewport draws from
    (its terminals; drawing alone doesn't pull it while a script steps time) and the
    top-level outputs."""
    from maya import cmds
    from . import _layout as LAYOUT
    out = []
    if cmds.attributeQuery(VIEWPORT_STREAM, node=graph, exists=True):
        out.append(graph + "." + VIEWPORT_STREAM)
    for n in G.list_nodes(graph, "/"):
        path = G.join_path("/", n)
        if G.node_type(graph, path) == G.IO_TYPE and not LAYOUT._is_input_node(graph, path):
            out += [graph + "." + p for p in G.list_ports(graph, path, True)
                    if cmds.attributeQuery(p, node=graph, exists=True)]
    return out


def settle(graph, before, ready=None, cycles=40, extra=8):
    """Let Maya evaluate until the graph has run since `before` (an execution_count), then
    until ready() is true (results such as watchpoint values land a few refreshes after the
    run), or `extra` more refreshes. False if the graph didn't run within `cycles`."""
    from maya import cmds
    import maya.utils
    plugs = output_plugs(graph)

    def pump():
        maya.utils.processIdleEvents()
        for plug in plugs:  # a graph runs only when pulled: its outputs may have no reader
            G._try(cmds.dgeval, plug)
        cmds.refresh(force=True)

    for _ in range(cycles):
        pump()
        if execution_count(graph) > before:
            break
    else:
        return False
    for _ in range(extra):
        if ready is not None and ready():
            break
        pump()
    return True


# --------------------------------------------------------------------------- watchpoints

def has_watch(graph, node_path, port):
    from maya import cmds
    return bool(G._try(cmds.vnnWatchPoint, graph, node_path, port, queryHasWatchPoint=True))


def create_watch(graph, node_path, port):
    from maya import cmds
    cmds.vnnWatchPoint(graph, node_path, port, create=True)


def remove_watch(graph, node_path, port):
    from maya import cmds
    G._try(cmds.vnnWatchPoint, graph, node_path, port, remove=True)


def read_watch(graph, node_path, port):
    """{"last": "...", "min": ..., ...}, or None while nothing has flowed through it."""
    from maya import cmds
    params = G._try(cmds.vnnWatchPoint, graph, node_path, port, queryParameters=True)
    if not params:
        return None
    values = {}
    for p in params:
        v = G._try(cmds.vnnWatchPoint, graph, node_path, port, queryRecordedValues=p)
        values[p] = v[0] if isinstance(v, list) and len(v) == 1 else v
    return values


# --------------------------------------------------------------------------- connections

def upstream_nodes(graph, compound_path, node_names):
    """Names of the nodes in a compound that the given nodes depend on, themselves included."""
    names = set(G.list_nodes(graph, compound_path))
    seen, queue = set(node_names), list(node_names)
    while queue:
        path = G.join_path(compound_path, queue.pop())
        for port in G.list_ports(graph, path, True):
            for p in [port] + [port + "." + c for c in G.port_children(graph, path, port)]:
                for src in G.sources(graph, path, p):
                    n = src.split(".", 1)[0]
                    if n in names and n not in seen:
                        seen.add(n)
                        queue.append(n)
    return seen


def ref(graph, compound_path, expr):
    """vnn reference '/c/node.port' for 'node.port' as sources() returns it. A source named
    after something that isn't on this level is the compound's own input: use its input node."""
    node, _, port = expr.partition(".")
    if node not in G.list_nodes(graph, compound_path):
        node = input_node_for(graph, compound_path, port.split(".", 1)[0])
    return "{}.{}".format(G.join_path(compound_path, node), port)


def input_node_for(graph, compound_path, port):
    for n in G.list_nodes(graph, compound_path):
        p = G.join_path(compound_path, n)
        if G.node_type(graph, p) == G.IO_TYPE and port in G.list_ports(graph, p, False):
            return n
    raise ValueError("{} has no input '{}'".format(compound_path, port))


def evaluated_candidates(graph, compound_path, limit=8):
    """Connections [(source ref, dest ref)] nearest the compound's outputs and terminals
    (its own, and those inside compounds that display something), walking upstream."""
    from . import _terminals as T
    names = G.list_nodes(graph, compound_path)

    def is_sink(n):
        p = G.join_path(compound_path, n)
        t = G.node_type(graph, p)
        if t == T.TERMINAL_TYPE:
            return True
        if t == G.IO_TYPE:
            return bool(G.list_ports(graph, p, True))
        return bool(G._try(T.provided, graph, p))

    sinks = [n for n in names if is_sink(n)]
    found, seen, queue = [], set(sinks), list(sinks)
    while queue and len(found) < limit:
        node = queue.pop(0)
        path = G.join_path(compound_path, node)
        for port in G.list_ports(graph, path, True):
            for p in [port] + [port + "." + c for c in G.port_children(graph, path, port)]:
                src = G.sources(graph, path, p)
                if not src:
                    continue
                src_node = src[0].split(".", 1)[0]
                if src_node not in names:
                    continue  # the compound's own input
                found.append((ref(graph, compound_path, src[0]), "{}.{}".format(path, p)))
                if src_node not in seen:
                    seen.add(src_node)
                    queue.append(src_node)
    return found[:limit]


class Probe(object):
    """force_eval nodes spliced in series into a connection that runs (src -> dst), each
    pulling one value through its `discard` port. remove() restores the connection."""

    def __init__(self, graph, compound_path, src, dst):
        self.graph, self.compound, self.src, self.dst = graph, compound_path, src, dst
        self.nodes = []
        self.tail = src  # what currently feeds dst
        self.connected = False
        node, _, port = dst.partition(".")
        # A fan-in entry's type, to recreate it should it be lost.
        self.entry_type = G.port_type(graph, node, port) if self._dst_is_entry() else None

    def _add(self, type_name):
        node = E.add_node(self.graph, self.compound, type_name)
        self.nodes.append(node)
        return G.join_path(self.compound, node)

    def attach(self, value_ref, dump=None, wrap=None):
        """Pull value_ref (a '/c/node.port' ref). Returns the (node path, port) to watch,
        or, with dump=(folder, filename, sample), the dump_object node path. With wrap=key,
        the value is first put in an empty Object under that key (dump_object only takes
        Objects), which is how arrays show their elements."""
        from maya import cmds
        fe = self._add(FORCE_EVAL)
        # Connecting onto a connected input replaces its source. Fan-in entries must not be
        # disconnected first (that deletes the entry); plain ports are, to be explicit.
        if not self._dst_is_entry():
            cmds.vnnConnect(self.graph, self.tail, self.dst, disconnect=True)
        cmds.vnnConnect(self.graph, self.tail, fe + ".input")
        cmds.vnnConnect(self.graph, fe + ".output", self.dst)
        self.tail = fe + ".output"
        if dump is None:
            cmds.vnnConnect(self.graph, value_ref, fe + ".discard")
            return fe, "discard"
        folder, filename, sample = dump
        node = self._add(DUMP)
        if wrap:
            holder = self._add(SET_PROPERTY)
            cmds.vnnNode(self.graph, holder, setPortDefaultValues=("key", wrap))
            cmds.vnnConnect(self.graph, value_ref, holder + ".value")
            value_ref = holder + ".out_object"
        cmds.vnnConnect(self.graph, value_ref, node + ".object")
        cmds.vnnConnect(self.graph, node + ".log_file_path", fe + ".discard")
        cmds.vnnNode(self.graph, node, setPortDefaultValues=("folder", folder))
        cmds.vnnNode(self.graph, node, setPortDefaultValues=("filename", filename))
        cmds.vnnNode(self.graph, node, setPortDefaultValues=("sample_size", str(sample)))
        return node, "object"

    def _dst_is_entry(self):
        node, _, port = self.dst.rpartition("/")[2].partition(".")
        return "." in port

    def remove(self):
        """Reconnect src -> dst first (replacing the probe's source), then delete the probe
        nodes: deleting the node wired into a fan-in entry would delete the entry."""
        from maya import cmds
        G._try(cmds.vnnConnect, self.graph, self.src, self.dst)
        for node in reversed(self.nodes):
            G._try(cmds.vnnCompound, self.graph, self.compound, removeNode=node.rsplit("/", 1)[-1])
        self.nodes = []
        node, _, port = self.dst.partition(".")
        if self.entry_type and self.src not in [ref(self.graph, self.compound, s)
                                                for s in G.sources(self.graph, node, port)]:
            G._try(cmds.vnnNode, self.graph, node, createInputPort=(port, self.entry_type))
            G._try(cmds.vnnConnect, self.graph, self.src, self.dst)

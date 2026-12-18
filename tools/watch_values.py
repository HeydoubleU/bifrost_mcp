import os
import shutil
import tempfile
from typing import Annotated, Optional

from . import tool
from . import _edit as E
from . import _evaluate as V
from . import _graph as G

MAX_DUMP_CHARS = 6000
WRAP_KEY = "value"  # property an array is wrapped in to dump its elements
CANDIDATES_TRIED = 6


@tool(read_only=True)
def watch_values(
        ports: Annotated[list[str], "Ports to read, as get_graph writes them: 'node.port' "
                                    "(an output, or an input that has a connection), "
                                    "'in.port' for a compound input, or with a path, "
                                    "'/compound/node.port'. Relative paths start from the "
                                    "compound the user is viewing."],
        frames: Annotated[Optional[list[float]], "Evaluate these frames (e.g. [1, 10, 20]) "
                                                 "and report min/max over them; the last "
                                                 "value is from the last frame. Default: "
                                                 "the current frame."] = None,
        sample: Annotated[int, "Elements shown per array inside Objects."] = 3,
        elements: Annotated[int, "Also show the first N elements of array values (0: only "
                                 "their size and min/max)."] = 0,
        keep: Annotated[bool, "Leave the watchpoints in the graph for the user to see."] = False,
        graph: Annotated[Optional[str], "Graph node. Default: the graph open in the Graph "
                                        "Editor."] = None):
    """Read the values flowing through a graph: what the viewport can't show.

    Numbers, vectors, matrices, strings: the value (arrays: their size) and, for math
    types, the min and max seen (per component). Objects (geometry and other key/value
    data): their contents, i.e. each property with its type, element count and first
    `sample` values. For geometry that includes each geo property's `target` component
    and each component's `count` (point_component, face_component, ...): read it before
    getting or setting geo properties, to know which exist and what sizes they take.
    With `elements`, arrays also show their first elements. Values that nothing
    downstream uses are made to evaluate for the read. The graph is left exactly as it
    was: temporary watchpoints and probe nodes are removed afterwards."""
    from maya import cmds
    g = G.resolve_graph(graph)
    V.ensure_sync(g)
    time_before = cmds.currentTime(q=True)
    warn = None
    if frames:
        from . import _sim as SIM
        warn = SIM.jump_warning(g)
        cmds.currentTime(frames[0], update=True)
    w = Watch(g, ports, sample, elements)
    try:
        w.setup()
        # More frames: watchpoints keep min/max over everything they saw.
        if frames and len(frames) > 1:
            for f in frames[1:]:
                before = V.execution_count(g)
                cmds.currentTime(f, update=True)
                V.settle(g, before, cycles=15, extra=3)
        text = "\n".join(w.read(reread=bool(frames and len(frames) > 1)))
        return text + ("\n\nWARNING: " + warn if warn else "")
    finally:
        w.cleanup(keep)
        if cmds.currentTime(q=True) != time_before:
            cmds.currentTime(time_before, update=True)


class Watch(object):
    """Watchpoints and probes on a graph's ports: set up once (evaluating the current
    frame), then read after each evaluation, then removed."""

    def __init__(self, g, ports, sample=3, elements=0):
        from maya import cmds
        self.g, self.sample, self.elements = g, sample, elements
        self.modified = cmds.file(q=True, modified=True)
        self.targets = []
        for spec in ports:
            try:
                self.targets.append(_target(g, spec))
            except ValueError as e:  # a bad spec fails its own line, not the whole read
                self.targets.append({"spec": spec, "done": True, "object": False, "error": str(e)})
        for t in self.targets:
            t["wrap"] = (elements > 0 and not t.get("done") and not t["object"]
                         and (t.get("type") or "").startswith("array"))
        self.created_watches, self.probe_watches, self.probes = [], [], []
        self.folder = tempfile.mkdtemp(prefix="bifrost_mcp_")

    def setup(self):
        g, targets = self.g, self.targets
        # 1. Values on connections that already run: a watchpoint is enough.
        direct = [t for t in targets if t.get("watch") and not t["object"] and not t.get("done")]
        before = V.execution_count(g)
        for t in direct:
            node, port = t["watch"]
            if not V.has_watch(g, node, port):
                V.create_watch(g, node, port)
                self.created_watches.append((node, port))
        if direct:
            V.settle(g, before, ready=lambda: all(V.read_watch(g, *t["watch"]) is not None
                                                  for t in direct))
        for t in direct:
            t["values"] = V.read_watch(g, *t["watch"])

        # 2. The rest (not running, or Objects): probes in a connection that runs.
        pending = [t for t in targets if not t.get("done") and (t.get("values") is None or t["wrap"])]
        by_compound = {}
        for t in pending:
            by_compound.setdefault(t["compound"], []).append(t)
        for compound, group in by_compound.items():
            if G.inside_referenced(g, compound):
                for t in group:
                    t["note"] = "not evaluated (inside a referenced compound, which can't be probed)"
                continue
            probe = _probe(g, compound, group, self.folder, self.sample, self.elements,
                           self.probe_watches, self.probes)
            if probe is None:
                for t in group:
                    t["note"] = "not evaluated: nothing in {} runs (is its result used or displayed?)".format(compound)

    def read(self, reread=True, latest=False):
        """Formatted lines, from what the last evaluation left. latest: without the min/max
        watchpoints keep over every evaluation they saw."""
        for t in self.targets:
            watch = t.get("watch_read") or (t.get("watch") if t.get("values") is not None else None)
            if watch and (reread or t.get("watch_read")):
                t["values"] = V.read_watch(self.g, *watch) or t.get("values")
            if t.get("dump_file"):
                t["dump"] = _read_dump(t["dump_file"])
            if t.get("wrap_file"):
                t["elements"] = _read_wrapped(t["wrap_file"])
        return [_format(t, latest) for t in self.targets]

    def cleanup(self, keep=False):
        from maya import cmds
        with E.bracket(self.g):
            for p in reversed(self.probes):
                p.remove()
        # Probe watchpoints went with their nodes; the direct ones stay only with keep.
        for node, port in ([] if keep else self.created_watches):
            V.remove_watch(self.g, node, port)
        shutil.rmtree(self.folder, ignore_errors=True)
        if not self.modified:
            cmds.file(modified=False)


def _target(g, spec):
    """What to read for one port spec: its type, where a watchpoint can go, and the
    reference to pull it from for a probe."""
    from maya import cmds
    dot = spec.find(".", spec.rfind("/") + 1)  # node path, then the port (which may hold dots)
    node_part, port = (spec[:dot], spec[dot + 1:]) if dot > 0 else (spec, "")
    if not node_part or not port:
        raise ValueError("'{}': give 'node.port'".format(spec))
    t = {"spec": spec}
    base, _, leaf = node_part.rpartition("/")
    if leaf in ("in", "out"):
        compound = G.resolve_path(g, base or "/") if node_part.startswith("/") or base else _viewed(g)
        if leaf == "in":
            node = V.input_node_for(g, compound, port)
        else:
            node = _output_node_for(g, compound, port)
        node_path = G.join_path(compound, node)
    else:
        node_path = G.resolve_path(g, node_part)
        compound = node_path.rsplit("/", 1)[0] or "/"
        if node_path.rsplit("/", 1)[-1] not in G.list_nodes(g, compound):
            raise ValueError("'{}': no node {}".format(spec, node_path))
    t["compound"] = compound
    inputs, outputs = G.list_ports(g, node_path, True), G.list_ports(g, node_path, False)
    base_port = port.split(".", 1)[0]
    t["type"] = G.port_type(g, node_path, port) or G.port_type(g, node_path, base_port)
    # Watchpoints read numbers, vectors, matrices, strings and arrays of them. Everything
    # else (Objects, fields, ...) is dumped instead: Objects as they are, the rest wrapped.
    t["object"] = not _watchable(t["type"])
    t["opaque"] = t["object"] and t["type"] not in ("Object", "array<Object>")
    if base_port in inputs:
        src = G.sources(g, node_path, port)
        if not src:
            t["done"] = True
            value = G.port_value(g, node_path, port)
            t["note"] = "not connected; its value is {}".format(G.fmt_value(value, t["type"]))
            return t
        t["watch"] = (node_path, port)
        t["pull"] = V.ref(g, compound, src[0])
    elif base_port in outputs:
        t["pull"] = "{}.{}".format(node_path, port)
        dests = cmds.vnnNode(g, node_path, connectedTo=port, listConnectedNodes=True) or []
        for d in dests:
            dn, _, dp = d.partition(".")
            if "." not in dp and dn in G.list_nodes(g, compound):
                t["watch"] = (G.join_path(compound, dn), dp)
                break
    else:
        raise ValueError("'{}': {} has no port '{}'".format(spec, node_path, port))
    return t


def _viewed(g):
    view = G.editor_view()
    return view["path"] if view and view["graph"] == g else "/"


_SCALARS = {"bool", "char", "uchar", "short", "ushort", "int", "uint", "long", "ulong",
            "float", "double", "string"}


def _watchable(type_name):
    base = type_name or ""
    while base.startswith("array<") and base.endswith(">"):
        base = base[6:-1]
    return base in _SCALARS or (base.startswith("Math::") and base != "Math::FCurve")


def _output_node_for(g, compound, port):
    for n in G.list_nodes(g, compound):
        p = G.join_path(compound, n)
        if G.node_type(g, p) == G.IO_TYPE and port in G.list_ports(g, p, True):
            return n
    raise ValueError("{} has no output '{}'".format(compound, port))


def _probe(g, compound, group, folder, sample, elements, probe_watches, probes):
    """Splice a probe into the connection nearest the outputs that actually runs: try each
    candidate in turn until the probed values arrive."""
    # Re-wiring a connection deletes its watchpoint: leave watched connections alone (the
    # user's, and the ones this call reads directly).
    # A probe whose output feeds (through dst) the very value it pulls would be a loop:
    # skip connections into anything the probed values depend on.
    pulled = {t["pull"].rsplit("/", 1)[-1].split(".", 1)[0] for t in group}
    feeds_values = V.upstream_nodes(g, compound, pulled)
    candidates = [(src, dst) for src, dst in V.evaluated_candidates(g, compound, CANDIDATES_TRIED * 4)
                  if dst.rsplit("/", 1)[-1].split(".", 1)[0] not in feeds_values
                  and not V.has_watch(g, *dst.split(".", 1))][:CANDIDATES_TRIED]
    for src, dst in candidates:
        probe = V.Probe(g, compound, src, dst)
        before = V.execution_count(g)
        attached = []
        with E.bracket(g):
            for i, t in enumerate(group):
                name = "dump{}_{}".format(len(probes), i)
                where = os.path.join(folder, name + ".txt")
                if t["object"]:
                    probe.attach(t["pull"], dump=(folder.replace("\\", "/"), name, sample),
                                 wrap=WRAP_KEY if t["opaque"] else None)
                    attached.append((t, ("dump", where)))
                    continue
                if t.get("values") is None:
                    attached.append((t, ("watch", probe.attach(t["pull"]))))
                if t["wrap"]:
                    probe.attach(t["pull"], dump=(folder.replace("\\", "/"), name, elements),
                                 wrap=WRAP_KEY)
                    attached.append((t, ("wrap", where)))
        for _t, (kind, where) in attached:
            if kind == "watch":
                V.create_watch(g, *where)

        def arrived(item):
            kind, where = item
            return os.path.isfile(where) if kind != "watch" else V.read_watch(g, *where) is not None

        V.settle(g, before, ready=lambda: all(arrived(w) for _t, w in attached))
        if any(arrived(w) for _t, w in attached):
            for t, (kind, where) in attached:
                if kind == "dump":
                    t["dump_file"] = where
                elif kind == "wrap":
                    t["wrap_file"] = where
                else:
                    t["watch_read"] = where
                    probe_watches.append(where)
            probes.append(probe)
            return probe
        with E.bracket(g):
            probe.remove()  # this connection doesn't run: try the next one
    return None


def _read_dump(path):
    import time
    import maya.utils
    from maya import cmds
    for _ in range(20):  # the file appears once the graph has run
        if os.path.isfile(path):
            break
        maya.utils.processIdleEvents()
        cmds.refresh(force=True)
        time.sleep(0.05)
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            text = f.read().strip()
    except OSError:
        return None
    if len(text) > MAX_DUMP_CHARS:
        text = text[:MAX_DUMP_CHARS] + "\n... [{} more characters]".format(len(text) - MAX_DUMP_CHARS)
    return text


def _read_wrapped(path):
    """The elements line of a dump of {value: <array>}: '[ a, b, ... ] N elements (type)'."""
    text = _read_dump(path)
    if not text:
        return None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith(WRAP_KEY + ":"):
            return line[len(WRAP_KEY) + 1:].strip()
    return None


def _fmt(v):
    """Watchpoint values: vectors come back as lists of strings."""
    if isinstance(v, (list, tuple)):
        return "(" + ", ".join(str(x) for x in v) + ")"
    return str(v)


def _format(t, latest=False):
    if t.get("error"):
        return "{}: error: {}".format(t["spec"], t["error"])
    head = "{} ({})".format(t["spec"], t.get("type") or "?")
    if t.get("object"):
        if t.get("dump") and t.get("opaque"):
            body = t["dump"].strip()
            if "(unknown data type)" in body:
                return "{}: evaluated, but its contents can't be shown (dump_object doesn't " \
                       "know this type; read what it produces downstream instead)".format(head)
            inner = body[1:-1].strip() if body.startswith("{") and body.endswith("}") else body
            if inner.startswith(WRAP_KEY + ":"):
                inner = inner[len(WRAP_KEY) + 1:].strip()
            return head + ": " + inner
        if t.get("dump"):
            return head + ":\n" + t["dump"]
        return "{}: {}".format(head, t.get("note") or "not evaluated")
    values = t.get("values")
    lines = []
    if values:
        order = [k for k in ("last", "size", "min", "max") if k in values]
        order += [k for k in values if k not in order]
        if latest or ("last" in values and values.get("min") == values["last"] == values.get("max")):
            order = [k for k in order if k not in ("min", "max")]  # nothing changed: just the value
        lines.append("{}: {}".format(head, " | ".join("{} {}".format(k, _fmt(values[k])) for k in order)))
    else:
        lines.append("{}: {}".format(head, t.get("note") or "not evaluated"))
    if t.get("elements"):
        lines.append("  elements: " + t["elements"])
    return "\n".join(lines)

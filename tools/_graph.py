"""Reading Bifrost graphs with the vnn commands, one compound level at a time, and writing
them out as code (see get_graph.py for the format).

Paths are vnn paths inside a graph: "/" is the top level, "/a/b" is node b inside compound a.
"""
import json
import re

from ._util import GRAPH_TYPES, ls_type

IO_TYPE = ""  # vnn type name of a compound's input/output nodes


# =========================================================================== graphs & view

def editor_view():
    """What the Bifrost Graph Editor shows: {"graph", "path", "selection", "editor"}, or None.
    Never set an editor's dgContainer either: that too opens a new editor window (use
    show_in_editor to switch graphs).
    vnnCompoundEditor takes the editor as name=, never as its first argument: given that
    way, a closed editor is created anew as a window of its own."""
    from maya import cmds
    try:
        editors = cmds.vnnCompoundEditor(q=True, listEditors=True) or []
    except RuntimeError:
        return None
    for ed in editors:
        try:
            container = cmds.vnnCompoundEditor(q=True, dgContainer=True, name=ed)
            if not container or not cmds.objExists(container):
                continue
            return {
                "graph": _graph_shape(container),
                "path": norm_path(cmds.vnnCompoundEditor(q=True, currentCompound=True, name=ed) or "/"),
                "selection": cmds.vnnCompoundEditor(q=True, nodeSelection=True, name=ed) or [],
                "editor": ed,
            }
        except (RuntimeError, ValueError):
            continue
    return None


def show_in_editor(graph, path=None):
    """Make the open Graph Editor show a graph (its tab, opened if needed) and optionally
    a compound in it. Only the MEL form of -edit switches graphs in place; the Python
    forms open a second editor window. Returns the view, or None if no editor is open."""
    from maya import mel
    import maya.utils
    view = editor_view()
    if not view:
        return None
    ed = view["editor"]
    if view["graph"] != graph:
        mel.eval('vnnCompoundEditor -name "{}" -edit "{}";'.format(ed, graph))
        maya.utils.processIdleEvents()
    if path and norm_path(path) != editor_view()["path"]:
        mel.eval('vnnCompoundEditor -name "{}" -currentCompound "{}";'.format(ed, norm_path(path)))
        maya.utils.processIdleEvents()
    return editor_view()


def _graph_shape(name):
    from maya import cmds
    for node in cmds.ls(name, long=True) or []:
        if cmds.nodeType(node) in GRAPH_TYPES:
            return node
        for shape in cmds.listRelatives(node, shapes=True, fullPath=True) or []:
            if cmds.nodeType(shape) in GRAPH_TYPES:
                return shape
    raise ValueError("'{}' is not a Bifrost graph. Graphs: {}".format(name, ", ".join(graph_names())))


def compound_name(graph):
    """The graph's top-level compound name, which compile messages use: the shape name for
    graphs made in the Graph Editor, 'BifrostGraph' (1, 2...) for ones made by command."""
    from maya import cmds
    raw = _try(cmds.vnnNode, graph, "/", queryTypeName=True) or ""
    return raw.split(",")[-1] or short(graph)


def create_graph(name):
    """A new Bifrost graph; returns its shape (long name), named <name>Shape under <name>.
    Bifrost names the graph's top-level compound only when the node is created unnamed (a
    name given to createNode leaves it 'BifrostGraph', shared by every such graph, which
    mixes up their compile messages); renaming afterwards renames the compound too."""
    from maya import cmds
    shape = cmds.createNode("bifrostGraphShape", skipSelect=True)
    transform = cmds.listRelatives(shape, parent=True, fullPath=True)[0]
    transform = cmds.rename(transform, name)
    shape = cmds.listRelatives(transform, shapes=True, fullPath=True)[0]
    shape = cmds.rename(shape, transform.split("|")[-1] + "Shape")
    return cmds.ls(shape, long=True)[0]


def graph_names():
    return [n.split("|")[-1] for t in GRAPH_TYPES for n in ls_type(t)]


def resolve_graph(graph=None):
    """Graph shape (long name): the one given, else the one open in the Graph Editor, else the
    only graph in the scene."""
    if graph:
        return _graph_shape(graph)
    view = editor_view()
    if view:
        return view["graph"]
    graphs = [n for t in GRAPH_TYPES for n in ls_type(t)]
    if len(graphs) == 1:
        return graphs[0]
    if not graphs:
        raise ValueError("There are no Bifrost graphs in the scene.")
    raise ValueError("Several graphs and none open in the Graph Editor; pass `graph`. Graphs: "
                     + ", ".join(graph_names()))


def norm_path(path):
    parts = [p for p in (path or "").split("/") if p]
    return "/" + "/".join(parts)


def join_path(base, name):
    return norm_path(base.rstrip("/") + "/" + name)


def resolve_path(graph, path):
    """Absolute paths stay; relative ones are taken from the compound the user is viewing."""
    if path and path.startswith("/"):
        return norm_path(path)
    view = editor_view()
    base = view["path"] if view and view["graph"] == graph else "/"
    return join_path(base, path or "")


def short(graph):
    return graph.split("|")[-1]


# =========================================================================== vnn helpers

def _try(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except RuntimeError:
        return None


def type_name(raw):
    """'BifrostGraph,Core::Math,add' -> 'Core::Math::add'."""
    if not raw:
        return raw or ""
    parts = raw.split(",")
    if len(parts) >= 3:
        ns, name = parts[1], parts[2]
        return "{}::{}".format(ns, name) if ns else name
    return raw


def node_type(graph, node_path):
    from maya import cmds
    return type_name(_try(cmds.vnnNode, graph, node_path, queryTypeName=True))


def compound_definition(graph, node_path):
    """{"definitionName", "ports": [...]} for a compound node, None for an operator."""
    from maya import cmds
    raw = _try(cmds.bifrostGraph, graph, getCompoundDefinition=node_path)
    if not raw or not raw.lstrip().startswith("{"):
        return None
    return json.loads(raw)


LOOP_KINDS = {"AminoVnn_ForEachCompound": "for_each", "AminoVnn_IterateCompound": "iterate",
              "AminoVnn_WhileCompound": "do_while"}
LOOP_NOTES = {
    "for_each": "parallel; outputs are arrays, one element per iteration",
    "iterate": "serial; state ports carry a value to the next iteration",
    "do_while": "serial; repeats while out.looping_condition is true",
}
_FLAG_KEYS = (("iterationLimit", "@limit"), ("iterationCounter", "@counter"),
              ("iterationTarget", "@target"))


def loop_kind(graph, compound_path):
    """'for_each', 'iterate', 'do_while', or None for a plain compound (or not a compound).
    Inferred loops (an array fed to a compound's single-value port) are plain compounds."""
    from maya import cmds
    kind = _try(cmds.vnnCompound, graph, compound_path, specializedTypeName=True) or ""
    return LOOP_KINDS.get(kind)


def port_flags(graph, compound_path, ports):
    """{port: "@limit @state(x_out) @feedback(y)"} for a compound's ports."""
    from maya import cmds
    out = {}
    for port in ports:
        flags = [tag for key, tag in _FLAG_KEYS
                 if _try(cmds.vnnCompound, graph, compound_path, queryPortMetaDataValue=(port, key)) == "true"]
        state = _try(cmds.vnnCompound, graph, compound_path, queryPortMetaDataValue=(port, "statePort"))
        if state:
            flags.append("@state({})".format(state))
        fb = _try(cmds.vnnCompound, graph, compound_path, queryPortMetaDataValue=(port, "feedbackPort"))
        if fb:
            flags.append("@feedback({})".format(fb))
        if flags:
            out[port] = " ".join(flags)
    return out


def is_referenced(graph, node_path):
    from maya import cmds
    return bool(_try(cmds.vnnCompound, graph, node_path, queryIsReferenced=True))


def inside_referenced(graph, path):
    """The referenced compound that `path` is (or is inside), or None."""
    parts = [p for p in path.split("/") if p]
    for i in range(1, len(parts) + 1):
        prefix = "/" + "/".join(parts[:i])
        if is_referenced(graph, prefix):
            return prefix
    return None


def list_ports(graph, node_path, inputs):
    from maya import cmds
    kw = {"inputPort": True} if inputs else {"outputPort": True}
    ports = _try(cmds.vnnNode, graph, node_path, listPorts=True, **kw) or []
    # vnn sometimes prefixes ports with the node name ("add.value")
    node = node_path.rsplit("/", 1)[-1]
    return [p[len(node) + 1:] if p.startswith(node + ".") else p for p in ports]


def sources(graph, node_path, port):
    from maya import cmds
    return _try(cmds.vnnNode, graph, node_path, connectedTo=port, listConnectedNodes=True) or []


def port_children(graph, node_path, port):
    from maya import cmds
    return _try(cmds.vnnNode, graph, node_path, listPortChildren=port) or []


def port_value(graph, node_path, port):
    from maya import cmds
    return _try(cmds.vnnNode, graph, node_path, queryPortDefaultValues=port)


def port_type(graph, node_path, port):
    from maya import cmds
    return _try(cmds.vnnNode, graph, node_path, queryPortDataType=port) or ""


def list_nodes(graph, path):
    from maya import cmds
    nodes = _try(cmds.vnnCompound, graph, path, listNodes=True)
    if nodes is None:
        raise ValueError("'{}' is not a compound in {} (operators have no graph inside)."
                         .format(path, short(graph)))
    return nodes


# =========================================================================== values

_NUM = re.compile(r"^[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?[fFdDlLuU]*$")


def _tokens(value):
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return [str(v) for v in value]
    return str(value).split()


def _norm_token(tok):
    if _NUM.match(tok):
        num = float(tok.rstrip("fFdDlLuU"))
        return float("%.6g" % num)
    return tok.lower()


def same_value(a, b):
    ta, tb = _tokens(a), _tokens(b)
    return len(ta) == len(tb) and all(_norm_token(x) == _norm_token(y) for x, y in zip(ta, tb))


def is_empty(value):
    return value is None or value == "" or value == []


def _fmt_token(tok):
    if _NUM.match(tok):
        num = float(tok.rstrip("fFdDlLuU"))
        return str(int(num)) if num == int(num) and abs(num) < 1e15 else "%.6g" % num
    return tok


MAX_STRING = 60   # characters of a string value shown
MAX_TOKENS = 12   # numbers of a long array value shown


def type_shape(type_name):
    """(array depth, scalar, components) of a type: 'array<Math::float3>' -> (1, 'float', 3),
    'Math::float4x4' -> (0, 'float', 16), 'string' -> (0, 'string', 1). scalar is None for
    types that aren't numbers, bools or strings."""
    t, depth = (type_name or "").strip(), 0
    while t.startswith("array<") and t.endswith(">"):
        t, depth = t[6:-1].strip(), depth + 1
    m = re.match(r"^(?:Math::)?(bool|char|uchar|short|ushort|int|uint|long|ulong|float|double|string)"
                 r"(?:([2-4])(?:x([2-4]))?)?$", t)
    if not m:
        return depth, None, 1
    n, k = int(m.group(2) or 1), int(m.group(3) or 1)
    return depth, m.group(1), n * k


def fmt_value(value, ptype=""):
    """A port value as code, with structured values (FCurves...) and long values shortened."""
    if isinstance(value, str) and value.lstrip().startswith("{"):
        return _summary(value, ptype)
    if ptype == "string":
        text = value if isinstance(value, str) else " ".join(_tokens(value))
        if len(text) > MAX_STRING:  # keep both ends: a path's file name is at the end
            head, tail = text[:MAX_STRING // 2], text[-(MAX_STRING // 2):]
            return json.dumps(head + "..." + tail) + " ({} chars)".format(len(text))
        return json.dumps(text)
    toks = _tokens(value)
    depth, scalar, comps = type_shape(ptype)
    if depth == 1 and scalar and comps > 1 and toks and len(toks) % comps == 0 \
            and not any(t.startswith("{") for t in toks):
        # A flat list of components: show it per element.
        elems = [toks[i:i + comps] for i in range(0, len(toks), comps)]
        shown = max(1, MAX_TOKENS // comps)
        text = ", ".join("(" + ", ".join(_fmt_token(t) for t in e) + ")" for e in elems[:shown])
        more = ", ...{} elements".format(len(elems)) if len(elems) > shown else ""
        return "[" + text + more + "]"
    if len(toks) == 1:
        return _fmt_token(toks[0])
    if len(toks) > MAX_TOKENS:
        return "(" + ", ".join(_fmt_token(t) for t in toks[:MAX_TOKENS]) + \
               ", ...{} values)".format(len(toks))
    return "(" + ", ".join(_fmt_token(t) for t in toks) + ")"


def _summary(text, ptype):
    kind = (ptype or "value").split("::")[-1]
    try:
        data = json.loads(text)
    except ValueError:
        return "<{}>".format(kind)
    if isinstance(data, dict) and isinstance(data.get("points"), list):
        n = len(data["points"])
        return "<{}, {} key{}>".format(kind if ptype else "FCurve", n, "" if n == 1 else "s")
    return "<{}>".format(kind)


# =========================================================================== reading a level

class Node(object):
    def __init__(self, name, path):
        self.name = name
        self.path = path
        self.type = ""
        self.args = []          # (port, expression, kind); see _read_ports
        self.deps = set()       # names of nodes feeding this one
        self.compound = None    # None | "local" | "referenced"
        self.note = ""


class Level(object):
    def __init__(self, graph, path):
        self.graph = graph
        self.path = path
        self.nodes = []         # Node, excluding input/output nodes
        self.inputs = []        # (port, type)
        self.outputs = []       # (port, type, expression or None)
        self.local_children = []
        self.maya = {}          # top level: port -> what it's wired to in Maya
        self.loop = None        # for_each / iterate / do_while
        self.flags = {}         # loop port -> "@target @state(x)"
        self.groups = {}        # port -> "Group/Nested" (Graph Editor port groups)
        self.notes = []         # sticky notes: (name, text, nearest node or None)


def read_level(graph, path, read_only=False):
    """Everything about one compound level, in vnn terms. read_only: the level is inside a
    referenced compound, so the compounds in it are library internals, not user-made."""
    from . import _instance
    level = Level(graph, path)
    names = list_nodes(graph, path)
    io_in, io_out, nodes = set(), set(), []
    for name in names:
        node_path = join_path(path, name)
        if node_type(graph, node_path) != IO_TYPE:
            nodes.append(_node_info(graph, node_path, name, read_only))
            continue
        ins, outs = list_ports(graph, node_path, True), list_ports(graph, node_path, False)
        if outs and not ins:  # input node: its outputs are the compound's inputs
            io_in.add(name)
            level.inputs += [(p, port_type(graph, node_path, p)) for p in outs]
        else:                 # output node: its inputs are the compound's outputs
            io_out.add(name)
            for p in ins:
                src = sources(graph, node_path, p)
                level.outputs.append((p, port_type(graph, node_path, p), src[0] if src else None))

    # What a fresh node of each library type looks like, to tell set values and types apart
    # from defaults (one throwaway graph for the whole level, cached per type).
    fresh = _instance.signatures([n.type for n, _ in nodes if n.compound != "local"])
    from . import _terminals
    for node, definition in nodes:
        _read_ports(graph, node, definition, fresh.get(node.type) if node.compound != "local" else None)
        terminal_note = _terminals.note(graph, node.path)
        if terminal_note:
            node.note = "; ".join(x for x in (node.note, terminal_note) if x)
        level.nodes.append(node)

    # Sources that are the compound's own inputs come back named after an input node or
    # after the compound itself: write them as in.<port>.
    # At the top level that name is the graph's own compound name (e.g. "BifrostGraph"): any
    # source naming a node that isn't on this level is the compound itself.
    io_in_names = set(io_in) | {"input"}
    if path != "/":
        io_in_names.add(path.rsplit("/", 1)[-1])
    exprs = [e for n, _d in nodes for _p, e, k in n.args if k == "link"]
    exprs += [e for _p, _t, e in level.outputs if e]
    io_in_names |= {e.split(".", 1)[0] for e in exprs} - set(names)
    for node in level.nodes:
        node.args = [(p, _rewrite_io(e, io_in_names) if k == "link" else e, k) for p, e, k in node.args]
        node.deps = {d for d in node.deps if d not in io_in_names}
    level.outputs = [(p, t, _rewrite_io(e, io_in_names) if e else e) for p, t, e in level.outputs]
    level.local_children = [n for n in level.nodes if n.compound == "local"]
    from . import _ui
    level.notes = _ui.notes(graph, path)
    if path == "/":
        level.maya = maya_links(graph, [p for p, _t in level.inputs], [p for p, _t, _e in level.outputs])
    else:
        level.groups = _ui.port_groups(graph, path)
        level.loop = loop_kind(graph, path)
        if not level.loop:  # any compound can hold feedback ports
            level.flags = {p: f for p, f in port_flags(graph, path, [p for p, _t in level.inputs]).items()
                           if f.startswith("@feedback")}
        else:
            ports = [p for p, _t in level.inputs] + [p for p, _t, _e in level.outputs]
            level.flags = port_flags(graph, path, ports)
            if level.loop == "for_each":  # its outputs are always iteration targets
                level.flags = {p: f for p, f in level.flags.items()
                               if not (f == "@target" and p in [o for o, _t, _e in level.outputs])}
    return level


def maya_links(graph, inputs, outputs):
    """What top-level ports are wired to in Maya: {port: "<- pCube1" / "-> meshOut"}."""
    from maya import cmds
    links = {}
    for port in inputs:
        src = _try(cmds.listConnections, "{}.{}".format(graph, port), source=True,
                   destination=False, plugs=True) or []
        if src:
            links[port] = "<- maya " + ", ".join(src)
    for port in outputs:
        dst = _try(cmds.listConnections, "{}.{}".format(graph, port), source=False,
                   destination=True) or []
        names = []
        for d in dst:
            if cmds.nodeType(d) == "bifrostGeoToMaya":  # made by create_maya_geometry
                for shape in cmds.listConnections(d, source=False, destination=True, shapes=True) or []:
                    if cmds.nodeType(shape) == "nodeGraphEditorInfo":  # Node Editor bookkeeping
                        continue
                    parent = cmds.listRelatives(shape, parent=True) or [shape]
                    names.append(parent[0] if cmds.objectType(shape, isAType="shape") else shape)
            elif cmds.nodeType(d) != "nodeGraphEditorInfo":  # Node Editor bookkeeping
                names.append(d)
        if names:
            links[port] = "-> maya " + ", ".join(dict.fromkeys(names))
    return links


def _rewrite_io(expr, io_in_names):
    node, _, rest = expr.partition(".")
    if node in io_in_names:
        return "in." + rest
    return expr


def _node_info(graph, node_path, name, read_only):
    """(Node with type and compound kind, compound definition or None)."""
    node = Node(name, node_path)
    node.type = node_type(graph, node_path)
    definition = compound_definition(graph, node_path)
    if definition is not None:
        if is_referenced(graph, node_path):
            node.compound = "referenced"
        elif read_only:
            node.compound = "internal"
            node.note = _compound_note(graph, node_path, definition, "compound")
        else:
            node.compound = "local"
            # vnn names it <graph>::<name>, which reads like a library type
            node.type = loop_kind(graph, node_path) or "compound"
            node.note = _compound_note(graph, node_path, definition, None)
    return node, definition


LOOP_DEFAULTS = {"@limit": "10", "@counter": "0"}  # what a new loop's ports hold


def _read_ports(graph, node, definition, fresh):
    """Connections, and the values and types that differ from a fresh node (fresh: from
    _instance) or, for local compounds, from the compound's own port declarations.
    node.args gets (port, expression, kind): kind "link" (a source node.port), "value", or
    "typed" for a port whose type was set or picked (an overload, an auto port), with
    expression "<type>" or "<type> = <value>"."""
    node_path = node.path
    declared = {}  # port -> (type, default)
    if fresh:
        declared = {p: (t, v) for p, t, v in fresh["inputs"]}
    elif definition is not None:
        declared = {p["portName"]: (p.get("portType", ""), p.get("portDefault"))
                    for p in definition.get("ports", []) if p.get("portDirection") == "input"}
        if node.type in LOOP_KINDS.values():  # every loop starts with these, declared or not
            flags = port_flags(graph, node_path, list(declared))
            for port, flag in flags.items():
                if flag in LOOP_DEFAULTS and not declared[port][1]:
                    declared[port] = (declared[port][0], LOOP_DEFAULTS[flag])

    looped = []
    for port in list_ports(graph, node_path, True):
        src = sources(graph, node_path, port)
        if src:
            node.args.append((port, src[0], "link"))
            node.deps.add(src[0].split(".", 1)[0])
            if definition is not None and _iterates(graph, node_path, port, src[0]):
                looped.append(port)
            continue
        # Fan-in entries (terminal.diagnostic.x) and vector components can be connected
        # individually even when the port itself isn't.
        child_args = []
        for child in port_children(graph, node_path, port):
            csrc = sources(graph, node_path, port + "." + child)
            if csrc:
                child_args.append((port + "." + child, csrc[0], "link"))
                node.deps.add(csrc[0].split(".", 1)[0])
        if child_args:
            node.args += child_args
            continue

        ptype = port_type(graph, node_path, port)
        decl_type, default = declared.get(port, (None, None))
        type_set = bool(ptype) and ptype != "auto" and decl_type is not None and ptype != decl_type
        if not fresh and decl_type in ("", "auto"):
            type_set = False  # a local compound's auto port: typed by what's inside it
        value = port_value(graph, node_path, port)
        value_set = not is_empty(value) and not (default is not None and same_value(value, default))
        if type_set:
            # A new type comes with that type's zero value: only show values set on top of it.
            shown = value_set and not _is_zero(value)
            node.args.append((port, ptype + (" = " + fmt_value(value, ptype) if shown else ""), "typed"))
        elif value_set:
            node.args.append((port, fmt_value(value, ptype), "value"))
    if looped:
        node.note = "; ".join(x for x in (node.note, "inferred loop over " + ", ".join(looped)) if x)


def _iterates(graph, node_path, port, src):
    """A compound fed an array on a single-value port loops over it (an inferred loop): the
    port keeps its own type while the source is an array of it. Operators don't do this;
    their ports take the array type instead."""
    ptype = port_type(graph, node_path, port)
    if not ptype or ptype == "auto":
        return False
    src_node, _, src_port = src.partition(".")
    parent = node_path.rsplit("/", 1)[0] or "/"
    stype = _try(port_type, graph, join_path(parent, src_node), src_port)
    return bool(stype) and type_shape(stype)[0] > type_shape(ptype)[0]


def _is_zero(value):
    toks = _tokens(value)
    return bool(toks) and all(_NUM.match(t) and float(t.rstrip("fFdDlLuU")) == 0 for t in toks)


def imported_from(graph, node_path):
    """The library type a made-editable compound was copied from, or ""."""
    from maya import cmds
    origin = _try(cmds.vnnCompound, graph, node_path, queryMetaData="_ImportedNodeName_")
    return type_name(origin[0] if isinstance(origin, list) and origin else origin or "")


def _compound_note(graph, node_path, definition, kind):
    inner = [n for n in list_nodes(graph, node_path)
             if node_type(graph, join_path(node_path, n)) != IO_TYPE]
    if kind is None:
        origin = imported_from(graph, node_path)
        kind = "local compound" + (" (editable copy of {})".format(origin) if origin else "")
    from . import _ui
    notes = len(_ui.note_names(graph, node_path))
    ins = [p["portName"] for p in definition.get("ports", []) if p.get("portDirection") == "input"]
    outs = [p["portName"] for p in definition.get("ports", []) if p.get("portDirection") == "output"]
    return "{}, {} node{}{}; in: {}; out: {}".format(
        kind, len(inner), "" if len(inner) == 1 else "s",
        ", {} note{}".format(notes, "" if notes == 1 else "s") if notes else "",
        ", ".join(ins) or "-", ", ".join(outs) or "-")


# =========================================================================== code output

def _ordered(nodes):
    """Data-flow order (sources first), keeping the original order where it doesn't matter."""
    by_name = {n.name: n for n in nodes}
    remaining = list(nodes)
    placed, out = set(), []
    while remaining:
        progress = False
        for n in list(remaining):
            if all(d in placed or d not in by_name for d in n.deps):
                out.append(n)
                placed.add(n.name)
                remaining.remove(n)
                progress = True
        if not progress:  # feedback loop: emit the rest as they are
            out += remaining
            break
    return out


def format_level(level, header=None, selection=()):
    lines = list(header or [])
    if level.loop:
        lines.append("# loop: {} ({})".format(level.loop, LOOP_NOTES[level.loop]))

    def sig(p, t):
        link = level.maya.get(p)
        flags = level.flags.get(p)
        group = level.groups.get(p)
        return (_port_sig(p, t) + (" " + flags if flags else "")
                + (" @group({})".format(json.dumps(group)) if group else "")
                + (" " + link if link else ""))
    for label, ports in (("in: ", [(p, t) for p, t in level.inputs]),
                         ("out:", [(p, t) for p, t, _ in level.outputs])):
        if not ports:
            continue
        if any(p in level.maya for p, _t in ports):  # Maya links make long lines: one per port
            lines += ["# {} {}".format(label if i == 0 else "    ", sig(p, t))
                      for i, (p, t) in enumerate(ports)]
        else:
            lines.append("# {} {}".format(label, ", ".join(sig(p, t) for p, t in ports)))
    for name, text, near in level.notes:  # sticky notes: comments on this level
        lines.append("note {} = {}".format(name, json.dumps(text, ensure_ascii=False))
                     + ("    # near {}".format(near) if near else ""))
    if not level.nodes and not level.outputs:
        lines.append("# (empty)")
    for n in _ordered(level.nodes):
        args = ", ".join(_fmt_arg(*a) for a in n.args)
        line = "{} = {}({})".format(n.name, n.type or "?", args)
        notes = [x for x in (n.note, "selected" if n.name in selection else "") if x]
        if notes:
            line += "    # " + "; ".join(notes)
        lines.append(line)
    for p, _t, e in level.outputs:
        if e:
            lines.append("out.{} = {}".format(p, e))
    return lines


def _fmt_arg(port, expr, kind):
    if kind == "typed":
        return "{}: {}".format(port, expr)  # value: Math::float3 = (0, 0, 1)
    return "{}={}".format(port, expr)


def _port_sig(port, ptype):
    return "{}: {}".format(port, ptype) if ptype else port

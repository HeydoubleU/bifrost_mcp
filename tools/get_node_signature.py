import re
from typing import Annotated, Optional

from . import tool
from . import _graph as G
from . import _instance
from . import _library


@tool(read_only=True)
def get_node_signature(
        nodes: Annotated[list[str], "Node paths in the graph, e.g. ['scatter_points', '/a/b'] "
                                    "(relative paths start from the compound the user is "
                                    "viewing), or node types, e.g. ['Core::Math::add']."],
        graph: Annotated[Optional[str], "Graph node. Default: the graph open in the Graph "
                                        "Editor."] = None):
    """Every input and output port of a node: name, type and default value, plus the types
    an overloaded node accepts.

    Give nodes in the graph, or type names to look a node up before adding it. Use it
    before connecting or setting ports; get_graph only lists the ports in use."""
    g = None
    blocks = []
    for name in nodes:
        try:
            if "::" in name:  # node names never contain "::", type names always do
                blocks.append("\n".join(_type_signature(name)))
                continue
            g = g or G.resolve_graph(graph)
            blocks.append("\n".join(_node_signature(g, G.resolve_path(g, name))))
        except ValueError as exc:
            blocks.append("{}: {}".format(name, exc))
    return "\n\n".join(blocks)


def _type_signature(type_name):
    sig = _instance.signature(type_name)
    if sig is None:
        raise ValueError("not a node type Bifrost can create")
    lines = ["{} (library node)".format(type_name)]
    for port, ptype, default in sig["inputs"]:
        line = "  in  " + G._port_sig(port, ptype)
        if not G.is_empty(default):
            line += " = " + G.fmt_value(default, ptype)
        lines.append(line)
    for port, ptype in sig["outputs"]:
        lines.append("  out " + G._port_sig(port, ptype))
    lines += _overload_lines(type_name, [p for p, _t, _d in sig["inputs"]])
    if not sig["inputs"]:
        lines.append("  (inputs are added as connections are made)")
    return lines


def _overload_lines(type_name, ports):
    accepted = _library.accepted_types(type_name)
    if not accepted:
        return []
    n = len(_library.overloads(type_name))
    lines = ["  overloads ({}), types accepted:".format(n)]
    for port, types in accepted.items():
        lines.append("    {}: {}".format(port, compact_types(types)))
    if any(p not in ports for p in accepted):
        lines.append("    (library port names; the graph may name these ports differently)")
    return lines


_MATH = re.compile(r"^(?:Math::)?([a-z]+?)(\d(?:x\d)?)?$")
_VECTORS = ("2", "3", "4")
_MATRICES = tuple("{}x{}".format(r, c) for r in "234" for c in "234")


def compact_types(types):
    """'float, Math::float2, Math::float3, ...' -> 'float, Math::float2-4, ...'; numeric
    families sharing the same shapes are grouped:
    'double, float, int (each also as Math::<type>2-4 and 2x2-4x4)'."""
    shapes, order, others = {}, [], []
    for t in types:
        m = _MATH.match(t)
        if not m:
            others.append(t)
            continue
        base, shape = m.group(1), m.group(2) or ""
        if base not in shapes:
            shapes[base] = set()
            order.append(base)
        shapes[base].add(shape)

    def suffixes(shape_set):
        out = []
        if set(_VECTORS) <= shape_set:
            out.append("2-4")
        else:
            out += [s for s in _VECTORS if s in shape_set]
        if set(_MATRICES) <= shape_set:
            out.append("2x2-4x4")
        else:
            out += [s for s in _MATRICES if s in shape_set]
        return out

    groups = {}  # identical shape sets share one description
    for base in order:
        groups.setdefault(frozenset(shapes[base]), []).append(base)
    parts = []
    for shape_set, bases in groups.items():
        extra = suffixes(set(shape_set))
        scalar = "" in shape_set
        if len(bases) > 2 and extra:
            parts.append("{}{} (each also as Math::<type>{})".format(
                ", ".join(bases), "" if scalar else " [no scalar]", " and ".join(extra)))
            continue
        for base in bases:
            if scalar:
                parts.append(base)
            parts += ["Math::" + base + s for s in extra]
    return ", ".join(parts + others)


def _node_signature(g, path):
    parent, _, name = path.rpartition("/")
    if name not in G.list_nodes(g, parent or "/"):
        raise ValueError("no such node")
    type_name = G.node_type(g, path)
    definition = G.compound_definition(g, path)
    if definition is not None:
        local = False
        if G.is_referenced(g, path):
            title = "{} (referenced compound)".format(type_name or "?")
        elif G.inside_referenced(g, path):
            title = "{} (compound inside a referenced compound, read-only)".format(type_name or "?")
        else:
            local = True
            origin = G.imported_from(g, path)
            title = "local compound" + (" (editable copy of {})".format(origin) if origin else "")
        lines = ["{}: {}".format(path, title)]
        for p in definition.get("ports", []):
            direction = "in " if p.get("portDirection") == "input" else "out"
            declared = p.get("portType", "")
            actual = G.port_type(g, path, p["portName"]) or declared
            ptype = declared if actual == declared else "{} (declared {})".format(actual, declared)
            sig = "  {} {}".format(direction, G._port_sig(p["portName"], ptype))
            default = p.get("portDefault")
            if direction == "in " and actual == declared and not G.is_empty(default):
                sig += " = " + G.fmt_value(default, actual)
            lines.append(sig)
        if not local:
            lines += _overload_lines(type_name, [p["portName"] for p in definition.get("ports", [])])
        return lines

    lines = ["{}: {} (operator)".format(path, type_name or "?")]
    ins = G.list_ports(g, path, True)
    for port in ins:
        lines.append("  in  " + G._port_sig(port, G.port_type(g, path, port)))
        children = G.port_children(g, path, port)
        if children and G.port_type(g, path, port).startswith("array"):
            lines.append("      entries: " + ", ".join(children))
    for port in G.list_ports(g, path, False):
        lines.append("  out " + G._port_sig(port, G.port_type(g, path, port)))
    lines += _overload_lines(type_name, ins)
    return lines

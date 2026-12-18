from typing import Annotated, Literal, Optional

from . import tool
from . import _edit as E
from . import _graph as G

GEOMETRY = {"mesh": "mesh", "nurbsCurve": "curve"}
MATRIX_TYPE = "Math::float4x4"


@tool
def add_maya_input(
        objects: Annotated[list[str], "Maya objects to bring in: meshes, curves, or any "
                                      "transform (locators, joints, groups...)."],
        mode: Annotated[Literal["auto", "geometry", "matrix"],
                        "auto: meshes and curves come in as geometry, other objects as "
                        "world matrices. matrix: world matrices of all of them."] = "auto",
        name: Annotated[Optional[str], "Port name. Default: mesh / meshes / curves / "
                                       "<object>_matrix / matrices."] = None,
        graph: Annotated[Optional[str], "Graph node. Default: the graph open in the Graph "
                                        "Editor."] = None):
    """Bring Maya objects into a graph, at the top level, on a new input node.

    - Meshes come in as Bifrost geometry: one mesh is an Object, several an array<Object>.
    - Curves come in as one Object (strands), however many there are.
    - Transforms (and anything with mode='matrix') come in as their world matrix
      (Math::float4x4), several as an array. Use these for positions, orientations, etc.
    The inputs stay live: changes in Maya flow into the graph. Mixed kinds get one port
    each. get_graph lists them as top-level inputs (`in.<port>`), with their Maya source."""
    from maya import cmds
    g = G.resolve_graph(graph)
    groups = {"mesh": [], "curve": [], "matrix": []}  # kind -> [(transform, shape or None)]
    for obj in objects:
        found = cmds.ls(obj, long=True)
        if not found:
            raise ValueError("no Maya object '{}'".format(obj))
        if len(found) > 1:
            raise ValueError("'{}' is ambiguous: {}".format(obj, ", ".join(found)))
        node = found[0]
        if cmds.objectType(node, isAType="shape"):
            transform, shapes = cmds.listRelatives(node, parent=True, fullPath=True)[0], [node]
        else:
            transform = node
            shapes = [s for s in cmds.listRelatives(node, shapes=True, fullPath=True) or []
                      if not cmds.getAttr(s + ".intermediateObject")]
        kind = None
        if mode != "matrix":
            for s in shapes:
                kind = GEOMETRY.get(cmds.nodeType(s))
                if kind:
                    groups[kind].append((transform, s))
                    break
        if kind is None:
            if mode == "geometry":
                raise ValueError("'{}' is not a mesh or curve".format(obj))
            groups["matrix"].append((transform, None))

    items = [(k, v) for k, v in groups.items() if v]
    if not items:
        raise ValueError("nothing to bring in")
    if name and len(items) > 1:
        raise ValueError("these objects need {} ports ({}); give no name, or call once per kind"
                         .format(len(items), ", ".join(k for k, _ in items)))
    # Ports and nodes share one namespace in a compound.
    taken = set(cmds.listAttr(g) or []) | _top_level_ports(g) | set(G.list_nodes(g, "/"))
    single = len(objects) == 1
    node_name = _short(items[0][1][0][1] or items[0][1][0][0]) if single else "Input_by_Path"

    lines = []
    with E.bracket(g):
        io = _add_input_node(g, node_name)
        lines.append("Input node '{}' at the top level:".format(io))
        for kind, members in items:
            port = E.unique(name or _default_name(kind, members), taken)
            taken.add(port)
            lines.append("  " + _add_port(g, io, port, kind, members))
    return "\n".join(lines + E.compile_report(g))


def _short(path):
    return path.split("|")[-1]


def _default_name(kind, members):
    if kind == "mesh":
        return "mesh" if len(members) == 1 else "meshes"
    if kind == "curve":
        return "curves"
    return _short(members[0][0]) + "_matrix" if len(members) == 1 else "matrices"


def _top_level_ports(g):
    ports = set()
    for n in G.list_nodes(g, "/"):
        if G.node_type(g, "/" + n) == G.IO_TYPE:
            ports |= set(G.list_ports(g, "/" + n, True)) | set(G.list_ports(g, "/" + n, False))
    return ports


def _add_input_node(g, wanted):
    from maya import cmds
    before = set(G.list_nodes(g, "/"))
    cmds.vnnCompound(g, "/", addIONode=True)  # True: an input node
    new = [n for n in G.list_nodes(g, "/") if n not in before]
    if not new:
        raise ValueError("could not add an input node")
    target = E.unique(wanted, before | _top_level_ports(g))
    cmds.vnnCompound(g, "/", renameNode=(new[0], target))
    return target if target in G.list_nodes(g, "/") else new[0]


def _add_port(g, io, port, kind, members):
    from maya import cmds
    if kind in ("mesh", "curve"):
        ptype = "array<Object>" if kind == "mesh" and len(members) > 1 else "Object"
        paths = " ".join(shape.replace("|", "/") for _t, shape in members)
        cmds.vnnNode(g, "/" + io, createOutputPort=(port, ptype),
                     portOptions='pathinfo={{path="{}";setOperation=+;active=true}}'.format(paths))
        what = ", ".join(_short(s) for _t, s in members)
        return "{}: {} <- {} ({})".format(port, ptype, what, "strands" if kind == "curve" else "mesh")
    ptype = MATRIX_TYPE if len(members) == 1 else "array<{}>".format(MATRIX_TYPE)
    cmds.vnnNode(g, "/" + io, createOutputPort=(port, ptype))
    if len(members) == 1:
        cmds.connectAttr(members[0][0] + ".worldMatrix[0]", "{}.{}".format(g, port))
    else:
        for i, (transform, _s) in enumerate(members):
            cmds.connectAttr(transform + ".worldMatrix[0]", "{}.{}[{}]".format(g, port, i))
    return "{}: {} <- world matrix of {}".format(port, ptype, ", ".join(_short(t) for t, _s in members))

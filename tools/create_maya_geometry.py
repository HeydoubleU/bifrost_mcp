from typing import Annotated, Optional

from . import tool
from . import _graph as G


@tool
def create_maya_geometry(
        output: Annotated[str, "A top-level graph output carrying a mesh or strands (Object), "
                               "or an array of them."],
        live: Annotated[bool, "True: the Maya geometry stays connected and updates with the "
                              "graph. False: a static copy of the current result."] = True,
        name: Annotated[Optional[str], "Name for the new Maya object(s). Default: from the "
                                       "output's name."] = None,
        graph: Annotated[Optional[str], "Graph node. Default: the graph open in the Graph "
                                        "Editor."] = None):
    """Turn a graph output into real Maya geometry (meshes or curves) that can be edited,
    rendered or used outside the graph. Bifrost geometry itself only exists inside the graph.

    Only meshes and strands convert; an array gives one Maya object per element. Add the
    output first with set_graph_output(channel='output'). Live geometry re-converts on
    every graph change, which can make updates slow for heavy meshes: use live=False when
    the user wants a result to keep or edit by hand."""
    from maya import cmds
    g = G.resolve_graph(graph)
    outputs = {}
    for n in G.list_nodes(g, "/"):
        if G.node_type(g, "/" + n) == G.IO_TYPE:
            for p in G.list_ports(g, "/" + n, True):
                outputs[p] = G.port_type(g, "/" + n, p)
    if output not in outputs:
        raise ValueError("no top-level graph output '{}'. Outputs: {}".format(
            output, ", ".join(outputs) or "none (add one with set_graph_output)"))
    if outputs[output] not in ("Object", "array<Object>"):
        raise ValueError("'{}' is {}; only geometry (Object or array<Object> holding meshes "
                         "or strands) becomes Maya geometry.".format(output, outputs[output]))

    before = set(cmds.ls(long=True))
    cmds.bifrostGraph(g, createMayaGeometry=output)
    new = [n for n in cmds.ls(long=True) if n not in before]
    transforms = [n for n in new if cmds.nodeType(n) == "transform"]
    if not transforms:
        return ("Nothing was created: '{}' holds no mesh or strands right now (check "
                "get_compile_errors, and that the output carries geometry).".format(output))
    shapes = [n for n in new if cmds.objectType(n, isAType="shape")]
    if not live:
        cmds.delete(transforms, constructionHistory=True)
    if name:
        renamed = []
        for i, t in enumerate(transforms):
            renamed.append(cmds.rename(t, name if len(transforms) == 1 else "{}{}".format(name, i + 1)))
        transforms = cmds.ls(renamed, long=True)
    kinds = sorted({cmds.nodeType(s) for s in cmds.listRelatives(transforms, shapes=True,
                                                                  fullPath=True) or []})
    return "Created {} Maya object{} ({}) from '{}', {}: {}".format(
        len(transforms), "" if len(transforms) == 1 else "s", ", ".join(kinds), output,
        "live (updates with the graph)" if live else "static (not connected to the graph)",
        ", ".join(t.split("|")[-1] for t in transforms)) if shapes else "Created: " + ", ".join(transforms)

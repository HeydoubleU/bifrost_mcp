from . import tool
from ._util import GRAPH_TYPES, ls_type


@tool(read_only=True)
def list_graphs():
    """List the Bifrost graphs in the scene (bifrostGraphShape and bifrostBoard nodes)."""
    from maya import cmds
    graphs = []
    for node_type in GRAPH_TYPES:
        for node in ls_type(node_type):
            parent = cmds.listRelatives(node, parent=True, fullPath=True)
            graphs.append({
                "node": node.split("|")[-1],
                "path": node,
                "type": node_type,
                "transform": parent[0] if parent else None,
            })
    return graphs

from typing import Annotated, Optional

from . import tool
from . import _graph as G
from . import _library

MAX_CHARS = 20000


@tool(read_only=True)
def get_node_docs(
        node: Annotated[Optional[str], "Node path in the graph, e.g. 'scatter_points'. Relative "
                                       "paths start from the compound the user is viewing."] = None,
        type: Annotated[Optional[str], "Or a node type, e.g. 'Modeling::Points::scatter_points'."] = None,
        graph: Annotated[Optional[str], "Graph node, when `node` is given. Default: the graph "
                                        "open in the Graph Editor."] = None):
    """The documentation of a library node (what it does, its ports, how to use it), as
    markdown. Give a node in the graph or a type name. Local compounds built in the scene
    have no library docs, unless they are editable copies of a library compound."""
    if not node and not type:
        raise ValueError("give `node` or `type`")
    type_name = type
    if node:
        g = G.resolve_graph(graph)
        path = G.resolve_path(g, node)
        type_name = G.node_type(g, path)
        if G.compound_definition(g, path) is not None and not G.is_referenced(g, path):
            origin = G.imported_from(g, path)
            if not origin:
                return "{} is a local compound built in this scene; it has no library docs.".format(path)
            type_name = origin
    if not type_name:
        raise ValueError("could not determine the node's type")

    doc = _library.documentation_path(type_name)
    if not doc:
        known = type_name in _library.index()
        return "No documentation found for {}{}.".format(
            type_name, "" if known else " (type not found in the Bifrost libraries)")
    with open(doc, encoding="utf-8", errors="replace") as f:
        text = f.read()
    if len(text) > MAX_CHARS:
        text = text[:MAX_CHARS] + "\n\n[... truncated, {} more characters]".format(len(text) - MAX_CHARS)
    return "# docs for {}\n\n{}".format(type_name, text)

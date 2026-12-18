from typing import Annotated, List, Optional

from . import tool
from . import _graph as G
from . import _layout as LAYOUT
from . import _ui as UI


@tool
def tidy_layout(
        path: Annotated[Optional[str], "Compound to lay out ('/' = top level). Default: the "
                                       "compound the user is viewing."] = None,
        nodes: Annotated[Optional[List[str]], "Only these nodes, laid out as a block where "
                                              "they are; others stay put. Default: all."] = None,
        graph: Annotated[Optional[str], "Graph node. Default: the graph open in the Graph "
                                        "Editor."] = None):
    """Tidy node positions in the Graph Editor: columns by data flow, sources on the left.
    Sticky notes move with the node they're next to. Only positions change; one undo step.
    Nodes added by edit_graph are already placed next to what they connect to: use this
    when the user asks, or after big changes left a level hard to read."""
    from maya import cmds
    g = G.resolve_graph(graph)
    view = G.editor_view()
    viewing = view["path"] if view and view["graph"] == g else None
    path = G.resolve_path(g, path) if path is not None else (viewing or "/")
    if G.inside_referenced(g, path):
        raise ValueError("{} is inside a referenced compound: its layout can't be changed here"
                         .format(path))
    if nodes:
        missing = [n for n in nodes if n not in G.list_nodes(g, path)]
        if missing:
            raise ValueError("no node {} in {}".format(", ".join(missing), path))
    # Sticky notes move with the node they're next to.
    before = LAYOUT.positions(g, path)
    notes = [(name, near, UI.coords(g, path, name)) for name, _text, near in UI.notes(g, path)
             if near and near in before]
    placed = LAYOUT.tidy(g, path, nodes)
    for name, near, c in notes:
        if near in placed and c:
            UI.place_note(g, path, name, near)  # a free spot by its node, in the new layout
    if viewing == path:
        G._try(cmds.vnnCompoundEditor, reload=True, name=view["editor"])  # show the new positions
    columns = sorted({x for x, _y in placed.values()})
    return "Laid out {} node{} in {} in {} column{}.".format(
        len(placed), "" if len(placed) == 1 else "s", path, len(columns),
        "" if len(columns) == 1 else "s")

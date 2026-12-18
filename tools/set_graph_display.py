from typing import Annotated, Literal, Optional

from . import tool
from . import _graph as G
from . import _terminals as T

Slot = Literal["final", "proxy", "diagnostic", "outputs"]


@tool
def set_graph_display(
        viewport: Annotated[Optional[list[Slot]], "Everything the viewport should show, e.g. "
                                                  "['proxy', 'diagnostic', 'outputs']. Omit to "
                                                  "leave it."] = None,
        renderer: Annotated[Optional[list[Slot]], "Everything renders should show, e.g. "
                                                  "['final', 'outputs']. Omit to leave it."] = None,
        graph: Annotated[Optional[str], "Graph node. Default: the graph open in the Graph "
                                        "Editor."] = None):
    """Choose which terminal channels and graph outputs a graph shows in the viewport and
    in renders (attributes on the graph shape). Give neither to read the current settings.

    Bifrost's defaults: viewport proxy, diagnostic, outputs; renderer final, outputs."""
    from maya import cmds
    g = G.resolve_graph(graph)
    for where, slots in (("viewport", viewport), ("renderer", renderer)):
        if slots is None:
            continue
        for slot in T.DISPLAY_SLOTS:
            cmds.setAttr("{}.{}".format(g, T.display_attr(slot, where)), slot in slots)
    shown = T.display_state(g)
    return "{}: viewport {} | render {}".format(
        G.short(g), ", ".join(shown["viewport"]) or "nothing", ", ".join(shown["renderer"]) or "nothing")

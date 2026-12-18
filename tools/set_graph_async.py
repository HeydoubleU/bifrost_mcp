from typing import Annotated, Optional

from . import tool
from . import _evaluate as V
from . import _graph as G


@tool
def set_graph_async(
        enabled: Annotated[bool, "True: evaluate in the background again (Bifrost's "
                                 "default). False: evaluate in step with Maya."] = True,
        graph: Annotated[Optional[str], "Graph node. Default with enabled=True: every graph "
                                        "this bridge turned async off for."] = None):
    """Turn a graph's async (background) evaluation on or off.

    The editing and value-reading tools turn it off for the graphs they work on, because
    background evaluation makes results arrive late and has crashed Maya during edits;
    they say so when they do. Turn it back on when the user is done working with the
    graph through this bridge, or when they ask."""
    from maya import cmds
    if graph:
        graphs = [G.resolve_graph(graph)]
    elif enabled:
        graphs = [g for g in V.async_disabled() if cmds.objExists(g)]
        if not graphs:
            for g in V.async_disabled():
                V.forget_async(g)
            return "No graph has async turned off by this bridge."
    else:
        graphs = [G.resolve_graph(None)]
    lines = []
    for g in graphs:
        cmds.setAttr(g + ".enableAsync", bool(enabled))
        if enabled:
            V.forget_async(g)
        lines.append("{}: async evaluation {}".format(G.short(g), "on" if enabled else "off"))
    return "\n".join(lines)

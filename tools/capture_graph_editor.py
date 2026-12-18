import json
from typing import Annotated, Optional

from . import tool
from . import _graph as G
from . import viewport as VP


@tool(read_only=True)
def capture_graph_editor(
        graph: Annotated[Optional[str], "Show this graph in the editor first (switching its "
                                        "tab). Default: whatever it shows."] = None,
        path: Annotated[Optional[str], "Show this compound first, e.g. '/scatter'."] = None):
    """Picture of the Bifrost Graph Editor as the user sees it right now (their view, zoom
    and selection; nothing is moved), or switched to a graph / compound first. For troubleshooting how a graph looks: overlapping
    nodes, notes, backdrops, something the user points at on screen. To understand a
    graph, read it with get_graph instead: exact, and far cheaper than an image."""
    from maya import cmds
    view = G.editor_view()
    if not view:
        raise ValueError("The Bifrost Graph Editor isn't open.")
    if graph or path:
        g = G.resolve_graph(graph) if graph else view["graph"]
        view = G.show_in_editor(g, G.resolve_path(g, path) if path else None)
    widget = _widget(view["editor"])
    if widget is None or not widget.isVisible() or widget.width() < 10 or widget.height() < 10:
        raise ValueError("The Graph Editor isn't visible (closed, or a hidden tab): ask the "
                         "user to show it.")
    img = widget.grab().toImage()
    w, h = VP._fit_size(img.width(), img.height())
    if (w, h) != (img.width(), img.height()):
        img = VP._scaled(img, w, h)
    info = {"graph": G.short(view["graph"]), "compound": view["path"],
            "selected": view["selection"], "size": [img.width(), img.height()]}
    return {"_content": [{"type": "text", "text": json.dumps(info)},
                         {"type": "image", "data": VP._encode(img), "mimeType": "image/jpeg"}]}


def _widget(name):
    from maya import OpenMayaUI
    try:
        from PySide6.QtWidgets import QWidget
        from shiboken6 import wrapInstance
    except ImportError:
        from PySide2.QtWidgets import QWidget
        from shiboken2 import wrapInstance
    ptr = OpenMayaUI.MQtUtil.findControl(name)
    return wrapInstance(int(ptr), QWidget) if ptr else None

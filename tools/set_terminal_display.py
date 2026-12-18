from typing import Annotated, Optional

from . import tool
from . import _edit as E
from . import _graph as G
from . import _terminals as T


@tool
def set_terminal_display(
        node: Annotated[str, "Node that contains terminals (marked '# terminals: ...' in "
                             "get_graph), or a terminal node. Relative paths start from the "
                             "compound the user is viewing."],
        final: Annotated[Optional[bool], "Turn the F toggle on/off. Omit to leave it."] = None,
        proxy: Annotated[Optional[bool], "Turn the P toggle on/off. Omit to leave it."] = None,
        diagnostic: Annotated[Optional[bool], "Turn the D toggle on/off. Omit to leave it."] = None,
        graph: Annotated[Optional[str], "Graph node. Default: the graph open in the Graph "
                                        "Editor."] = None):
    """Toggle a node's terminal display channels: the F/P/D badge in the Graph Editor.

    A channel toggled off hides that channel of every terminal inside the node, however
    deep. A node only has toggles for the channels its terminals show something on. Give
    no channel to read the current toggles."""
    g = G.resolve_graph(graph)
    path = G.resolve_path(g, node)
    is_terminal = G.node_type(g, path) == T.TERMINAL_TYPE
    provided = T.provided(g, path)
    if not is_terminal and T.flags(g, path) is None and not provided:
        raise ValueError("{} contains no terminals, so it has no display toggles.".format(path))
    wanted = {"final": final, "proxy": proxy, "diagnostic": diagnostic}
    changes = {c: v for c, v in wanted.items() if v is not None and c in provided}
    skipped = [c for c, v in wanted.items() if v is not None and c not in provided]
    if changes:
        with E.bracket(g):
            for channel, on in changes.items():
                T.set_flag(g, path, channel, on)
    state = T.flags(g, path) or {c: True for c in T.CHANNELS}
    lines = ["{} toggles: {}".format(path, ", ".join(
        "{} {}".format(T.LETTER[c], "on" if state[c] else "off") for c in provided) or "none")]
    if skipped:
        lines.append("Not changed: {} shows nothing on {}, so it has no {} toggle.".format(
            path, ", ".join(skipped), "/".join(T.LETTER[c] for c in skipped)))
    return "\n".join(lines)

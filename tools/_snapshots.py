"""What the model last saw of each compound level, so changes made since (by the user, in
the Graph Editor) can be shown as a short diff instead of the whole level again.

get_graph and edit_graph remember the levels they return. Other tools that change graphs
forget everything (see dispatch): their changes are the model's own, and a stale snapshot
would report them as the user's. Kept until bifrost_mcp.reload().
"""
import difflib

_seen = {}  # (graph shape, compound path) -> [code lines]


def remember(graph, path, lines):
    _seen[(graph, path)] = list(lines)


def forget(graph=None):
    if graph is None:
        _seen.clear()
        return
    for key in [k for k in _seen if k[0] == graph]:
        del _seen[key]


def known(graph, path):
    return (graph, path) in _seen


def diff(graph, path, lines):
    """['- old line', '+ new line', ...] since the level was last seen; None if it wasn't."""
    old = _seen.get((graph, path))
    if old is None:
        return None
    return [d for d in difflib.ndiff(old, list(lines)) if d[:2] in ("- ", "+ ")]

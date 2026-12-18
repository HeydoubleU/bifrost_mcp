from typing import Annotated, Optional

from . import tool
from . import _graph as G
from . import _terminals as T
from . import _snapshots as S

BIG_LEVEL = 40  # nodes on one level past which get_graph suggests grouping


@tool(read_only=True)
def get_graph(
        graph: Annotated[Optional[str], "Graph node. Default: the graph open in the Bifrost "
                                        "Graph Editor, else the only graph in the scene."] = None,
        path: Annotated[Optional[str], "Compound to read: '/' is the top level, '/a/b' is "
                                       "compound b inside a; a relative path starts from the "
                                       "compound the user is viewing. Default: the compound "
                                       "the user is viewing."] = None,
        depth: Annotated[int, "Levels of local compounds to include: 1 = this level only, "
                              "2 = also the local compounds in it, and so on."] = 1,
        changes: Annotated[bool, "Only what changed since you last read or edited each "
                                 "level, as -/+ lines. Use it when the user says they "
                                 "changed the graph. A level you haven't read comes whole."] = False):
    """Read a Bifrost graph as code, one compound level at a time.

    Each node is one line, in data-flow order: `name = Type(port=source, port=value, ...)`.
    A source is `node.port`; `in.port` / `out.port` are the compound's own ports. Only
    connections and values changed from their defaults are listed (get_node_signature lists
    every port). The header says where the user is in the Graph Editor and which nodes are
    selected; edits the user asks for usually belong in the compound they are viewing.

    Local compounds (nested graphs built in this scene, editable) are marked on their line
    and can be read with `path` or `depth`. Every other node is a library node, a single
    unit: read its docs with get_node_docs rather than its insides. Referenced compounds
    can still be read by path when really needed, but are read-only until made editable
    (edit_graph's make_editable).

    Nodes that contain terminals are marked `# terminals: F, P, D` with the display
    channels they provide (final, proxy, diagnostic) and which the user toggled off. The
    top-level header says which channels the viewport and renderer show.

    Loop compounds read as `name = for_each(...)` / `iterate(...)` / `do_while(...)`;
    inside one, the header says which kind and marks ports @limit (max iterations),
    @counter (current index), @target (iterated array) and @state(out) (carried to the
    next iteration). Any compound also loops when an array is fed to a single-value port:
    its line says `inferred loop over <ports>`, and its outputs become arrays.
    `note name = "text"` lines are the user's sticky notes, comments on that level; a
    compound's line counts the notes inside it, often an explanation of what it does.
    Port groups show as @group("Group/Nested") on compound ports; they are only visual.
    @feedback(out) on a compound input: it reads what `out` was on the previous evaluation
    (its connection gives the first value); graphs with these, or with solvers, simulate:
    step them with run_simulation, don't jump between frames.
    Change graphs with edit_graph, which takes this same syntax. Your reads aren't updated
    when the user edits the graph; when they say they did, read again with changes=True."""
    g = G.resolve_graph(graph)
    view = G.editor_view()
    path = G.resolve_path(g, path) if path is not None else (
        view["path"] if view and view["graph"] == g else "/")

    sections = _read(g, path, max(1, int(depth)), view, top=True, changes=changes)
    return "\n".join(sections)


def _read(g, path, depth, view, top, changes=False):
    kind = _kind(g, path)
    level = G.read_level(g, path, read_only=kind.endswith("read-only"))
    header = ["# graph {} | {} | {}".format(G.short(g), path, kind)]
    if path == "/":
        shown = T.display_state(g)
        header.append("# display: viewport {} | render {}".format(
            ", ".join(shown["viewport"]) or "nothing", ", ".join(shown["renderer"]) or "nothing"))
    if len(level.nodes) > BIG_LEVEL and not kind.endswith("read-only"):
        header.append("# {} nodes on this level: consider grouping related nodes into compounds "
                      "(edit_graph's group); suggest it to the user rather than doing it."
                      .format(len(level.nodes)))
    selection = ()
    if top and view and view["graph"] == g:
        if view["path"] == path:
            header.append("# The user is viewing this compound in the Graph Editor.")
            selection = view["selection"]
            if selection:
                header.append("# Selected: " + ", ".join(selection))
        else:
            header.append("# The user is viewing {} in the Graph Editor.".format(view["path"]))
    body = G.format_level(level)
    delta = S.diff(g, path, body) if changes else None
    S.remember(g, path, body)
    if delta is None:
        lines = G.format_level(level, header, selection)
    else:
        header[0] += " | " + ("changed since you last saw it:" if delta else
                             "unchanged since you last saw it")
        lines = header + delta
    if depth > 1:
        for child in level.local_children:
            lines.append("")
            lines += _read(g, child.path, depth - 1, view, top=False, changes=changes)
    return lines


def _kind(g, path):
    if path == "/":
        return "top level, editable"
    ref = G.inside_referenced(g, path)
    if ref == path:
        return "referenced compound {}, read-only".format(G.node_type(g, path))
    if ref:
        return "inside referenced compound {} ({}), read-only".format(ref, G.node_type(g, ref))
    origin = G.imported_from(g, path)
    return "local compound{}, editable".format(" (editable copy of {})".format(origin) if origin else "")

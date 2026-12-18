from typing import Annotated, Literal, Optional

from . import tool
from . import _edit as E
from . import _graph as G
from . import _terminals as T


@tool
def set_graph_output(
        source: Annotated[str, "What to show or output: 'node.port' in the compound, or "
                               "'in.port' for one of the compound's inputs."],
        channel: Annotated[Literal["final", "proxy", "diagnostic", "output"],
                           "Terminal channel, or 'output' for a top-level graph output."],
        name: Annotated[Optional[str], "Entry / output port name. Default: the source port's "
                                       "name. With remove=True: the entry or port to remove."] = None,
        path: Annotated[Optional[str], "Compound the source is in ('/' = top level). Default: "
                                       "the compound the user is viewing."] = None,
        remove: Annotated[bool, "Remove the entry or output port `name` instead."] = False,
        graph: Annotated[Optional[str], "Graph node. Default: the graph open in the Graph "
                                        "Editor."] = None):
    """Show geometry on a terminal display channel, or add a top-level graph output.

    Which to use:
    - diagnostic: views that explain or debug, e.g. points, vectors, colors, overlays.
      Viewport only by default. Check the library's Diagnostic::Display::*_scope nodes
      first (find_nodes namespace='Diagnostic'). A good pattern when building one is to put
      the view inside the compound it explains: a terminal inside, inputs to configure it,
      toggled with the node's D badge. Diagnostic::Display::transform_scope works this
      way: transforms in, inputs for axis shape and size, a terminal on diagnostic inside,
      and the geometry also on an output for wiring elsewhere. Library scopes start with
      D toggled off: turn it on with set_terminal_display to see them.
    - proxy: a light stand-in for a heavy result (low resolution, bounds). Viewport only.
    - final: the full, heavy result. Rendered; hidden in the viewport by default.
    - output: a port on the graph node itself, shown in viewport and render. Needed for
      anything that isn't an Object (floats, vectors, arrays...) and for values Maya or
      another graph connects to. Top level only, and only types Maya can hold.
    Terminal channels take Objects (geometry) and work in any compound: no need to wire
    the geometry up to the top level. Each compound level uses one terminal node, added
    when missing. The graph shape decides which channels the viewport and renderer show
    (set_graph_display); nodes containing terminals have F/P/D toggles
    (set_terminal_display)."""
    g = G.resolve_graph(graph)
    view = G.editor_view()
    compound = G.resolve_path(g, path) if path is not None else (
        view["path"] if view and view["graph"] == g else "/")
    G.list_nodes(g, compound)  # raises if it isn't a compound
    if G.inside_referenced(g, compound):
        raise ValueError("{} is a referenced compound (read-only).".format(compound))
    if channel == "output" and compound != "/":
        raise ValueError("Graph outputs live at the top level. From {}, use a terminal channel "
                         "for geometry, or expose the value through the compound's outputs."
                         .format(compound))

    if remove:
        if not name:
            raise ValueError("give `name`: the entry or output port to remove")
        with E.bracket(g):
            done = _remove(g, compound, channel, name)
        return "\n".join([done] + E.compile_report(g))

    src_node, src_port = _source(g, compound, source)
    src_path = G.join_path(compound, src_node)
    if src_port not in G.list_ports(g, src_path, False):
        raise ValueError("{} has no output port '{}'. Outputs: {}".format(
            src_node, src_port, ", ".join(G.list_ports(g, src_path, False))))
    src_type = G.port_type(g, src_path, src_port)

    with E.bracket(g):
        if channel == "output":
            lines = _add_output(g, src_node, src_port, src_type, name or src_port)
        else:
            lines = _add_terminal_entry(g, compound, channel, src_node, src_port, src_type,
                                        name or src_port)
    return "\n".join(lines + _visibility_hints(g, compound, channel) + E.compile_report(g))


def _source(g, compound, source):
    node, _, port = source.partition(".")
    if not node or not port:
        raise ValueError("source must be 'node.port' or 'in.port'")
    if node == "in":
        inputs = [n for n in G.list_nodes(g, compound)
                  if G.node_type(g, G.join_path(compound, n)) == G.IO_TYPE
                  and port in G.list_ports(g, G.join_path(compound, n), False)]
        if not inputs:
            raise ValueError("{} has no input '{}'".format(compound, port))
        return inputs[0], port
    if node not in G.list_nodes(g, compound):
        raise ValueError("no node '{}' in {}".format(node, compound))
    return node, port


def _add_terminal_entry(g, compound, channel, src_node, src_port, src_type, entry):
    from maya import cmds
    if src_type not in ("Object", "auto", ""):
        raise ValueError("Terminal channels take an Object (geometry); {}.{} is {}. Use "
                         "channel='output' at the top level for other types.".format(
                             src_node, src_port, src_type))
    lines = []
    terminal = T.find_terminal(g, compound)
    if terminal is None:
        terminal = E.add_node(g, compound, T.TERMINAL_TYPE)
        lines.append("Added terminal node '{}' in {}.".format(terminal, compound))
    term_path = G.join_path(compound, terminal)
    existing = T.entries(g, term_path, channel)
    for e, src in existing:
        if src == "{}.{}".format(src_node, src_port):
            return ["{}.{}.{} already shows {}.{}.".format(terminal, channel, e, src_node, src_port)]
    entry = E.unique(entry, {e for e, _ in existing})
    cmds.vnnNode(g, term_path, createInputPort=("{}.{}".format(channel, entry), "Object"))
    cmds.vnnConnect(g, E.port_ref(compound, src_node, src_port),
                    E.port_ref(compound, terminal, "{}.{}".format(channel, entry)))
    lines.append("{}.{}.{} = {}.{} (in {})".format(terminal, channel, entry, src_node, src_port, compound))
    return lines


def _output_node(g):
    ios = [n for n in G.list_nodes(g, "/") if G.node_type(g, "/" + n) == G.IO_TYPE]
    named = [n for n in ios if n.startswith("output")]
    if named:
        return named[0]
    with_inputs = [n for n in ios if G.list_ports(g, "/" + n, True)]
    if with_inputs:
        return with_inputs[0]
    raise ValueError("the graph has no output node")


def _add_output(g, src_node, src_port, src_type, port):
    from maya import cmds
    if src_type in ("auto", ""):
        raise ValueError("{}.{} has no concrete type yet (auto); connect or set its inputs "
                         "first so the output port gets a type.".format(src_node, src_port))
    out = _output_node(g)
    out_path = "/" + out
    for p in G.list_ports(g, out_path, True):
        if (G.sources(g, out_path, p) or [None])[0] == "{}.{}".format(src_node, src_port):
            return ["Graph output '{}' already carries {}.{}.".format(p, src_node, src_port)]
    before = set(G.list_ports(g, out_path, True))
    port = E.unique(port, before | set(G.list_nodes(g, "/")))  # ports and nodes share names
    cmds.vnnNode(g, out_path, createInputPort=(port, src_type))
    new = [p for p in G.list_ports(g, out_path, True) if p not in before]
    if not new:
        raise ValueError("Bifrost won't make a graph output of type {}: Maya can't hold it as "
                         "an attribute. Convert it first, or show geometry on a terminal "
                         "channel.".format(src_type))
    port = new[0]
    if not cmds.attributeQuery(port, node=g, exists=True):
        cmds.vnnNode(g, out_path, deletePort=port)
        raise ValueError("Maya can't hold {} as an attribute, so it can't be a graph output. "
                         "Convert it first, or show geometry on a terminal channel."
                         .format(src_type))
    cmds.vnnConnect(g, E.port_ref("/", src_node, src_port), E.port_ref("/", out, port))
    return ["Graph output '{}' ({}) = {}.{}; attribute {}.{}".format(
        port, src_type, src_node, src_port, G.short(g), port)]


def _remove(g, compound, channel, name):
    from maya import cmds
    if channel == "output":
        out = _output_node(g)
        if name not in G.list_ports(g, "/" + out, True):
            raise ValueError("no graph output '{}'".format(name))
        cmds.vnnNode(g, "/" + out, deletePort=name)
        return "Removed graph output '{}'.".format(name)
    terminal = T.find_terminal(g, compound)
    if terminal is None or name not in G.port_children(g, G.join_path(compound, terminal), channel):
        raise ValueError("no {} entry '{}' on a terminal in {}".format(channel, name, compound))
    cmds.vnnNode(g, G.join_path(compound, terminal), deletePort="{}.{}".format(channel, name))
    return "Removed {}.{}.{} in {}.".format(terminal, channel, name, compound)


def _visibility_hints(g, compound, channel):
    """Why the result might not be visible: shape display settings, toggles above it."""
    hints = []
    shown = T.display_state(g)
    slot = "outputs" if channel == "output" else channel
    if slot not in shown["viewport"]:
        hints.append("Note: this graph doesn't show {} in the viewport ({}); set_graph_display "
                     "changes that.".format(slot, "renders only" if slot in shown["renderer"]
                                            else "nor in renders"))
    if channel != "output":
        parts = [p for p in compound.split("/") if p]
        for i in range(1, len(parts) + 1):
            ancestor = "/" + "/".join(parts[:i])
            state = T.flags(g, ancestor)
            if state is not None and not state[channel]:
                hints.append("Note: {} has {} toggled off ({}), which hides this entry; "
                             "set_terminal_display turns it back on.".format(
                                 ancestor, channel, T.LETTER[channel]))
    return hints

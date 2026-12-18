import difflib
import json
import re
from typing import Annotated, Optional

from . import tool
from . import _edit as E
from . import _graph as G
from . import _layout as LAYOUT
from . import _snapshots as S
from . import _ui as UI
from . import _values as VAL

LOOP_TYPES = {"for_each": "Core::Iterators::for_each", "iterate": "Core::Iterators::iterate",
              "do_while": "Core::Iterators::do_while"}
FLAG_KEYS = {"target": "iterationTarget", "limit": "iterationLimit", "counter": "iterationCounter"}


@tool
def edit_graph(
        code: Annotated[str, "Edits, one per line, in get_graph's syntax (see the description)."],
        path: Annotated[Optional[str], "Compound the edits start in ('/' = top level). Default: "
                                       "the compound the user is viewing."] = None,
        show: Annotated[bool, "Return each edited compound as get_graph reads it afterwards."] = True,
        graph: Annotated[Optional[str], "Graph node. Default: the graph open in the Graph "
                                        "Editor."] = None):
    """Edit a graph by writing it as code, in the syntax get_graph reads it in.

    Lines run in order, as one undo step; if one fails, nothing is changed.
      n = Core::Math::add(value=a.output, offset=(0, 1, 0))   add a node (or update it, if
                                     n exists with that type); args connect or set values
      n(offset=2.5)                  update an existing node's ports
      n.port = a.output              connect (replaces what was connected)
      n.port = 2.5 | "text" | (1, 2, 3) | [(1, 0, 0), (0, 1, 0)]   set a value
      n.port: Math::float3 = (0, 0, 1)   set an auto port's / overload's type, then a value
      n.port = default               reset to the default    n.port = None   disconnect
      del n | del n.port             remove a node | disconnect / remove an added port
      rename n new_name              rename a node (also: rename in.port new_name)
    Compound ports (the compound being edited):
      in.offset: Math::float3 = (0, 0, 0)   add an input (or change its type / default)
      out.result = n.output          connect an output, adding it when missing
      del in.offset | del out.result
    Compounds and loops:
      c = compound()   c = for_each()   c = iterate()   c = do_while()   new local compound;
                                     linking a source to a port it lacks adds that input
      group c = [n1, n2]             move nodes into a new compound, rewiring across it
      explode c                      move a local compound's nodes out into this level
      copy a, b                      duplicate nodes/compounds here, with everything inside
                                     and their inputs; copies get new names (in the result)
      copy a, b into c               duplicate into another compound (relative or absolute
                                     path); from <path> or from <graph>:<path> copies nodes
                                     from elsewhere (default: here), without their inputs
      move a, b into c               move nodes into existing compound c on this level,
                                     adding the ports their connections need
      make_editable c                turn referenced (library) compound c into a local copy
                                     you can edit; it stops following library updates, and
                                     referenced compounds inside it stay referenced
      cd c   cd ..   cd /a/b         edit inside another compound (relative, .. or absolute)
    Sticky notes (comments on the compound being edited, shown by get_graph). A note about
    what a compound does goes inside it (cd in first): it travels with the compound, and
    whoever opens it reads it next to the nodes. Notes elsewhere are general comments.
      note "text" near n             add a note above node n (or above everything)
      note sticky_note1 = "text"     change a note's text   del sticky_note1   rename too
    Port groups (how the compound's ports are grouped on its node; visual only):
      in.offset: Math::float3 @group("Offset Params")   nest with "Offset Params/Advanced";
                                     @-group takes the port out of its group
    Feedback ports, on any compound being edited (cd into it), carry a value from one
    evaluation of the graph to the next (simulations, caches):
      in.prev: Object @feedback(result)   in.prev reads what out.result was last time; what's
                                     connected to the compound's prev input is the first value
    Loop port flags, on the loop compound being edited (cd into it):
      in.points: auto @target        iterate over this array, one element per iteration
      in.acc: float = 0 @state(acc_out)   state port: acc_out feeds acc on the next pass
      @limit / @counter mark max_iterations / current_index; @-target removes a flag.
    Types: node types as find_nodes lists them; value nodes as Core::Constants::<type>,
    e.g. Core::Constants::array<Math::float3>. Inputs of multi-input nodes (add, multiply,
    ...) are created as you name them; a value for one goes through a value node (named
    node_port), since Bifrost doesn't save values on those ports. New nodes are placed next to what they connect to.
    Matrices are 16 numbers in Maya's order (translation at 12-14). For large arrays or
    data from the scene, use add_value.
    Connecting into a connected input replaces that connection: the result says so when it
    was one you didn't make in this call. It also shows what the user changed in the
    starting compound since you last saw it."""
    g = G.resolve_graph(graph)
    start = G.resolve_path(g, path)
    _check_editable(g, start)
    statements = parse(code)
    user_changes = _user_changes(g, start)
    stale = E.take_messages(g)  # printed before this call: about the graph as it was
    ed = Editor(g, start)
    from maya import cmds
    was_async = G._try(cmds.getAttr, g + ".enableAsync")
    try:
        _apply(ed, g, statements)
    except ValueError as e:
        _restore_async(g, was_async)
        if user_changes:
            raise ValueError("{}\n(The user changed {} since you last saw it: get_graph with "
                             "changes=True shows how.)".format(e, start))
        raise
    except Exception:
        _restore_async(g, was_async)
        raise
    lines = []
    if user_changes:
        lines += ["Before these edits, {} had changed since you last saw it (by the user):"
                  .format(start)] + ["  " + d for d in user_changes] + [""]
    lines += ["Applied {} edit{}.".format(len(statements), "" if len(statements) == 1 else "s")]
    lines += ed.log + ["Warning: " + w for w in ed.warnings]
    if stale or getattr(ed, "settled", False):
        # Errors from before may be fixed now, and Maya may have compiled a half-edited
        # graph during the batch: have the finished graph compiled, and report that.
        E.recompile(g)
    lines += E.compile_report(g)
    # Paths inside the graph may have moved (rename, group, explode): start afresh.
    S.forget(g)
    from .get_graph import _read
    view = G.editor_view()
    for level in [start] + [p for p in dict.fromkeys(ed.touched) if p != start]:
        if G._try(G.list_nodes, g, level) is None:
            continue
        if show:
            lines += [""] + _read(g, level, 1, view, top=False)
        else:  # the model knows what it wrote: remember the result for changes=True
            S.remember(g, level, G.format_level(G.read_level(g, level)))
    return "\n".join(lines)


def _restore_async(g, was_async):
    """A failed edit is undone (see dispatch): leave async evaluation as it was, too."""
    from maya import cmds
    from . import NOTICES, _evaluate
    if was_async and not G._try(cmds.getAttr, g + ".enableAsync"):
        undo = cmds.undoInfo(q=True, state=True)
        cmds.undoInfo(stateWithoutFlush=False)  # outside the chunk dispatch undoes
        try:
            cmds.setAttr(g + ".enableAsync", True)
        finally:
            cmds.undoInfo(stateWithoutFlush=undo)
        _evaluate.forget_async(g)
        del NOTICES[:]


def _user_changes(g, path):
    """How a level the model has seen differs from the graph now: the user's edits."""
    if not S.known(g, path):
        return None
    body = G.format_level(G.read_level(g, path))
    return S.diff(g, path, body)


def _apply(ed, g, statements):
    with E.bracket(g):
        for line_no, text, stmt in statements:
            try:
                ed.run(stmt)
            except ValueError as e:
                raise ValueError("line {}: {}\n  {}".format(line_no, text, e))
            except RuntimeError as e:
                raise ValueError("line {}: {}\n  Maya refused: {}".format(
                    line_no, text, str(e).strip() or "command error"))
        ed.finish()


def _check_editable(g, path):
    G.list_nodes(g, path)  # raises if it isn't a compound
    ref = G.inside_referenced(g, path)
    if ref:
        raise ValueError(_ref_error(g, path, ref))


def _ref_error(g, path, ref):
    parent, _, name = ref.rpartition("/")
    return ("{} is {}referenced compound {} ({}), a library node, so it can't be edited. "
            "If it needs changes, make it editable first: edit_graph('make_editable {}', "
            "path='{}'). The copy no longer follows library updates; ask the user if unsure."
            .format(path, "" if ref == path else "inside ", ref, G.node_type(g, ref), name,
                    parent or "/"))


# =========================================================================== parsing

_TOKEN = re.compile(r'''\s*(?:
    (?P<str>"(?:[^"\\]|\\.)*")
  | (?P<num>[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)
  | (?P<name>[A-Za-z_][A-Za-z0-9_]*(?:::[A-Za-z_][A-Za-z0-9_]*)*(?:<[^()=,@\[\]]*>)?)
  | (?P<op>\.\.|[()\[\],=:.@\-/<>])
  )''', re.X)


def _strip_comment(line):
    out, in_str, esc = [], False, False
    for ch in line:
        if in_str:
            out.append(ch)
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
            out.append(ch)
        elif ch == "#":
            break
        else:
            out.append(ch)
    return "".join(out).strip()


def _logical_lines(code):
    """(first line number, text) with comments removed and bracketed spans joined."""
    pending, start, depth = [], 0, 0
    for i, raw in enumerate(code.splitlines(), 1):
        line = _strip_comment(raw)
        if not line and not pending:
            continue
        if not pending:
            start = i
        pending.append(line)
        depth += sum(line.count(c) for c in "([") - sum(line.count(c) for c in ")]")
        if depth <= 0:
            yield start, " ".join(pending)
            pending, depth = [], 0
    if pending:
        yield start, " ".join(pending)


def tokenize(text):
    toks, pos = [], 0
    while pos < len(text):
        if text[pos:].strip() == "":
            break
        m = _TOKEN.match(text, pos)
        if not m or m.end() == pos:
            raise ValueError("can't read this from: {!r}".format(text[pos:].strip()))
        kind = m.lastgroup
        toks.append((kind, m.group(kind)))
        pos = m.end()
    return toks


class _Parser(object):
    def __init__(self, toks):
        self.toks, self.i = toks, 0

    def peek(self, k=0):
        return self.toks[self.i + k] if self.i + k < len(self.toks) else (None, None)

    def next(self):
        tok = self.peek()
        self.i += 1
        return tok

    def accept(self, value):
        if self.peek()[1] == value:
            self.i += 1
            return True
        return False

    def expect(self, value):
        if not self.accept(value):
            got = self.peek()[1]
            raise ValueError("expected '{}'{}".format(value, ", got '{}'".format(got) if got else " at the end"))

    def name(self):
        kind, value = self.next()
        if kind != "name":
            raise ValueError("expected a name{}".format(", got '{}'".format(value) if value else ""))
        return value

    def done(self):
        return self.i >= len(self.toks)

    def end(self):
        if not self.done():
            raise ValueError("unexpected '{}'".format(self.peek()[1]))

    def ref(self):
        """node.port.sub -> ['node', 'port', 'sub']"""
        parts = [self.name()]
        while self.peek()[1] == "." and self.peek(1)[0] == "name":
            self.next()
            parts.append(self.name())
        return parts

    def type_name(self):
        return self.name()

    def literal(self):
        kind, value = self.peek()
        if kind == "str":
            self.next()
            return json.loads(value)
        if kind == "num":
            self.next()
            return float(value) if any(c in value for c in ".eE") else int(value)
        if value in ("(", "["):
            self.next()
            close = ")" if value == "(" else "]"
            items = []
            while not self.accept(close):
                items.append(self.literal())
                if not self.accept(","):
                    self.expect(close)
                    break
            return tuple(items) if close == ")" else items
        if value == "-" and self.peek(1)[0] == "num":
            self.next()
            v = self.literal()
            return -v
        if kind == "name" and value in ("true", "True", "false", "False"):
            self.next()
            return value in ("true", "True")
        if value == "<":
            raise ValueError("values shown as <...> (FCurves and other structured values) "
                             "can't be set from code")
        raise ValueError("expected a value{}".format(", got '{}'".format(value) if value else ""))

    def expr(self):
        """('link', [parts]) | ('value', v) | ('default',) | ('none',)"""
        kind, value = self.peek()
        if kind == "name" and value == "default" and self.peek(1)[1] != ".":
            self.next()
            return ("default",)
        if kind == "name" and value == "None":
            self.next()
            return ("none",)
        if kind == "name" and value not in ("true", "True", "false", "False"):
            return ("link", self.ref())
        return ("value", self.literal())

    def flags(self):
        out = []
        while self.accept("@"):
            remove = self.accept("-")
            flag = self.name()
            arg = None
            if self.accept("("):
                arg = json.loads(self.next()[1]) if self.peek()[0] == "str" else self.name()
                self.expect(")")
            out.append((flag, arg, not remove))
        return out

    def args(self):
        """Inside (...): [(port, type or None, expr or None)]"""
        out = []
        self.expect("(")
        while not self.accept(")"):
            port = ".".join(self.ref())
            ptype, ex = None, None
            if self.accept(":"):
                ptype = self.type_name()
                if self.accept("="):
                    ex = self.expr()
            else:
                self.expect("=")
                ex = self.expr()
            out.append((port, ptype, ex))
            if not self.accept(","):
                self.expect(")")
                break
        return out


def parse(code):
    """[(line number, text, statement)], statement = (kind, ...)."""
    out = []
    for line_no, text in _logical_lines(code):
        try:
            out.append((line_no, text, _statement(text)))
        except ValueError as e:
            raise ValueError("line {}: {}\n  {}".format(line_no, text, e))
    if not out:
        raise ValueError("no edits given")
    return out


def _copy_statement(word, rest):
    """copy a, b [from <path> | from <graph>:<path>] [into <path>]   move a, b into <path>"""
    m = re.match(r"(?P<names>.+?)(?:\s+from\s+(?P<src>\S+))?(?:\s+into\s+(?P<dest>\S+))?\s*$", rest)
    names = [n.strip() for n in (m.group("names") if m else "").split(",")]
    if not m or not all(re.match(r"^[A-Za-z_]\w*$", n) for n in names):
        raise ValueError("write: {} a, b{}".format(word, " into c" if word == "move" else
                                                    " [from <path>|<graph>:<path>] [into <path>]"))
    if word == "move":
        if m.group("src") or not m.group("dest"):
            raise ValueError("write: move a, b into c   (c: a local compound on this level)")
        return ("move", names, m.group("dest"))
    return ("copy", names, m.group("src"), m.group("dest"))


def _deep_state(g, node_path):
    """{relative path: unconnected input (type, value)} for a node and, for a local
    compound, everything inside it."""
    out = {"": _inputs_state(g, node_path)}
    if G.compound_definition(g, node_path) is not None and not G.is_referenced(g, node_path):
        for n in G.list_nodes(g, node_path):
            inner = G.join_path(node_path, n)
            if G.node_type(g, inner) == G.IO_TYPE:
                continue
            for rel, state in _deep_state(g, inner).items():
                out[n + ("/" + rel if rel else "")] = state
    return out


def _inputs_state(g, node_path):
    return {port: (G.port_type(g, node_path, port), G.port_value(g, node_path, port))
            for port in G.list_ports(g, node_path, True) if not G.sources(g, node_path, port)}


def _restore_deep(editor, node_path, states):
    for rel, state in states.items():
        path = node_path + ("/" + rel if rel else "")
        if G._try(G.list_ports, editor.g, path, True) is not None:
            editor._restore_ports(path, state)


def _statement(text):
    word = text.split(None, 1)[0] if text.split() else ""
    rest = text[len(word):].strip()
    if word == "cd":
        if not rest:
            raise ValueError("cd needs a compound")
        return ("cd", rest)
    if word in ("copy", "move") and not re.match(r"\s*=", rest):
        return _copy_statement(word, rest)
    p = _Parser(tokenize(text))
    if word == "note" and p.peek(1)[1] != "=":  # (a node named note is assigned with =)
        p.next()
        name = None
        if p.peek()[0] == "name":
            name = p.name()
            p.expect("=")
        kind, value = p.next()
        if kind != "str":
            raise ValueError('a note takes text in quotes: note "text" (near node)')
        near = None
        if p.accept("near"):
            near = p.name()
        p.end()
        return ("note", name, json.loads(value), near)
    if word in ("del", "rename", "group", "explode", "make_editable"):
        p.next()
        if word == "del":
            parts = p.ref()
            p.end()
            return ("del", parts)
        if word == "rename":
            old = p.ref()
            new = p.ref()
            p.end()
            return ("rename", old, new)
        if word in ("explode", "make_editable"):
            name = p.name()
            p.end()
            return (word, name)
        name = p.name()
        p.expect("=")
        p.expect("[")
        members = []
        while not p.accept("]"):
            members.append(p.name())
            if not p.accept(","):
                p.expect("]")
                break
        p.end()
        return ("group", name, members)
    target = p.ref()
    if len(target) == 1 and p.peek()[1] == "=" and p.peek(2)[1] == "(":
        p.next()
        type_name = p.type_name()
        args = p.args()
        p.end()
        return ("node", target[0], type_name, args)
    if len(target) == 1 and p.peek()[1] == "(":
        args = p.args()
        p.end()
        return ("update", target[0], args)
    if len(target) < 2:
        raise ValueError("expected 'name = Type(...)', 'name(...)' or 'name.port = ...'")
    ptype, ex = None, None
    if p.accept(":"):
        ptype = p.type_name()
    if p.accept("="):
        ex = p.expr()
    flags = p.flags()
    p.end()
    if ptype is None and ex is None and not flags:
        raise ValueError("nothing to do: give '= value', ': Type' or @flags")
    return ("port", target, ptype, ex, flags)


# =========================================================================== editing

class Editor(object):
    def __init__(self, graph, start):
        self.g = graph
        self.start = start
        self.path = start
        self.log = []
        self.warnings = []
        self.new_nodes = {}       # compound path -> [names], for layout
        self.flags = []           # (compound, port, flag, arg, on): applied at the end
        self.loops_touched = set()
        self.touched = []         # compound paths edited, in order
        self.note_spots = []      # (compound, note, near node): placed after the nodes
        self.linked = set()       # (node path, port) connected by this call

    # ------------------------------------------------------------------ helpers
    def p(self, name, compound=None):
        return G.join_path(compound or self.path, name)

    def nodes(self, compound=None):
        compound = compound or self.path
        try:
            return G.list_nodes(self.g, compound)
        except ValueError:
            # A compound made with `create` can't be listed while a change bracket is
            # open: look with the bracket closed.
            from maya import cmds
            cmds.vnnChangeBracket(self.g, close=True)
            try:
                return G.list_nodes(self.g, compound)
            finally:
                cmds.vnnChangeBracket(self.g, open=True)

    def io_nodes(self, compound=None, inputs=True):
        """Input (or output) nodes of a compound."""
        compound = compound or self.path
        out = []
        for n in self.nodes(compound):
            path = self.p(n, compound)
            if G.node_type(self.g, path) != G.IO_TYPE:
                continue
            ins, outs = G.list_ports(self.g, path, True), G.list_ports(self.g, path, False)
            is_input = bool(outs) and not ins if (ins or outs) else n.startswith("input")
            if is_input == inputs:
                out.append(n)
        return out

    def compound_ports(self, compound=None, inputs=True):
        compound = compound or self.path
        ports = []
        for io in self.io_nodes(compound, inputs):
            ports += G.list_ports(self.g, self.p(io, compound), not inputs)
        return ports

    def io_for(self, port, compound=None, inputs=True):
        compound = compound or self.path
        for io in self.io_nodes(compound, inputs):
            if port in G.list_ports(self.g, self.p(io, compound), not inputs):
                return self.p(io, compound)
        return None

    def require_node(self, name):
        names = self.nodes()
        if name not in names:
            real = [n for n in names if G.node_type(self.g, self.p(n)) != G.IO_TYPE]
            raise ValueError("no node '{}' in {}{}".format(name, self.path, _suggest(name, real)))
        return self.p(name)

    def kind(self, node_path):
        """'operator', 'library' (referenced compound), or for local compounds 'compound',
        'for_each', 'iterate', 'do_while'."""
        from maya import cmds
        if G.compound_definition(self.g, node_path) is None:
            return "operator"
        if G.is_referenced(self.g, node_path):
            return "library"
        return G.loop_kind(self.g, node_path) or "compound"

    def source(self, parts):
        """A source reference ['node', 'port'] / ['in', 'port'] -> '/path/node.port'."""
        if len(parts) < 2:
            raise ValueError("'{}' isn't a port: write node.port".format(".".join(parts)))
        node, port = parts[0], ".".join(parts[1:])
        if node == "in" and "in" not in self.nodes():
            io = self.io_for(port, inputs=True)
            if io is None:
                raise ValueError("this compound has no input '{}'{}; add it with 'in.{}: <type>'"
                                 .format(port, _suggest(port, self.compound_ports(inputs=True)), port))
            return "{}.{}".format(io, port)
        path = self.require_node(node)
        outs = G.list_ports(self.g, path, False)
        if port not in outs:
            raise ValueError("{} has no output '{}'{}".format(node, port, _suggest(port, outs)))
        return "{}.{}".format(path, port)

    def port_type_of(self, ref):
        """Type of '/path/node.port' (the port name may hold dots). Types resolve when the
        change bracket closes, so an unresolved one is read again after a flush."""
        node_path, port = _split_ref(ref)
        ptype = G.port_type(self.g, node_path, port)
        if ptype in ("", "auto"):
            self.flush()
            ptype = G.port_type(self.g, node_path, port)
        return ptype

    def ensure_input(self, node_path, port, src=None, value=None):
        """Make sure node_path has input `port`, creating it where Bifrost lets ports be
        added: inputs of multi-input nodes, fan-in entries, inputs of local compounds."""
        from maya import cmds
        name = node_path.rsplit("/", 1)[-1]
        ins = G.list_ports(self.g, node_path, True)
        if port in ins:
            return port
        base = port.split(".", 1)[0]
        if "." in port and base in ins:  # fan-in entry: terminal.diagnostic.x, scope.positions.x
            if port in [base + "." + c for c in G.port_children(self.g, node_path, base)]:
                return port
            ptype = (self.port_type_of(src) if src else "") or "auto"
            cmds.vnnNode(self.g, node_path, createInputPort=(port, ptype))
            return port
        kind = self.kind(node_path)
        if kind == "operator" and _associative(G.node_type(self.g, node_path)):
            cmds.vnnNode(self.g, node_path, createInputPort=(port, "auto"))
            made = [p for p in G.list_ports(self.g, node_path, True) if p not in ins]
            got = made[0] if made else port
            self.log.append("{}: added input '{}'{}".format(name, got, "" if got == port else
                            " ('{}' is reserved on {}; use {}.{} from now on)".format(port, name, name, got)))
            return got
        if kind not in ("operator", "library"):
            ptype = (self.port_type_of(src) if src else None) or (
                VAL.infer(value, True) if value is not None else "auto")
            self.create_compound_port(node_path, port, ptype, inputs=True)
            self.log.append("{}: added compound input '{}: {}'".format(name, port, ptype))
            return port
        raise ValueError("{} has no input '{}'{}".format(name, port, _suggest(port, ins)))

    def create_compound_port(self, compound, port, ptype, inputs):
        from maya import cmds
        clash = E.name_clash(self.g, compound, port, self.nodes)
        if clash:
            raise ValueError("{}: a compound's ports and the nodes in it can't share a name; "
                             "pick another".format(clash))
        ios = self.io_nodes(compound, inputs)
        if not ios:
            raise ValueError("{} has no {} node".format(compound, "input" if inputs else "output"))
        io = self.p(ios[0], compound)
        if inputs:
            cmds.vnnNode(self.g, io, createOutputPort=(port, ptype))
        else:
            cmds.vnnNode(self.g, io, createInputPort=(port, ptype))
        if port not in self.compound_ports(compound, inputs):
            raise ValueError("Bifrost didn't create {} port '{}: {}'{}".format(
                "input" if inputs else "output", port, ptype,
                " (Maya can't hold that type as a graph attribute)" if compound == "/" else ""))
        return io

    def set_value(self, node_path, port, value, ptype=None, compound_default=False):
        from maya import cmds
        if ptype:
            cmds.vnnNode(self.g, node_path, setPortDataType=(port, ptype))
        current = G.port_type(self.g, node_path, port)
        if current in ("", "auto"):
            current = VAL.infer(value, True)
            cmds.vnnNode(self.g, node_path, setPortDataType=(port, current))
        text = VAL.value_string(value, current)
        cmds.vnnNode(self.g, node_path, setPortDefaultValues=(port, text))

    def connect(self, src, node_path, port):
        from maya import cmds
        port = self.ensure_input(node_path, port, src=src)
        self._note_replaced(node_path, port, "{} now".format(self._show_ref(src)))
        cmds.vnnConnect(self.g, src, "{}.{}".format(node_path, port))
        self.linked.add((node_path, port))
        return port

    def _note_replaced(self, node_path, port, now, label=None):
        """Log a connection about to be replaced, unless this call made it: the model may
        not know it's there (the user may have just made it)."""
        if (node_path, port) in self.linked:
            return
        old = G.sources(self.g, node_path, port)
        if not old:
            return
        old_ref = self._show_ref(self._abs_src(node_path, old[0]))
        if old_ref != now.rsplit(" ", 1)[0]:
            self.log.append("{}: replaced its connection from {} ({})".format(
                label or "{}.{}".format(node_path.rsplit("/", 1)[-1], port), old_ref, now))

    def _show_ref(self, ref):
        """'/a/n.port' as the code writes it here: n.port, or in.port for the compound's input."""
        node_path, port = _split_ref(ref) if "." in ref.rsplit("/", 1)[-1] else (ref, "")
        name = node_path.rsplit("/", 1)[-1]
        compound = node_path.rsplit("/", 1)[0] or "/"
        if G.node_type(self.g, node_path) == G.IO_TYPE:
            name = "in" if G.list_ports(self.g, node_path, False) and port in G.list_ports(
                self.g, node_path, False) else "out"
        if compound != self.path and name not in ("in", "out"):
            name = node_path
        return "{}.{}".format(name, port) if port else name

    def apply_arg(self, node_path, port, ptype, ex):
        """One `port=expr` / `port: Type = value` on a node."""
        from maya import cmds
        name = node_path.rsplit("/", 1)[-1]
        if ex is None:  # port: Type
            port = self.ensure_input(node_path, port)
            cmds.vnnNode(self.g, node_path, setPortDataType=(port, ptype))
            return
        what = ex[0]
        if what == "link":
            src = self.source(ex[1])
            port = self.connect(src, node_path, port)
            if ptype:
                cmds.vnnNode(self.g, node_path, setPortDataType=(port, ptype))
            return
        if what == "value" and self.kind(node_path) == "operator" and \
                _associative(G.node_type(self.g, node_path)):
            return self._value_through_node(node_path, port, ptype, ex[1])
        if what == "value":
            port = self.ensure_input(node_path, port, value=ex[1])
            self._note_replaced(node_path, port, "a value now")
            for s in G.sources(self.g, node_path, port):  # a value replaces a connection
                cmds.vnnConnect(self.g, self._abs_src(node_path, s), "{}.{}".format(node_path, port),
                                disconnect=True)
            # A multi-input node (add, ...) drops an input when it's disconnected: add it back.
            if port not in G.list_ports(self.g, node_path, True):
                cmds.vnnNode(self.g, node_path, createInputPort=(port, "auto"))
            self.set_value(node_path, port, ex[1], ptype)
            return
        self._require_input(node_path, port)
        if what == "default":
            cmds.vnnNode(self.g, node_path, resetPortDefaultValues=port)
        elif what == "none":
            srcs = G.sources(self.g, node_path, port)
            if not srcs:
                raise ValueError("{}.{} isn't connected".format(name, port))
            for s in srcs:
                cmds.vnnConnect(self.g, self._abs_src(node_path, s), "{}.{}".format(node_path, port),
                                disconnect=True)

    def _value_through_node(self, node_path, port, ptype, value):
        """A value for a multi-input node's port (add, multiply...): Bifrost doesn't save
        values on those ports (scene files and published compounds drop them), so it goes
        through a value node, as library compounds do. Reuses the value node already
        feeding the port."""
        name = node_path.rsplit("/", 1)[-1]
        vtype = ptype or VAL.infer(value, True)
        ins = G.list_ports(self.g, node_path, True)
        srcs = G.sources(self.g, node_path, port) if port in ins else []
        if len(srcs) == 1:
            src_node = self._abs_src(node_path, srcs[0]).rsplit(".", 1)[0]
            if G.node_type(self.g, src_node) == "Core::Constants::" + vtype and \
                    len(G.sources(self.g, src_node, "output")) == 1:
                self.set_value(src_node, "value", value, vtype)
                return port
        taken = set(self.nodes()) | set(self.compound_ports(inputs=True)) | \
            set(self.compound_ports(inputs=False))
        vname = self.add(E.unique("{}_{}".format(name, port), taken), "Core::Constants::" + vtype)
        self.set_value(self.p(vname), "value", value, vtype)
        port = self.connect(self.p(vname) + ".output", node_path, port)
        self.log.append("{}.{}: set through value node {} (values on multi-input ports aren't "
                        "saved by Bifrost)".format(name, port, vname))
        return port

    def _require_input(self, node_path, port):
        ins = G.list_ports(self.g, node_path, True)
        base = port.split(".", 1)[0]
        if port not in ins and base not in ins:
            raise ValueError("{} has no input '{}'{}".format(
                node_path.rsplit("/", 1)[-1], port, _suggest(port, ins)))

    def _abs_src(self, node_path, src):
        """A source as vnn lists it ('node.port', relative to node_path's compound)."""
        compound = node_path.rsplit("/", 1)[0] or "/"
        node = src.split(".", 1)[0]
        if node not in self.nodes(compound):  # the compound's own input, named after it
            port = src.split(".", 1)[1]
            io = self.io_for(port, compound, inputs=True)
            return "{}.{}".format(io, port) if io else src
        return G.join_path(compound, src)

    def flush(self):
        """Close and reopen the change bracket: a compound made inside a bracket has no
        insides (not even its input/output nodes) until the bracket closes."""
        from maya import cmds
        cmds.vnnChangeBracket(self.g, close=True)
        cmds.vnnChangeBracket(self.g, open=True)

    def settle_ui(self):
        """After a compound is removed or made: let the Graph Editor catch up before the
        next statement. In one batch it otherwise keeps pointers to the removed compound's
        widgets, and a later change crashes Maya (explode then group, in one call)."""
        from maya import cmds
        if not cmds.vnnCompoundEditor(q=True, listEditors=True):
            self.flush()
            return
        self.settled = True  # Maya may have compiled the graph halfway through the batch
        cmds.vnnChangeBracket(self.g, close=True)
        try:
            import maya.utils
            maya.utils.processIdleEvents()
            try:
                from PySide6 import QtCore, QtWidgets
            except ImportError:
                from PySide2 import QtCore, QtWidgets
            app = QtWidgets.QApplication.instance()
            if app:
                app.processEvents()
                app.sendPostedEvents(None, QtCore.QEvent.DeferredDelete)
        finally:
            cmds.vnnChangeBracket(self.g, open=True)

    # ------------------------------------------------------------------ statements
    def run(self, stmt):
        if stmt[0] != "cd":
            self.touched.append(self.path)
        getattr(self, "do_" + stmt[0])(*stmt[1:])

    def do_cd(self, target):
        target = target.strip()
        if target.startswith("/"):
            path = G.norm_path(target)
        else:
            parts = [p for p in self.path.split("/") if p]
            for piece in target.split("/"):
                if piece == "..":
                    parts = parts[:-1]
                elif piece and piece != ".":
                    parts.append(piece)
            path = "/" + "/".join(parts)
        if path != "/" and G.compound_definition(self.g, path) is None:
            raise ValueError("{} isn't a compound".format(path))
        self.nodes(path)
        ref = G.inside_referenced(self.g, path)
        if ref:
            raise ValueError(_ref_error(self.g, path, ref))
        self.path = path

    def do_node(self, name, type_name, args):
        existing = name in self.nodes()
        if existing:
            node_path = self.p(name)
            kind = self.kind(node_path)
            have = kind if kind not in ("operator", "library") else G.node_type(self.g, node_path)
            if _norm_type(have) != _norm_type(type_name):
                raise ValueError("'{}' already exists as {}; pick another name, or 'del {}' first"
                                 .format(name, have, name))
        else:
            node_path = self.p(self.add(name, type_name))
        for port, ptype, ex in args:
            self.apply_arg(node_path, port, ptype, ex)

    def add(self, name, type_name):
        from maya import cmds
        from .find_nodes import all_types
        clash = E.name_clash(self.g, self.path, name, self.nodes)
        if clash:
            raise ValueError("{}; pick another name (a compound's ports and nodes share names)"
                             .format(clash))
        before = set(self.nodes())
        if type_name == "compound":
            cmds.vnnCompound(self.g, self.path, create=name)
        elif type_name in LOOP_TYPES:
            E.add_node(self.g, self.path, LOOP_TYPES[type_name])
        elif type_name.startswith("Core::Constants::") and _value_node_type(type_name):
            cmds.vnnCompound(self.g, self.path,
                             addNode="BifrostGraph,Core::Constants," + _value_node_type(type_name))
        else:
            known = all_types(include_internal=True)
            if type_name not in known:
                raise ValueError("no node type '{}'{}".format(type_name, _suggest_type(type_name, known)))
            E.add_node(self.g, self.path, type_name)
        if type_name == "compound" or type_name in LOOP_TYPES:
            self.flush()
        new = [n for n in self.nodes() if n not in before]
        if not new:
            raise ValueError("Bifrost didn't add a {}".format(type_name))
        node = new[0]
        if node != name:
            cmds.vnnCompound(self.g, self.path, renameNode=(node, name))
            node = name if name in self.nodes() else [n for n in self.nodes() if n not in before][0]
        self.new_nodes.setdefault(self.path, []).append(node)
        if type_name in LOOP_TYPES:
            self.loops_touched.add(self.p(node))
        if node != name:
            self.log.append("'{}' was taken: the new node is '{}'".format(name, node))
        return node

    def do_update(self, name, args):
        node_path = self.require_node(name)
        for port, ptype, ex in args:
            self.apply_arg(node_path, port, ptype, ex)

    def do_port(self, target, ptype, ex, flags):
        head, port = target[0], ".".join(target[1:])
        if head in ("in", "out") and head not in self.nodes():
            return self.compound_port(head == "in", port, ptype, ex, flags)
        if flags:
            raise ValueError("@flags go on the ports of the loop being edited (in.x / out.x)")
        self.apply_arg(self.require_node(head), port, ptype, ex)

    def compound_port(self, is_input, port, ptype, ex, flags):
        from maya import cmds
        have = port in self.compound_ports(inputs=is_input)
        if is_input:
            if ex is not None and ex[0] == "link":
                raise ValueError("in.{} is fed from outside the compound; connect it there".format(port))
            if not have:
                self.create_compound_port(self.path, port, ptype or (
                    VAL.infer(ex[1], True) if ex and ex[0] == "value" else "auto"), True)
                self.log.append("added input in.{}".format(port))
            elif ptype:
                io = self.io_for(port, inputs=True)
                cmds.vnnNode(self.g, io, setPortDataType=(port, ptype))
            if ex is not None:
                self._compound_default(port, ex)
        else:
            src = self.source(ex[1]) if ex is not None and ex[0] == "link" else None
            if not have:
                ptype = ptype or (self.port_type_of(src) if src else "auto") or "auto"
                if self.path == "/" and ptype == "auto":
                    raise ValueError("a graph output needs a concrete type and {} has none yet: "
                                     "write out.{}: <type> = ...".format(ex[1] if ex else "it", port))
                self.create_compound_port(self.path, port, ptype, False)
                self.log.append("added output out.{}".format(port))
            elif ptype:
                cmds.vnnNode(self.g, self.io_for(port, inputs=False), setPortDataType=(port, ptype))
            io = self.io_for(port, inputs=False)
            if src:
                self._note_replaced(io, port, "{} now".format(self._show_ref(src)), "out." + port)
                cmds.vnnConnect(self.g, src, "{}.{}".format(io, port))
                self.linked.add((io, port))
            elif ex is not None and ex[0] == "none":
                for s in G.sources(self.g, io, port):
                    cmds.vnnConnect(self.g, self._abs_src(io, s), "{}.{}".format(io, port), disconnect=True)
            elif ex is not None:
                raise ValueError("out.{} takes a connection (out.{} = node.port)".format(port, port))
        for flag, arg, on in flags:
            self.flags.append((self.path, port, is_input, flag, arg, on))

    def _compound_default(self, port, ex):
        from maya import cmds
        if ex[0] != "value":
            if ex[0] == "default":
                cmds.vnnCompound(self.g, self.path, resetPortDefaultValues=port)
                return
            raise ValueError("in.{} takes a default value here".format(port))
        ptype = G.port_type(self.g, self.io_for(port, inputs=True), port)
        if ptype in ("", "auto"):
            ptype = VAL.infer(ex[1], True)
            cmds.vnnNode(self.g, self.io_for(port, inputs=True), setPortDataType=(port, ptype))
        text = VAL.value_string(ex[1], ptype)
        cmds.vnnCompound(self.g, self.path, setPortDefaultValues=(port, text))
        if self.path != "/":  # the compound's own node, seen from its parent
            G._try(cmds.vnnNode, self.g, self.path, setPortDefaultValues=(port, text))

    def do_del(self, parts):
        from maya import cmds
        head = parts[0]
        if len(parts) == 1:
            if head not in self.nodes() and head in UI.note_names(self.g, self.path):
                UI.remove_note(self.g, self.path, head)
                return
            local = self.kind(self.require_node(head)) not in ("operator", "library")
            cmds.vnnCompound(self.g, self.path, removeNode=head)
            if local:
                self.settle_ui()
            return
        port = ".".join(parts[1:])
        if head in ("in", "out") and head not in self.nodes():
            if port not in self.compound_ports(inputs=head == "in"):
                raise ValueError("no {} '{}'{}".format("input" if head == "in" else "output", port,
                                                     _suggest(port, self.compound_ports(inputs=head == "in"))))
            cmds.vnnCompound(self.g, self.path, deletePort=port)
            UI.remove_port(self.g, self.path, port)
            return
        node_path = self.require_node(head)
        self._require_input(node_path, port)
        srcs = G.sources(self.g, node_path, port)
        for s in srcs:
            cmds.vnnConnect(self.g, self._abs_src(node_path, s), "{}.{}".format(node_path, port), disconnect=True)
        if port in G.list_ports(self.g, node_path, True) or "." in port:
            if "." in port or _associative(G.node_type(self.g, node_path)):
                G._try(cmds.vnnNode, self.g, node_path, deletePort=port)
                return
        if not srcs:
            raise ValueError("{}.{} isn't connected (to remove its value: {}.{} = default)"
                             .format(head, port, head, port))

    def do_rename(self, old, new):
        from maya import cmds
        if old[0] in ("in", "out") and len(old) == 2 and old[0] not in self.nodes():
            new_name = new[-1]
            if old[1] not in self.compound_ports(inputs=old[0] == "in"):
                raise ValueError("no compound port '{}'".format(".".join(old)))
            clash = E.name_clash(self.g, self.path, new_name, self.nodes)
            if clash:
                raise ValueError(clash + "; pick another name")
            cmds.vnnCompound(self.g, self.path, renamePort=(old[1], new_name))
            UI.rename_port(self.g, self.path, old[1], new_name)
            return
        if len(old) != 1 or len(new) != 1:
            raise ValueError("rename takes a node and its new name (or in.port / out.port)")
        if old[0] not in self.nodes() and old[0] in UI.note_names(self.g, self.path):
            got = UI.rename_note(self.g, self.path, old[0], new[0])
            if not got:
                raise ValueError("Bifrost didn't rename note {} (is '{}' taken?)".format(old[0], new[0]))
            return
        self.require_node(old[0])
        clash = E.name_clash(self.g, self.path, new[0], self.nodes)
        if clash:
            raise ValueError(clash + "; pick another name")
        cmds.vnnCompound(self.g, self.path, renameNode=(old[0], new[0]))
        if new[0] not in self.nodes():
            got = [n for n in self.nodes() if n.startswith(new[0])]
            self.log.append("'{}' was taken: renamed to '{}'".format(new[0], got[-1] if got else "?"))

    def do_group(self, name, members):
        from maya import cmds
        if not members:
            raise ValueError("group needs nodes")
        clash = E.name_clash(self.g, self.path, name, self.nodes)
        if clash:
            raise ValueError(clash + "; pick another name")
        pos = {m: LAYOUT.get_pos(self.g, self.require_node(m)) for m in members}
        kept = {m: self._port_state(self.p(m)) for m in members}
        before = set(self.nodes())
        cmds.vnnCompound(self.g, self.path, create=name, moveNodeIn=members)
        self.settle_ui()
        new = [n for n in self.nodes() if n not in before]
        if not new:
            raise ValueError("Bifrost didn't create the compound")
        comp = self.p(new[0])
        for m, state in kept.items():
            self._restore_ports(self.p(m, comp), state)
        # Boundary inputs are named after the source port ('output'): name them after
        # what they feed inside instead.
        renamed = []
        for port in self.compound_ports(comp, inputs=True):
            io = self.io_for(port, comp, inputs=True)
            dests = G.sources(self.g, io, port)
            if not dests:
                continue
            want = dests[0].split(".", 1)[1].split(".")[0]
            taken = self.compound_ports(comp, True) + self.compound_ports(comp, False)
            if want != port and want not in taken:
                cmds.vnnCompound(self.g, comp, renamePort=(port, want))
                renamed.append("{} -> {}".format(port, want))
        # Outputs are named after their source port, numbered when an input held that
        # name at the time (output1): take the plain name now that it may be free.
        for port in self.compound_ports(comp, inputs=False):
            io = self.io_for(port, comp, inputs=False)
            srcs = G.sources(self.g, io, port)
            if not srcs:
                continue
            want = srcs[0].split(".", 1)[1].split(".")[0]
            taken = self.compound_ports(comp, True) + self.compound_ports(comp, False)
            if want != port and want not in taken:
                cmds.vnnCompound(self.g, comp, renamePort=(port, want))
                renamed.append("{} -> {}".format(port, want))
        placed = [p for p in pos.values() if p]
        if placed:
            LAYOUT.set_pos(self.g, comp, sum(p[0] for p in placed) / len(placed),
                           sum(p[1] for p in placed) / len(placed))
        self.log.append("grouped {} into {}{}".format(", ".join(members), new[0],
                        " (ports renamed: {})".format(", ".join(renamed)) if renamed else ""))

    def do_note(self, name, text, near):
        if near:
            self.require_node(near)
        if name and name in UI.note_names(self.g, self.path):
            UI.set_note(self.g, self.path, name, text)
            if near:
                self.note_spots.append((self.path, name, near))
            return
        if name and name in self.nodes():
            raise ValueError("'{}' is a node, not a note".format(name))
        made = UI.add_note(self.g, self.path, text)
        if name and name != made:
            made = UI.rename_note(self.g, self.path, made, name) or made
        self.note_spots.append((self.path, made, near))
        self.log.append("added note {}".format(made))

    def do_make_editable(self, name):
        from maya import cmds
        comp = self.require_node(name)
        kind = self.kind(comp)
        if kind == "operator":
            raise ValueError("{} is an operator: it has no graph inside to edit".format(name))
        if kind != "library":
            raise ValueError("{} is already a local, editable compound".format(name))
        type_name = G.node_type(self.g, comp)
        cmds.vnnCompound(self.g, comp, setIsReferenced=False)
        if G.is_referenced(self.g, comp):
            raise ValueError("Bifrost didn't make {} editable".format(name))
        self.touched.append(comp)  # shown afterwards: its insides are what gets edited next
        inner = [n for n in self.nodes(comp) if G.is_referenced(self.g, self.p(n, comp))]
        self.log.append("{} is now an editable copy of {} (no longer follows library updates){}"
                        .format(name, type_name, "; still referenced inside it: " + ", ".join(inner)
                                if inner else ""))

    def do_explode(self, name):
        from maya import cmds
        comp = self.require_node(name)
        if self.kind(comp) in ("operator", "library"):
            raise ValueError("{} isn't a local compound".format(name))
        inner = [n for n in self.nodes(comp) if G.node_type(self.g, self.p(n, comp)) != G.IO_TYPE]
        if not inner:  # exploding an empty compound crashes Maya
            cmds.vnnCompound(self.g, self.path, removeNode=name)
            self.log.append("{} was empty: removed it".format(name))
            return
        cpos = LAYOUT.get_pos(self.g, comp)
        inner_pos = {n: LAYOUT.get_pos(self.g, self.p(n, comp)) for n in inner}
        kept = {n: self._port_state(self.p(n, comp)) for n in inner}
        before = set(self.nodes())
        cmds.vnnCompound(self.g, self.path, explode=name)
        self.settle_ui()
        out = [n for n in self.nodes() if n not in before]
        for n in out:
            if n in kept:
                self._restore_ports(self.p(n), kept[n])
        placed = [p for p in inner_pos.values() if p]
        if cpos and placed:  # keep their arrangement, centred where the compound was
            cx = sum(p[0] for p in placed) / len(placed)
            cy = sum(p[1] for p in placed) / len(placed)
            for n in out:
                p = LAYOUT.get_pos(self.g, self.p(n))
                if p:
                    LAYOUT.set_pos(self.g, self.p(n), p[0] - cx + cpos[0], p[1] - cy + cpos[1])
        self.log.append("exploded {}: {}".format(name, ", ".join(out)))

    def _resolve(self, target):
        """A compound path written like cd's: relative, .. or absolute."""
        if target.startswith("/"):
            return G.norm_path(target)
        parts = [x for x in self.path.split("/") if x]
        for piece in target.split("/"):
            if piece == "..":
                parts = parts[:-1]
            elif piece and piece != ".":
                parts.append(piece)
        return "/" + "/".join(parts)

    def _dest(self, target):
        dest = self._resolve(target)
        if dest != "/":
            if G.compound_definition(self.g, dest) is None:
                raise ValueError("{} isn't a compound".format(dest))
            ref = G.inside_referenced(self.g, dest) or (dest if G.is_referenced(self.g, dest) else None)
            if ref:
                raise ValueError(_ref_error(self.g, dest, ref))
        return dest

    def _paste(self, src_graph, src_path, names, dest, keep_inputs):
        """Copy nodes with Bifrost's own copy/paste, restore what pasting resets (values
        set on auto ports, also inside copied compounds) and return {name: copy's name}."""
        from maya import cmds
        have = G.list_nodes(src_graph, src_path)
        for n in names:
            if n not in have or G.node_type(src_graph, G.join_path(src_path, n)) == G.IO_TYPE:
                real = [x for x in have if G.node_type(src_graph, G.join_path(src_path, x)) != G.IO_TYPE]
                raise ValueError("no node '{}' in {}{}".format(n, src_path, _suggest(n, real)))
        states = {n: _deep_state(src_graph, G.join_path(src_path, n)) for n in names}
        pos = {n: LAYOUT.get_pos(src_graph, G.join_path(src_path, n)) for n in names}
        before = set(self.nodes(dest))
        cmds.vnnCopy(src_graph, src_path, sourceNode=names)
        if keep_inputs:
            cmds.vnnPaste(self.g, dest, duplicateSourceInputConnections=True)
        else:
            cmds.vnnPaste(self.g, dest)
        self.flush()
        new = [n for n in self.nodes(dest) if n not in before]
        if len(new) != len(names):
            raise ValueError("Bifrost pasted {} nodes for {}".format(len(new), len(names)))
        made = dict(zip(names, new))  # pasted in the order they were copied
        for n, copy in made.items():
            _restore_deep(self, G.join_path(dest, copy), states[n])
        self._arrange(dest, {made[n]: pos[n] for n in names}, beside=None if dest != src_path or
                      src_graph != self.g else [G.join_path(dest, n) for n in names])
        return made

    def _arrange(self, compound, pos, beside=None):
        """Keep the copies' arrangement: below the originals (beside) or right of what's in
        the compound already."""
        placed = {n: p for n, p in pos.items() if p}
        if not placed:
            return
        x0 = min(p[0] for p in placed.values())
        y0 = min(p[1] for p in placed.values())
        others = {n: p for n, p in LAYOUT.positions(self.g, compound).items()
                  if n not in pos and G.node_type(self.g, self.p(n, compound)) != G.IO_TYPE}
        if beside:
            ys = [LAYOUT.get_pos(self.g, b) for b in beside]
            ys = [p[1] + LAYOUT._height(self.g, b) for p, b in zip(ys, beside) if p]
            x, y = x0, (max(ys) if ys else y0) + 80
        elif others:
            x, y = max(p[0] for p in others.values()) + LAYOUT.DX, min(p[1] for p in others.values())
        else:
            x, y = x0, y0
        for n, p in placed.items():
            LAYOUT.set_pos(self.g, self.p(n, compound), p[0] - x0 + x, p[1] - y0 + y)

    def do_copy(self, names, src, dest):
        src_graph, src_path = self.g, self.path
        if src:
            if ":" in src.split("/", 1)[0]:
                graph_name, src = src.split(":", 1)
                src_graph = G.resolve_graph(graph_name)
                src_path = G.norm_path(src or "/")
            else:
                src_path = self._resolve(src)
            G.list_nodes(src_graph, src_path)  # raises if it doesn't exist
        dest_path = self._dest(dest) if dest else self.path
        here = src_graph == self.g and src_path == dest_path
        made = self._paste(src_graph, src_path, names, dest_path, keep_inputs=here)
        if dest_path != self.path:
            self.touched.append(dest_path)
        self.log.append("copied {}{} as {}{}".format(
            ", ".join(names), "" if src_graph == self.g else " from " + G.short(src_graph),
            ", ".join(made[n] for n in names),
            " (with their inputs)" if here else " into " + dest_path))

    def do_move(self, names, target):
        from maya import cmds
        dest = self._dest(target)
        if dest == "/" or (dest.rsplit("/", 1)[0] or "/") != self.path:
            if self.path != "/" and dest == (self.path.rsplit("/", 1)[0] or "/"):
                raise ValueError(
                    "move only goes into a compound, not out of one. To take nodes out: cd "
                    "{} and `copy <nodes> from {}`, connect the copies, then delete the "
                    "originals (and ports left unused) inside; or explode the compound"
                    .format(dest, self.path))
            raise ValueError("move goes into a compound on this level ({} isn't one); "
                             "cd to its parent first".format(dest))
        dname = dest.rsplit("/", 1)[1]
        if dname in names:
            raise ValueError("can't move {} into itself".format(dname))
        if self.kind(dest) not in ("compound", "for_each", "iterate", "do_while"):
            raise ValueError("{} isn't a local compound".format(dname))
        members = set(names)
        for n in names:
            self.require_node(n)
        incoming, outgoing, internal, from_dest = [], [], [], []
        dest_read = set()  # dest outputs read by nodes that stay
        for n in names:  # what feeds the movers from outside
            path = self.p(n)
            for port in G.list_ports(self.g, path, True):
                for s in G.sources(self.g, path, port):
                    sn = s.split(".", 1)[0]
                    if sn == dname:  # reads dest's output: read its source inside instead
                        from_dest.append((s.split(".", 1)[1], n, port))
                    elif sn not in members:
                        incoming.append((self._abs_src(path, s), n, port))
        for other in self.nodes():  # what the movers feed outside
            if other in members:
                continue
            path = self.p(other)
            for port in G.list_ports(self.g, path, True):
                for s in G.sources(self.g, path, port):
                    sn, sp = s.split(".", 1)
                    if sn == dname:
                        dest_read.add(sp.split(".")[0])
                    if sn in members:
                        (internal if other == dname else outgoing).append((sn, sp, path, port))
        made = self._paste(self.g, self.path, names, dest, keep_inputs=False)
        added = []

        def port_name(base, inputs):
            taken = set(self.compound_ports(dest, True) + self.compound_ports(dest, False))
            return E.unique(base, taken | set(self.nodes(dest)))

        fed = {}
        for src, n, port in incoming:
            if src not in fed:
                ptype = G.port_type(self.g, self.p(n), port) or "auto"
                name = port_name(port.split(".")[0], True)
                self.create_compound_port(dest, name, ptype, True)
                cmds.vnnConnect(self.g, src, "{}.{}".format(dest, name))
                fed[src] = name
                added.append("added in." + name)
            io = self.io_for(fed[src], dest, inputs=True)
            cmds.vnnConnect(self.g, "{}.{}".format(io, fed[src]),
                            "{}.{}".format(self.p(made[n], dest), port))
        sent = {}
        for n, sp, path, port in outgoing:
            key = (n, sp)
            if key not in sent:
                ptype = G.port_type(self.g, self.p(n), sp) or "auto"
                # named after what it feeds (positions), not the mover's port (output)
                base = sp if _associative(G.node_type(self.g, path)) else port
                name = port_name(base.split(".")[0], False)
                self.create_compound_port(dest, name, ptype, False)
                io = self.io_for(name, dest, inputs=False)
                cmds.vnnConnect(self.g, "{}.{}".format(self.p(made[n], dest), sp),
                                "{}.{}".format(io, name))
                sent[key] = name
                added.append("added out." + name)
            cmds.vnnConnect(self.g, "{}.{}".format(dest, sent[key]), "{}.{}".format(path, port))
            self.linked.add((path, port))
        for n, sp, path, port in internal:  # dest.port was fed by a mover: wire inside
            io = self.io_for(port, dest, inputs=True)
            for d in G.sources(self.g, io, port):  # an output port lists its destinations
                cmds.vnnConnect(self.g, "{}.{}".format(self.p(made[n], dest), sp), G.join_path(dest, d))
            cmds.vnnCompound(self.g, dest, deletePort=port)
            UI.remove_port(self.g, dest, port)
            added.append("removed in.{} (now fed inside)".format(port))
        for out_port, n, port in from_dest:
            io = self.io_for(out_port, dest, inputs=False)
            for s in G.sources(self.g, io, out_port):
                cmds.vnnConnect(self.g, G.join_path(dest, s), "{}.{}".format(self.p(made[n], dest), port))
            if out_port not in dest_read and out_port in self.compound_ports(dest, False):
                cmds.vnnCompound(self.g, dest, deletePort=out_port)
                UI.remove_port(self.g, dest, out_port)
                added.append("removed out.{} (now read inside)".format(out_port))
        for n in names:
            cmds.vnnCompound(self.g, self.path, removeNode=n)
        self.touched.append(dest)
        renamed = ["{} as {}".format(n, made[n]) for n in names if made[n] != n]
        self.log.append("moved {} into {}{}{}".format(
            ", ".join(names), dname, " (" + ", ".join(renamed) + ")" if renamed else "",
            "; ports: " + ", ".join(added) if added else ""))
        if G.loop_kind(self.g, dest) == "for_each" and any(a.startswith("added out.") for a in added):
            self.log.append("  note: {} is a for_each, so its outputs are arrays (one element "
                            "per iteration)".format(dname))

    def _port_state(self, node_path):
        """Types and values of a node's unconnected inputs. Moving nodes between compounds
        (group, explode) resets the ones set by command on auto ports: restored after."""
        state = {}
        for port in G.list_ports(self.g, node_path, True):
            if not G.sources(self.g, node_path, port):
                state[port] = (G.port_type(self.g, node_path, port), G.port_value(self.g, node_path, port))
        return state

    def _restore_ports(self, node_path, state):
        from maya import cmds
        ins = set(G.list_ports(self.g, node_path, True))
        for port, (ptype, value) in state.items():
            if port not in ins or G.sources(self.g, node_path, port):
                continue
            if ptype and ptype != "auto" and G.port_type(self.g, node_path, port) != ptype:
                G._try(cmds.vnnNode, self.g, node_path, setPortDataType=(port, ptype))
            if not G.is_empty(value) and not G.same_value(G.port_value(self.g, node_path, port), value):
                G._try(cmds.vnnNode, self.g, node_path, setPortDefaultValues=(port, _raw_value(value, ptype)))

    # ------------------------------------------------------------------ end
    def finish(self):
        from maya import cmds
        for compound, port, is_input, flag, arg, on in self.flags:
            if flag == "group":
                if compound == "/":
                    raise ValueError("@group: the graph's own top-level ports have no groups")
                if on and not arg:
                    raise ValueError('@group needs a name: @group("Offset Params")')
                ports = self.compound_ports(compound, inputs=is_input)
                UI.set_group(self.g, compound, port, arg if on else None, ports)
                continue
            if flag == "feedback":
                if compound == "/":
                    raise ValueError("@feedback goes on a compound's ports, not the graph's own")
                if not is_input or (on and not arg):
                    raise ValueError("write the pair on the input: in.x: T @feedback(x_out)")
                if on and arg not in self.compound_ports(compound, inputs=False):
                    raise ValueError("@feedback({}): {} has no output '{}'".format(arg, compound, arg))
                cmds.vnnCompound(self.g, compound, setPortMetaDataValue=(port, "feedbackPort", arg if on else ""))
                continue
            kind = G.loop_kind(self.g, compound) if compound != "/" else None
            if not kind:
                raise ValueError("@{} needs a loop compound (for_each, iterate, do_while); {} "
                                 "isn't one".format(flag, compound))
            if flag == "state":
                if not is_input or not arg:
                    raise ValueError("write the state pair on the input: in.x: T @state(x_out)")
                if arg not in self.compound_ports(compound, inputs=False):
                    raise ValueError("@state({}): {} has no output '{}'".format(arg, compound, arg))
                cmds.vnnCompound(self.g, compound, setPortMetaDataValue=(port, "statePort", arg if on else ""))
            elif flag in FLAG_KEYS:
                cmds.vnnCompound(self.g, compound, setPortMetaDataValue=(
                    port, FLAG_KEYS[flag], "true" if on else "false"))
            else:
                raise ValueError("unknown flag @{} (use @group(\"name\"), or on loops @target, "
                                 "@limit, @counter, @state(out))".format(flag))
            self.loops_touched.add(compound)
        for compound, names in self.new_nodes.items():
            LAYOUT.place(self.g, compound, names)
        for compound, note, near in self.note_spots:  # nodes have positions now
            UI.place_note(self.g, compound, note, near)
        for loop in self.loops_touched:
            if not G._try(G.list_nodes, self.g, loop):
                continue
            for port in self.compound_ports(loop, inputs=False):
                io = self.io_for(port, loop, inputs=False)
                if not G.sources(self.g, io, port) and G.port_type(self.g, io, port) in ("", "auto"):
                    self.warnings.append("{}: output '{}' is unconnected and untyped; a loop with "
                                         "one doesn't evaluate. Connect it or delete it."
                                         .format(loop, port))


# =========================================================================== helpers

def _raw_value(value, ptype):
    """A value as queryPortDefaultValues returned it, back into setPortDefaultValues form."""
    if isinstance(value, (list, tuple)):
        depth, _scalar, comps = G.type_shape(ptype)
        if len(value) == 1 and not depth and comps == 1:
            return str(value[0])
        return "{" + ", ".join(str(v) for v in value) + "}"
    return str(value)


def _split_ref(ref):
    """'/a/node.port.sub' -> ('/a/node', 'port.sub')."""
    head, _, tail = ref.rpartition("/")
    node, _, port = tail.partition(".")
    return (head + "/" + node) if head else "/" + node, port


_CONSTANT_NAMES = None


def _value_node_type(type_name):
    """'Core::Constants::Math::float3' -> 'Math::float3' for value nodes; None for the
    named constants (pi, e, zero...)."""
    global _CONSTANT_NAMES
    from maya import cmds
    rest = type_name[len("Core::Constants::"):]
    if _CONSTANT_NAMES is None:
        _CONSTANT_NAMES = set(cmds.vnn(nodes=("BifrostGraph", "Core::Constants")) or []) - {"float"}
    if rest in _CONSTANT_NAMES:
        return None
    return rest


def _norm_type(t):
    return (t or "").replace(" ", "")


def _associative(type_name):
    from . import _library as L
    found = L.definition(type_name) if type_name else None
    definition = found[0] if isinstance(found, tuple) else found
    return bool(definition and definition.get("associativity"))


def _suggest(name, options):
    close = difflib.get_close_matches(name, list(options), n=3, cutoff=0.5)
    if close:
        return " (did you mean {}?)".format(", ".join(close))
    if options and len(options) <= 12:
        return " (has: {})".format(", ".join(options))
    return ""


def _suggest_type(type_name, known):
    short = type_name.rsplit("::", 1)[-1]
    by_short = [t for t in known if t.rsplit("::", 1)[-1] == short]
    if by_short:
        return " (did you mean {}?)".format(", ".join(sorted(by_short)[:3]))
    close = difflib.get_close_matches(type_name, list(known), n=3, cutoff=0.6)
    return " (did you mean {}?)".format(", ".join(close)) if close else " (search with find_nodes)"

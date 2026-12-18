"""Graph Editor positions (LayoutPos metadata) for nodes the tools add.

Nodes added by command have no position. New nodes go right of the nodes feeding them,
or left of the ones they feed, at the height of their neighbours, nudged down until they
don't overlap. Nodes the user placed are never moved."""
from . import _graph as G

DX = 300.0   # column spacing
DY = 170.0   # row spacing
W, H = 250.0, 140.0  # rough node size, for overlap checks


def get_pos(graph, node_path):
    from maya import cmds
    value = G._try(cmds.vnnNode, graph, node_path, queryMetaData="LayoutPos")
    if isinstance(value, list):
        value = value[0] if value else None
    try:
        x, y = (float(v) for v in str(value).strip('"').split())
        return x, y
    except (TypeError, ValueError):
        return None


def set_pos(graph, node_path, x, y):
    from maya import cmds
    cmds.vnnNode(graph, node_path, setMetaData=("LayoutPos", "{:.0f} {:.0f}".format(x, y)))


def positions(graph, compound):
    out = {}
    for name in G.list_nodes(graph, compound):
        p = get_pos(graph, G.join_path(compound, name))
        if p:
            out[name] = p
    return out


def neighbours(graph, compound, name):
    """(nodes feeding `name`, nodes fed by it), on this level."""
    path = G.join_path(compound, name)
    srcs, dsts = set(), set()
    for port in G.list_ports(graph, path, True):
        for p in [port] + [port + "." + c for c in G.port_children(graph, path, port)]:
            srcs.update(s.split(".", 1)[0] for s in G.sources(graph, path, p))
    for port in G.list_ports(graph, path, False):
        dsts.update(d.split(".", 1)[0] for d in G.sources(graph, path, port))
    srcs.discard(name)
    dsts.discard(name)
    return srcs, dsts


def place(graph, compound, new_names):
    """Give each new node (in order) a free spot next to its neighbours."""
    if not new_names:
        return
    pos = positions(graph, compound)
    names = set(G.list_nodes(graph, compound))
    new = [n for n in new_names if n in names]
    for n in new:
        pos.pop(n, None)
    for n in new:
        srcs, dsts = neighbours(graph, compound, n)
        sp = [pos[s] for s in srcs if s in pos]
        dp = [pos[d] for d in dsts if d in pos]
        if sp:
            x, y = max(p[0] for p in sp) + DX, sum(p[1] for p in sp) / len(sp)
        elif dp:
            x, y = min(p[0] for p in dp) - DX, sum(p[1] for p in dp) / len(dp)
        elif pos:
            x, y = min(p[0] for p in pos.values()), max(p[1] for p in pos.values()) + DY
        else:
            x, y = 0.0, 0.0
        while any(abs(x - px) < W and abs(y - py) < H for px, py in pos.values()):
            y += DY
        pos[n] = (x, y)
        set_pos(graph, G.join_path(compound, n), x, y)
    _place_io(graph, compound, pos)


def _is_input_node(graph, path):
    """An input node has only outputs (the compound's inputs); one with no ports at all is
    told apart by its name."""
    ins, outs = G.list_ports(graph, path, True), G.list_ports(graph, path, False)
    if ins or outs:
        return bool(outs) and not ins
    return path.rsplit("/", 1)[-1].startswith("input")


def _place_io(graph, compound, pos):
    """A new compound's input and output nodes have no position: put them left and right
    of its contents."""
    io = [n for n in G.list_nodes(graph, compound)
          if n not in pos and G.node_type(graph, G.join_path(compound, n)) == G.IO_TYPE]
    inner = [p for n, p in pos.items()
             if G.node_type(graph, G.join_path(compound, n)) != G.IO_TYPE]
    if not io or not inner:
        return
    y = sum(p[1] for p in inner) / len(inner)
    for n in io:
        path = G.join_path(compound, n)
        is_input = _is_input_node(graph, path)
        x = min(p[0] for p in inner) - DX if is_input else max(p[0] for p in inner) + DX
        set_pos(graph, path, x, y)


# =========================================================================== tidy

COLUMN_GAP = 305.0   # x distance between columns, as the Graph Editor's own layout uses
ROW_GAP = 40.0       # free space between nodes in a column


def _height(graph, node_path):
    """Rough drawn height: a title bar plus a row per port on the busier side."""
    ins, outs = G.list_ports(graph, node_path, True), G.list_ports(graph, node_path, False)
    return 60.0 + 24.0 * max(len(ins), len(outs), 1)


def tidy(graph, compound, names=None):
    """Lay out nodes in columns by data flow: sources left, each node right of everything
    feeding it, rows ordered to keep wires short. names: only these nodes (laid out where
    they are now, as a block); others stay put. Returns {name: (x, y)}."""
    every = G.list_nodes(graph, compound)
    chosen = [n for n in every if names is None or n in names]
    if not chosen:
        return {}
    old = positions(graph, compound)
    is_io = {n: G.node_type(graph, G.join_path(compound, n)) == G.IO_TYPE for n in chosen}
    srcs = {}
    for n in chosen:
        s, _d = neighbours(graph, compound, n)
        srcs[n] = [x for x in s if x in chosen]
    inputs = [n for n in chosen if is_io[n] and _is_input_node(graph, G.join_path(compound, n))]
    outputs = [n for n in chosen if is_io[n] and n not in inputs]

    # Column: longest chain of sources (input nodes first, output nodes last).
    col = {}

    def column(n, seen=()):
        if n in col:
            return col[n]
        if n in inputs:
            col[n] = 0
            return 0
        if n in seen:  # a feedback loop: break it here
            return 0
        c = 1 + max([column(s, seen + (n,)) for s in srcs[n] if s not in outputs] or [0])
        col[n] = c
        return c
    for n in chosen:
        if n not in outputs:
            column(n)
    last = max(col.values() or [0]) + 1
    for n in outputs:
        col[n] = last
    if not inputs:  # nothing in column 0: close the gap
        low = min(col.values())
        col = {n: c - low for n, c in col.items()}

    # Rows: start from the current order, then sort by where the sources sit (two sweeps).
    columns = {}
    for n in sorted(chosen, key=lambda n: (old.get(n, (0, 0))[1], n)):
        columns.setdefault(col[n], []).append(n)
    height = {n: _height(graph, G.join_path(compound, n)) for n in chosen}
    y = {}

    def stack(c):
        top = 0.0
        for n in columns[c]:
            y[n] = top
            top += height[n] + ROW_GAP

    for c in sorted(columns):
        stack(c)
    for _sweep in range(2):
        for c in sorted(columns):
            def centre(n):
                ys = [y[s] + height[s] / 2 for s in srcs[n] if s in y and col[s] < c]
                return sum(ys) / len(ys) if ys else y[n] + height[n] / 2
            columns[c].sort(key=centre)
            # Each node as close to its sources' centre as the nodes above it allow.
            top = None
            for n in columns[c]:
                want = centre(n) - height[n] / 2
                y[n] = want if top is None else max(want, top)
                top = y[n] + height[n] + ROW_GAP

    # Place: a subset keeps its top-left corner; a whole level keeps its own.
    placed = [old[n] for n in chosen if n in old]
    ox = min(p[0] for p in placed) if placed else 0.0
    oy = min(p[1] for p in placed) if placed else 0.0
    shift = oy - min(y.values())
    result = {}
    for n in chosen:
        x, yy = ox + col[n] * COLUMN_GAP, y[n] + shift
        set_pos(graph, G.join_path(compound, n), x, yy)
        result[n] = (x, yy)
    return result

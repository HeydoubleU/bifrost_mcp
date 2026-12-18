"""Graph Editor extras that don't affect evaluation: sticky notes and port groups.

Sticky notes are annotations of a compound: its metadata lists them by name, and each has
`type` "sticky_note", `text` and `coords` ("x y width height"). They read as comments of
the compound level. Backdrops are annotations too, but what they mean depends on which
nodes sit inside their box, so they're left out.

Port groups live in the compound node's `UILayout` metadata: JSON with nested
{"group": name, "items": [...], "unique_id": n} entries around {"port": name} entries.
Renaming or deleting a port by command doesn't update it, so edits here keep it in step.
"""
import json

from . import _graph as G
from . import _layout as LAYOUT

NOTE_COLOR = "#ffe2cc5c"  # the Graph Editor's default sticky note yellow
NEAR = 500.0              # a note this close to a node is said to be about it


# =========================================================================== sticky notes

def _annotations(graph, path, kind):
    from maya import cmds
    out = []
    for name in G._try(cmds.vnnCompound, graph, path, queryMetaDatas=True) or []:
        if G._try(cmds.vnnCompound, graph, path, queryAnnotationMetaDataValue=(name, "type")) == kind:
            out.append(name)
    return out


def note_names(graph, path):
    return _annotations(graph, path, "sticky_note")


def _value(graph, path, name, key):
    from maya import cmds
    return G._try(cmds.vnnCompound, graph, path, queryAnnotationMetaDataValue=(name, key)) or ""


def coords(graph, path, name):
    try:
        x, y, w, h = (float(v) for v in _value(graph, path, name, "coords").split())
        return x, y, w, h
    except ValueError:
        return None


def _gap(a, b):
    """Distance between two boxes (x, y, w, h); 0 when they overlap."""
    dx = max(0.0, b[0] - (a[0] + a[2]), a[0] - (b[0] + b[2]))
    dy = max(0.0, b[1] - (a[1] + a[3]), a[1] - (b[1] + b[3]))
    return (dx * dx + dy * dy) ** 0.5


def _node_boxes(graph, path):
    """{node: (x, y, w, h)}, from positions (top-left corners) and a typical node size."""
    return {n: (p[0], p[1], LAYOUT.W, LAYOUT.H) for n, p in LAYOUT.positions(graph, path).items()}


def notes(graph, path):
    """[(name, text, nearest node or None)]"""
    boxes = _node_boxes(graph, path)
    out = []
    for name in note_names(graph, path):
        c = coords(graph, path, name)
        near = None
        if c and boxes:
            centre = (c[0] + c[2] / 2, c[1] + c[3] / 2)
            near = min(boxes, key=lambda n: (_gap(c, boxes[n]), (
                (boxes[n][0] + LAYOUT.W / 2 - centre[0]) ** 2 + (boxes[n][1] + LAYOUT.H / 2 - centre[1]) ** 2)))
            if _gap(c, boxes[near]) > NEAR:
                near = None
        out.append((name, _value(graph, path, name, "text"), near))
    return out


def _size(text):
    lines = text.splitlines() or [""]
    return min(500.0, max(200.0, 9.0 * max(len(l) for l in lines) + 40)), 35.0 + 22.0 * len(lines)


def _spot(graph, path, near, size, skip=None):
    """A free spot above node `near` (else below it, else left of it), or above everything."""
    boxes = _node_boxes(graph, path)
    for other in note_names(graph, path):  # stay clear of other notes too
        c = coords(graph, path, other)
        if c and other != skip:
            boxes["#" + other] = c
    w, h = size
    if near and near in boxes:
        x, y = boxes[near][0], boxes[near][1]
        others = [b for n, b in boxes.items() if n != near]
        for spot in ((x, y - h - 30), (x, y + LAYOUT.H + 30), (x - w - 30, y)):
            if all(_gap(spot + (w, h), b) > 10 for b in others):
                return spot
        return x, y - h - 30
    if boxes:
        return (min(b[0] for b in boxes.values()), min(b[1] for b in boxes.values()) - h - 50)
    return 0.0, 0.0


def place_note(graph, path, name, near=None):
    from maya import cmds
    size = _size(_value(graph, path, name, "text"))
    x, y = _spot(graph, path, near, size, skip=name)
    cmds.vnnCompound(graph, path, setAnnotationMetaDataValue=(
        name, "coords", "{:.0f} {:.0f} {:.0f} {:.0f}".format(x, y, size[0], size[1])))


def add_note(graph, path, text, near=None):
    from maya import cmds
    before = set(G._try(cmds.vnnCompound, graph, path, queryMetaDatas=True) or [])
    cmds.vnnCompound(graph, path, addStickyNote="")
    new = [n for n in note_names(graph, path) if n not in before]
    if not new:
        raise ValueError("Bifrost didn't add a sticky note")
    name = new[0]
    cmds.vnnCompound(graph, path, setAnnotationMetaDataValue=(name, "color", NOTE_COLOR))
    set_note(graph, path, name, text, near, place=True)
    return name


def set_note(graph, path, name, text, near=None, place=False):
    from maya import cmds
    cmds.vnnCompound(graph, path, setAnnotationMetaDataValue=(name, "text", text))
    size = _size(text)
    old = coords(graph, path, name)
    if place or near or not old:
        x, y = _spot(graph, path, near, size, skip=name)
    else:
        x, y = old[0], old[1]
    cmds.vnnCompound(graph, path, setAnnotationMetaDataValue=(
        name, "coords", "{:.0f} {:.0f} {:.0f} {:.0f}".format(x, y, size[0], size[1])))


def remove_note(graph, path, name):
    from maya import cmds
    cmds.vnnCompound(graph, path, removeAnnotation=name)


def rename_note(graph, path, old, new):
    from maya import cmds
    cmds.vnnCompound(graph, path, renameAnnotation=(old, new))
    names = note_names(graph, path)
    return new if new in names else None


# =========================================================================== port groups

def _read_layout(graph, path):
    from maya import cmds
    raw = G._try(cmds.vnnNode, graph, path, queryMetaData="UILayout")
    raw = raw[0] if isinstance(raw, list) and raw else raw
    try:
        return json.loads(raw) if raw else None
    except ValueError:
        return None


def _write_layout(graph, path, layout):
    from maya import cmds
    cmds.vnnNode(graph, path, setMetaData=("UILayout", json.dumps(layout, indent=4)))


def port_groups(graph, path):
    """{port: "Group/Nested group"} for a compound's grouped ports."""
    layout = _read_layout(graph, path)
    out = {}

    def walk(items, trail):
        for item in items or []:
            if "port" in item and trail:
                out[item["port"]] = "/".join(trail)
            elif "group" in item:
                walk(item.get("items"), trail + [item["group"]])
    if layout:
        walk(layout.get("NodeLayout", {}).get("items"), [])
    return out


def _drop(items, port):
    """Remove a port's entry, and any group left empty by it."""
    out = []
    for item in items:
        if item.get("port") == port:
            continue
        if "group" in item:
            item["items"] = _drop(item.get("items") or [], port)
            if not item["items"]:
                continue
        out.append(item)
    return out


def _ids(items):
    for item in items:
        if "group" in item:
            yield item.get("unique_id", 0)
            yield from _ids(item.get("items") or [])


def set_group(graph, path, port, group, ports):
    """Put a port in group "A/B" (made when missing), or out of any group (group None).
    ports: the compound's ports in order, to start a layout when there is none."""
    if group is not None and not [g for g in group.split("/") if g.strip()]:
        raise ValueError("@group needs a name, e.g. @group(\"Offset Params\")")
    layout = _read_layout(graph, path) or {
        "NodeLayout": {"hideUndeclaredPorts": False, "items": [{"port": p} for p in ports]}}
    node_layout = layout.setdefault("NodeLayout", {})
    items = _drop(node_layout.get("items") or [], port)
    if group is not None:
        next_id = max(list(_ids(items)) or [0]) + 1
        level = items
        for name in [g.strip() for g in group.split("/") if g.strip()]:
            found = next((i for i in level if i.get("group") == name), None)
            if found is None:
                found = {"group": name, "items": [], "unique_id": next_id}
                next_id += 1
                level.append(found)
            level = found.setdefault("items", [])
        level.append({"port": port})
    elif not any(i.get("port") == port for i in items):
        items.append({"port": port})
    node_layout["items"] = items
    _write_layout(graph, path, layout)


def rename_port(graph, path, old, new):
    layout = _read_layout(graph, path)
    if not layout:
        return

    def walk(items):
        for item in items or []:
            if item.get("port") == old:
                item["port"] = new
            walk(item.get("items"))
    walk(layout.get("NodeLayout", {}).get("items"))
    _write_layout(graph, path, layout)


def remove_port(graph, path, port):
    layout = _read_layout(graph, path)
    if not layout:
        return
    node_layout = layout.get("NodeLayout", {})
    node_layout["items"] = _drop(node_layout.get("items") or [], port)
    _write_layout(graph, path, layout)

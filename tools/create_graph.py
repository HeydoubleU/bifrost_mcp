from typing import Annotated, Optional

from . import tool
from . import _evaluate as V
from . import _graph as G


@tool
def create_graph(
        name: Annotated[str, "Name for the graph's transform; its shape is <name>Shape. A "
                             "taken name gets a number."] = "bifrostGraph",
        template: Annotated[Optional[str], "Start from an example graph in the Bifrost "
                                           "library, e.g. '/Scatter Pack/basic_scatter_example'. "
                                           "'?' lists the categories; '?word' the examples "
                                           "whose path has the word, e.g. '?particles'."] = None):
    """Create a new Bifrost graph in the scene, empty or from a library example graph.
    Build it with edit_graph (graph=<the shape this returns>); results reach Maya through
    graph outputs (set_graph_output, create_maya_geometry) or the viewport via terminals."""
    from maya import cmds
    if template and template.startswith("?"):
        return _listing(template[1:].strip())
    if template:
        type_names = _template_types(template)
        before = set(_shapes())
        for type_name in type_names:
            try:
                cmds.bifrostGraph(importGraphAsShape=type_name)
                break
            except RuntimeError:
                continue
        new = [s for s in _shapes() if s not in before]
        if not new:
            raise ValueError("Bifrost didn't create a graph from " + template)
        transform = cmds.listRelatives(new[0], parent=True, fullPath=True)[0]
        transform = cmds.rename(transform, name)
        shape = cmds.listRelatives(transform, shapes=True, fullPath=True)[0]
        shape = cmds.ls(cmds.rename(shape, transform.split("|")[-1] + "Shape"), long=True)[0]
    else:
        shape = G.create_graph(name)
    V.ensure_sync(shape)
    lines = ["Created graph {} ({}){}.".format(
        G.short(shape), shape, " from " + template if template else "")]
    if template:
        from .get_graph import _read
        lines += [""] + _read(shape, "/", 1, G.editor_view(), top=True)
    else:
        lines.append("It's empty: add nodes with edit_graph(graph='{}', path='/', ...).".format(
            G.short(shape)))
    return "\n".join(lines)


def _listing(word):
    """Example graphs whose path has `word`, or the categories with their counts."""
    from maya import cmds
    known = sorted(cmds.bifrostGraph(listGraphs=True) or [])
    if word:
        hits = [t for t in known if word.lower() in t.lower()]
        if not hits:
            return "No example graph has '{}' in its path; template='?' lists the categories.".format(word)
        return "Example graphs matching '{}':\n".format(word) + "\n".join(hits)
    counts = {}
    for t in known:
        cat = t.strip("/").rsplit("/", 1)[0] if "/" in t.strip("/") else "(top)"
        counts[cat] = counts.get(cat, 0) + 1
    return ("Example graph categories (template='?<word>' lists the examples, e.g. "
            "'?particles'):\n" +
            "\n".join("{} ({})".format(c, n) for c, n in counts.items()))


def _template_types(template):
    """Library type names to import for a template given as listed ('/Scatter Pack/x') or
    as a type ('Graphs::Scatter::x'). The listing's folders aren't the type's namespace,
    so match on the name, preferring the Graphs:: namespace."""
    from maya import cmds
    from . import _library as L
    if "::" in template:
        return [template]
    known = cmds.bifrostGraph(listGraphs=True) or []
    if template not in known:
        close = [t for t in known if template.strip("/").lower() in t.lower()]
        raise ValueError("no library graph '{}'{}".format(
            template, "; did you mean: " + ", ".join(close[:8]) if close else
            " (template='?' lists the categories, '?word' searches)"))
    name = template.rstrip("/").split("/")[-1]
    found = [k for k in L.index() if k.split("::")[-1] == name]
    found.sort(key=lambda k: not k.startswith("Graphs::"))
    if not found:
        raise ValueError("can't find the library type of " + template)
    return found


def _shapes():
    from ._util import GRAPH_TYPES, ls_type
    return [n for t in GRAPH_TYPES for n in ls_type(t)]

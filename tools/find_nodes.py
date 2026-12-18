import re
from typing import Annotated, Optional

from . import tool
from . import _library

SUMMARY_CHARS = 110


def all_types(include_internal=False):
    """Every node type Bifrost can create, as 'Namespace::name' (from Bifrost itself, so
    built-in nodes and installed packs are all there)."""
    from maya import cmds
    types = []
    for ns in cmds.vnn(libraries="BifrostGraph") or []:
        if not ns or (not include_internal and "Internal" in ns.split("::")):
            continue
        try:
            names = cmds.vnn(nodes=("BifrostGraph", ns)) or []
        except RuntimeError:
            continue
        types += ["{}::{}".format(ns, n) for n in names]
    return types


def _words(text):
    return [w for w in re.split(r"[^a-z0-9]+", text.lower()) if w]


def _summary(type_name):
    """First sentence of the node's documentation, or ""."""
    path = _library.documentation_path(type_name)
    if not path:
        return ""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError:
        return ""
    for para in re.split(r"\n\s*\n", text):
        para = " ".join(para.split())
        if para and not para.startswith(("#", "!", "<", "|", "`")):
            para = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", para).replace("`", "").replace("*", "")
            sentence = re.split(r"(?<=[.!?])\s", para, 1)[0]
            return sentence if len(sentence) <= SUMMARY_CHARS else sentence[:SUMMARY_CHARS - 3] + "..."
    return ""


@tool(read_only=True)
def find_nodes(
        query: Annotated[str, "Words to look for in node names, e.g. 'scatter points' or "
                              "'noise field'. Empty: list the namespace."] = "",
        namespace: Annotated[Optional[str], "Only nodes in this namespace (and below), "
                                            "e.g. 'Modeling::Points'."] = None,
        limit: Annotated[int, "Most results to return."] = 25,
        include_internal: Annotated[bool, "Include nodes in Internal namespaces."] = False):
    """Search the Bifrost node library (built-in nodes and installed packs) by name.

    Returns type names with the first sentence of their docs. Then get_node_signature
    (with the type name) gives the ports, and get_node_docs the full documentation.
    To search a graph in the scene instead, use find_in_graph."""
    words = _words(query)
    ns = (namespace or "").strip(":")
    scored = []
    for t in all_types(include_internal):
        if ns and not (t.startswith(ns + "::")):
            continue
        space, _, name = t.rpartition("::")
        name_words, space_words = _words(name), _words(space)
        if not all(any(w in nw for nw in name_words + space_words) for w in words):
            continue
        # Best: query words are whole words of the name; then parts of the name; then namespace.
        score = sum(3 if w in name_words else 2 if any(w in nw for nw in name_words) else 1
                    for w in words)
        scored.append((-score, len(name), t))
    scored.sort()
    if not scored:
        return "No nodes match{}{}.".format(" '{}'".format(query) if query else "",
                                            " in " + ns if ns else "")
    lines = ["{} node{} match{}:".format(len(scored), "" if len(scored) == 1 else "s",
                                         "es" if len(scored) == 1 else "")]
    for _s, _n, t in scored[:max(1, limit)]:
        summary = _summary(t)
        lines.append(t + ("  - " + summary if summary else ""))
    if len(scored) > limit:
        lines.append("... {} more; narrow the query or set namespace.".format(len(scored) - limit))
    return "\n".join(lines)

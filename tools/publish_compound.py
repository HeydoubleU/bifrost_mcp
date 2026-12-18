import json
import os
import re
from typing import Annotated, Optional

from . import tool
from . import _graph as G
from . import _library as L

DOC_META = "documentation"  # compound metadata: the .md file, relative to the .json


@tool
def publish_compound(
        compound: Annotated[str, "Local compound to publish, e.g. 'sort_values' or "
                                 "'/tools/sort_values'."],
        namespace: Annotated[str, "Where it goes in the library, PascalCase parts: "
                                  "'Studio::Array'."],
        name: Annotated[Optional[str], "Node name, snake_case. Default: the compound's "
                                       "name."] = None,
        folder: Annotated[Optional[str], "Library folder to publish into. Default: the "
                                         "user's Bifrost library (Maya loads it at start)."] = None,
        file: Annotated[Optional[str], "Exact .json path, instead of <folder>/<namespace "
                                       "parts>/<name>.json."] = None,
        overload: Annotated[bool, "Add this as another overload of an already published "
                                  "node with the same name and ports but other port types."] = False,
        doc: Annotated[Optional[str], "Write a documentation page (markdown) linked from "
                                      "the node: its text, or '' for an empty page to fill "
                                      "in later. Default: none."] = None,
        doc_file: Annotated[Optional[str], "The page's path relative to the .json. "
                                           "Default: <name>.md next to it."] = None,
        keep_local: Annotated[bool, "Leave the compound in the graph local. Default: it "
                                    "becomes an instance of the published node."] = False,
        graph: Annotated[Optional[str], "Graph node. Default: the graph open in the Graph "
                                        "Editor."] = None):
    """Publish a local compound to the node library, as <namespace>::<name>.

    Files go in the user's library, one folder per namespace part
    (Studio::Array::sort_values -> <library>/Studio/Array/sort_values.json), unless the
    user says otherwise. Publishing a node again replaces it, and every instance of it,
    in every open graph, updates at once. Overloads are versions of one node with the
    same port names but other port types (a sort for floats, vectors, strings); their
    insides can differ completely. Before publishing, check the compound compiles and
    its ports are named and grouped as users should see them; values on its inputs
    become the node's defaults."""
    from maya import cmds
    g = G.resolve_graph(graph)
    path = G.resolve_path(g, compound)
    if path == "/":
        raise ValueError("publish a compound inside the graph, not the graph itself")
    if G.compound_definition(g, path) is None or G.is_referenced(g, path) or \
            G.inside_referenced(g, path):
        raise ValueError("{} isn't a local compound: only local compounds can be published"
                         .format(path))
    node = path.rsplit("/", 1)[-1]
    name = name or node
    namespace = namespace.strip(":")
    if not re.match(r"^[A-Za-z_]\w*(::[A-Za-z_]\w*)*$", namespace):
        raise ValueError("namespace '{}': write it as Part::Part".format(namespace))
    if not re.match(r"^[A-Za-z_]\w*$", name):
        raise ValueError("name '{}': letters, digits and _ only".format(name))
    type_name = "{}::{}".format(namespace, name)
    notes = []
    if any(not p[0].isupper() for p in namespace.split("::")):
        notes.append("Namespaces are usually PascalCase (Studio::Array).")
    if name != name.lower():
        notes.append("Node names are usually snake_case (sort_values).")

    if file:
        target = os.path.abspath(os.path.expanduser(file))
    else:
        root = os.path.abspath(os.path.expanduser(folder)) if folder else L.user_library()
        target = os.path.join(root, *namespace.split("::")) + os.sep + name + ".json"
    target = os.path.normpath(target)
    if not target.lower().endswith(".json"):
        raise ValueError("file must be a .json path")

    # One node lives in one file: refuse to start a second definition elsewhere.
    elsewhere = [f for f in L.files_of(type_name) if os.path.normcase(os.path.abspath(f))
                 != os.path.normcase(target)]
    if elsewhere:
        raise ValueError("{} is already published in {}: publish to that file (file=...) to "
                         "update it, or pick another name".format(type_name, elsewhere[0]))
    ports = _ports_of(g, path)
    existing = _published(target, type_name)
    action = _check_signature(type_name, ports, existing, overload)
    fixed = _identity_defaults(g, path, ports)
    if fixed:
        notes.append("Gave {} an identity default: {} all zeros, which isn't a usable "
                     "transform (inputs that were connected never got a value).".format(
                         ", ".join(fixed), "it was" if len(fixed) == 1 else "they were"))

    if doc is not None:
        rel = (doc_file or name + ".md").replace("\\", "/")
        cmds.vnnCompound(g, path, setMetaData=(DOC_META, rel))
    else:  # overloads share one page: keep the link the published versions have
        linked = [_meta(e, DOC_META) for e in existing if _meta(e, DOC_META)]
        if linked:
            cmds.vnnCompound(g, path, setMetaData=(DOC_META, linked[0]))
    os.makedirs(os.path.dirname(target), exist_ok=True)
    before = os.path.getmtime(target) if os.path.exists(target) else None
    # The last argument (overloadable) stays False: with it, publishing still adds new
    # overloads and replaces same-typed ones, while True makes Bifrost refuse some
    # republishes (it returns False and writes nothing).
    ok = cmds.vnnCompound(g, path, publish=(target.replace("\\", "/"), namespace, name, False))
    written = os.path.exists(target) and os.path.getmtime(target) != before
    if not ok or not written or not any(_same_types(ports, c) for c in _published(target, type_name)):
        raise ValueError("Bifrost didn't write {} to {}; nothing was published".format(
            type_name, target))
    lines = [action.format(type_name, target)]

    if doc is not None:
        page = os.path.normpath(os.path.join(os.path.dirname(target), rel))
        if doc or not os.path.exists(page):
            os.makedirs(os.path.dirname(page), exist_ok=True)
            with open(page, "w", encoding="utf-8") as f:
                f.write(doc if doc else "# {}\n".format(name))
        lines.append("Documentation: {} (linked from the node)".format(page))

    L.refresh()
    if not keep_local:
        cmds.bifrostGraph(g, replaceNodes=type_name, nodes=[path], newName=node)
        if G.is_referenced(g, path) and G.node_type(g, path) == type_name:
            lines.append("{} in the graph is now an instance of {}.".format(node, type_name))
        else:
            lines.append("Couldn't turn {} into an instance of {}; it stays local.".format(
                node, type_name))
    if not _in_library(target):
        notes.append("{} isn't in a library folder Maya loads: the node works in this "
                     "session only, until that folder is added to a library config."
                     .format(os.path.dirname(target)))
    used = _instances(type_name)
    if action.startswith("Republished") and used:
        lines.append("Updated instances: " + ", ".join(used))
    return "\n".join(lines + notes)


@tool(read_only=True)
def delete_published(
        node_type: Annotated[str, "The published node to delete, e.g. 'Studio::Array::sort_values'."],
        doc: Annotated[bool, "Also delete its documentation page."] = True):
    """Delete a published compound's files. The user confirms in a dialog in Maya, which
    lists the files; nothing is deleted otherwise. Bifrost keeps the node loaded until
    Maya restarts; after that, graphs using it can't find it. To change a published
    node, publish it again instead: that updates it in place."""
    from maya import cmds
    files = L.files_of(node_type)
    if not files:
        raise ValueError("no published node {} in the libraries".format(node_type))
    install = os.path.normcase(os.path.abspath(os.environ.get("BIFROST_LOCATION", "") or "\0"))
    doomed = []
    for f in files:
        if os.path.normcase(os.path.abspath(f)).startswith(install):
            raise ValueError("{} comes with Bifrost ({}): not deleting it".format(node_type, f))
        try:
            with open(f, encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError) as e:
            raise ValueError("can't read {}: {}".format(f, e))
        others = sorted({c.get("name") for c in data.get("compounds", [])} - {node_type})
        if others or data.get("types"):
            raise ValueError("{} also defines {}: delete it by hand if that's intended".format(
                f, ", ".join(others) or "types"))
        doomed.append(f)
        if doc:
            for c in data.get("compounds", []):
                page = _meta(c, DOC_META)
                if page:
                    page = os.path.normpath(os.path.join(os.path.dirname(f), page))
                    if os.path.isfile(page) and page not in doomed:
                        doomed.append(page)
    used = _instances(node_type)
    message = "Delete these files of {}?\n\n{}\n\n{}It stays loaded until Maya restarts.".format(
        node_type, "\n".join(doomed),
        "Used in: {}. Those graphs won't find it after a restart.\n\n".format(", ".join(used))
        if used else "")
    answer = cmds.confirmDialog(title="Delete published compound", message=message,
                                button=["Delete", "Cancel"], defaultButton="Cancel",
                                cancelButton="Cancel", dismissString="Cancel", icon="warning")
    if answer != "Delete":
        return "The user cancelled: nothing was deleted."
    gone = []
    for f in doomed:
        os.remove(f)
        gone.append(f)
        _prune_empty(os.path.dirname(f))
    L.refresh()
    return "Deleted (the user confirmed):\n{}\nBifrost keeps {} loaded until Maya restarts.".format(
        "\n".join(gone), node_type)


# --------------------------------------------------------------------------- helpers

def _ports_of(g, path):
    """[(name, direction, type)] of a local compound."""
    from maya import cmds
    d = json.loads(cmds.bifrostGraph(g, getCompoundDefinition=path))
    return [(p["portName"], p["portDirection"], _ptype(p)) for p in d.get("ports", [])]


IDENTITY = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]


def _identity_defaults(g, path, ports):
    """Matrix inputs whose default is all zeros (never set, as when connected) get the
    identity, as library nodes have. Returns the ports changed."""
    from maya import cmds
    from . import _graph as G
    from . import _values as VAL
    changed = []
    for port, direction, ptype in ports:
        if direction != "input" or ptype not in ("Math::float4x4", "Math::double4x4"):
            continue
        value = G.port_value(g, path, port)
        try:
            nums = [float(x) for x in re.findall(r"-?[\d.]+(?:e-?\d+)?", str(value))]
        except ValueError:
            continue
        if nums and not any(nums):
            text = VAL.value_string(IDENTITY, ptype)
            cmds.vnnCompound(g, path, setPortDefaultValues=(port, text))
            G._try(cmds.vnnNode, g, path, setPortDefaultValues=(port, text))
            changed.append(port)
    return changed


def _ptype(port):
    """A port's type; published files leave it out for auto ports."""
    return port.get("portType") or "auto"


def _published(target, type_name):
    if not os.path.isfile(target):
        return []
    with open(target, encoding="utf-8") as f:
        data = json.load(f)
    return [c for c in data.get("compounds", []) if c.get("name") == type_name]


def _same_types(ports, entry):
    theirs = {(p["portName"], p["portDirection"]): _ptype(p) for p in entry.get("ports", [])}
    return all(theirs.get((n, d)) == t for n, d, t in ports) and len(theirs) == len(ports)


def _check_signature(type_name, ports, existing, overload):
    if not existing:
        return "Published {} to {}"
    names = {(n, d) for n, d, _t in ports}
    for entry in existing:
        theirs = {(p["portName"], p["portDirection"]) for p in entry.get("ports", [])}
        if theirs != names:
            raise ValueError(
                "{}'s published ports are {}; this compound has {}. Overloads share port "
                "names and directions (only types differ). Rename ports to match, or "
                "publish under another name.".format(
                    type_name, _fmt(theirs), _fmt(names)))
    if any(_same_types(ports, e) for e in existing):
        return "Republished {} to {} (replacing the version with these port types)"
    if not overload:
        raise ValueError(
            "{} is published with other port types ({}). Publishing this adds an overload "
            "beside it: pass overload=True if that's intended. To change the published "
            "version's types instead, delete it (delete_published) and publish again."
            .format(type_name, "; ".join(_types(e) for e in existing)))
    return "Published a new overload of {} to {}"


def _fmt(ports):
    return ", ".join("{} {}".format("in" if d == "input" else "out", n) for n, d in sorted(ports))


def _types(entry):
    return ", ".join("{}: {}".format(p["portName"], _ptype(p)) for p in entry.get("ports", []))


def _meta(entry, key):
    for m in entry.get("metadata", []):
        if m.get("metaName") == key:
            return m.get("metaValue")
    return None


def _in_library(target):
    t = os.path.normcase(os.path.abspath(target))
    roots = {os.path.normcase(os.path.abspath(L.user_library()))}
    roots |= {os.path.normcase(os.path.abspath(os.path.dirname(f))) for f in L.library_files()}
    return any(t.startswith(r + os.sep) or os.path.dirname(t) == r for r in roots)


def _instances(type_name):
    """'graph:/path' of nodes of this type in the scene's graphs."""
    from maya import cmds
    from ._util import GRAPH_TYPES, ls_type
    out = []
    for t in GRAPH_TYPES:
        for g in ls_type(t):
            for p in G._try(cmds.bifrostGraph, g, findNodes=type_name, skipReferencedCompounds=False) or []:
                out.append("{}:{}".format(G.short(g), p))
    return out


def _prune_empty(folder):
    """Remove folders the deletion left empty, up to the library root."""
    root = os.path.normcase(os.path.abspath(L.user_library()))
    while folder and os.path.normcase(os.path.abspath(folder)).startswith(root + os.sep):
        try:
            os.rmdir(folder)  # only succeeds when empty
        except OSError:
            return
        folder = os.path.dirname(folder)

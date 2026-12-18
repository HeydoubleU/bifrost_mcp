import json
import os
from typing import Annotated, Any, Optional

from . import tool
from . import _edit as E
from . import _graph as G
from . import _values as VAL

MAX_INLINE = 100   # elements stored in the graph; past this, values go to a .npy file
READ_NUMPY = "File::NumPy::read_NumPy"
NUMPY_SCALARS = {"float": "float32", "double": "float64", "int": "int32", "long": "int64"}


@tool
def add_value(
        values: Annotated[Any, "The value as JSON: a number, bool, string, or a list. A list "
                               "of 2-4 numbers is a vector (Math::float3...); a list of such "
                               "lists is an array of vectors; any other list of numbers is "
                               "an array. Matrices: 16 numbers in Maya's order (translation "
                               "at 12-14), and give `type`. Leave out when using `python`."] = None,
        type: Annotated[Optional[str], "Bifrost type, e.g. 'float', 'Math::float3', "
                                       "'array<Math::float3>', 'array<string>', "
                                       "'Math::float4x4'. Default: worked out from the value."] = None,
        python: Annotated[Optional[str], "Instead of `values`: Python run in Maya (cmds and "
                                         "np = numpy available) that sets `result` to a list "
                                         "or numpy array, for data that comes from the scene "
                                         "or is computed, e.g. mesh points. numpy shapes: "
                                         "(N,) array, (N, 3) array of float3, (N, 4, 4) "
                                         "array of float4x4."] = None,
        name: Annotated[Optional[str], "Node name. Default: 'value' or 'read_NumPy'."] = None,
        connect_to: Annotated[Optional[list[str]], "Input ports to feed, 'node.port' in the "
                                                   "same compound."] = None,
        path: Annotated[Optional[str], "Compound to add it in ('/' = top level). Default: the "
                                       "compound the user is viewing."] = None,
        max_inline: Annotated[int, "Most elements stored in the graph itself."] = MAX_INLINE,
        graph: Annotated[Optional[str], "Graph node. Default: the graph open in the Graph "
                                        "Editor."] = None):
    """Add a constant: a value node, or for long arrays a NumPy file read into the graph.

    For a single port, setting its value directly is simpler; use a value node when the
    value is used in several places or should stand apart for the user to find and edit.
    Up to `max_inline` elements are stored in the graph, where the user can see and edit
    each one. Longer numeric arrays are written to a .npy file in a '<scene>_bifrost_data'
    folder next to the scene (the scene must be saved) and read with read_NumPy; undo
    removes the node but not the file."""
    from maya import cmds
    g = G.resolve_graph(graph)
    compound = G.resolve_path(g, path)
    G.list_nodes(g, compound)  # raises if it isn't a compound
    if python is not None:
        data = _run(python)
    elif values is not None:
        data = values
    else:
        raise ValueError("give `values` or `python`")
    data, type_name = _normalize(data, type)
    depth, scalar, comps = G.type_shape(type_name)
    if scalar is None:
        raise ValueError("{}: only numbers, vectors, matrices, bools and strings (and arrays "
                         "of them) can be values".format(type_name))
    count = len(data) if depth else 1
    VAL.check_count(data, type_name)
    to_file = depth == 1 and count > max_inline and scalar in NUMPY_SCALARS
    lines = []
    with E.bracket(g):
        if to_file:
            file_path = _write_npy(g, name or "data", data, scalar, comps)
            node = E.add_node(g, compound, READ_NUMPY)
            node_path = G.join_path(compound, node)
            cmds.vnnNode(g, node_path, setPortDataType=("type", type_name))
            cmds.vnnNode(g, node_path, setPortDefaultValues=("file_path", file_path))
            out_port = "data"
            node = _rename(g, compound, node, name)
            lines.append("Added {} '{}' in {}: {} elements of {} from {}".format(
                READ_NUMPY.split("::")[-1], node, compound, count,
                type_name[6:-1], file_path))
        else:
            node = _add_constant(g, compound, type_name)
            cmds.vnnNode(g, G.join_path(compound, node),
                         setPortDefaultValues=("value", VAL.value_string(data, type_name)))
            out_port = "output"
            node = _rename(g, compound, node, name)
            lines.append("Added value node '{}' ({}{}) in {}, stored in the graph.".format(
                node, type_name, ", {} elements".format(count) if depth else "", compound))
            if depth == 1 and count > max_inline:
                lines.append("({} can't go in a NumPy file, so all {} elements are in the "
                             "graph.)".format(type_name, count))
        if not connect_to:
            lines.append("Read it from {}.{}.".format(node, out_port))
        for target in connect_to or []:
            dst = target if target.startswith("/") else G.join_path(compound, target)
            try:
                cmds.vnnConnect(g, E.port_ref(compound, node, out_port), dst)
                lines.append("{}.{} -> {}".format(node, out_port, target))
            except RuntimeError as e:
                lines.append("Could not connect to {}: {}".format(target, str(e).strip()))
    lines += E.compile_report(g)
    return "\n".join(lines)


# --------------------------------------------------------------------------- values

def _run(code):
    from maya import cmds
    import numpy as np
    scope = {"cmds": cmds, "np": np}
    exec(compile(code, "<add_value>", "exec"), scope)
    if "result" not in scope:
        raise ValueError("the python code must set `result`")
    return scope["result"]


def _normalize(data, type_name):
    """(data as nested Python lists, its Bifrost type)."""
    try:
        import numpy as np
    except ImportError:
        np = None
    if np is not None and isinstance(data, np.ndarray):
        if type_name is None:
            type_name = _numpy_type(data)
        data = data.tolist()
    elif np is not None and isinstance(data, np.generic):
        data = data.item()
    if type_name is None:
        type_name = VAL.infer(data)
    return data, type_name


def _numpy_type(arr):
    kind = arr.dtype.kind
    scalar = {"f": "float", "i": "long", "u": "long", "b": "bool"}.get(kind)
    if scalar is None:
        raise ValueError("numpy dtype {} isn't supported; give `type`".format(arr.dtype))
    if arr.ndim == 1:
        return "array<{}>".format(scalar)
    if arr.ndim == 2 and 2 <= arr.shape[1] <= 4 and scalar != "bool":
        return "array<Math::{}{}>".format(scalar, arr.shape[1])
    if arr.ndim == 3 and arr.shape[1] == arr.shape[2] and 2 <= arr.shape[1] <= 4 and scalar != "bool":
        return "array<Math::{0}{1}x{1}>".format(scalar, arr.shape[1])
    raise ValueError("can't tell the type of a numpy array of shape {}; give `type`".format(arr.shape))












# --------------------------------------------------------------------------- nodes and files

def _add_constant(g, compound, type_name):
    from maya import cmds
    before = set(G.list_nodes(g, compound))
    cmds.vnnCompound(g, compound, addNode="BifrostGraph,Core::Constants," + type_name)
    new = [n for n in G.list_nodes(g, compound) if n not in before]
    if not new:
        raise ValueError("could not add a value node of type {}".format(type_name))
    return new[0]


def _rename(g, compound, node, name):
    from maya import cmds
    if not name or name == node:
        return node
    taken = set(G.list_nodes(g, compound)) - {node}
    new = E.unique(name, taken)
    cmds.vnnCompound(g, compound, renameNode=(node, new))
    return new


def _write_npy(g, name, data, scalar, comps):
    from maya import cmds
    import numpy as np
    scene = cmds.file(q=True, sceneName=True)
    if not scene:
        raise ValueError("Save the scene first: long arrays are written to a .npy file "
                         "next to it, and an unsaved scene has no folder.")
    folder = os.path.join(os.path.dirname(scene),
                          os.path.splitext(os.path.basename(scene))[0] + "_bifrost_data")
    os.makedirs(folder, exist_ok=True)
    stem = "{}_{}".format(G.short(g), name)
    path, i = os.path.join(folder, stem + ".npy"), 1
    while os.path.exists(path):
        path, i = os.path.join(folder, "{}{}.npy".format(stem, i)), i + 1
    arr = np.asarray(data, dtype=NUMPY_SCALARS[scalar])
    flat = arr.reshape(len(data), -1) if comps > 1 else arr.reshape(len(data))
    if comps > 1 and flat.shape[1] != comps:
        raise ValueError("each element needs {} numbers, got {}".format(comps, flat.shape[1]))
    np.save(path, flat)
    return path.replace("\\", "/")

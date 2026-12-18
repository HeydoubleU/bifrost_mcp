"""Python values <-> Bifrost port values: type inference and the strings
vnnNode setPortDefaultValues takes. Shared by add_value and edit_graph."""
import json

from . import _graph as G


def is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def infer(v, tuples=False):
    """The Bifrost type of a Python value. A list of 2-4 numbers is a vector, a list of
    such lists an array of vectors, any other list of numbers an array.
    tuples: the value comes from code that writes vectors as tuples and arrays as lists
    (edit_graph), so a list is always an array: [0.1, 0.2] is array<float>, not float2."""
    if tuples and isinstance(v, list) and v:
        if all(isinstance(x, list) for x in v):
            inner = {infer(x, True) for x in v}
            if len(inner) == 1:
                return "array<{}>".format(inner.pop())
            raise ValueError("the arrays in {} hold different types".format(json.dumps(v)))
        if all(is_num(x) for x in v) and not all(isinstance(x, bool) for x in v):
            return "array<long>" if all(isinstance(x, int) for x in v) else "array<float>"
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, int):
        return "long"
    if isinstance(v, float):
        return "float"
    if isinstance(v, str):
        return "string"
    if isinstance(v, (list, tuple)) and v:
        if all(is_num(x) for x in v):
            if 2 <= len(v) <= 4:
                return "Math::float{}".format(len(v))
            return "array<long>" if all(isinstance(x, int) for x in v) else "array<float>"
        if all(isinstance(x, str) for x in v):
            return "array<string>"
        if all(isinstance(x, bool) for x in v):
            return "array<bool>"
        if all(isinstance(x, (list, tuple)) and x and all(is_num(c) for c in x) for x in v):
            sizes = {len(x) for x in v}
            if len(sizes) == 1 and 2 <= min(sizes) <= 4:
                return "array<Math::float{}>".format(min(sizes))
    raise ValueError("can't tell the type of {}; give the type".format(json.dumps(v)))


def flat(v):
    if isinstance(v, (list, tuple)):
        out = []
        for x in v:
            out.extend(flat(x))
        return out
    return [v]


def check_count(data, type_name):
    """A wrong number of components leaves a Bifrost array empty: refuse it up front."""
    depth, scalar, comps = G.type_shape(type_name)
    if scalar in (None, "string") or depth > 1:
        return
    count = len(data) if depth and isinstance(data, (list, tuple)) else 1
    n = len(flat(data))
    if n != count * comps:
        raise ValueError("{} needs {} number(s) per element; got {} for {} element(s)"
                         .format(type_name, comps, n, count))


def _scalar(x, scalar):
    if scalar == "bool":
        return "1" if x else "0"
    if scalar in ("float", "double"):
        x = float(x)
        return str(int(x)) if x.is_integer() and abs(x) < 1e15 else repr(x)
    return str(int(x))


def value_string(data, type_name):
    """The string setPortDefaultValues takes for `data` on a port of `type_name`: elements
    flattened to their components ('{1, 0, 0, 0, 1, 0}' for two float3), one {...} per
    inner array of a nested array."""
    depth, scalar, _comps = G.type_shape(type_name)
    if scalar is None:
        raise ValueError("values of type {} can't be set as text".format(type_name))
    if depth > 2:
        raise ValueError("arrays nested more than two deep can't be set as a value")
    if depth and not isinstance(data, (list, tuple)):
        data = [data]
    check_count(data, type_name)
    if scalar == "string":
        if depth == 0:
            return str(data)
        return "{" + ", ".join(json.dumps(str(s)) for s in flat(data)) + "}"
    if depth == 2:
        return "{" + ", ".join("{" + ", ".join(_scalar(x, scalar) for x in flat(row)) + "}"
                               for row in data) + "}"
    items = flat(data)
    text = ", ".join(_scalar(x, scalar) for x in items)
    return "{" + text + "}" if depth or len(items) > 1 else text

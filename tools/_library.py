"""The Bifrost node library on disk: which JSON file defines each compound/operator type,
its definition, and its documentation file.

Library locations come from Bifrost's own config files ($BIFROST_LIB_CONFIG_FILES), so
Autodesk's library and any installed packs are covered. The name index is built lazily on
first use (about half a second). Users publish compounds during a session, so cached
results are dropped when their file changes, and the index is rebuilt when a type is
missing and a library folder has changed since it was built.
"""
import json
import os
import re
import time

DOC_LANGUAGES = ("ENU", "en", "en_US")

_index = None        # type name -> json file (the first that defines it)
_all_files = None    # type name -> every json file that defines it (overloads may be split)
_definitions = {}    # type name -> (definition dict, json file)
_tables = {}         # json file -> {type name: [overload, ...]}
_mtimes = {}         # json file -> modification time when it was read
_folders = {}        # library folder -> modification time when the index was built
_folders_checked = 0.0

_NAME_RX = re.compile(r'"name"\s*:\s*"([A-Za-z_]\w*(?:::\w+)+)"')


def _read_config(path, seen, lib_paths):
    path = os.path.normpath(path)
    if path in seen or not os.path.isfile(path):
        return
    seen.add(path)
    base = os.path.dirname(path)
    with open(path, encoding="utf-8") as f:
        pairs = json.load(f, object_pairs_hook=lambda p: p)  # keeps repeated "include" keys
    for key, value in pairs:
        if key == "include":
            _read_config(os.path.join(base, value), seen, lib_paths)
        elif key == "AminoConfigurations":
            for cfg in value:
                for lib in dict(cfg).get("jsonLibs", []):
                    lib_path = dict(lib).get("path")
                    if lib_path:
                        lib_paths.append(os.path.normpath(os.path.join(base, lib_path)))


def user_library():
    """The Bifrost user library Maya loads on its own: <home>/Autodesk/Bifrost/Compounds,
    with home as Python's Path.home() (the user profile on Windows, not Maya's HOME)."""
    from pathlib import Path
    return str(Path.home() / "Autodesk" / "Bifrost" / "Compounds")


def library_files():
    lib_paths, seen = [], set()
    for cfg in os.environ.get("BIFROST_LIB_CONFIG_FILES", "").split(os.pathsep):
        if cfg.strip():
            try:
                _read_config(cfg.strip(), seen, lib_paths)
            except (OSError, ValueError):
                pass  # unreadable config: skip that library
    user = user_library()
    if os.path.isdir(user) and user not in seen:
        lib_paths.append(user)  # Maya loads it without a config file
    files = []
    for p in lib_paths:
        if os.path.isfile(p):
            files.append(p)
            continue
        for root, _dirs, names in os.walk(p):
            files.extend(os.path.join(root, n) for n in sorted(names) if n.endswith(".json"))
    return files


def _mtime(path):
    try:
        return os.path.getmtime(path)
    except OSError:
        return None


def _stale(path):
    return path is not None and _mtimes.get(path) != _mtime(path)


def _read_file(path):
    _mtimes[path] = _mtime(path)
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def file_of(type_name):
    """The json file defining a type, looking again when it's missing and a library folder
    changed since the index was built (a compound published during the session)."""
    global _index, _folders_checked
    path = index().get(type_name)
    # Built-in types have no file at all: look at the folders at most once a second.
    if path is None and time.time() - _folders_checked > 1.0:
        _folders_checked = time.time()
        if any(_mtime(d) != t for d, t in _folders.items()):
            _index = None
            path = index().get(type_name)
    return path


def version(type_name):
    """Changes when the type's definition file does: for caches keyed by type."""
    path = file_of(type_name)
    return (path, _mtime(path)) if path else None


def index():
    """Type name -> the json file that defines it."""
    global _index, _all_files
    if _index is None:
        idx, every = {}, {}
        files = library_files()
        _folders.clear()
        for d in {os.path.dirname(p) for p in files}:
            _folders[d] = _mtime(d)
        for path in files:
            try:
                with open(path, encoding="utf-8", errors="replace") as f:
                    text = f.read()
            except OSError:
                continue
            for m in _NAME_RX.finditer(text):
                idx.setdefault(m.group(1), path)
                files = every.setdefault(m.group(1), [])
                if path not in files:
                    files.append(path)
        _index, _all_files = idx, every
    return _index


def _table(path):
    """{type name: [overload]} for one library file, parsed once. An overload is
    {"inputs": [(port, type)], "outputs": [(port, type)], "default": bool}."""
    if path in _tables and _stale(path):
        del _tables[path]
    if path not in _tables:
        table = {}
        try:
            doc = _read_file(path)
        except (OSError, ValueError):
            doc = {}

        def walk(obj):
            for key in ("compounds", "operators"):
                for item in obj.get(key, []) or []:
                    name = item.get("name") or ""
                    if "::" in name:
                        ports = item.get("ports", []) or []
                        table.setdefault(name, []).append({
                            "inputs": [(p.get("portName"), p.get("portType", "")) for p in ports
                                       if p.get("portDirection") == "input"],
                            "outputs": [(p.get("portName"), p.get("portType", "")) for p in ports
                                        if p.get("portDirection") == "output"],
                            "default": item.get("isDefaultOverload") == "true",
                        })
                    walk(item)

        walk(doc)
        _tables[path] = table
    return _tables[path]


def overloads(type_name):
    """Every library definition of a type (one per overload), duplicates removed."""
    file_of(type_name)
    out, seen = [], set()
    for path in _all_files.get(type_name, []):
        for ov in _table(path).get(type_name, []):
            key = (tuple(ov["inputs"]), tuple(ov["outputs"]))
            if key not in seen:
                seen.add(key)
                out.append(ov)
    return out


def accepted_types(type_name):
    """{input port: [types]} over all overloads, for ports whose type varies between them.
    Empty when the type has a single definition. Port names are the library's, which can
    differ from the graph's for associative operators (add: first/second vs value/port)."""
    ovs = overloads(type_name)
    if len(ovs) < 2:
        return {}
    by_port = {}
    for ov in ovs:
        for port, ptype in ov["inputs"]:
            types = by_port.setdefault(port, [])
            if ptype not in types:
                types.append(ptype)
    return {p: t for p, t in by_port.items() if len(t) > 1}


def _find_named(obj, name):
    """The compound or operator definition called `name` anywhere in a library document."""
    for key in ("compounds", "operators"):
        for item in obj.get(key, []) or []:
            if item.get("name") == name:
                return item
            found = _find_named(item, name)
            if found is not None:
                return found
    return None


def definition(type_name):
    """(definition, json file) for a library type, or (None, None) if it isn't in the library.
    Definitions use the same JSON layout as a graph's .sc attribute."""
    if type_name in _definitions and not _stale(_definitions[type_name][1]):
        return _definitions[type_name]
    path = file_of(type_name)
    result = (None, None)
    if path:
        doc = _read_file(path)
        found = _find_named(doc, type_name)
        if found is not None:
            result = (found, path)
    _definitions[type_name] = result
    return result


def meta_value(definition_dict, name):
    for m in definition_dict.get("metadata", []) or []:
        if m.get("metaName") == name:
            return m.get("metaValue")
    return None


def documentation_path(type_name):
    """The markdown file documenting a library type, or None."""
    d, path = definition(type_name)
    rel = meta_value(d, "documentation") if d is not None else None
    if not rel:
        return _doc_by_name(type_name)
    base = os.path.dirname(path)
    if "${language}" not in rel:
        full = os.path.normpath(os.path.join(base, rel))
        return full if os.path.isfile(full) else None
    for lang in DOC_LANGUAGES:
        full = os.path.normpath(os.path.join(base, rel.replace("${language}", lang)))
        if os.path.isfile(full):
            return full
    # Any language present beats none.
    head, tail = rel.split("${language}", 1)
    lang_root = os.path.normpath(os.path.join(base, head))
    if os.path.isdir(lang_root):
        for lang in sorted(os.listdir(lang_root)):
            full = os.path.normpath(os.path.join(lang_root, lang + tail))
            if os.path.isfile(full):
                return full
    return None


def _doc_by_name(type_name):
    """Built-in nodes that no library JSON defines still have docs, named after the type
    (Core::Array::get_from_array -> docs/ENU/Core_Array_get_from_array.md)."""
    filename = type_name.replace("::", "_") + ".md"
    dirs = []
    for path in library_files():
        d = os.path.normpath(os.path.join(os.path.dirname(path), "..", "docs"))
        if d not in dirs:
            dirs.append(d)
    for d in dirs:
        for lang in DOC_LANGUAGES:
            full = os.path.join(d, lang, filename)
            if os.path.isfile(full):
                return full
    return None


def files_of(type_name):
    """Every json file that defines a type (its overloads may be split across files)."""
    index()
    return list(_all_files.get(type_name, []))


def refresh():
    """Re-read the library on the next lookup: after publishing or deleting a compound."""
    global _index, _all_files
    _index, _all_files = None, None

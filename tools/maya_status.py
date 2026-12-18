from . import LOAD_ERRORS, tool
from ._util import GRAPH_TYPES, ls_type


@tool(read_only=True)
def maya_status():
    """Maya version, open scene, Bifrost plugin state, and how many Bifrost graphs exist.
    Call this first to confirm the connection."""
    from maya import cmds
    import bifrost_mcp
    loaded = bool(cmds.pluginInfo("bifrostGraph", q=True, loaded=True))
    status = {
        "bifrost_mcp": bifrost_mcp.__version__,
        "maya": cmds.about(iv=True),
        "scene": cmds.file(q=True, sceneName=True) or "(untitled)",
        "scene_modified": bool(cmds.file(q=True, modified=True)),
        "bifrost_loaded": loaded,
        "bifrost_version": cmds.pluginInfo("bifrostGraph", q=True, version=True) if loaded else None,
        "graph_count": sum(len(ls_type(t)) for t in GRAPH_TYPES),
    }
    if LOAD_ERRORS:  # tool files that failed to import in Maya: last line of each error
        status["tool_load_errors"] = {name: tb.strip().splitlines()[-1]
                                      for name, tb in LOAD_ERRORS.items()}
    return status

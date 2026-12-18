"""Helpers shared by tools. Not a tool file: the leading underscore keeps it out of discovery."""

GRAPH_TYPES = ("bifrostGraphShape", "bifrostBoard")


def ls_type(node_type):
    """Long names of all nodes of a type; [] if Maya doesn't know the type."""
    from maya import cmds
    try:
        return cmds.ls(type=node_type, long=True) or []
    except RuntimeError:  # node type unknown: plugin not loaded or older Bifrost
        return []

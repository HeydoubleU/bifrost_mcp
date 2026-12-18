"""Vision: capture the viewport (single frames or sequences) and move cameras.

Captures render through a temporary hidden model panel, so the user's viewports, selection
and current frame are left exactly as they were.
"""
import base64
import glob
import json
import math
import os
import shutil
import tempfile
import time
from typing import Annotated, Literal, Optional, Union

from . import tool

DEFAULT_CAMERA = "persp"
MAX_SHEET_FRAMES = 64      # frames in one contact sheet
MAX_SEPARATE_FRAMES = 8    # frames returned as individual images
MAX_LONG_SIDE = 1568       # the model downsizes anything larger anyway
MAX_PIXELS = 1150000
JPEG_QUALITY = 85

_TMP_DIR = os.path.join(tempfile.gettempdir(), "bifrost_mcp_captures")

# modelEditor settings for captures. Flags missing in a Maya version are skipped.
_EDITOR = [
    ("rendererName", "vp2Renderer"),
    ("displayLights", "default"),
    ("shadows", False),
    ("xray", False),
    ("selectionHiliteDisplay", False),
    ("useDefaultMaterial", False),
    ("twoSidedLighting", True),
    # Clutter that never helps judge a result.
    ("cameras", False), ("lights", False), ("manipulators", False), ("headsUpDisplay", False),
    ("handles", False), ("pivots", False), ("dimensions", False), ("ikHandles", False),
    ("motionTrails", False), ("imagePlane", False), ("hulls", False), ("controlVertices", False),
]
_DISPLAY = {
    "shaded": [("displayAppearance", "smoothShaded"), ("displayTextures", False),
               ("wireframeOnShaded", False)],
    "textured": [("displayAppearance", "smoothShaded"), ("displayTextures", True),
                 ("wireframeOnShaded", False)],
    "wireframe": [("displayAppearance", "wireframe"), ("wireframeOnShaded", False)],
    "wireframe_on_shaded": [("displayAppearance", "smoothShaded"), ("displayTextures", False),
                            ("wireframeOnShaded", True)],
}


# =========================================================================== tools

@tool(read_only=True)
def capture_viewport(
        camera: Annotated[str, "Camera to look through."] = DEFAULT_CAMERA,
        frames: Annotated[Optional[list[float]], "Specific frames to capture."] = None,
        start: Annotated[Optional[float], "First frame of a range."] = None,
        end: Annotated[Optional[float], "Last frame of a range (inclusive)."] = None,
        step: Annotated[float, "Frame step for a range."] = 1,
        width: Annotated[int, "Width of each frame in pixels."] = 960,
        height: Annotated[int, "Height of each frame in pixels."] = 540,
        display: Literal["shaded", "textured", "wireframe", "wireframe_on_shaded"] = "shaded",
        focus: Annotated[Optional[list[str]],
                         "Nodes to frame. Uses a temporary camera on the same view direction; "
                         "the real camera is not moved."] = None,
        isolate: Annotated[Optional[list[str]], "Show only these nodes (and their children)."] = None,
        grid: Annotated[bool, "Show the ground grid."] = True,
        sheet: Annotated[bool, "Several frames: one labelled contact sheet (true) or separate "
                               "images (false, max 8)."] = True):
    """See the Maya viewport. With no frame arguments, captures the current frame.

    Give `frames` or `start`/`end` for a sequence. Sequences come back as one contact sheet
    with frame numbers in each cell, read left to right, top to bottom. Simulations only
    evaluate correctly when captured in order from their start frame.
    Nothing in the scene changes, including the current frame."""
    from maya import cmds

    frame_list = _resolve_frames(frames, start, end, step)
    limit = MAX_SHEET_FRAMES if sheet else MAX_SEPARATE_FRAMES
    if len(frame_list) > limit:
        raise ValueError("{} frames requested; max is {} {}. Raise `step` or narrow the range."
                         .format(len(frame_list), limit, "per sheet" if sheet else "as separate images"))
    width, height = int(width), int(height)
    cam_xform, cam_shape = _resolve_camera(camera)

    shots_dir = os.path.join(_TMP_DIR, "cap_{}".format(time.time_ns()))
    os.makedirs(shots_dir)
    orig_time = cmds.currentTime(q=True)
    focus_cam = None
    try:
        shoot_shape = cam_shape
        if focus:
            focus_cam = _temp_camera_like(cam_shape)
            shoot_shape = focus_cam[1]
        with _AttrGuard(_capture_attrs(shoot_shape)), \
                _CapturePanel(shoot_shape, display, grid, isolate) as panel:
            paths = []
            for i, f in enumerate(frame_list):
                cmds.currentTime(f, update=True)
                if focus_cam:  # re-frame every frame, so moving targets stay in shot
                    _frame_nodes(focus_cam[0], focus_cam[1], cam_xform, focus, width / float(height))
                base = os.path.join(shots_dir, "f{:03d}".format(i))
                cmds.playblast(frame=[f], format="image", compression="png", filename=base,
                               framePadding=4, viewer=False, showOrnaments=False, offScreen=True,
                               percent=100, widthHeight=(width, height), forceOverwrite=True,
                               editorPanelName=panel, clearCache=True, quality=100)
                found = sorted(glob.glob(glob.escape(base) + ".*.png"))
                if not found:
                    raise RuntimeError("playblast produced no image for frame {}".format(f))
                paths.append(found[-1])

        info = {"camera": cam_xform.split("|")[-1], "frames": frame_list,
                "size": [width, height], "display": display}
        stepped = frame_list[0] in (orig_time, orig_time + 1) and all(
            b - a == 1 for a, b in zip(frame_list, frame_list[1:]))  # plays on from here
        if not stepped and any(f != orig_time for f in frame_list):
            warn = _sim_warning()
            if warn:
                info["warning"] = warn
        if focus:
            info["focus"] = focus
        if len(paths) == 1:
            images = [_encode(_load_fit(paths[0]))]
        elif sheet:
            images = [_encode(_contact_sheet(paths, frame_list))]
            info["layout"] = "contact sheet, left to right, top to bottom"
        else:
            images = [_encode(_load_fit(p)) for p in paths]
    finally:
        if focus_cam and cmds.objExists(focus_cam[0]):
            cmds.delete(focus_cam[0])
        cmds.currentTime(orig_time, update=True)
        shutil.rmtree(shots_dir, ignore_errors=True)

    content = [{"type": "text", "text": json.dumps(info)}]
    content += [{"type": "image", "data": data, "mimeType": "image/jpeg"} for data in images]
    return {"_content": content}


@tool
def set_camera(
        camera: Annotated[str, "Camera to move."] = DEFAULT_CAMERA,
        position: Annotated[Optional[list[float]], "World position [x, y, z]."] = None,
        rotation: Annotated[Optional[list[float]], "World rotation [x, y, z] in degrees. "
                                                   "Ignored when aiming at something."] = None,
        look_at: Annotated[Optional[Union[list[float], str]],
                           "Aim at a world point [x, y, z] or a node's bounding-box center."] = None,
        frame: Annotated[Optional[list[str]],
                         "Fit these nodes in view; [] fits all visible geometry."] = None,
        azimuth: Annotated[Optional[float],
                           "Degrees around the up axis to view the target from: 0 = from +Z "
                           "(front), 90 = from +X (side). Needs look_at or frame."] = None,
        elevation: Annotated[Optional[float],
                             "Degrees above the horizon to view the target from. "
                             "Needs look_at or frame."] = None,
        distance: Annotated[Optional[float],
                            "Distance from the look_at target. Ignored when framing."] = None,
        focal_length: Annotated[Optional[float], "Lens focal length in mm."] = None):
    """Move a camera, then report where it is. With no arguments, only reports.

    Ways to place it, combinable: `position`/`rotation` directly; `look_at` to aim from the
    current or given position; `azimuth`/`elevation` (+ `distance`) to orbit around the
    look_at target; `frame` to fit nodes in view, keeping the current view direction unless
    azimuth/elevation are given. One undo step; the user can undo it in Maya."""
    from maya import cmds

    xform, shape = _resolve_camera(camera)
    if focal_length is not None:
        cmds.setAttr(shape + ".focalLength", float(focal_length))
    if position is not None:
        cmds.xform(xform, worldSpace=True, translation=_vec3(position, "position"))
    if rotation is not None:
        cmds.xform(xform, worldSpace=True, rotation=_vec3(rotation, "rotation"))

    orbiting = azimuth is not None or elevation is not None
    if frame is not None:
        if orbiting:
            _aim_from_angles(xform, _bbox_center(_frame_targets(frame)), azimuth, elevation, 1.0)
        _frame_nodes(xform, shape, xform, frame, 16.0 / 9.0)
    elif look_at is not None:
        target = _point_of(look_at)
        if orbiting or distance is not None:
            if distance is None:
                distance = _dist(cmds.xform(xform, q=True, worldSpace=True, translation=True), target)
            _aim_from_angles(xform, target, azimuth, elevation, float(distance))
        else:
            eye = cmds.xform(xform, q=True, worldSpace=True, translation=True)
            _set_view(xform, eye, target)
    elif orbiting:
        raise ValueError("azimuth/elevation need a look_at or frame target")

    return _camera_state(xform, shape)


# =========================================================================== frames

def _resolve_frames(frames, start, end, step):
    from maya import cmds
    if frames:
        return sorted({float(f) for f in frames})
    if start is None and end is None:
        return [cmds.currentTime(q=True)]
    s = cmds.playbackOptions(q=True, minTime=True) if start is None else float(start)
    e = cmds.playbackOptions(q=True, maxTime=True) if end is None else float(end)
    step = float(step or 1)
    if step <= 0 or e < s:
        raise ValueError("need start <= end and step > 0")
    count = int(math.floor((e - s) / step + 1e-6)) + 1
    return [round(s + i * step, 4) for i in range(count)]


# =========================================================================== cameras

def _resolve_camera(name):
    """(transform, shape) long names for a camera given by transform or shape name."""
    from maya import cmds
    for node in cmds.ls(name, long=True) or cmds.ls(name, recursive=True, long=True) or []:
        if cmds.nodeType(node) == "camera":
            return cmds.listRelatives(node, parent=True, fullPath=True)[0], node
        shapes = cmds.listRelatives(node, shapes=True, type="camera", fullPath=True) or []
        if shapes:
            return node, shapes[0]
    cams = [cmds.listRelatives(s, parent=True)[0] for s in cmds.ls(type="camera")]
    raise ValueError("Camera '{}' not found. Cameras: {}".format(name, ", ".join(sorted(cams))))


_COPY_CAM_ATTRS = ["focalLength", "horizontalFilmAperture", "verticalFilmAperture", "filmFit",
                   "lensSqueezeRatio", "cameraScale", "nearClipPlane", "farClipPlane",
                   "orthographic", "orthographicWidth"]


def _temp_camera_like(src_shape):
    from maya import cmds
    xform, shape = cmds.camera(name="bifrost_mcp_focusCam")
    xform, shape = cmds.ls(xform, long=True)[0], cmds.ls(shape, long=True)[0]
    for attr in _COPY_CAM_ATTRS:
        cmds.setAttr("{}.{}".format(shape, attr), cmds.getAttr("{}.{}".format(src_shape, attr)))
    src_xform = cmds.listRelatives(src_shape, parent=True, fullPath=True)[0]
    cmds.xform(xform, worldSpace=True, matrix=cmds.xform(src_xform, q=True, worldSpace=True, matrix=True))
    return xform, shape


def _camera_state(xform, shape):
    from maya import cmds
    m = cmds.xform(xform, q=True, worldSpace=True, matrix=True)
    pos = m[12:15]
    view = [-c for c in _norm(m[8:11])]
    coi = cmds.getAttr(shape + ".centerOfInterest")
    return {
        "camera": xform.split("|")[-1],
        "position": [round(c, 4) for c in pos],
        "rotation": [round(c, 3) for c in cmds.xform(xform, q=True, worldSpace=True, rotation=True)],
        "view_direction": [round(c, 4) for c in view],
        "center_of_interest": [round(pos[i] + view[i] * coi, 4) for i in range(3)],
        "focal_length": round(cmds.getAttr(shape + ".focalLength"), 3),
        "orthographic": bool(cmds.getAttr(shape + ".orthographic")),
    }


def _up_vector():
    from maya import cmds
    return [0.0, 0.0, 1.0] if cmds.upAxis(q=True, axis=True) == "z" else [0.0, 1.0, 0.0]


def _set_view(xform, eye, target):
    """Place the camera at eye, looking at target, with the world up axis kept up."""
    from maya import cmds
    z = _norm([eye[i] - target[i] for i in range(3)])  # cameras look down -Z
    up = _up_vector()
    if abs(_dot(z, up)) > 0.9999:  # looking straight up/down: any horizontal x works
        up = [0.0, 0.0, -1.0] if up[1] == 1.0 else [0.0, 1.0, 0.0]
    x = _norm(_cross(up, z))
    y = _cross(z, x)
    cmds.xform(xform, worldSpace=True, matrix=x + [0.0] + y + [0.0] + z + [0.0] + list(eye) + [1.0])
    shape = cmds.listRelatives(xform, shapes=True, type="camera", fullPath=True)
    if shape:  # so tumbling in the viewport pivots around the target
        cmds.setAttr(shape[0] + ".centerOfInterest", max(_dist(eye, target), 1e-4))


def _aim_from_angles(xform, target, azimuth, elevation, distance):
    """Orbit: put the camera `distance` from target at the given angles, looking at it.
    Angles left as None keep the camera's current ones."""
    from maya import cmds
    eye = cmds.xform(xform, q=True, worldSpace=True, translation=True)
    cur_az, cur_el = _angles_of([eye[i] - target[i] for i in range(3)])
    az = math.radians(cur_az if azimuth is None else azimuth)
    el = math.radians(cur_el if elevation is None else elevation)
    h, v = math.cos(el), math.sin(el)
    if _up_vector()[2] == 1.0:  # Z-up: front is -Y
        offset = [h * math.sin(az), -h * math.cos(az), v]
    else:
        offset = [h * math.sin(az), v, h * math.cos(az)]
    _set_view(xform, [target[i] + offset[i] * distance for i in range(3)], target)


def _angles_of(d):
    """(azimuth, elevation) in degrees of a direction from the target toward the camera."""
    d = _norm(d)
    if _up_vector()[2] == 1.0:
        horiz, vert, fwd = d[0], d[2], -d[1]
    else:
        horiz, vert, fwd = d[0], d[1], d[2]
    return math.degrees(math.atan2(horiz, fwd)), math.degrees(math.asin(max(-1.0, min(1.0, vert))))


# =========================================================================== framing

def _frame_targets(nodes):
    """Nodes to frame; [] means all visible geometry."""
    from maya import cmds
    if nodes:
        missing = [n for n in nodes if not cmds.objExists(n)]
        if missing:
            raise ValueError("Nodes not found: {}".format(", ".join(missing)))
        return list(nodes)
    shapes = cmds.ls(type=["mesh", "nurbsSurface", "nurbsCurve", "bifrostGraphShape"],
                     visible=True, noIntermediate=True, long=True) or []
    if not shapes:
        raise ValueError("No visible geometry to frame")
    return shapes


def _bbox(nodes):
    from maya import cmds
    bb = cmds.exactWorldBoundingBox(nodes, ignoreInvisible=True)
    if max(bb[3] - bb[0], bb[4] - bb[1], bb[5] - bb[2]) <= 0:
        raise ValueError("Nothing to frame: empty bounding box for {}".format(nodes))
    return bb


def _bbox_center(nodes):
    bb = _bbox(nodes)
    return [(bb[0] + bb[3]) * 0.5, (bb[1] + bb[4]) * 0.5, (bb[2] + bb[5]) * 0.5]


def _point_of(target):
    if isinstance(target, str):
        return _bbox_center([target])
    return _vec3(target, "look_at")


def _fov_tans(shape, aspect):
    """tan(half horizontal fov), tan(half vertical fov) for an image of this aspect."""
    from maya import cmds
    hfa = cmds.getAttr(shape + ".horizontalFilmAperture") * 25.4
    vfa = cmds.getAttr(shape + ".verticalFilmAperture") * 25.4
    fl = cmds.getAttr(shape + ".focalLength")
    fit = cmds.getAttr(shape + ".filmFit")  # 0 fill, 1 horizontal, 2 vertical, 3 overscan
    film_aspect = hfa / vfa
    if fit == 1:
        horizontal = True
    elif fit == 2:
        horizontal = False
    elif fit == 0:
        horizontal = film_aspect <= aspect
    else:
        horizontal = film_aspect > aspect
    if horizontal:
        tan_h = hfa / (2.0 * fl)
        return tan_h, tan_h / aspect
    tan_v = vfa / (2.0 * fl)
    return tan_v * aspect, tan_v


def _frame_nodes(xform, shape, axis_xform, nodes, aspect, padding=1.1):
    """Move camera `xform` along the view axis of `axis_xform` until the nodes fit."""
    from maya import cmds
    bb = _bbox(_frame_targets(nodes))
    center = [(bb[0] + bb[3]) * 0.5, (bb[1] + bb[4]) * 0.5, (bb[2] + bb[5]) * 0.5]
    m = cmds.xform(axis_xform, q=True, worldSpace=True, matrix=True)
    x, y, z = _norm(m[0:3]), _norm(m[4:7]), _norm(m[8:11])

    if cmds.getAttr(shape + ".orthographic"):
        half_w = half_h = 0.0
        for corner in _corners(bb):
            d = [corner[i] - center[i] for i in range(3)]
            half_w, half_h = max(half_w, abs(_dot(d, x))), max(half_h, abs(_dot(d, y)))
        cmds.setAttr(shape + ".orthographicWidth", 2.0 * padding * max(half_w, half_h * aspect))
        radius = math.sqrt(sum((bb[i + 3] - bb[i]) ** 2 for i in range(3)))
        dist = radius * 2.0
    else:
        # The camera sits at center + z*dist looking down -z. A corner at camera-space offset
        # (cx, cy, cz) from the center is at depth dist - cz; it fits when
        # |cx| <= tan_h * (dist - cz) / padding, i.e. dist >= padding*|cx|/tan_h + cz.
        tan_h, tan_v = _fov_tans(shape, aspect)
        dist = 0.0
        for corner in _corners(bb):
            d = [corner[i] - center[i] for i in range(3)]
            cx, cy, cz = _dot(d, x), _dot(d, y), _dot(d, z)
            dist = max(dist, padding * abs(cx) / tan_h + cz, padding * abs(cy) / tan_v + cz)
    pos = [center[i] + z[i] * dist for i in range(3)]
    cmds.xform(xform, worldSpace=True, matrix=x + [0.0] + y + [0.0] + z + [0.0] + pos + [1.0])
    cmds.setAttr(shape + ".centerOfInterest", max(dist, 1e-4))
    if cmds.getAttr(shape + ".nearClipPlane") > dist * 0.2:
        cmds.setAttr(shape + ".nearClipPlane", dist * 0.01)
    if cmds.getAttr(shape + ".farClipPlane") < dist * 20:
        cmds.setAttr(shape + ".farClipPlane", dist * 20)


def _corners(bb):
    return [[px, py, pz] for px in (bb[0], bb[3]) for py in (bb[1], bb[4]) for pz in (bb[2], bb[5])]


# =========================================================================== capture panel

def _capture_attrs(shape):
    """Attributes set for the capture and restored afterwards."""
    return {
        shape + ".overscan": 1.0,
        shape + ".panZoomEnabled": False,
        shape + ".displayResolution": False,
        shape + ".displayFilmGate": False,
        shape + ".displayGateMask": False,
        "hardwareRenderingGlobals.multiSampleEnable": True,
        "hardwareRenderingGlobals.multiSampleCount": 8,
    }


class _AttrGuard(object):
    """Set attributes for the duration of a block, then restore them."""

    def __init__(self, values):
        self.values = values
        self.saved = {}

    def __enter__(self):
        from maya import cmds
        for plug, value in self.values.items():
            try:
                if not cmds.objExists(plug):
                    continue
                self.saved[plug] = cmds.getAttr(plug)
                cmds.setAttr(plug, value)
            except Exception:  # locked or connected: leave it
                self.saved.pop(plug, None)
        return self

    def __exit__(self, *exc):
        from maya import cmds
        for plug, value in self.saved.items():
            try:
                cmds.setAttr(plug, value)
            except Exception:
                pass


class _CapturePanel(object):
    """A temporary window holding a model panel that looks through the capture camera."""

    def __init__(self, camera_shape, display, grid, isolate):
        self.camera_shape = camera_shape
        self.display = display
        self.grid = grid
        self.isolate = isolate
        self.window = None
        self.panel = None

    def __enter__(self):
        from maya import cmds
        if self.display not in _DISPLAY:
            raise ValueError("display must be one of: " + ", ".join(_DISPLAY))
        self.window = cmds.window(title="bifrost_mcp capture", widthHeight=(320, 240))
        cmds.paneLayout()
        self.panel = cmds.modelPanel(menuBarVisible=False, label="bifrost_mcp_capture")
        cmds.showWindow(self.window)
        cmds.modelEditor(self.panel, edit=True, allObjects=True)
        settings = _EDITOR + _DISPLAY[self.display] + [("grid", self.grid),
                                                       ("camera", self.camera_shape)]
        for flag, value in settings:
            try:
                cmds.modelEditor(self.panel, edit=True, **{flag: value})
            except Exception:
                pass  # flag not supported in this Maya version
        if self.isolate:
            self._isolate()
        return self.panel

    def _isolate(self):
        from maya import cmds
        missing = [n for n in self.isolate if not cmds.objExists(n)]
        if missing:
            raise ValueError("isolate: nodes not found: {}".format(", ".join(missing)))
        # Isolate starts from the selection: start from an empty one, then restore the user's.
        selection = cmds.ls(selection=True, long=True) or []
        cmds.select(clear=True)
        try:
            cmds.isolateSelect(self.panel, state=True)
            for node in self.isolate:
                cmds.isolateSelect(self.panel, addDagObject=node)
        finally:
            if selection:
                cmds.select(selection, replace=True, noExpand=True)

    def __exit__(self, *exc):
        from maya import cmds
        if self.panel and cmds.modelPanel(self.panel, exists=True):
            cmds.deleteUI(self.panel, panel=True)
        if self.window and cmds.window(self.window, exists=True):
            cmds.deleteUI(self.window)


# =========================================================================== images (Qt)

def _qt():
    try:
        from PySide6 import QtCore, QtGui
    except ImportError:
        from PySide2 import QtCore, QtGui
    return QtCore, QtGui


def _fit_size(w, h, max_long=MAX_LONG_SIDE, max_pixels=MAX_PIXELS):
    scale = min(1.0, float(max_long) / max(w, h), math.sqrt(float(max_pixels) / (w * h)))
    return max(1, int(w * scale)), max(1, int(h * scale))


def _scaled(img, w, h):
    QtCore, _ = _qt()
    return img.scaled(w, h, QtCore.Qt.IgnoreAspectRatio, QtCore.Qt.SmoothTransformation)


def _load(path):
    """Read a playblast PNG without its alpha: the viewport background is stored as
    transparent, but its colors are the background the user sees."""
    _, QtGui = _qt()
    img = QtGui.QImage(path)
    if img.isNull():
        raise RuntimeError("could not read capture " + path)
    return img.convertToFormat(QtGui.QImage.Format_RGB32)


def _load_fit(path):
    img = _load(path)
    w, h = _fit_size(img.width(), img.height())
    return img if (w, h) == (img.width(), img.height()) else _scaled(img, w, h)


def _contact_sheet(paths, frame_list):
    QtCore, QtGui = _qt()
    first = _load(paths[0])
    fw, fh = first.width(), first.height()
    n = len(paths)
    # Pick the column count that makes the sheet closest to square-ish (4:3).
    cols = min(range(1, n + 1), key=lambda c: abs(math.log((c * fw) / (math.ceil(n / float(c)) * fh) / (4.0 / 3.0))))
    rows = int(math.ceil(n / float(cols)))
    gap = 4
    cw, ch = _fit_size(cols * fw, rows * fh)
    cell_w, cell_h = max(1, (cw - gap * (cols - 1)) // cols), max(1, (ch - gap * (rows - 1)) // rows)

    sheet = QtGui.QImage(cols * cell_w + gap * (cols - 1), rows * cell_h + gap * (rows - 1),
                         QtGui.QImage.Format_RGB32)
    sheet.fill(QtGui.QColor(40, 40, 40))
    painter = QtGui.QPainter(sheet)
    try:
        font = painter.font()
        font.setPixelSize(max(10, min(24, cell_h // 8)))
        font.setBold(True)
        painter.setFont(font)
        metrics = QtGui.QFontMetrics(font)
        for i, (path, frame) in enumerate(zip(paths, frame_list)):
            x, y = (i % cols) * (cell_w + gap), (i // cols) * (cell_h + gap)
            painter.drawImage(x, y, _scaled(_load(path), cell_w, cell_h))
            label = ("%g" % frame)
            box_w, box_h = metrics.horizontalAdvance(label) + 8, metrics.height() + 2
            painter.fillRect(x, y, box_w, box_h, QtGui.QColor(0, 0, 0, 170))
            painter.setPen(QtGui.QColor(255, 255, 255))
            painter.drawText(x + 4, y + metrics.ascent() + 1, label)
    finally:
        painter.end()
    return sheet


def _encode(img):
    QtCore, _ = _qt()
    buf = QtCore.QBuffer()
    mode = getattr(QtCore.QIODevice, "WriteOnly", None) or QtCore.QIODevice.OpenModeFlag.WriteOnly
    buf.open(mode)
    img.save(buf, "JPG", JPEG_QUALITY)
    return base64.b64encode(bytes(buf.data())).decode("ascii")


# =========================================================================== math

def _vec3(v, what):
    if not isinstance(v, (list, tuple)) or len(v) != 3:
        raise ValueError("{} must be [x, y, z]".format(what))
    return [float(c) for c in v]


def _dot(a, b):
    return sum(a[i] * b[i] for i in range(3))


def _cross(a, b):
    return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]


def _norm(v):
    length = math.sqrt(_dot(v, v)) or 1.0
    return [c / length for c in v]


def _dist(a, b):
    return math.sqrt(sum((a[i] - b[i]) ** 2 for i in range(3)))


def _sim_warning():
    """Jumping to frames misshows graphs that simulate."""
    from ._util import GRAPH_TYPES, ls_type
    from . import _sim as SIM
    from . import _graph as G
    sims = [G.short(g) for t in GRAPH_TYPES for g in ls_type(t) if G._try(SIM.stateful_nodes, g, "/", 1)]
    if not sims:
        return None
    return ("{} simulate{}: at frames reached by jumping they don't show what playback "
            "would. run_simulation steps to a frame; then capture that frame.".format(
                ", ".join(sims), "s" if len(sims) == 1 else ""))

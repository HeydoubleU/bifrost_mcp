import math
import time
from typing import Annotated, Optional

from . import tool
from . import _evaluate as V
from . import _graph as G
from . import _sim as SIM

RESET_KEY = (ord("R"), 67108864)  # Ctrl+R in the Graph Editor: reset feedback ports


@tool(read_only=True)
def run_simulation(
        end: Annotated[float, "Last frame to simulate."],
        start: Annotated[Optional[float], "Frame to start (and reset) at. Default: the "
                                          "start of the playback range."] = None,
        watch: Annotated[Optional[list[str]], "Ports to read while it runs, as watch_values "
                                              "takes them ('node.port', '/compound/node.port')."] = None,
        elements: Annotated[int, "Also show the first N elements of watched arrays."] = 0,
        samples: Annotated[int, "How many frames to read the watched ports at, spread over "
                                "the run (the last frame is always one)."] = 5,
        budget: Annotated[float, "Seconds to run at most; then it stops and says where. "
                                 "resume=True carries on from there."] = 60.0,
        resume: Annotated[bool, "Continue from the current frame instead of resetting at "
                                "start (after a run stopped by the budget)."] = False,
        reset_feedback: Annotated[bool, "Also reset every feedback port first (the Graph "
                                        "Editor's Ctrl+R; needs the editor open, and "
                                        "switches it to this graph). Only when needed: "
                                        "see below."] = False,
        graph: Annotated[Optional[str], "Graph node. Default: the graph open in the Graph "
                                        "Editor."] = None):
    """Simulate a graph by stepping time one frame at a time from a reset, as playback
    does: the way to evaluate graphs that carry state between frames (solvers, feedback
    ports), where jumping to a frame gives a wrong value. Reports the watched values at
    sample frames, values that become NaN/inf, and how long frames take. Time is left on
    the last frame reached, so capture_viewport shows the result there.

    Resetting: solvers reset themselves when time is at or before their start frame, so
    a run from `start` needs nothing more. Other feedback ports (caches of an expensive
    step, such as a shatter, kept from run to run) are left alone, which saves redoing
    that work while tuning simulation settings. Use reset_feedback only when such a
    cache holds a stale result, e.g. after changing what it caches.
    The user can stop a run with Esc between frames. Watching evaluates the current frame
    once when it starts and ends: harmless for solvers and frame-gated feedback, but a
    feedback port that steps on every evaluation steps once more each time."""
    from maya import cmds, mel
    g = G.resolve_graph(graph)
    view = None
    if reset_feedback:  # Ctrl+R resets the graph the editor shows: show this one
        view = G.show_in_editor(g)
        if not view or view.get("graph") != g:
            raise ValueError("reset_feedback needs the Graph Editor open (it sends its "
                             "Ctrl+R): ask the user to open it")
    V.ensure_sync(g)
    stateful = SIM.stateful_nodes(g, limit=6)
    if resume:
        first = math.floor(cmds.currentTime(q=True)) + 1
        if first > end:
            raise ValueError("time is already at {}: nothing to resume up to frame {}".format(
                cmds.currentTime(q=True), end))
    else:
        start = cmds.playbackOptions(q=True, min=True) if start is None else start
        if start > end:
            raise ValueError("start ({}) is after end ({})".format(start, end))
        first = start
    frames = []
    f = first
    while f <= end + 1e-6:
        frames.append(f)
        f += 1.0
    sample_at = _sample_frames(frames, samples)
    notes = []
    w = None
    if watch:
        from .watch_values import Watch
        w = Watch(g, watch, elements=elements)
        w.setup()
    if reset_feedback:
        import maya.utils
        cmds.vnnCompoundEditor(sendKey=RESET_KEY, name=view["editor"])
        maya.utils.processIdleEvents()
        notes.append("Reset the feedback ports (Ctrl+R).")
    bar = mel.eval("$_bifrost_mcp_tmp = $gMainProgressBar")
    cmds.progressBar(bar, e=True, beginProgress=True, isInterruptable=True,
                     status="Bifrost simulation (Esc stops)", maxValue=max(len(frames), 1))
    pulls = V.output_plugs(g)
    times, reads, bad = [], [], {}
    stopped = None
    began = time.time()
    try:
        for f in frames:
            if cmds.progressBar(bar, q=True, isCancelled=True):
                stopped = "stopped by the user (Esc)"
                break
            if time.time() - began > budget:
                stopped = "stopped: the {:g} s budget ran out".format(budget)
                break
            t0 = time.time()
            cmds.currentTime(f, update=True)
            for plug in pulls:  # evaluate even when nothing in Maya reads the graph
                cmds.dgeval(plug)
            cmds.refresh(force=True)  # viewport terminals evaluate when drawn
            times.append((f, time.time() - t0))
            cmds.progressBar(bar, e=True, step=1)
            if w and (f in sample_at or f == frames[-1]):
                lines = w.read(latest=True)
                reads.append((f, lines))
                for line in lines:
                    low = line.lower()
                    if "nan" in low or "inf" in low:
                        bad.setdefault(line.split(" (", 1)[0], f)
        if w and times and (not reads or reads[-1][0] != times[-1][0]):
            reads.append((times[-1][0], w.read(latest=True)))  # stopped early: where it got to
    finally:
        cmds.progressBar(bar, e=True, endProgress=True)
        if w:
            w.cleanup()
    return _report(g, frames, times, reads, bad, stopped, notes, stateful, resume, end)


def _sample_frames(frames, samples):
    if not frames or samples <= 0:
        return set()
    n = min(samples, len(frames))
    if n == 1:
        return {frames[-1]}
    return {frames[round(i * (len(frames) - 1) / (n - 1))] for i in range(n)}


def _report(g, frames, times, reads, bad, stopped, notes, stateful, resume, end):
    from maya import cmds
    lines = []
    if times:
        total = sum(t for _f, t in times)
        slow_f, slow_t = max(times, key=lambda x: x[1])
        lines.append("{} {} frames {:g}-{:g} ({} frames, {:.1f} s; slowest frame {:g}: {:.2f} s).".format(
            "Continued" if resume else "Simulated", G.short(g), times[0][0], times[-1][0],
            len(times), total, slow_f, slow_t))
        tenth = max(1, len(times) // 10)
        if len(times) >= 20:
            early = sum(t for _f, t in times[:tenth]) / tenth
            late = sum(t for _f, t in times[-tenth:]) / tenth
            if late > 2 * early and late > 0.05:
                lines.append("Frames slow down: {:.2f} s each at the start, {:.2f} s at the end."
                             .format(early, late))
    else:
        lines.append("No frames simulated.")
    if stopped:
        lines.append("{} at frame {:g}; run_simulation(end={:g}, resume=True) continues.".format(
            stopped, times[-1][0] if times else frames[0], end))
    lines.append("Time is now frame {:g}.".format(cmds.currentTime(q=True)))
    if stateful:
        lines.append("Carrying state: " + ", ".join(stateful))
    else:
        lines.append("Nothing in this graph carries state between frames: jumping to a frame "
                     "(watch_values frames) gives the same values.")
    lines += [n for n in notes if n]
    for name, f in bad.items():
        lines.append("WARNING: {} became NaN/inf by frame {:g}.".format(name, f))
    previous = {}
    for f, values in reads:
        lines.append("")
        lines.append("frame {:g}:".format(f))
        for i, v in enumerate(values):
            if "\n" in v and i in previous:  # an Object dump: only what changed
                prev_f, prev_v = previous[i]
                old = set(_keyed(prev_v))
                changed = ["    " + l for l in _keyed(v) if l not in old]
                head = v.split("\n", 1)[0]
                v = "{} changed since frame {:g}:\n{}".format(head.rstrip(":"), prev_f, "\n".join(
                    changed)) if changed else "{} unchanged since frame {:g}".format(head.rstrip(":"), prev_f)
                previous[i] = (f, values[i])
            elif "\n" in v:
                previous[i] = (f, v)
            lines.append("  " + v.replace("\n", "\n  "))
    return "\n".join(lines)


def _keyed(dump):
    """A dump's value lines, each prefixed with the property it's in: 'point_age.data: [..]'."""
    out, stack = [], []
    for line in dump.splitlines()[1:]:
        text = line.strip()
        if not text or text in ("{", "}", "[", "]"):
            continue
        indent = len(line) - len(line.lstrip())
        while stack and stack[-1][0] >= indent:
            stack.pop()
        if text.endswith(":"):
            stack.append((indent, text[:-1]))
            continue
        out.append(".".join([n for _i, n in stack] + [text]))
    return out

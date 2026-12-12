#!/usr/bin/env python3
"""PROPixx scanner version of the PsychoPy retinotopy port (GPL-3.0-only).

Upstream copyright (2026) Christophe Pallier <christophe@pallier.org>.
Port created 2026-09-28. See README.md for differences and validation limits.
"""
from __future__ import annotations

import argparse
import csv
from datetime import datetime, timezone
import json
import math
import re
import sys
from pathlib import Path
from time import perf_counter

import numpy as np
from PIL import Image

from config_files import KEYBOARD_KEYS, control_name, key_control, load_controls, load_rig
from controller_input import CONTROLS as CONTROLLER_CONTROLS, KINDS as CONTROLLER_KINDS

ROOT = Path(__file__).resolve().parent
UPSTREAM_COMMIT = "be2ea4de40c66ff0f59f04a27b9ff54412559713"
RUNS = ("RETBAR1", "RETBAR2", "RETCCW", "RETCW", "RETEXP", "RETCON")
RATE = 15.0
SIZE = 768
COLORS = ((255, 255, 255), (0, 0, 0), (255, 0, 0))
MASKS = {1: ("swippingBars", "bar", 1680), 2: ("swippingBars", "bar", 1680),
         3: ("rotatingWedge", "wedge", 480), 4: ("rotatingWedge", "wedge", 480),
         5: ("expendingCircles", "circle", 420), 6: ("expendingCircles", "circle", 420)}
#: Each setting a rig file can decide: a command-line flag wins, then --rig, then this.
DEFAULTS = {"subject": "0", "run": 1, "controls": ROOT / "controls" / "keyboard.json",
            "output": ROOT / "data", "screen_width": 30.0, "viewing_distance": 50.0,
            "display": 0, "windowed": False, "vsync": True, "window_size": (1024, 768)}
#: What the experimenter presses, once the run is loaded, for it to wait for the scanner:
#: fmri-gym's start key.
READY_KEY = "RETURN"
#: What the experimenter presses to stop: the run alone (the session script goes on to its next
#: line), or the session (the script stops). With CTRL held, as in fmri-gym, so that no single
#: stray press stops a run.
STOP_KEYS = {"run": "CTRL+RETURN", "session": "CTRL+ESCAPE"}
#: The exit status of a run whose session was stopped: fmri-gym's for a run that was quit. A
#: session script that sets `set -e` stops there.
SESSION_STOPPED = 3
#: pyglet's key symbols and CTRL modifier (pyglet.window.key), which are X11's.
PYGLET_RETURN, PYGLET_ENTER, PYGLET_ESCAPE, PYGLET_CTRL = 0xff0d, 0xff8d, 0xff1b, 1 << 1
#: fmri-gym's photodiode patch colours: full contrast whatever the background.
PATCH_LIT, PATCH_DARK = (255, 255, 255), (0, 0, 0)


def read_columns(path, columns):
    with Path(path).open(newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        if not set(columns).issubset(reader.fieldnames or []):
            raise ValueError(f"Missing columns {columns} in {path}")
        result = [[] for _ in columns]
        for line, row in enumerate(reader, 2):
            for values, col in zip(result, columns):
                try:
                    values.append(int(row[col]))
                except (ValueError, TypeError) as exc:
                    raise ValueError(f"Invalid integer in {path}, line {line}, {col}") from exc
    return result


def load_orders(assets, subject, run, lead_in=-1, duration=None):
    if run not in MASKS or subject < 0:
        raise ValueError("Run must be 1-6 and subject must be a nonnegative integer.")
    order_dir = Path(assets) / "StimuliOrder"
    masks, = read_columns(order_dir / "maskOrderRetinotopy.csv", [RUNS[run-1]])
    order = order_dir / f"sub-{subject:03d}_stimuliOrderRetinotopy.csv"
    if not order.is_file():
        raise ValueError(f"No stimulus order {order}: choose one that exists with --order.")
    patterns, dots = read_columns(order, [f"run{run}_pattern", f"run{run}_dotColor"])
    if not masks or len({len(masks), len(patterns), len(dots)}) != 1:
        raise ValueError("Mask, pattern and dot schedules must be nonempty and equal length.")
    rows = np.column_stack((masks, patterns, dots)).astype(np.int32)
    for col, low, high in ((0, -1, MASKS[run][2]-1), (1, 0, 99), (2, 0, 2)):
        if np.any((rows[:, col] < low) | (rows[:, col] > high)):
            raise ValueError(f"Schedule column {col} contains out-of-range IDs.")
    blank = next((i for i, m in enumerate(masks) if m >= 0), len(masks))
    dropped = 0 if lead_in < 0 else max(0, blank - int(math.floor(lead_in*RATE + .5)))
    rows = rows[dropped:]
    if duration is not None:
        rows = rows[:max(1, int(math.floor(duration*RATE + .5)))]
    if not len(rows):
        raise ValueError("No stimulus steps remain after trimming.")
    return rows, dropped


def instruction_steps(rows, seconds):
    """How many steps, from the trigger, the instructions replace the fixation: ``seconds`` on
    the 15-Hz grid, never past the initial blank period, so no stimulus step is hidden and
    the schedule keeps its timing against the scanner."""
    blank = next((i for i, m in enumerate(rows[:, 0]) if m >= 0), len(rows))
    return min(blank, max(0, int(math.floor(seconds*RATE + .5))))


def geometry(width_px, height_px, width_cm, distance_cm, eccentricity=15):
    """Flat-screen visual angle: radius = distance * tan(eccentricity)."""
    desired = 2 * distance_cm * math.tan(math.radians(eccentricity)) * width_px / width_cm
    diameter = min(desired, width_px, height_px)
    actual = math.degrees(math.atan((diameter/2) * width_cm/width_px / distance_cm))
    return diameter, actual


def schedule_index(predicted_elapsed, period):
    """Select the 15-Hz step at the nearest refresh; no accumulated 66-ms drift."""
    return max(0, int(math.floor((predicted_elapsed + period/2)*RATE + 1e-8)))


def load_pixels(path, mode):
    with Image.open(path) as im:
        if im.size != (SIZE, SIZE):
            raise ValueError(f"Expected {SIZE}x{SIZE} image: {path}; got {im.size}")
        return np.array(im.convert(mode), dtype=np.uint8)


def preload(assets, run, rows, progress=lambda msg: None):
    assets = Path(assets)
    patterns, masks = {}, {}
    visible = rows[rows[:, 0] >= 0]
    folder, prefix, _ = MASKS[run]
    tasks = [(patterns, int(i), assets / "patterns" / f"pattern_{i+1:04d}.png", "RGB")
             for i in np.unique(visible[:, 1])]
    tasks += [(masks, int(i), assets / "masks" / folder / f"{prefix}_{i+1:04d}.png", "L")
              for i in np.unique(visible[:, 0])]
    for n, (dest, i, path, mode) in enumerate(tasks):
        if n % 25 == 0:
            progress(f"Loading stimulus images: {n}/{len(tasks)}")
        dest[i] = load_pixels(path, mode)
    grid = np.full((SIZE, SIZE, 4), 255, dtype=np.uint8)
    grid[:, :, 3] = load_pixels(assets / "fixationGrid.png", "L")
    return patterns, masks, Image.fromarray(grid)


def compose(pattern, mask, buffer):
    """PIL retains top-to-bottom source orientation; PsychoPy flips on upload."""
    buffer[:, :, :3] = pattern
    buffer[:, :, 3] = mask
    return Image.fromarray(buffer)


def photodiode_square(window_px, canvas_px, corner, size_px):
    """Centre and side, in PsychoPy pixels (origin at the window's centre), of the square
    fmri-gym paints under a rig's photodiode: in the ``corner`` of its ``canvas_px`` canvas,
    scaled into the window with its aspect kept, so one taped diode serves both programs."""
    scale = min(window_px[0] / canvas_px[0], window_px[1] / canvas_px[1])
    side = size_px * scale
    half_w, half_h = canvas_px[0] * scale / 2, canvas_px[1] * scale / 2
    x = half_w - side / 2 if corner[1] == "r" else side / 2 - half_w
    y = side / 2 - half_h if corner[0] == "b" else half_h - side / 2
    return (x, y), side


def bids_names(subject, session=None, order=None):
    """The participant and the session as the other DBP tasks name them, and the participant's
    stimulus order.

    :param subject: ``sub-BC03``, ``BC03`` or a number (``3``: ``sub-003``).
    :param session: ``ses-001``, ``001`` or a number (``1``: ``ses-001``); ``None`` or blank:
        no session.
    :param order: which ``assets/StimuliOrder/sub-NNN_...csv`` to play; ``None``: the number
        in the participant's name (``sub-BC03``: 3; without one: 0).
    :return: ``(subject label, session label or None, order)``.
    :raises ValueError: for a name that is no BIDS label, or a negative order.
    """
    def label(value, prefix, digits):
        text = str(value).strip()
        text = text[len(prefix):] if text.lower().startswith(prefix) else text
        if not re.fullmatch(r"[A-Za-z0-9]+", text):
            raise ValueError(f"{value!r} is no {prefix}<label>: letters and digits only.")
        return prefix + (f"{int(text):0{digits}d}" if text.isdigit() else text)
    subject_label = label(subject, "sub-", 3)
    session_label = label(session, "ses-", 3) if session is not None and str(session).strip() else None
    if order is None:
        order = int(re.sub(r"\D", "", subject_label) or 0)
    if order < 0:
        raise ValueError("The stimulus order must be a nonnegative integer.")
    return subject_label, session_label, order


def output_stem(a):
    """Where a run's files go and how their names start, without the date:
    ``<data root>/sub-XX/ses-NNN/beh/sub-XX_ses-NNN_task-<stimulus>``, the BIDS tree the other
    DBP tasks write; no ``ses-NNN`` without ``--session``. A folder given with ``--output`` is
    used as it is."""
    names = [n for n in (a.subject_label, a.session_label) if n]
    folder = a.output if a.sources["output"] == "command line" else a.output.joinpath(*names, "beh")
    return folder / "_".join((*names, f"task-{RUNS[a.run-1]}"))


def parse_args(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("-s", "--subject", help="Participant: sub-BC03, BC03, or a number (3: sub-003; "
                                           "default 0)")
    p.add_argument("--session", help="Session: ses-001, 001 or 1; without it, no ses- folder")
    p.add_argument("--order", type=int,
                   help="Stimulus order file, assets/StimuliOrder/sub-NNN_... (default: the number "
                        "in the participant's name, else 0)")
    p.add_argument("-r", "--run", type=int, choices=range(1, 7), help="Run 1-6 (default 1)")
    p.add_argument("--controls", type=Path,
                   help="Controls JSON: response bindings, start controls and on-screen labels "
                        "(default: controls/keyboard.json)")
    p.add_argument("--rig", type=Path,
                   help="fmri-gym rig JSON: display, window, screen geometry, controllers, "
                        "trigger key, output folder and photodiode patch")
    p.add_argument("--assets", type=Path, default=ROOT / "assets")
    p.add_argument("--output", type=Path,
                   help="Folder for the run's files, used as it is (default: sub-XX/ses-NNN/beh/ "
                        "in the rig's data_root, else in data/)")
    p.add_argument("--screen-width", type=float,
                   help="Physical full display width, cm (default: rig geometry, else 30)")
    p.add_argument("--viewing-distance", type=float,
                   help="Eye to display distance, cm (default: rig geometry, else 50)")
    p.add_argument("--display", type=int, help="Display index (default: rig monitor, else 0)")
    p.add_argument("--windowed", action="store_true", default=None,
                   help="Uncalibrated window preview (default: rig is_fullscreen, else off)")
    p.add_argument("--lead-in", type=float, default=-1, help="Negative keeps full baseline; preview: 2")
    p.add_argument("--duration", type=float, help="Preview duration, seconds (default: entire schedule)")
    p.add_argument("--instructions-duration", type=float, default=5.0,
                   help="Seconds of instructions after the trigger, shown in place of the "
                        "fixation at the start of the initial baseline (0: none; default 5)")
    start = p.add_mutually_exclusive_group()
    start.add_argument("--vpixx", dest="scanner", action="store_true", default=None,
                       help="Start on the VPixx DIN trigger (the default without --rig)")
    start.add_argument("--no-vpixx", "--keyboard-preview", dest="scanner", action="store_false",
                       default=None, help="Start on a keyboard trigger or a start control "
                                          "(the default with --rig)")
    p.add_argument("--gamepad-index", type=int, default=-1,
                   help="SDL joystick index of the controller (-1 for automatic selection)")
    p.add_argument("--trigger-bit", type=int, choices=range(16), default=4, help="Scanner DIN bit, zero based")
    p.add_argument("--trigger-level", type=int, choices=(0, 1), default=0, help="Active scanner level: 0=low, 1=high")
    p.add_argument("--skip-triggers", type=int, default=0, help="Ignore N fresh pulses, then start on pulse N+1")
    p.add_argument("--trigger", help="Keyboard scanner trigger key such as 5 (default: rig "
                                     "triggers.sync.key; blank: none: the run then starts on "
                                     "the experimenter's RETURN)")
    p.add_argument("--no-dialog", action="store_true",
                   help="Skip the settings dialog; also skipped when --subject, --run, --rig "
                        "and --controls are all given")
    p.add_argument("--validate-only", action="store_true",
                   help="Check schedule/assets, controls and rig without PsychoPy")
    a = p.parse_args(argv)
    a.dialog = not a.no_dialog and None in (a.subject, a.run, a.rig, a.controls)
    return a


def apply_rig(a):
    """Load ``--rig`` and fill every setting the command line left unset: from the rig, else
    :data:`DEFAULTS`. ``a.sources`` says where each came from.

    :return: the rig; ``None`` without one.
    :raises ValueError: for a rig file that cannot be used.
    """
    rig = load_rig(a.rig) if a.rig is not None else None
    from_rig = rig.settings(ROOT) if rig is not None else {}
    a.sources = {}
    for name, default in DEFAULTS.items():
        if getattr(a, name, None) is not None:
            a.sources[name] = "command line"
        else:
            a.sources[name] = "rig" if name in from_rig else "default"
            setattr(a, name, from_rig.get(name, default))
    # VPixx unless a rig says how its scanner starts the run; then the rig's trigger key, or
    # none: the experimenter's RETURN then starts it.
    a.sources["scanner"] = "command line" if a.scanner is not None else "rig" if rig else "default"
    if a.scanner is None:
        a.scanner = rig is None
    a.sources["trigger"] = "command line" if a.trigger is not None else "rig" if rig else "default"
    if a.trigger is None:
        a.trigger = rig.sync_key if rig is not None and rig.sync_mode == "wait" else ""
    return rig


def validate_args(a):
    for name in ("screen_width", "viewing_distance"):
        v = getattr(a, name)
        if not math.isfinite(v) or v <= 0:
            raise ValueError(f"{name} must be finite and greater than zero.")
    if not math.isfinite(a.lead_in):
        raise ValueError("lead_in must be finite.")
    if a.duration is not None and (not math.isfinite(a.duration) or a.duration <= 0):
        raise ValueError("duration must be finite and greater than zero.")
    if not math.isfinite(a.instructions_duration) or a.instructions_duration < 0:
        raise ValueError("instructions_duration must be finite and zero or more.")
    a.subject_label, a.session_label, a.order = bids_names(a.subject, a.session, a.order)
    if a.display < 0:
        raise ValueError("The display must be nonnegative.")
    if a.skip_triggers < 0:
        raise ValueError("skip_triggers must be nonnegative.")
    if not 0 <= a.trigger_bit <= 15 or a.trigger_level not in (0, 1):
        raise ValueError("DIN bit must be 0-15; active levels must be 0 or 1.")
    trigger = str(a.trigger).strip()
    a.trigger = control_name(trigger) if trigger else ""
    if a.trigger in ("ESCAPE", "RETURN"):
        raise ValueError(f"{a.trigger} is the experimenter's key: it cannot be the scanner's.")
    if a.trigger and a.trigger not in KEYBOARD_KEYS:
        raise ValueError(f"The scanner trigger {a.trigger} must be a keyboard key.")


def controller_kinds(a, rig, controls):
    """The kinds of controller that can press every controller control this run reads.

    :return: the kinds, best first; empty when the run reads only the keyboard.
    :raises ValueError: when a response is the scanner's trigger key, or no controller the
        rig allows has every control the run reads.
    """
    if not a.scanner and a.trigger in controls.actions:
        raise ValueError(f"{controls.path}: {a.trigger} is the scanner's trigger key, so every "
                         "volume would be logged as a response; bind another control")
    needed = controls.controller_controls()
    if not needed:
        return ()
    allowed = rig.controller_kinds if rig is not None else CONTROLLER_KINDS
    if not allowed:
        raise ValueError(f"{controls.path} reads {', '.join(sorted(needed))}, but the rig's "
                         f"inputs ({', '.join(rig.inputs)}) have no controller")
    kinds = tuple(k for k in allowed if needed <= CONTROLLER_CONTROLS[k])
    if not kinds:
        raise ValueError(f"{controls.path} reads {', '.join(sorted(needed))}, which no controller "
                         f"of {', '.join(allowed)} has all of")
    return kinds


class StopRequest(Exception):
    """The experimenter stopped the run (``what`` = ``"run"``) or the session (``"session"``)."""

    def __init__(self, what):
        super().__init__(STOP_KEYS[what])
        self.what = what


class StopKeys:
    """:data:`STOP_KEYS`, read from the window's own key events.

    PsychoPy's keyboard reports a key without its modifiers, so CTRL+RETURN would be a plain
    RETURN there. pyglet hands each key press to the window with the modifiers held, whichever
    keyboard PsychoPy reads (Psychtoolbox's or pyglet's).
    """

    def __init__(self, win):
        self.request = None
        self.handle = getattr(win, "winHandle", None)
        if self.handle is not None:
            self.handle.push_handlers(on_key_press=self._on_key_press)

    def _on_key_press(self, symbol, modifiers):
        if not modifiers & PYGLET_CTRL:
            return
        if symbol == PYGLET_ESCAPE:
            self.request = "session"
        elif symbol in (PYGLET_RETURN, PYGLET_ENTER) and self.request is None:
            self.request = "run"

    def poll(self):
        """``"run"``, ``"session"`` or ``None``: what the experimenter asked to stop."""
        if self.handle is not None:
            self.handle.dispatch_events()  # Psychtoolbox's keyboard does not read the window's events.
        return self.request

    def check(self):
        """:raises StopRequest: when the experimenter asked to stop."""
        if self.poll() is not None:
            raise StopRequest(self.request)


def json_scalar(value):
    if isinstance(value, (np.integer, np.floating, np.bool_)):
        return value.item()
    raise TypeError(f"Unsupported session metadata type {type(value).__name__}")


def save_csv(path, fields, rows):
    with Path(path).open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def init_x11_threads():
    """On Linux, put Xlib in thread-safe mode before anything opens an X connection.

    Psychtoolbox's keyboard (PsychHID, behind psychopy.hardware.keyboard) needs it and
    refuses to start if something used Xlib first without it: pygame's display (opened for a
    controller), the PsychoPy window, or a dialog toolkit that does not call it itself.

    :return: whether Xlib was put in thread-safe mode.
    """
    if not sys.platform.startswith("linux"):
        return False
    import ctypes
    import ctypes.util
    try:
        xlib = ctypes.CDLL(ctypes.util.find_library("X11") or "libX11.so.6")
    except OSError:
        return False  # No Xlib (Wayland only or headless): nothing to make thread-safe.
    return bool(xlib.XInitThreads())


def run_experiment(a):
    # Must come before PsychoPy, pygame or any dialog touches the display.
    xlib_threads = init_x11_threads()
    try:
        import psychopy
        from psychopy import core, event, gui, monitors, visual
        from psychopy.hardware import keyboard
    except ImportError as exc:
        raise RuntimeError("Open this script in PsychoPy Coder and click Run. See README.md.") from exc

    rig = apply_rig(a)
    # With --subject, --run, --rig and --controls all given there is nothing to ask: the
    # first screen is the window's, which ends waiting for the trigger.
    if a.dialog:
        info = {"Subject ID": str(a.subject), "Session (blank = none)": a.session or "", "Run": [RUNS[a.run-1]] + [r for r in RUNS if r != RUNS[a.run-1]],
                "Controls file": str(a.controls), "Rig file": str(a.rig or "(none)"),
                "Screen width (cm)": a.screen_width, "Viewing distance (cm)": a.viewing_distance,
                "Display index": a.display, "Windowed preview": a.windowed,
                "Lead-in seconds (-1 = full)": a.lead_in,
                "Preview duration (blank = full)": "" if a.duration is None else str(a.duration),
                "Instructions seconds (over the baseline)": a.instructions_duration,
                "Use VPixx for scanner trigger": a.scanner,
                "Scanner DIN bit (zero based)": a.trigger_bit,
                "Scanner active level (0=low, 1=high)": a.trigger_level,
                "Controller device index (-1 = auto)": a.gamepad_index,
                "Skip initial scanner pulses": a.skip_triggers,
                "Scanner trigger key (blank = none)": a.trigger}
        if not gui.DlgFromDict(info, title="Retinotopy - PsychoPy", sortKeys=False,
                               fixed=["Rig file"]).OK:
            return
        before = dict(vars(a))
        a.subject = str(info["Subject ID"])
        a.session = str(info["Session (blank = none)"])
        a.run = RUNS.index(info["Run"]) + 1
        a.controls = Path(info["Controls file"])
        a.screen_width = float(info["Screen width (cm)"])
        a.viewing_distance = float(info["Viewing distance (cm)"])
        a.display = int(info["Display index"])
        a.windowed = bool(info["Windowed preview"])
        a.lead_in = float(info["Lead-in seconds (-1 = full)"])
        a.duration = float(info["Preview duration (blank = full)"]) if str(info["Preview duration (blank = full)"]).strip() else None
        a.instructions_duration = float(info["Instructions seconds (over the baseline)"])
        a.scanner = bool(info["Use VPixx for scanner trigger"])
        a.trigger_bit = int(info["Scanner DIN bit (zero based)"])
        a.trigger_level = int(info["Scanner active level (0=low, 1=high)"])
        a.gamepad_index = int(info["Controller device index (-1 = auto)"])
        a.skip_triggers = int(info["Skip initial scanner pulses"])
        a.trigger = str(info["Scanner trigger key (blank = none)"])
        a.sources.update({k: "dialog" for k in a.sources if getattr(a, k) != before[k]})
    validate_args(a)
    controls = load_controls(a.controls)
    kinds = controller_kinds(a, rig, controls)
    if controls.ignored:
        print(f"{controls.path}: not used by the retinotopy: {', '.join(controls.ignored)} (the "
              f"scanner starts a run, after the experimenter's {READY_KEY})", file=sys.stderr)
    if rig is not None and rig.ignored:
        baseline = (" (the schedules hold their own fixation baseline)"
                    if {"start_fixation", "end_fixation"} & set(rig.ignored) else "")
        print(f"{rig.path}: not used by the retinotopy: {', '.join(rig.ignored)}{baseline}",
              file=sys.stderr)
    if not a.windowed and "default" in (a.sources["screen_width"], a.sources["viewing_distance"]):
        print("Warning: screen width or viewing distance is a default, not this display's: the "
              "visual angle is uncalibrated. Give the rig a screen geometry or pass "
              "--screen-width and --viewing-distance.", file=sys.stderr)
    rows, dropped = load_orders(a.assets, a.order, a.run, a.lead_in, a.duration)
    overlay = instruction_steps(rows, a.instructions_duration)
    if overlay / RATE < a.instructions_duration:
        print(f"Instructions shortened to {overlay/RATE:.2f} s, where the initial fixation "
              "baseline ends.", file=sys.stderr)
    instructions = (f"{RUNS[a.run-1]} | {len(rows)/RATE:.1f} seconds\n\n"
                    f"Keep looking at the central dot.\nPress {controls.describe(controls.actions)} "
                    "whenever its color changes.")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
    stem = output_stem(a)
    stem = stem.with_name(f"{stem.name}_{stamp}")
    stem.parent.mkdir(parents=True, exist_ok=True)
    meta = {k: str(v) if isinstance(v, Path) else v for k, v in vars(a).items()}
    meta.update(upstream_commit=UPSTREAM_COMMIT, psychopy_version=psychopy.__version__,
                run_label=RUNS[a.run-1], stimulus_rate_hz=RATE, dropped_lead_in_steps=dropped,
                planned_steps=len(rows), planned_duration_s=len(rows)/RATE, status="initializing",
                geometry_calibrated=not a.windowed, utc_started=stamp,
                xlib_threads_initialized=xlib_threads, instructions_text=instructions,
                instructions_steps=overlay, instructions_duration_s=overlay/RATE,
                controls_file=controls.record(), rig_file=rig.record() if rig is not None else None)
    steps, responses, flips = [], [], []
    win = scanner = pad = patch = None
    exit_status = 0
    scanner_events = []
    pulse_count = 0
    start_trigger = start_sync = None
    first_flip_host = None
    try:
        if kinds:
            from controller_input import Controller
            pad = Controller(kinds, a.gamepad_index)
            meta.update(controller=pad.kind, controller_name=pad.name, controller_index=pad.index)
        meta["response_devices"] = ["keyboard"] + ([pad.kind] if pad is not None else [])
        monitor = monitors.Monitor("retinotopy_session", width=a.screen_width, distance=a.viewing_distance)
        win = visual.Window(size=a.window_size, fullscr=not a.windowed, screen=a.display,
                            monitor=monitor, units="pix", color=(128, 128, 128), colorSpace="rgb255",
                            waitBlanking=a.vsync, allowGUI=a.windowed, autoLog=False)
        win.mouseVisible = False
        clock = core.Clock()
        kb = keyboard.Keyboard(clock=clock)
        stops = StopKeys(win)
        text = visual.TextStim(win, color="white", height=24, wrapWidth=min(900, win.size[0]-60), autoLog=False)
        if rig is not None and rig.photodiode is not None:
            corner, size_px = rig.photodiode
            centre, side = photodiode_square(win.size, a.window_size, corner, size_px)
            patch = visual.Rect(win, width=side, height=side, pos=centre, units="pix", lineColor=None,
                                fillColor=PATCH_DARK, colorSpace="rgb255", autoLog=False)
            meta["photodiode_patch"] = dict(corner=corner, size_px=size_px, window_side_px=side,
                                            window_centre_px=list(centre))

        def draw_patch(lit):
            if patch is not None:
                patch.fillColor = PATCH_LIT if lit else PATCH_DARK
                patch.draw()

        def status(message):
            text.text = message
            text.draw()
            draw_patch(False)
            win.flip()
            stops.check()

        def read_scanner():
            """Keep all pulses, including several edges returned in one batch."""
            nonlocal start_trigger, start_sync, pulse_count
            for item in scanner.read():
                if item["kind"] not in ("trigger", "trigger_release"):
                    continue
                if item["kind"] == "trigger":
                    pulse_count += 1
                    item["pulse_number"] = pulse_count
                    if pulse_count <= a.skip_triggers:
                        item["role"] = "skipped"
                    elif start_trigger is None and start_press is None:
                        item["role"] = "start"
                        start_trigger = item
                        start_sync = dict(scanner.sync)
                    else:
                        item["role"] = "subsequent"
                scanner_events.append(item)

        diameter, eccentricity = geometry(*win.size, a.screen_width, a.viewing_distance)
        if a.windowed:
            diameter = float(min(win.size))
            eccentricity = None  # A window's pixel width is not the physical monitor width.
        meta.update(window_pixels=[int(x) for x in win.size], stimulus_diameter_px=diameter,
                    actual_max_eccentricity_deg=eccentricity)
        patterns, masks, grid_image = preload(a.assets, a.run, rows, status)
        rgba = np.zeros((SIZE, SIZE, 4), dtype=np.uint8)
        stim = visual.ImageStim(win, image=Image.fromarray(rgba), size=(diameter, diameter),
                                units="pix", interpolate=False, autoLog=False)
        grid = visual.ImageStim(win, image=grid_image, size=(diameter, diameter), units="pix",
                                interpolate=False, autoLog=False)
        dot = visual.Circle(win, radius=7*diameter/SIZE, edges=64, units="pix", lineColor=None,
                            fillColor=COLORS[0], colorSpace="rgb255", autoLog=False)
        # Warm texture upload/drawing before the timed interval.
        if patterns:
            stim.setImage(compose(next(iter(patterns.values())), next(iter(masks.values())), rgba), log=False)
            stim.draw()
        dot.draw()
        grid.draw()
        win.flip()
        status("Measuring display refresh rate...")
        hz = win.getActualFrameRate(nIdentical=20, nMaxFrames=240, nWarmUpFrames=30, threshold=1)
        if hz is None or hz < 30:
            raise RuntimeError("Could not measure a stable display refresh rate >=30 Hz. Check display settings and retry.")
        period = 1.0 / hz
        meta.update(measured_refresh_hz=float(hz), refreshes_per_step=float(hz/RATE),
                    timing_policy="nearest-refresh, elapsed-time schedule; missed steps logged as skipped")
        win.refreshThreshold = 1.5*period
        # Upload the actual first texture before accepting the start pulse.
        first_mask, first_pattern, first_dot = map(int, rows[0])
        if first_mask >= 0:
            stim.setImage(compose(patterns[first_pattern], masks[first_mask], rgba), log=False)
        dot.fillColor = COLORS[first_dot]
        keyboard_trigger = not a.scanner and bool(a.trigger)
        start_press = None  # (control, clock time, source): the trigger key, or the experimenter's READY_KEY
        calibration = "Windowed preview (visual angle uncalibrated)" if a.windowed else f"Maximum eccentricity: {eccentricity:.2f} degrees"
        if a.scanner:
            status("Connecting to scanner input...\nDo not start the scanner yet.")
            from scanner_input import ScannerInput
            scanner = ScannerInput(a.trigger_bit, a.trigger_level)
            meta.update(python_version=sys.version.split()[0], python_executable=sys.executable,
                        pypixxlib_version=scanner.package_version, din_log_mode="Classic",
                        din_log_backend=scanner.log_backend)
        # Two steps, as in fmri-gym. The run is loaded and waits for the experimenter: nothing
        # starts it yet, so the pulses of another sequence (a localizer, a field map) pass by.
        # On READY_KEY it waits for the scanner, and says so on screen; the scanner alone (its
        # TTL or its trigger key) then starts it. No key or button does in its place: a run
        # started by hand is not aligned to the acquisition, and nothing in the images says so.
        # Without a scanner trigger (a rig whose sync mode is none) READY_KEY starts the run.
        # What the operator needs goes to the console.
        scanner_wait = (f"scanner TTL on DIN bit {a.trigger_bit}, active {a.trigger_level}" if a.scanner
                        else f"scanner key {a.trigger}" if keyboard_trigger else "")
        skip = f" (skip {a.skip_triggers}, start on pulse {a.skip_triggers+1})" if scanner_wait else ""
        print(f">>> READY {RUNS[a.run-1]} | {len(rows)/RATE:.1f} s | {calibration}\n"
              f"    Press {READY_KEY} to {'wait for the scanner' if scanner_wait else 'start the run (no scanner trigger)'}.\n"
              f"    {STOP_KEYS['run']} stops the run, {STOP_KEYS['session']} the session; "
              "the data are saved.", file=sys.stderr)
        status("Please keep your head as still as possible.")
        kb.clearEvents()
        ready = False
        while not ready:
            stops.check()
            ready = any(key_control(key.name) == READY_KEY
                        for key in kb.getKeys(waitRelease=False, clear=True))
            if pad is not None:
                pad.read()  # Presses here are nothing; reading surfaces a disconnect.
            if not ready:
                core.wait(.001)
        if scanner is not None:
            # Armed only now: loading, texture uploads and refresh measurement are done, and
            # the device retains edges from here, even during the waiting flip.
            scanner.arm()
            meta["scanner_armed_device_time_s"] = scanner.armed_time
        if scanner_wait:
            print(f">>> WAITING for the scanner: starts on {scanner_wait}{skip}; then "
                  f"{overlay/RATE:g} s of instructions.", file=sys.stderr)
            status("Waiting for scanner")  # Its check also stops on a READY_KEY that came with CTRL.
        else:
            stops.check()
        kb.clearEvents()
        clock.reset()
        if not scanner_wait:
            start_press = (READY_KEY, 0., "experimenter")
        while start_trigger is None and start_press is None:
            stops.check()
            if scanner is not None:
                read_scanner()  # First, so a hardware-timed pulse wins a tie with a key.
            for key in kb.getKeys(waitRelease=False, clear=True):
                control = key_control(key.name)
                if start_trigger is not None:
                    continue
                if keyboard_trigger and control == a.trigger:
                    pulse_count += 1
                    if pulse_count > a.skip_triggers:
                        start_press = (control, key.rt, "trigger_key")
                        break
            if pad is not None:
                pad.read()  # Presses before stimulus onset are no responses; reading surfaces disconnects.
            if start_trigger is None and start_press is None:
                core.wait(.001)
        meta["start_source"] = "vpixx_ttl" if start_trigger is not None else start_press[2]
        # Keep keyboard times relative to the first actual stimulus flip.
        def begin():
            nonlocal first_flip_host
            first_flip_host = perf_counter()
            if start_press is not None:
                meta["start_control"] = start_press[0]
                meta["start_key_to_first_flip_s"] = clock.getTime() - start_press[1]
            clock.reset()
        kb.clearEvents()
        win.callOnFlip(begin)
        win.recordFrameIntervals = True
        if pad is not None:
            pad.read()  # Flush any pre-run button events immediately before presenting.
        current = -1
        first_flip = None
        previous_dot = None
        last_flip = None
        patch_lit = False
        text.text = instructions
        meta["status"] = "running"
        while True:
            if first_flip is None:
                index = 0
            else:
                predicted = win.getFutureFlipTime(clock=None) - first_flip
                index = max(current, schedule_index(predicted, period))
            ending = index >= len(rows)
            changed = index != current
            if ending:
                patch_lit = False  # Clear to grey at the planned end, removing the final frame.
            else:
                mask_id, pattern_id, dot_id = map(int, rows[index])
                if changed:
                    if mask_id >= 0 and index != 0:
                        stim.setImage(compose(patterns[pattern_id], masks[mask_id], rgba), log=False)
                    dot.fillColor = COLORS[dot_id]
                    patch_lit = not patch_lit  # Each stimulus step is an edge for the photodiode.
                if index < overlay:
                    text.draw()  # In place of the fixation, within the blank baseline.
                else:
                    if mask_id >= 0:
                        stim.draw()
                    dot.draw()
                    grid.draw()  # Matches upstream's grid-over-dot draw order.
            draw_patch(patch_lit)
            absolute = win.flip()
            if absolute is None:
                raise RuntimeError("Window.flip did not return a timestamp; VSync is required.")
            if first_flip is None:
                first_flip = absolute
            elapsed = absolute - first_flip
            flips.append({"flip_index": len(flips), "onset_s": elapsed,
                          "interval_s": "" if last_flip is None else absolute-last_flip,
                          "step_index": -1 if ending else index,
                          "photodiode_lit": "" if patch is None else patch_lit})
            last_flip = absolute
            if changed and not ending:
                # A dot hidden by the instructions changes nothing the participant saw.
                dot_visible = index >= overlay
                dot_changed = dot_visible and previous_dot is not None and dot_id != previous_dot
                steps.append({"step_index": index, "source_row": index+dropped,
                              "target_onset_s": index/RATE, "actual_onset_s": elapsed,
                              "onset_error_s": elapsed-index/RATE, "mask_id": mask_id,
                              "pattern_id": pattern_id, "dot_color_id": dot_id,
                              "dot_visible": dot_visible, "dot_changed": dot_changed,
                              "status": "presented"})
                previous_dot = dot_id if dot_visible else None
                current = index
            abort = stops.poll()
            if abort:
                responses.append({"time_s": clock.getTime(), "kind": "abort", "key": STOP_KEYS[abort],
                                  "timing_source": "host_poll"})
            for key in kb.getKeys(waitRelease=False, clear=True):
                control = key_control(key.name)
                if keyboard_trigger and control == a.trigger:
                    responses.append({"time_s": key.rt, "kind": "trigger", "key": control})
                elif control in controls.actions:
                    responses.append({"time_s": key.rt, "kind": "response", "key": control,
                                      "action": controls.actions[control]})
            for control in pad.read() if pad is not None else ():
                if control in controls.actions:
                    responses.append({"time_s": clock.getTime(), "kind": "response", "key": control,
                                      "action": controls.actions[control], "timing_source": "host_poll"})
            if scanner is not None:
                read_scanner()  # Hardware retained every edge since the last read.
            if ending or abort:
                meta["status"] = "aborted" if abort else "completed"
                if abort:
                    meta["stopped_by"] = STOP_KEYS[abort]
                    exit_status = SESSION_STOPPED if abort == "session" else 0
                if abort and not ending:
                    draw_patch(False)
                    last_flip = win.flip()  # Remove stimulus immediately on abort.
                    flips.append({"flip_index": len(flips), "onset_s": last_flip-first_flip,
                                  "interval_s": last_flip-absolute, "step_index": -1,
                                  "photodiode_lit": "" if patch is None else False})
                meta["actual_duration_s"] = last_flip-first_flip
                break
    except StopRequest as stop:  # Before the first stimulus flip.
        meta.update(status="aborted", stopped_by=STOP_KEYS[stop.what])
        exit_status = SESSION_STOPPED if stop.what == "session" else 0
    except KeyboardInterrupt:  # Ctrl+C in the terminal, which stops the session script too.
        meta.update(status="aborted", stopped_by="Ctrl+C")
        exit_status = SESSION_STOPPED
    except Exception as exc:
        meta.update(status="error", error=f"{type(exc).__name__}: {exc}")
        raise
    finally:
        if scanner is not None:
            meta["scanner_max_pending_edges"] = scanner.max_pending
            meta["scanner_last_clock_sample"] = scanner.sync
            try:
                scanner.close()
            except Exception as exc:
                meta["scanner_cleanup_error"] = str(exc)
        # Device and host clocks differ. Preserve raw device times and explicitly
        # label the midpoint mapping as an estimate, never as physical onset.
        device_first_flip = None
        if start_trigger is not None:
            meta["scanner_start_trigger_device_time_s"] = start_trigger["device_time_s"]
            meta["scanner_start_clock_sample"] = start_sync
            if first_flip_host is not None:
                midpoint = (start_sync["host_before_s"] + start_sync["host_after_s"])/2
                device_first_flip = start_sync["device_time_s"] + first_flip_host-midpoint
                meta["scanner_trigger_to_first_flip_s_estimate"] = device_first_flip-start_trigger["device_time_s"]
                meta["scanner_clock_sample_span_s"] = start_sync["host_after_s"]-start_sync["host_before_s"]
                meta["scanner_detection_to_first_flip_s"] = first_flip_host-start_trigger["host_detected_s"]
        for item in scanner_events:
            item["since_start_trigger_s"] = (item["device_time_s"]-start_trigger["device_time_s"]
                                               if start_trigger is not None else "")
            item["time_s_estimate"] = (item["device_time_s"]-device_first_flip
                                       if device_first_flip is not None else "")
            item["host_detection_since_flip_s"] = (item["host_detected_s"]-first_flip_host
                                                    if first_flip_host is not None else "")
        if pad is not None:
            pad.close()
        if win is not None:
            meta["psychopy_dropped_refreshes"] = int(win.nDroppedFrames)
            win.close()
        if a.scanner:
            save_csv(str(stem)+"_scanner.csv", ["device_time_s", "since_start_trigger_s", "time_s_estimate",
                     "host_detected_s", "host_detection_since_flip_s", "kind", "key", "raw_din",
                     "pulse_number", "role"], scanner_events)
        shown = {s["step_index"]: s for s in steps}
        last_shown = max(shown, default=-1)
        for i, (mask_id, pattern_id, dot_id) in enumerate(rows):
            if i not in shown:
                steps.append({"step_index": i, "source_row": i+dropped, "target_onset_s": i/RATE,
                              "actual_onset_s": "", "onset_error_s": "", "mask_id": int(mask_id),
                              "pattern_id": int(pattern_id), "dot_color_id": int(dot_id),
                              "dot_visible": "", "dot_changed": "",
                              "status": "skipped" if i < last_shown or meta["status"] == "completed" else "not_presented"})
        steps.sort(key=lambda s: s["step_index"])
        # Associate responses by event timestamp, not by the time they were polled.
        visible_steps = [s for s in steps if s["status"] == "presented"]
        onsets = np.array([s["actual_onset_s"] for s in visible_steps])
        changes = [s["actual_onset_s"] for s in visible_steps if s["dot_changed"]]
        for response in responses:
            response.setdefault("timing_source", "host_poll" if response["kind"] == "mousepress" else "psychopy_keyboard")
            t = response["time_s"]
            j = int(np.searchsorted(onsets, t, side="right"))-1
            response["step_index"] = visible_steps[j]["step_index"] if j >= 0 else -1
            c = int(np.searchsorted(changes, t, side="right"))-1
            response["since_dot_change_s"] = t-changes[c] if c >= 0 else ""
        meta["skipped_steps"] = sum(s["status"] == "skipped" for s in steps)
        meta["presented_steps"] = len(visible_steps)
        save_csv(str(stem)+"_steps.csv", ["step_index", "source_row", "target_onset_s", "actual_onset_s",
                 "onset_error_s", "mask_id", "pattern_id", "dot_color_id", "dot_visible", "dot_changed",
                 "status"], steps)
        responses.sort(key=lambda response: response["time_s"])
        save_csv(str(stem)+"_responses.csv", ["time_s", "kind", "key", "action", "step_index",
                 "since_dot_change_s", "timing_source"], responses)
        save_csv(str(stem)+"_flips.csv", ["flip_index", "onset_s", "interval_s", "step_index",
                 "photodiode_lit"], flips)
        Path(str(stem)+"_session.json").write_text(json.dumps(meta, indent=2, default=json_scalar), encoding="utf-8")
        print(f"{meta['status']}: saved {stem}_*.csv and _session.json")
    if exit_status == SESSION_STOPPED:
        print(f"{meta['stopped_by']}: the session stops here (exit status {SESSION_STOPPED}).", file=sys.stderr)
    return exit_status


def main(argv=None):
    a = parse_args(argv)
    if a.validate_only:
        rig = apply_rig(a)
        validate_args(a)
        controls = load_controls(a.controls)
        kinds = controller_kinds(a, rig, controls)
        rows, dropped = load_orders(a.assets, a.order, a.run, a.lead_in, a.duration)
        patterns, masks, _ = preload(a.assets, a.run, rows)
        start = ("the VPixx DIN trigger, after " if a.scanner else f"scanner key {a.trigger}, after "
                 if a.trigger else "") + f"the experimenter's {READY_KEY}"
        print(f"Validated {RUNS[a.run-1]}: {len(rows)} steps, {len(rows)/RATE:.3f} s; "
              f"{len(patterns)} patterns, {len(masks)} masks; {dropped} baseline steps removed.\n"
              f"Controls {controls.path}: responses {controls.describe(controls.actions)}; "
              f"controller {' or '.join(kinds) if kinds else 'none needed'}; starts on {start}.")
        if rig is not None:
            print(f"Rig {rig.describe()}.")
        print(f"Output {output_stem(a)}_<date>_*.")
        return 0
    return run_experiment(a) or 0


if __name__ == "__main__":
    sys.exit(main())

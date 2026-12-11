"""Controls and rig files, read the way tomov/fmri-gym reads them.

A **controls file** (``--controls``) binds the participant's controls::

    {
        "controls": {"CONTROLLER_BUTTON_A": 0},
        "controls_to_dismiss": ["CONTROLLER_BUTTON_A", "SPACE"],
        "labels": {"CONTROLLER_BUTTON_A": "A"}
    }

- ``controls`` (required): each control that counts as a fixation-task
  response, mapped to the action code logged with each press of it.
- ``controls_to_dismiss`` (default ``["SPACE"]``): the operator's controls
  that dismiss the "Waiting for trigger" screen and start the run. The scanner
  (its VPixx TTL or trigger key) starts it too: whichever comes first.
- ``labels`` (optional): how a control is named on screen; without one, its
  name without ``CONTROLLER_BUTTON_``/``CONTROLLER_AXIS_``.
- Keys starting with ``#`` are comments.

Names are fmri-gym's (humans/inputs/control_names.py): a key by pygame's
constant without ``K_`` (``SPACE``, ``5``, ``EQUALS``, ``KP5``), a controller
control by SDL's (``CONTROLLER_BUTTON_A``, ``CONTROLLER_AXIS_TRIGGERRIGHT``).
Case does not matter, and PsychoPy's key names (``space``, ``equal``,
``num_5``) are accepted too. As in fmri-gym, the experimenter's keys (Escape,
Return, the modifiers, F1-F12) are never the participant's. Stick directions
are not read here.

A **rig file** (``--rig``) is an fmri-gym rig file
(``configs/<team>/rigs/<rig>.json``), read for what a retinotopy run uses:

- ``screen``: ``monitor`` (display index), ``is_fullscreen``, ``size`` (the
  window, when not fullscreen), ``has_vsync``, and ``geometry``
  (``width_cm``, ``height_cm``, ``distance_cm``) for the visual angle;
- ``inputs``: which controllers the participant may answer with;
- ``triggers``: ``sync`` ``wait`` starts the run on the key the scanner types
  (``sync.key``, fmri-gym's default ``EQUALS``) or the operator's
  ``controls_to_dismiss``; ``none`` on the operator's alone; ``send`` cannot
  start a retinotopy run;
- ``data_root``: the output folder;
- ``photodiode_patch``: the square under the rig's photodiode.

``start_fixation`` and ``end_fixation`` are not added: the retinotopy
schedules hold their own baseline, and extra seconds would shift every step
against the scanner's volumes. Audio, response keys, EyeLink, DBP_MEG and
measurement settings play no part here. All of it is filed with the run.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from controller_input import CONTROLS as CONTROLS_BY_KIND, KINDS as CONTROLLER_KINDS

# -- Control names (fmri-gym humans/inputs/control_names.py) ------------------------------
KEYBOARD_KEYS = frozenset((
    "UP", "DOWN", "LEFT", "RIGHT", "SPACE", "RETURN", "ESCAPE", "BACKSPACE", "TAB",
    "LSHIFT", "RSHIFT", "LCTRL", "RCTRL", "LALT", "RALT", "COMMA", "PERIOD", "SLASH",
    "SEMICOLON", "QUOTE", "MINUS", "EQUALS", "BACKQUOTE", "LEFTBRACKET", "RIGHTBRACKET",
    "BACKSLASH", "INSERT", "DELETE", "HOME", "END", "PAGEUP", "PAGEDOWN",
    *(f"F{n}" for n in range(1, 13)), *(f"KP{n}" for n in range(10)),
    "KP_ENTER", "KP_PLUS", "KP_MINUS", "KP_MULTIPLY", "KP_DIVIDE", "KP_PERIOD",
    *"ABCDEFGHIJKLMNOPQRSTUVWXYZ", *"0123456789"))
STICK_CONTROLS = frozenset(f"CONTROLLER_AXIS_{axis}{side}"
                           for axis, sides in (("LEFTX", ("_LEFT", "_RIGHT")),
                                               ("LEFTY", ("_UP", "_DOWN")),
                                               ("RIGHTX", ("_LEFT", "_RIGHT")),
                                               ("RIGHTY", ("_UP", "_DOWN")))
                           for side in ("", *sides))
CONTROLLER_CONTROLS = frozenset().union(*CONTROLS_BY_KIND.values())
CONTROLS = KEYBOARD_KEYS | CONTROLLER_CONTROLS | STICK_CONTROLS
#: Never the participant's: the run's stop and start keys, the modifiers, the function keys.
EXPERIMENTER_KEYS = frozenset(("ESCAPE", "RETURN", "LSHIFT", "RSHIFT", "LCTRL", "RCTRL",
                               "LALT", "RALT", *(f"F{n}" for n in range(1, 13))))
#: PsychoPy's key names that are not fmri-gym's upper-cased.
_PSYCHOPY_KEYS = {
    "equal": "EQUALS", "apostrophe": "QUOTE", "grave": "BACKQUOTE", "quoteleft": "BACKQUOTE",
    "bracketleft": "LEFTBRACKET", "bracketright": "RIGHTBRACKET", "num_enter": "KP_ENTER",
    "num_add": "KP_PLUS", "num_subtract": "KP_MINUS", "num_multiply": "KP_MULTIPLY",
    "num_divide": "KP_DIVIDE", "num_decimal": "KP_PERIOD",
    **{f"num_{n}": f"KP{n}" for n in range(10)}}


def control_name(name) -> str:
    """A control's fmri-gym name, whatever its case, or its PsychoPy key name.

    :raises ValueError: for a name that is no control.
    """
    if not isinstance(name, str) or not name.strip():
        raise ValueError(f"{name!r} is no control name")
    canonical = _PSYCHOPY_KEYS.get(name.strip().lower(), name.strip().upper())
    if canonical not in CONTROLS:
        raise ValueError(f"{name!r} is no control name (keys as SPACE, 5, EQUALS; controller "
                         "controls as CONTROLLER_BUTTON_A; see fmri-gym "
                         "humans/inputs/control_names.py)")
    return canonical


def key_control(psychopy_key) -> str | None:
    """The control a key PsychoPy reports is (``equal``: ``EQUALS``); ``None`` for a key
    fmri-gym does not name (Caps Lock, Command...).

    Without Psychtoolbox (its PsychHID does not load on macOS), PsychoPy's keyboard reads
    pyglet's events and names a key ``[name, time]``: the name is its first item."""
    if isinstance(psychopy_key, (list, tuple)):
        psychopy_key = psychopy_key[0] if psychopy_key else ""
    name = _PSYCHOPY_KEYS.get(psychopy_key, str(psychopy_key).upper())
    return name if name in KEYBOARD_KEYS else None


def short_name(control: str) -> str:
    """A control's name without ``CONTROLLER_BUTTON_`` or ``CONTROLLER_AXIS_``."""
    for prefix in ("CONTROLLER_BUTTON_", "CONTROLLER_AXIS_"):
        if control.startswith(prefix):
            return control[len(prefix):]
    return control


def _load_json(path, what: str) -> dict:
    path = Path(path)
    if not path.is_file():
        raise ValueError(f"{path}: no such {what}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"{path}: not JSON ({exc})") from None
    if not isinstance(data, dict):
        raise ValueError(f"{path}: expected a JSON object")
    return data


# -- Controls file ----------------------------------------------------------------------
@dataclass(frozen=True)
class Controls:
    """A controls file, checked, every name in fmri-gym's spelling."""

    path: str
    #: each response control -> the action code logged with it
    actions: dict
    #: the controls that start a run no scanner trigger starts
    dismiss: tuple
    #: control -> its name on screen
    labels: dict

    def label(self, control: str) -> str:
        return self.labels.get(control, short_name(control))

    def describe(self, controls) -> str:
        """``A``, ``A or Space``, ``Y, B or A``."""
        names = list(dict.fromkeys(self.label(c) for c in controls))
        return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} or {names[-1]}"

    def controller_controls(self) -> frozenset:
        """The controls of a controller that the run reads."""
        return frozenset(c for c in (*self.actions, *self.dismiss) if c not in KEYBOARD_KEYS)

    def record(self) -> dict:
        return {"path": self.path, "controls": dict(self.actions),
                "controls_to_dismiss": list(self.dismiss), "labels": dict(self.labels)}


def _participant_control(name, where: str, problems: list):
    """``name`` in fmri-gym's spelling if a participant may press it; else ``None``, the
    reason added to ``problems``."""
    try:
        control = control_name(name)
    except ValueError as exc:
        problems.append(f"{where}: {exc}")
        return None
    if control in EXPERIMENTER_KEYS:
        problems.append(f"{where}: {control} is an experimenter's key, never a participant's")
    elif control in STICK_CONTROLS:
        problems.append(f"{where}: {control}: stick directions are not read here; "
                        "bind a button or a trigger")
    else:
        return control
    return None


def load_controls(path) -> Controls:
    """The controls file at ``path``, checked.

    :raises ValueError: naming every problem in the file.
    """
    d = _load_json(path, "controls file")
    problems = [f"unknown key {k!r}; the keys are controls, controls_to_dismiss and labels"
                for k in d if k not in ("controls", "controls_to_dismiss", "labels")
                and not k.startswith("#")]
    actions = {}
    controls = d.get("controls")
    if not isinstance(controls, dict) or not controls:
        problems.append('"controls": missing; map each response control to the code logged '
                        'with it, e.g. {"CONTROLLER_BUTTON_A": 0}')
    else:
        for name, code in controls.items():
            if name == "":
                continue  # fmri-gym's "nothing held" action: no press, nothing to log
            if "+" in name:
                problems.append(f'"controls": {name!r}: bind each control on its own')
                continue
            control = _participant_control(name, '"controls"', problems)
            if control is None:
                continue
            if isinstance(code, bool) or not isinstance(code, int):
                problems.append(f'"controls": {name!r}: the action code must be an integer, '
                                f"got {code!r}")
            elif control in actions:
                problems.append(f'"controls": {control} is bound twice')
            else:
                actions[control] = code
        if not actions and not problems:
            problems.append('"controls": binds no control')
    dismiss = ()
    raw_dismiss = d.get("controls_to_dismiss", ["SPACE"])
    if not isinstance(raw_dismiss, list) or not raw_dismiss:
        problems.append(f'"controls_to_dismiss": expected a list of control names, '
                        f"got {raw_dismiss!r}")
    else:
        dismiss = tuple(dict.fromkeys(
            c for c in (_participant_control(n, '"controls_to_dismiss"', problems)
                        for n in raw_dismiss) if c is not None))
    labels = {}
    raw_labels = d.get("labels", {})
    if not isinstance(raw_labels, dict):
        problems.append(f'"labels": expected {{control: its name on screen}}, got {raw_labels!r}')
    else:
        for name, text in raw_labels.items():
            try:
                control = control_name(name)
            except ValueError as exc:
                problems.append(f'"labels": {exc}')
                continue
            if not isinstance(text, str) or not text.strip():
                problems.append(f'"labels": {name!r}: expected its name on screen, got {text!r}')
            else:
                labels[control] = text
    if problems:
        raise ValueError(f"{path}: " + "; ".join(problems))
    return Controls(path=str(path), actions=actions, dismiss=dismiss, labels=labels)


# -- Rig file ---------------------------------------------------------------------------
_SIZE = re.compile(r"([1-9]\d*)x([1-9]\d*)")
GEOMETRY_KEYS = ("width_cm", "height_cm", "distance_cm")
PHOTODIODE_CORNERS = ("br", "bl", "tr", "tl")
#: What a rig file may say that a retinotopy run does not use.
RIG_IGNORED = ("start_fixation", "end_fixation", "has_audio", "response_keys", "eyelink",
               "dbp_meg", "rig_measurement")


def _is_positive(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0


@dataclass(frozen=True)
class Rig:
    """What a retinotopy run uses of an fmri-gym rig file, fmri-gym's defaults where it is
    silent (humans/config/rig.py: ``DEFAULTS``, ``TriggerSettings``)."""

    path: str
    #: the file as written, filed with each run
    raw: dict
    window_size: tuple
    fullscreen: bool
    monitor: int
    vsync: bool
    #: width_cm, height_cm, distance_cm; ``None`` when the file gives no geometry
    geometry: dict | None
    inputs: tuple
    data_root: str
    #: ``wait`` for ``sync_key``, or ``none``
    sync_mode: str
    sync_key: str
    backend: str
    #: (corner, size in the window's pixels at ``window_size``); ``None``: no photodiode
    photodiode: tuple | None

    @property
    def controller_kinds(self) -> tuple:
        return tuple(k for k in CONTROLLER_KINDS if k in self.inputs)

    @property
    def ignored(self) -> list:
        """The keys of the file that the run does not use."""
        return [k for k in RIG_IGNORED if self.raw.get(k) not in (None, {}, [])]

    def settings(self, root: Path) -> dict:
        """The run's settings the rig decides, by their command-line names; a relative
        ``data_root`` is taken from ``root``."""
        out = {"display": self.monitor, "windowed": not self.fullscreen, "vsync": self.vsync,
               "window_size": self.window_size, "output": Path(root) / self.data_root}
        if self.geometry is not None:
            out.update(screen_width=self.geometry["width_cm"],
                       viewing_distance=self.geometry["distance_cm"])
        return out

    def describe(self) -> str:
        window = (f"fullscreen on display {self.monitor}" if self.fullscreen else
                  f"{self.window_size[0]}x{self.window_size[1]} window on display {self.monitor}")
        geometry = ("{width_cm:g}x{height_cm:g} cm at {distance_cm:g} cm".format(**self.geometry)
                    if self.geometry else "no geometry")
        start = f"trigger key {self.sync_key}" if self.sync_mode == "wait" else "no trigger key"
        return f"{self.path}: {window}, {geometry}, {start}"

    def record(self) -> dict:
        return {"path": self.path, "file": self.raw, "ignored": self.ignored}


def load_rig(path) -> Rig:
    """The fmri-gym rig file at ``path``, checked for what a retinotopy run uses.

    :raises ValueError: naming every problem in the file.
    """
    d = _load_json(path, "rig file")
    problems = []
    screen = d.get("screen", {})
    if not isinstance(screen, dict):
        raise ValueError(f'{path}: "screen": expected an object, got {screen!r}')
    size = screen.get("size", "1024x768")
    match = _SIZE.fullmatch(size) if isinstance(size, str) else None
    if match is None:
        problems.append(f'"screen": "size" must be <width>x<height> such as 1024x768, got {size!r}')
    monitor = screen.get("monitor", 0)
    if not isinstance(monitor, int) or isinstance(monitor, bool) or monitor < 0:
        problems.append(f'"screen": "monitor" must be a display index (0: the first), got {monitor!r}')
    flags = {k: screen.get(k, True) for k in ("is_fullscreen", "has_vsync")}
    problems += [f'"screen": "{k}" must be true or false, got {v!r}'
                 for k, v in flags.items() if not isinstance(v, bool)]
    geometry = screen.get("geometry")
    if geometry is not None and not (isinstance(geometry, dict) and set(geometry) == set(GEOMETRY_KEYS)
                                     and all(_is_positive(geometry[k]) for k in GEOMETRY_KEYS)):
        problems.append(f'"screen": "geometry" must be {{"width_cm", "height_cm", "distance_cm"}}, '
                        f"each more than 0, got {geometry!r}")
    inputs = d.get("inputs", ["keyboard"])
    if not (isinstance(inputs, list) and inputs
            and all(n in ("keyboard", *CONTROLLER_KINDS) for n in inputs)):
        problems.append(f'"inputs": expected names from keyboard, {", ".join(CONTROLLER_KINDS)}, '
                        f"got {inputs!r}")
    root = d.get("data_root", "data")
    if not isinstance(root, str) or not root:
        problems.append(f'"data_root" must be a folder, got {root!r}')
    triggers = d.get("triggers", {})
    sync = triggers.get("sync", {}) if isinstance(triggers, dict) else None
    mode = key = backend = None
    if not isinstance(sync, dict):
        problems.append(f'"triggers": expected {{"sync": {{...}}, "backend": ...}}, got {triggers!r}')
    else:
        mode = sync.get("mode", "wait")
        backend = triggers.get("backend", "null")
        if mode == "send":
            problems.append('"triggers": "sync": "mode" "send" starts the recording from the trigger '
                            'line, which a retinotopy run cannot do; use "wait" (a scanner key) '
                            'or "none" (a start control)')
        elif mode not in ("wait", "none"):
            problems.append(f'"triggers": "sync": unknown "mode" {mode!r}')
        try:
            key = control_name(sync.get("key", "EQUALS"))
            if key not in KEYBOARD_KEYS or key == "ESCAPE":
                raise ValueError(f"{key} is no key the scanner can type")
        except ValueError as exc:
            problems.append(f'"triggers": "sync": "key": {exc}')
    photodiode = d.get("photodiode_patch")
    if photodiode is not None:
        patch = {"corner": "br", "size_px": 120, **photodiode} if isinstance(photodiode, dict) else {}
        if (set(patch) != {"corner", "size_px"} or patch["corner"] not in PHOTODIODE_CORNERS
                or not isinstance(patch["size_px"], int) or not _is_positive(patch["size_px"])):
            problems.append(f'"photodiode_patch": expected {{"corner": one of '
                            f'{", ".join(PHOTODIODE_CORNERS)}, "size_px": pixels}}, got {photodiode!r}')
        else:
            photodiode = (patch["corner"], patch["size_px"])
    if problems:
        raise ValueError(f"{path}: " + "; ".join(problems))
    return Rig(path=str(path), raw=d, window_size=(int(match[1]), int(match[2])),
               fullscreen=flags["is_fullscreen"], monitor=monitor, vsync=flags["has_vsync"],
               geometry={k: float(geometry[k]) for k in GEOMETRY_KEYS} if geometry else None,
               inputs=tuple(inputs), data_root=root, sync_mode=mode, sync_key=key,
               backend=backend, photodiode=photodiode)

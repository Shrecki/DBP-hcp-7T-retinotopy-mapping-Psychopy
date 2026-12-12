"""Synthetic scanner tests. These do not certify physical scanner/display timing."""
import csv
import json
import struct
from pathlib import Path
import tempfile
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

import config_files as cf
import controller_input as ci
import retinotopy_scanner as r
from scanner_input import ScannerInput

KEYBOARD_CONTROLS = r.ROOT / "controls" / "keyboard.json"
GMPD3_CONTROLS = r.ROOT / "controls" / "gmpd3.json"


def write_json(folder, name, data):
    path = Path(folder) / name
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


class FakeDPx:
    def __init__(self, initial=31, selected=True, error=0, ram_unit=2):
        self.ram_unit = ram_unit
        self.raw = initial
        self.selected = selected
        self.time = 100.
        self._rows = []
        self.running = False
        self.closed = False
        self.debounce_disabled = False
        self.error = error
        self.pending_override = None

    def DPxOpen(self): pass
    def DPxSelectDevice(self, name): return int(self.selected)
    def DPxClose(self): self.closed = True
    def DPxUpdateRegCache(self): pass
    def DPxGetTime(self): return self.time
    def DPxGetError(self): return self.error
    def DPxGetDinValue(self): return self.raw
    def DPxDisableDinLogEvents(self): self.running = False
    def DPxEnableDinLogEvents(self): self.running = True
    def DPxIsDinLogEvents(self): return self.running
    def DPxIsDoutDinLoopback(self): return False
    def DPxGetDinDataDir(self): return 0
    def DPxGetRamSize(self): return 32_000_000
    def DPxEnableDinLogTimetags(self): pass
    def DPxEnableDinStabilize(self): pass
    def DPxDisableDinDebounce(self): self.debounce_disabled = True
    def DPxSetDinBuff(self, base, size):
        self.base, self.size, self.offset = base, size, 0
        self.memory = bytearray(size)
    @property
    def rows(self):
        return self._rows
    @rows.setter
    def rows(self, events):
        self._rows = events
        for t, bits in events:
            struct.pack_into("<QH", self.memory, self.offset, round(t * 1e9), bits)
            self.offset = (self.offset + 10) % self.size
    def DPxGetDinBuffWriteAddr(self):
        if self.pending_override is not None:
            return self.base + self.pending_override * 10
        return self.base + self.offset
    def DPxReadRam(self, addr, length):
        if length % 2:
            self.error = "DPX_ERR_RAM_READ_LEN_ODD"
            return b""
        start = addr - self.base
        end = start + length * self.ram_unit
        assert 0 <= start < end <= self.size
        raw = self.memory[start:end]
        return np.frombuffer(raw, dtype="<u2") if self.ram_unit == 2 else bytes(raw)


class InputTests(unittest.TestCase):
    def device(self, initial=31, error=0, ram_unit=2, **kwargs):
        fake = FakeDPx(initial, error=error, ram_unit=ram_unit)
        module = ModuleType("pypixxlib")
        module._libdpx = fake
        with patch.dict("sys.modules", {"pypixxlib": module}):
            scanner = ScannerInput(**kwargs)
        self.addCleanup(scanner.close)
        scanner.arm()
        return fake, scanner

    def test_symbolic_success_during_connect_arm_and_read(self):
        fake, scanner = self.device(error="DPX_SUCCESS")
        fake.rows = [(100.01, 15)]
        self.assertEqual(scanner.read()[0]["kind"], "trigger")
        fake.error = "DPX_ERR_USB"
        with self.assertRaisesRegex(RuntimeError, "DPX_ERR_USB"):
            scanner.read()

    def test_monitor_reports_unassigned_line_and_both_edges(self):
        fake, scanner = self.device()
        fake.rows = [(100.001, 31 | (1 << 12)), (100.002, 31)]
        self.assertEqual([(e["key"], e["kind"]) for e in scanner.read(monitor_all=True)],
                         [("DIN12", "rising"), ("DIN12", "falling")])

    def test_short_pulse_and_release_in_same_batch_are_retained(self):
        fake, scanner = self.device()
        fake.rows = [(100.001, 15), (100.0011, 31)]
        events = scanner.read()
        self.assertEqual([e["kind"] for e in events], ["trigger", "trigger_release"])
        self.assertEqual([e["device_time_s"] for e in events], [100.001, 100.0011])
        self.assertTrue(fake.debounce_disabled)

    def test_multiple_pulses_and_box_response_are_not_collapsed(self):
        fake, scanner = self.device()
        fake.rows = [(100.001, 15), (100.002, 31), (100.003, 15),
                     (100.004, 31), (100.005, 30), (100.006, 31)]
        events = scanner.read()
        self.assertEqual([e["kind"] for e in events],
                         ["trigger", "trigger_release", "trigger", "trigger_release", "boxpress", "boxrelease"])
        self.assertEqual(events[-2]["key"], "red")

    def test_active_input_at_arming_requires_release_then_fresh_edge(self):
        fake, scanner = self.device(initial=15)
        self.assertEqual(scanner.read(), [])
        fake.rows = [(100.001, 15), (100.002, 31), (100.003, 15)]
        events = scanner.read()
        self.assertEqual([e["kind"] for e in events], ["trigger_release", "trigger"])
        self.assertEqual(events[-1]["device_time_s"], 100.003)

    def test_stale_log_rows_do_not_revert_the_arm_snapshot(self):
        fake, scanner = self.device(initial=15)
        fake.rows = [(99.9, 31), (100., 31), (100.001, 15)]
        self.assertEqual(scanner.read(), [])
        fake.rows = [(100.002, 31), (100.003, 15)]
        self.assertEqual([e["kind"] for e in scanner.read()], ["trigger_release", "trigger"])

    def test_wrap_preserves_both_edges(self):
        fake, scanner = self.device()
        fake.offset = scanner.read_offset = fake.size - 10
        fake.rows = [(100.001, 15), (100.002, 31)]
        self.assertEqual([e["kind"] for e in scanner.read()], ["trigger", "trigger_release"])
        self.assertEqual(scanner.read(), [])

    def test_single_and_simultaneous_button_edges_in_both_ram_formats(self):
        for unit in (1, 2):
            with self.subTest(unit=unit):
                fake, scanner = self.device(ram_unit=unit)
                fake.offset = scanner.read_offset = fake.size - 10
                for t, bits, expected in [(100.1, 30, ["boxpress"]),
                                          (100.2, 31, ["boxrelease"]),
                                          (100.3, 14, ["boxpress", "trigger"])]:
                    fake.rows = [(t, bits)]
                    result = scanner.read()
                    self.assertEqual([e["kind"] for e in result], expected)
                    self.assertEqual([e["device_time_s"] for e in result], [t] * len(expected))
                    self.assertEqual(scanner.read(), [])

    def test_device_error_identifies_first_arming_call(self):
        fake, scanner = self.device()
        fake.DPxEnableDinLogTimetags = lambda: setattr(fake, "error", "DPX_ERR_USB_SYSDEVSEL_INDEX")
        with self.assertRaisesRegex(RuntimeError, "DPxEnableDinLogTimetags.*DPX_ERR_USB_SYSDEVSEL_INDEX"):
            scanner.arm()

    def test_raw_zero_uses_bit_values_without_binary_string_errors(self):
        fake, scanner = self.device()
        fake.rows = [(100.001, 0)]
        events = scanner.read()
        self.assertEqual(sum(e["kind"] == "trigger" for e in events), 1)
        self.assertEqual(sum(e["kind"] == "boxpress" for e in events), 4)

    def test_high_polarity_and_different_trigger_bit(self):
        fake, scanner = self.device(initial=15, trigger_bit=7, trigger_level=1)
        fake.rows = [(100.001, 143), (100.002, 15)]
        self.assertEqual([e["kind"] for e in scanner.read()], ["trigger", "trigger_release"])

    def test_missing_device_closes_connection(self):
        fake = FakeDPx(selected=False)
        module = ModuleType("pypixxlib")
        module._libdpx = fake
        with patch.dict("sys.modules", {"pypixxlib": module}):
            with self.assertRaisesRegex(RuntimeError, "not found"):
                ScannerInput()
        self.assertTrue(fake.closed)

    def test_stopped_logging_and_nearly_full_buffer_fail_explicitly(self):
        fake, scanner = self.device()
        fake.running = False
        with self.assertRaisesRegex(RuntimeError, "stopped"):
            scanner.read()
        fake.running = True
        fake.pending_override = 9000
        with self.assertRaisesRegex(RuntimeError, "nearly full"):
            scanner.read()

    def test_error_during_log_transfer_rejects_returned_events(self):
        fake, scanner = self.device()
        fake.rows = [(100.001, 15)]
        original_read = fake.DPxReadRam
        def failed_transfer(status, count):
            rows = original_read(status, count)
            fake.error = 77
            return rows
        fake.DPxReadRam = failed_transfer
        with self.assertRaisesRegex(RuntimeError, "77"):
            scanner.read()

    def test_invalid_gui_values_are_rejected_after_parsing(self):
        for field, value in (("trigger_bit", 16), ("trigger_bit", -1),
                             ("trigger_level", 2),):
            with self.subTest(field=field, value=value):
                arguments = r.parse_args([])
                r.apply_rig(arguments)
                setattr(arguments, field, value)
                with self.assertRaises(ValueError):
                    r.validate_args(arguments)


class ControllerTests(unittest.TestCase):
    PG = dict(JOYBUTTONDOWN=1, JOYDEVICEREMOVED=3, CONTROLLERBUTTONDOWN=4,
              CONTROLLERAXISMOTION=5, CONTROLLERDEVICEREMOVED=6)

    def pad(self, kind, events):
        pad = ci.Controller.__new__(ci.Controller)
        pad.kind, pad.instance, pad.name, pad.held = kind, 7, "simulated", set()
        pad.buttons = {i: name for i, name in enumerate(ci.XBOX_BUTTONS)}
        pad.triggers = {4: "CONTROLLER_AXIS_TRIGGERLEFT", 5: "CONTROLLER_AXIS_TRIGGERRIGHT"}
        pad.pg = SimpleNamespace(**self.PG, event=SimpleNamespace(get=lambda: events))
        return pad

    def test_gmpd3_sdl_button_mapping_and_device_filter(self):
        events = [SimpleNamespace(instance_id=7, type=1, button=i) for i in range(6)]
        events.extend([SimpleNamespace(instance_id=9, type=1, button=1),
                       SimpleNamespace(instance_id=7, type=2, button=1)])
        self.assertEqual(self.pad(ci.GMPD3, events).read(),
                         ["CONTROLLER_BUTTON_Y", "CONTROLLER_BUTTON_B", "CONTROLLER_BUTTON_X",
                          "CONTROLLER_AXIS_TRIGGERLEFT", "CONTROLLER_BUTTON_A",
                          "CONTROLLER_AXIS_TRIGGERRIGHT"])

    def test_xbox_buttons_and_trigger_pressed_once_past_half_travel(self):
        axis = lambda value: SimpleNamespace(instance_id=7, type=5, axis=5, value=value)
        events = [SimpleNamespace(instance_id=7, type=4, button=0), axis(10000), axis(20000),
                  axis(30000), axis(12000), axis(5000), axis(25000)]
        self.assertEqual(self.pad(ci.XBOX, events).read(),
                         ["CONTROLLER_BUTTON_A", "CONTROLLER_AXIS_TRIGGERRIGHT",
                          "CONTROLLER_AXIS_TRIGGERRIGHT"])

    def test_unplugged_controller_fails_explicitly(self):
        for kind, removed in ((ci.GMPD3, 3), (ci.XBOX, 6)):
            with self.subTest(kind=kind):
                pad = self.pad(kind, [SimpleNamespace(instance_id=7, type=removed)])
                with self.assertRaisesRegex(RuntimeError, "disconnected"):
                    pad.read()


class ControlsFileTests(unittest.TestCase):
    def load(self, data):
        with tempfile.TemporaryDirectory() as tmp:
            return cf.load_controls(write_json(tmp, "controls.json", data))

    def test_example_in_fmri_gym_names_with_any_case(self):
        controls = self.load({"controls": {"CONTROLLER_BUTTON_A": 0},
                              "controls_to_dismiss": ["CONTROLLER_BUTTON_A", "space"],
                              "labels": {"CONTROLLER_BUTTON_A": "A"}})
        self.assertEqual(controls.actions, {"CONTROLLER_BUTTON_A": 0})
        self.assertEqual(controls.dismiss, ("CONTROLLER_BUTTON_A", "SPACE"))
        self.assertEqual(controls.describe(controls.dismiss), "A or SPACE")
        self.assertEqual(controls.controller_controls(), {"CONTROLLER_BUTTON_A"})

    def test_psychopy_key_names_and_defaults(self):
        controls = self.load({"controls": {"num_1": 1, "equal": 2, "": 0}})
        self.assertEqual(controls.actions, {"KP1": 1, "EQUALS": 2})
        self.assertEqual(controls.dismiss, ("SPACE",))
        self.assertEqual(cf.key_control("num_1"), "KP1")
        self.assertIsNone(cf.key_control("lcommand"))
        self.assertEqual(cf.key_control(["space", 1.5]), "SPACE")   # PsychoPy without Psychtoolbox

    def test_shipped_controls_files_load(self):
        self.assertEqual(cf.load_controls(KEYBOARD_CONTROLS).actions, {"SPACE": 0})
        gmpd3 = cf.load_controls(GMPD3_CONTROLS)
        self.assertEqual(gmpd3.actions, {"CONTROLLER_BUTTON_A": 0})  # One response button.
        self.assertEqual(gmpd3.describe(gmpd3.actions), "A")
        self.assertEqual(gmpd3.dismiss, ("SPACE",))  # The operator's, never the participant's.

    def test_every_problem_is_named(self):
        cases = [({}, "missing"),
                 ({"controls": {"CONTROLLER_BUTTON_Z": 0}}, "no control name"),
                 ({"controls": {"escape": 0}}, "experimenter's key"),
                 ({"controls": {"CONTROLLER_AXIS_LEFTX_LEFT": 0}}, "stick"),
                 ({"controls": {"A": "zero"}}, "integer"),
                 ({"controls": {"A+B": 0}}, "on its own"),
                 ({"controls": {"A": 0}, "controls_to_dismiss": "SPACE"}, "list"),
                 ({"controls": {"A": 0}, "labels": {"A": ""}}, "name on screen"),
                 ({"controls": {"A": 0}, "curriculum": []}, "unknown key")]
        for data, message in cases:
            with self.subTest(data=data), self.assertRaisesRegex(ValueError, message):
                self.load(data)


FMRI_RIG = {"pi": "MT", "modality": "fmri",
            "screen": {"size": "800x600", "is_fullscreen": False, "monitor": 1, "has_vsync": True,
                       "geometry": {"width_cm": 44.5, "height_cm": 25.0, "distance_cm": 122.0}},
            "inputs": ["keyboard", "current_designs_gamepad3"], "start_fixation": 10.0,
            "end_fixation": 10.0, "triggers": {"sync": {"mode": "wait", "key": "5"}, "backend": "null"},
            "photodiode_patch": {"corner": "br", "size_px": 100}}


class RigFileTests(unittest.TestCase):
    def load(self, data):
        with tempfile.TemporaryDirectory() as tmp:
            return cf.load_rig(write_json(tmp, "rig.json", data))

    def test_fmri_rig_settings(self):
        rig = self.load(FMRI_RIG)
        self.assertEqual(rig.settings(Path("/x")), {
            "display": 1, "windowed": True, "vsync": True, "window_size": (800, 600),
            "output": Path("/x/data"), "screen_width": 44.5, "viewing_distance": 122.0})
        self.assertEqual((rig.sync_mode, rig.sync_key, rig.photodiode), ("wait", "5", ("br", 100)))
        self.assertEqual(rig.controller_kinds, (ci.GMPD3,))
        self.assertEqual(rig.ignored, ["start_fixation", "end_fixation"])

    def test_fmri_gym_defaults_for_a_minimal_rig(self):
        rig = self.load({"screen": {"geometry": {"width_cm": 28.6, "height_cm": 17.9, "distance_cm": 50}}})
        self.assertEqual((rig.fullscreen, rig.monitor, rig.window_size), (True, 0, (1024, 768)))
        self.assertEqual((rig.sync_mode, rig.sync_key, rig.inputs), ("wait", "EQUALS", ("keyboard",)))
        self.assertIsNone(rig.photodiode)

    def test_unusable_rigs_are_refused(self):
        cases = [({"triggers": {"sync": {"mode": "send"}, "backend": "serial"}}, "send"),
                 ({"screen": {"size": "big"}}, "size"),
                 ({"screen": {"geometry": {"width_cm": 0, "height_cm": 1, "distance_cm": 1}}}, "geometry"),
                 ({"inputs": ["keyboard", "joystick"]}, "inputs"),
                 ({"triggers": {"sync": {"mode": "wait", "key": "CONTROLLER_BUTTON_A"}}}, "key"),
                 ({"photodiode_patch": {"corner": "middle"}}, "photodiode_patch")]
        for data, message in cases:
            with self.subTest(data=data), self.assertRaisesRegex(ValueError, message):
                self.load(data)

    def test_photodiode_square_sits_in_the_scaled_canvas_corner(self):
        self.assertEqual(r.photodiode_square((1024, 768), (1024, 768), "br", 120), ((452.0, -324.0), 120.0))
        (x, y), side = r.photodiode_square((1920, 1080), (1024, 768), "tl", 120)
        self.assertAlmostEqual(side, 168.75)
        self.assertAlmostEqual(x, -720 + 84.375)
        self.assertAlmostEqual(y, 540 - 84.375)


class InstructionTests(unittest.TestCase):
    def test_instructions_never_outlast_the_initial_blank(self):
        rows = np.array([[-1, 0, 0]] * 5 + [[3, 0, 0]] * 4, dtype=np.int32)
        self.assertEqual(r.instruction_steps(rows, 0.2), 3)
        self.assertEqual(r.instruction_steps(rows, 10), 5)  # Never over a stimulus step.
        self.assertEqual(r.instruction_steps(rows, 0), 0)
        self.assertEqual(r.instruction_steps(rows[5:], 5), 0)  # --lead-in 0: none.


class X11Tests(unittest.TestCase):
    def test_thread_safe_xlib_on_linux_only(self):
        calls = []
        xlib = SimpleNamespace(XInitThreads=lambda: calls.append(1) or 1)
        with patch.object(r.sys, "platform", "linux"), patch("ctypes.CDLL", return_value=xlib):
            self.assertTrue(r.init_x11_threads())
        self.assertEqual(calls, [1])
        with patch.object(r.sys, "platform", "linux"), patch("ctypes.CDLL", side_effect=OSError):
            self.assertFalse(r.init_x11_threads())  # No Xlib installed.
        with patch.object(r.sys, "platform", "darwin"), patch("ctypes.CDLL") as cdll:
            self.assertFalse(r.init_x11_threads())
        cdll.assert_not_called()


class SettingsTests(unittest.TestCase):
    def resolve(self, argv, rig=FMRI_RIG):
        with tempfile.TemporaryDirectory() as tmp:
            a = r.parse_args(argv + ["--rig", str(write_json(tmp, "rig.json", rig))] if rig else argv)
            loaded = r.apply_rig(a)
            r.validate_args(a)
        return a, loaded

    def test_without_a_rig_the_old_defaults_hold(self):
        a, rig = self.resolve([], rig=None)
        self.assertIsNone(rig)
        self.assertTrue(a.dialog)
        self.assertEqual((a.scanner, a.trigger, a.display, a.windowed, a.screen_width), (True, "", 0, False, 30.0))
        self.assertEqual(a.controls, KEYBOARD_CONTROLS)

    def test_rig_fills_what_flags_leave_unset(self):
        a, _ = self.resolve(["--display", "2", "--screen-width", "40"])
        self.assertEqual((a.display, a.screen_width, a.viewing_distance), (2, 40.0, 122.0))
        self.assertEqual((a.windowed, a.window_size, a.scanner, a.trigger), (True, (800, 600), False, "5"))
        self.assertEqual(a.sources["display"], "command line")
        self.assertEqual(a.sources["viewing_distance"], "rig")

    def test_vpixx_and_trigger_flags_override_the_rig(self):
        a, _ = self.resolve(["--vpixx"])
        self.assertTrue(a.scanner)
        a, _ = self.resolve(["--trigger", "equal"])
        self.assertEqual(a.trigger, "EQUALS")
        a, _ = self.resolve([], rig={**FMRI_RIG, "triggers": {"sync": {"mode": "none"}}})
        self.assertEqual((a.scanner, a.trigger), (False, ""))

    def test_dialog_only_when_subject_run_rig_or_controls_is_missing(self):
        full = ["-s", "1", "-r", "2", "--rig", "x.json", "--controls", "y.json"]
        self.assertFalse(r.parse_args(full).dialog)
        for i in range(0, len(full), 2):
            with self.subTest(missing=full[i]):
                self.assertTrue(r.parse_args(full[:i] + full[i+2:]).dialog)

    def test_controller_needed_only_for_controller_controls(self):
        keyboard = cf.load_controls(KEYBOARD_CONTROLS)
        gmpd3 = cf.load_controls(GMPD3_CONTROLS)
        a, rig = self.resolve([])
        self.assertEqual(r.controller_kinds(a, rig, keyboard), ())
        self.assertEqual(r.controller_kinds(a, rig, gmpd3), (ci.GMPD3,))
        a, rig = self.resolve([], rig={**FMRI_RIG, "inputs": ["keyboard"]})
        with self.assertRaisesRegex(ValueError, "no controller"):
            r.controller_kinds(a, rig, gmpd3)
        a, rig = self.resolve([], rig=None)  # Without a rig, any pad with these buttons.
        self.assertEqual(r.controller_kinds(a, rig, gmpd3), (ci.GMPD3, ci.XBOX))
        with tempfile.TemporaryDirectory() as tmp:
            start = cf.load_controls(write_json(tmp, "c.json", {"controls": {"CONTROLLER_BUTTON_START": 0}}))
        self.assertEqual(r.controller_kinds(a, rig, start), (ci.XBOX,))

    def test_trigger_key_cannot_be_a_response(self):
        a, rig = self.resolve([])
        with tempfile.TemporaryDirectory() as tmp:
            controls = cf.load_controls(write_json(tmp, "c.json", {"controls": {"5": 0}}))
        with self.assertRaisesRegex(ValueError, "trigger key"):
            r.controller_kinds(a, rig, controls)


class OutputNameTests(unittest.TestCase):
    def test_participant_session_and_order(self):
        self.assertEqual(r.bids_names("3"), ("sub-003", None, 3))
        self.assertEqual(r.bids_names("sub-BC03", "1"), ("sub-BC03", "ses-001", 3))
        self.assertEqual(r.bids_names("BC03", "ses-012"), ("sub-BC03", "ses-012", 3))
        self.assertEqual(r.bids_names("sub-test", " "), ("sub-test", None, 0))
        self.assertEqual(r.bids_names("sub-BC101", "pilot", order=7), ("sub-BC101", "ses-pilot", 7))
        for subject, session in (("sub-", None), ("BC 03", None), ("3", "ses_1")):
            with self.subTest(subject=subject, session=session), self.assertRaises(ValueError):
                r.bids_names(subject, session)
        with self.assertRaises(ValueError):
            r.bids_names("3", order=-1)

    def stem(self, argv):
        a = r.parse_args(argv)
        r.apply_rig(a)
        r.validate_args(a)
        return r.output_stem(a)

    def test_bids_tree_in_the_data_root_and_output_as_it_is(self):
        self.assertEqual(self.stem(["-s", "sub-BC03", "--session", "1", "-r", "3"]),
                         r.ROOT / "data" / "sub-BC03" / "ses-001" / "beh" / "sub-BC03_ses-001_task-RETCCW")
        self.assertEqual(self.stem(["-s", "7"]), r.ROOT / "data" / "sub-007" / "beh" / "sub-007_task-RETBAR1")
        self.assertEqual(self.stem(["-s", "7", "--session", "2", "--output", "/x/y"]),
                         Path("/x/y") / "sub-007_ses-002_task-RETBAR1")

    def test_missing_stimulus_order_is_named(self):
        with self.assertRaisesRegex(ValueError, "--order"):
            r.load_orders(r.ROOT / "assets", 101, 1)


class RuntimeTests(unittest.TestCase):
    """Use independent fake host/device clocks, never real PsychoPy or USB."""
    def simulate(self, output, preview=False, abort_wait=False, abort_run=False, batch_start=False,
                 connect_error=False, keyboard_ttl=False, controls=GMPD3_CONTROLS, space_start=None,
                 pad_start=False, run_keys=(), arguments=None, extra=(), stop="run",
                 early_keys=()):
        if space_start is None:
            space_start = preview  # The operator's Space, first thing on the waiting screen.
        state = SimpleNamespace(time=0., started=False, frames=0, key_started=not space_start,
                                scanner_reads=0, closed=False, scanner_closed=False,
                                resets=[], scans_at_start=None, sent_frames=set(),
                                window=None, pads=[], pad_reads=0, fives=0, x11=[], texts=[],
                                early=list(early_keys), ready=False, armed_ready=None)

        class Clock:
            def __init__(self): self.zero = state.time
            def reset(self):
                self.zero = state.time
                state.resets.append(state.time)
            def getTime(self): return state.time-self.zero

        class Window:
            def __init__(self, **kwargs):
                self.size = np.array([1920, 1080], dtype=np.int64)
                self.nDroppedFrames = 0
                self.callbacks = []
                state.window = kwargs
                # pyglet's window: the stop keys arrive here, with CTRL held.
                self.winHandle = SimpleNamespace(push_handlers=self.push_handlers,
                                                 dispatch_events=self.dispatch_events)
            def push_handlers(self, on_key_press): self.on_key_press = on_key_press
            def dispatch_events(self):
                if ((abort_wait and not state.started and state.scanner_reads >= 4)
                        or (abort_run and state.frames == 5)):
                    symbol = r.PYGLET_ESCAPE if stop == "session" else r.PYGLET_RETURN
                    self.on_key_press(symbol, r.PYGLET_CTRL)
            def flip(self):
                state.time += 1/60
                if state.started:
                    state.frames += 1
                for callback in self.callbacks:
                    callback()
                self.callbacks = []
                return state.time
            def callOnFlip(self, callback):
                state.started = True
                state.scans_at_start = state.scanner_reads
                self.callbacks.append(callback)
            def getActualFrameRate(self, **kwargs): return 60.
            def getFutureFlipTime(self, **kwargs): return state.time+1/60
            def close(self): state.closed = True

        class Stim:
            def __init__(self, *args, **kwargs): pass
            def draw(self): pass
            def setImage(self, *args, **kwargs): pass

        class Text(Stim):
            text = ""
            def draw(self): state.texts.append((state.started, self.text))

        class Keyboard:
            def __init__(self, clock): self.clock = clock
            def clearEvents(self): pass
            def getKeys(self, keyList=None, **kwargs):
                if keyList:
                    return []
                if not state.ready:  # The experimenter's RETURN, after any keys that came early.
                    name = state.early.pop(0) if state.early else "return"
                    state.ready = name == "return"
                    return [SimpleNamespace(name=name, rt=self.clock.getTime())]
                if not state.key_started:
                    state.key_started = True
                    return [SimpleNamespace(name="space", rt=self.clock.getTime())]
                if keyboard_ttl and not state.started:
                    state.fives += 1
                    return [SimpleNamespace(name="5", rt=self.clock.getTime())]
                if state.started and state.frames == 4 and state.frames not in state.sent_frames:
                    return [SimpleNamespace(name=name, rt=self.clock.getTime()) for name in run_keys]
                return []

        class Scanner:
            package_version = "synthetic"
            log_backend = "synthetic"
            def __init__(self, *args):
                if connect_error:
                    raise RuntimeError("simulated controller failure")
                self.max_pending = np.int64(0)
                self.sync = None
            def arm(self):
                state.armed_ready = state.ready
                self.armed_time = 100+state.time
            def read(self):
                state.scanner_reads += 1
                self.sync = dict(device_time_s=100+state.time, host_before_s=state.time-.0001,
                                 host_after_s=state.time+.0001)
                events = []
                def item(kind, when, key="scanner"):
                    return dict(kind=kind, device_time_s=100+when, host_detected_s=state.time,
                                key=key, raw_din=15 if kind == "trigger" else 31)
                if not state.started and not abort_wait:
                    if batch_start and state.scanner_reads == 3:
                        for offset in (-.0008, -.0005, -.0002):
                            events += [item("trigger", state.time+offset),
                                       item("trigger_release", state.time+offset+.0001)]
                    elif not batch_start and state.scanner_reads in (3, 4, 5):
                        events += [item("trigger", state.time-.0002),
                                   item("trigger_release", state.time-.0001)]
                if state.started and state.frames not in state.sent_frames:
                    state.sent_frames.add(state.frames)
                    if state.frames in (3, 8, 12):
                        events += [item("trigger", state.time-.0002), item("trigger_release", state.time-.0001)]
                    if state.frames == 5:
                        events.append(item("boxpress", state.time-.001, "red"))
                self.max_pending = max(self.max_pending, len(events))
                return events
            def close(self): state.scanner_closed = True

        psychopy = ModuleType("psychopy")
        psychopy.__version__ = "synthetic-test"
        psychopy.core = SimpleNamespace(Clock=Clock, wait=lambda duration: setattr(state, "time", state.time+duration))
        psychopy.event = SimpleNamespace(Mouse=lambda **kwargs: SimpleNamespace(getPressed=lambda: [False]*3))
        psychopy.gui = SimpleNamespace()
        psychopy.monitors = SimpleNamespace(Monitor=lambda *args, **kwargs: None)
        psychopy.visual = SimpleNamespace(Window=Window, TextStim=Text, ImageStim=Stim, Circle=Stim, Rect=Stim)
        hardware = ModuleType("psychopy.hardware")
        hardware.keyboard = SimpleNamespace(Keyboard=Keyboard)
        class Pad:
            name = "simulated GMPD3"
            index = 0
            def __init__(self, kinds, index):
                self.kind = kinds[0]
                state.pads.append(kinds)
            def read(self):
                state.pad_reads += 1
                if pad_start and not state.started and state.pad_reads == 3:
                    return ["CONTROLLER_BUTTON_A"]
                # B then A: only the button the controls file binds is a response.
                return ["CONTROLLER_BUTTON_B", "CONTROLLER_BUTTON_A"] if state.started and state.frames == 5 else []
            def close(self): pass

        scanner_module = ModuleType("scanner_input")
        scanner_module.ScannerInput = Scanner
        rows = np.array([[-1, 0, 0 if index < 2 else 1] for index in range(9)], dtype=np.int32)
        if arguments is None:
            arguments = ["--no-dialog", "--windowed", "--duration", "0.6", "--skip-triggers", "2",
                         "--output", str(output), "--controls", str(controls)]
            if connect_error:
                arguments.remove("--windowed")
            if preview:
                arguments.append("--keyboard-preview")
            if keyboard_ttl:
                arguments += ["--no-vpixx", "--trigger", "5"]
            arguments += list(extra)
        modules = {"psychopy": psychopy, "psychopy.hardware": hardware, "scanner_input": scanner_module,
                   "controller_input": SimpleNamespace(Controller=Pad)}
        # Record what was open when Xlib was made thread-safe: nothing may be yet.
        x11 = lambda: state.x11.append((state.window, list(state.pads))) or True
        with patch.dict("sys.modules", modules), patch.object(r, "perf_counter", side_effect=lambda: state.time), \
                patch.object(r, "init_x11_threads", side_effect=x11), \
                patch.object(r, "load_orders", return_value=(rows, 0)), \
                patch.object(r, "preload", return_value=({}, {}, Image.new("RGBA", (768, 768)))):
            exit_status = r.run_experiment(r.parse_args(arguments))
        session = next(output.rglob("*_session.json"))
        result = {"meta": json.loads(session.read_text()), "state": state, "session_file": session,
                  "exit_status": exit_status}
        for label in ("steps", "responses", "flips", "scanner"):
            paths = list(output.rglob(f"*_{label}.csv"))
            if paths:
                with paths[0].open() as stream:
                    result[label] = list(csv.DictReader(stream))
        return result

    def test_fullscreen_failure_saves_numeric_metadata_and_original_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(RuntimeError, "simulated controller failure"):
                self.simulate(Path(tmp), connect_error=True)
            meta = json.loads(next(Path(tmp).glob("*_session.json")).read_text())
            self.assertEqual(meta["status"], "error")
            self.assertIsInstance(meta["stimulus_diameter_px"], int)
            self.assertIn("simulated controller failure", meta["error"])

    def test_start_on_pulse_n_plus_one_and_later_triggers_do_not_reset(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.simulate(Path(tmp))
        pulses = [event for event in result["scanner"] if event["kind"] == "trigger"]
        self.assertEqual([event["role"] for event in pulses[:3]], ["skipped", "skipped", "start"])
        self.assertTrue(all(event["role"] == "subsequent" for event in pulses[3:]))
        self.assertEqual(result["state"].scans_at_start, 5)
        self.assertEqual(result["meta"]["start_source"], "vpixx_ttl")
        self.assertEqual(len(result["state"].resets), 2)  # Waiting origin, then first presentation flip.
        self.assertEqual(float(pulses[2]["since_start_trigger_s"]), 0.)
        self.assertAlmostEqual(result["meta"]["actual_duration_s"], .6)
        self.assertEqual(result["meta"]["presented_steps"], 9)
        self.assertEqual(result["meta"]["skipped_steps"], 0)
        self.assertTrue(result["state"].scanner_closed)
        self.assertTrue(result["state"].closed)
        box = [event for event in result["responses"] if event["kind"] == "response"]
        self.assertEqual(len(box), 1)
        self.assertEqual(box[0]["timing_source"], "host_poll")
        self.assertEqual((box[0]["key"], box[0]["action"]), ("CONTROLLER_BUTTON_A", "0"))
        self.assertEqual(result["meta"]["response_devices"], ["keyboard", ci.GMPD3])
        self.assertFalse(any(e["kind"].startswith("box") for e in result["scanner"]))
        self.assertGreater(result["meta"]["scanner_trigger_to_first_flip_s_estimate"], 0.)

    def test_several_pulses_in_start_batch_are_all_logged(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.simulate(Path(tmp), batch_start=True)
        pulses = [event for event in result["scanner"] if event["kind"] == "trigger"]
        self.assertEqual([event["role"] for event in pulses[:3]], ["skipped", "skipped", "start"])
        self.assertEqual(result["state"].scans_at_start, 3)
        self.assertEqual(result["meta"]["status"], "completed")

    def test_stop_while_waiting_saves_partial_run_and_closes_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.simulate(Path(tmp), abort_wait=True)
        self.assertEqual(result["meta"]["status"], "aborted")
        self.assertEqual((result["meta"]["stopped_by"], result["exit_status"]), ("CTRL+RETURN", 0))
        self.assertFalse(result["state"].started)
        self.assertTrue(result["state"].scanner_closed)
        self.assertTrue(result["state"].closed)
        self.assertEqual(result["scanner"], [])
        self.assertTrue(all(step["status"] == "not_presented" for step in result["steps"]))

    def test_stop_during_run_removes_stimulus_and_saves(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.simulate(Path(tmp), abort_run=True)
        self.assertEqual(result["meta"]["status"], "aborted")
        self.assertLess(result["meta"]["actual_duration_s"], .6)
        self.assertEqual(result["flips"][-1]["step_index"], "-1")
        self.assertTrue(result["state"].scanner_closed)
        # CTRL+RETURN stops the run alone: exit status 0, the session script goes on.
        self.assertEqual((result["meta"]["stopped_by"], result["exit_status"]), ("CTRL+RETURN", 0))
        self.assertEqual([e["key"] for e in result["responses"] if e["kind"] == "abort"], ["CTRL+RETURN"])

    def test_ctrl_escape_stops_the_session_with_exit_status_3(self):
        for when in ("abort_wait", "abort_run"):
            with self.subTest(when=when), tempfile.TemporaryDirectory() as tmp:
                result = self.simulate(Path(tmp), stop="session", **{when: True})
                self.assertEqual(result["meta"]["status"], "aborted")
                self.assertEqual((result["meta"]["stopped_by"], result["exit_status"]), ("CTRL+ESCAPE", 3))

    def test_escape_or_return_alone_stops_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.simulate(Path(tmp), preview=True, controls=KEYBOARD_CONTROLS,
                                   run_keys=("escape", "return"))
        self.assertEqual((result["meta"]["status"], result["exit_status"]), ("completed", 0))
        self.assertEqual(result["responses"], [])

    def test_stop_keys_need_ctrl_and_the_session_wins(self):
        handlers = {}
        stops = r.StopKeys(SimpleNamespace(winHandle=SimpleNamespace(
            push_handlers=lambda **kwargs: handlers.update(kwargs), dispatch_events=lambda: None)))
        press = handlers["on_key_press"]
        press(r.PYGLET_ESCAPE, 0)
        press(r.PYGLET_RETURN, 0)
        self.assertIsNone(stops.poll())
        press(r.PYGLET_ENTER, r.PYGLET_CTRL)
        self.assertEqual(stops.poll(), "run")
        press(r.PYGLET_ESCAPE, r.PYGLET_CTRL | 1)  # With SHIFT held too.
        press(r.PYGLET_RETURN, r.PYGLET_CTRL)
        with self.assertRaises(r.StopRequest) as raised:
            stops.check()
        self.assertEqual(raised.exception.what, "session")
        self.assertIsNone(r.StopKeys(SimpleNamespace()).poll())  # No pyglet window: nothing to read.

    def test_keyboard_scanner_start_and_gamepad(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.simulate(Path(tmp), keyboard_ttl=True)
        self.assertEqual(result["state"].scanner_reads, 0)
        self.assertEqual(result["meta"]["status"], "completed")
        self.assertEqual([e["key"] for e in result["responses"] if e["kind"] == "response"],
                         ["CONTROLLER_BUTTON_A"])

    def test_keyboard_preview_runs_without_a_hardware_connection(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.simulate(Path(tmp), preview=True)
        self.assertEqual(result["state"].scanner_reads, 0)
        self.assertEqual(result["meta"]["status"], "completed")
        self.assertAlmostEqual(result["meta"]["actual_duration_s"], .6)
        self.assertIn("start_key_to_first_flip_s", result["meta"])
        self.assertEqual(result["meta"]["start_control"], "SPACE")
        self.assertNotIn("scanner", result)
        self.assertEqual([e["key"] for e in result["responses"] if e["kind"] == "response"],
                         ["CONTROLLER_BUTTON_A"])

    def test_keyboard_only_controls_open_no_controller(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.simulate(Path(tmp), preview=True, controls=KEYBOARD_CONTROLS,
                                   run_keys=("space", "x"))
        self.assertEqual(result["state"].pads, [])
        self.assertEqual(result["meta"]["response_devices"], ["keyboard"])
        responses = [e for e in result["responses"] if e["kind"] == "response"]
        self.assertEqual([(e["key"], e["action"], e["timing_source"]) for e in responses],
                         [("SPACE", "0", "psychopy_keyboard")])
        self.assertAlmostEqual(float(responses[0]["time_s"]), 3/60)  # Polled at the fourth flip.
        self.assertEqual(responses[0]["step_index"], "0")

    def test_waiting_screen_then_instructions_over_the_baseline(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.simulate(Path(tmp), preview=True, controls=KEYBOARD_CONTROLS,
                                   extra=("--instructions-duration", "0.2"))
        meta = result["meta"]
        waiting = [text for started, text in result["state"].texts if not started]
        # Loaded: the participant's screen until the experimenter's RETURN; then the scanner's.
        self.assertEqual(waiting[-2:], ["Please keep your head as still as possible.",
                                        "Waiting for scanner"])
        self.assertFalse(any("Escape exits and saves" in t or "Skip" in t for t in waiting))
        self.assertEqual(meta["instructions_text"], "RETBAR1 | 0.6 seconds\n\nKeep looking at the "
                         "central dot.\nPress Space whenever its color changes.")
        running = [text for started, text in result["state"].texts if started]
        # Three 15-Hz steps of four 60-Hz flips each, from the trigger; then the fixation.
        self.assertEqual(running, [meta["instructions_text"]] * 12)
        self.assertEqual((meta["instructions_steps"], meta["instructions_duration_s"]), (3, 0.2))
        self.assertAlmostEqual(meta["actual_duration_s"], .6)  # The schedule is not delayed.
        steps = result["steps"]
        self.assertEqual([s["dot_visible"] for s in steps], ["False"] * 3 + ["True"] * 6)
        # The dot turned black at step 2, under the instructions: no change the participant saw.
        self.assertEqual([s["dot_changed"] for s in steps], ["False"] * 9)

    def test_controller_start_control_starts_the_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            controls = write_json(tmp, "c.json", {"controls": {"CONTROLLER_BUTTON_A": 0},
                                                  "controls_to_dismiss": ["CONTROLLER_BUTTON_A", "SPACE"]})
            result = self.simulate(Path(tmp), preview=True, space_start=False, pad_start=True,
                                   controls=controls)
        self.assertEqual(result["meta"]["status"], "completed")
        self.assertEqual(result["meta"]["start_control"], "CONTROLLER_BUTTON_A")
        self.assertEqual(result["meta"]["start_source"], "operator")

    def test_operator_starts_before_the_vpixx_trigger(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.simulate(Path(tmp), space_start=True)
        meta = result["meta"]
        self.assertEqual((meta["status"], meta["start_source"], meta["start_control"]),
                         ("completed", "operator", "SPACE"))
        pulses = [event for event in result["scanner"] if event["kind"] == "trigger"]
        # Pulses during the run never become a start; nothing is timed from them.
        self.assertEqual([event["role"] for event in pulses], ["skipped", "skipped", "subsequent"])
        self.assertNotIn("scanner_start_trigger_device_time_s", meta)
        self.assertNotIn("scanner_trigger_to_first_flip_s_estimate", meta)

    def test_operator_starts_before_the_scanner_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.simulate(Path(tmp), keyboard_ttl=True, space_start=True)
        self.assertEqual((result["meta"]["start_source"], result["meta"]["start_control"]),
                         ("operator", "SPACE"))
        self.assertEqual(result["meta"]["status"], "completed")

    def test_nothing_starts_the_run_before_the_experimenters_return(self):
        with tempfile.TemporaryDirectory() as tmp:  # Scanner pulses and a Space, then RETURN.
            result = self.simulate(Path(tmp), keyboard_ttl=True, early_keys=("5", "5", "5", "5", "space"))
        self.assertEqual(result["meta"]["start_source"], "trigger_key")
        self.assertEqual(result["state"].fives, 3)  # Counted from RETURN: two skipped, then the start.
        self.assertFalse(any(e["kind"] == "trigger" for e in result["responses"]))

    def test_vpixx_is_armed_on_the_experimenters_return(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.simulate(Path(tmp))
        self.assertTrue(result["state"].armed_ready)

    def test_trigger_key_listed_to_dismiss_still_skips_pulses(self):
        with tempfile.TemporaryDirectory() as tmp:
            controls = write_json(tmp, "c.json", {"controls": {"SPACE": 0},
                                                  "controls_to_dismiss": ["5", "SPACE"]})
            result = self.simulate(Path(tmp), keyboard_ttl=True, controls=controls)
        self.assertEqual(result["meta"]["start_source"], "trigger_key")
        self.assertEqual(result["state"].fives, 3)  # Two skipped, started on the third.

    def test_rig_and_controls_go_straight_to_the_trigger_without_a_dialog(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "rig-data"
            rig = write_json(tmp, "rig.json", {**FMRI_RIG, "data_root": str(out)})
            arguments = ["-s", "sub-BC03", "--session", "1", "-r", "2", "--rig", str(rig),
                         "--controls", str(GMPD3_CONTROLS), "--duration", "0.6", "--skip-triggers", "2"]
            # psychopy.gui has no DlgFromDict here: a dialog would fail the run.
            result = self.simulate(out, keyboard_ttl=True, arguments=arguments)
        window = result["state"].window
        self.assertEqual((window["size"], window["screen"], window["fullscr"], window["waitBlanking"]),
                         ((800, 600), 1, False, True))
        meta = result["meta"]
        self.assertEqual(meta["status"], "completed")
        self.assertEqual((meta["run"], meta["scanner"], meta["trigger"]), (2, False, "5"))
        # In the rig's data root, the BIDS tree of the other tasks; sub-BC03 plays order 3.
        self.assertEqual((meta["subject_label"], meta["session_label"], meta["order"]),
                         ("sub-BC03", "ses-001", 3))
        self.assertEqual(result["session_file"].parent, out / "sub-BC03" / "ses-001" / "beh")
        self.assertTrue(result["session_file"].name.startswith("sub-BC03_ses-001_task-RETBAR2_"))
        self.assertEqual((meta["screen_width"], meta["viewing_distance"]), (44.5, 122.0))
        self.assertEqual(meta["rig_file"]["ignored"], ["start_fixation", "end_fixation"])
        self.assertEqual(meta["controls_file"]["controls_to_dismiss"], ["SPACE"])
        self.assertEqual(meta["start_source"], "trigger_key")
        self.assertEqual(result["state"].pads, [(ci.GMPD3,)])
        # Xlib thread-safe once, before the window or the controller's display opened.
        self.assertEqual(result["state"].x11, [(None, [])])
        self.assertTrue(meta["xlib_threads_initialized"])
        self.assertEqual(meta["photodiode_patch"]["window_side_px"], 100 * 1080 / 600)
        self.assertEqual(meta["start_control"], "5")
        lit = [f["photodiode_lit"] for f in result["flips"]]
        # Lit and dark in turn at each 15-Hz step (four 60-Hz flips), dark once cleared.
        self.assertEqual(lit[:8], ["True"] * 4 + ["False"] * 4)
        self.assertEqual(lit[-1], "False")


if __name__ == "__main__":
    unittest.main()

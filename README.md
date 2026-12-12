# Retinotopy with keyboard or controller responses and optional VPixx triggering

A PsychoPy experiment for presenting retinotopic mapping stimuli during fMRI. It combines precomputed bar, wedge, and ring masks with changing image patterns, displays a central fixation task, and records participant responses from the keyboard or a game controller (a Current Designs GMPD3 or an Xbox-layout pad).

Each run loads, then waits for the experimenter: on **Return** it shows **Waiting for scanner**, and from then on starts on whichever comes first: the scanner (a VPixx PROPixx controller digital input or a scanner keyboard pulse) or the operator's start key. The participant then sees the run's instructions for the first seconds of the initial fixation baseline, so the stimulus schedule keeps its timing against the scanner. Which controls count as responses, which are the operator's start keys, and how they are named on screen come from a **controls file** (`--controls`); the display, screen geometry, controllers, trigger key and output folder can come from an [fmri-gym](https://github.com/tomov/fmri-gym) **rig file** (`--rig`). A controller is opened only when the controls file binds one. Schedule validation and synthetic tests can run without connected hardware.

## Project contents

```text
retinotopy_gmpd3/
├── retinotopy_scanner.py       # Experiment, command-line options, and data saving
├── config_files.py            # Controls and fmri-gym rig files, fmri-gym control names
├── controller_input.py        # GMPD3/Xbox-layout controller input and standalone monitor
├── scanner_input.py           # VPixx digital-input logging and standalone monitor
├── controls/
│   ├── keyboard.json          # Default: Space responds and is the operator's start key
│   └── gmpd3.json             # GMPD3: A responds; the operator's Space starts
├── test_scanner.py            # Synthetic input and experiment runtime tests
├── GMPD3_SETUP.md             # Additional device and lab setup notes
├── requirements-original.txt  # Original environment snapshot
├── LICENSE
├── assets/
│   ├── fixationGrid.png
│   ├── patterns/              # 100 pattern images
│   ├── masks/
│   │   ├── swippingBars/      # 1,680 bar masks
│   │   ├── rotatingWedge/     # 480 wedge masks
│   │   └── expendingCircles/  # 420 ring masks
│   └── StimuliOrder/          # Shared mask order and subject-specific schedules
└── data/                     # Default location for session outputs
```

Keep the asset folder names exactly as supplied, including `swippingBars` and `expendingCircles`. All stimulus PNGs are 768 × 768 pixels.

## Requirements and setup

Use a Python environment that can run PsychoPy on the presentation workstation. The experiment directly uses:

| Package | Purpose |
| --- | --- |
| `psychopy` | Display, configuration dialog, keyboard input, and flip timestamps |
| `numpy` | Schedules, image buffers, and response-to-step association |
| `Pillow` | Loading and composing stimulus images |
| `pygame` 2.x | Controller input through SDL; only when the controls file binds a controller |
| `pypixxlib` | VPixx scanner triggering only |

Throughout this README, `python` means the interpreter used to launch the experiment. Use `python3` instead where appropriate. Install the supporting packages into that same environment:

```sh
python -m pip install numpy Pillow "pygame>=2,<3"
```

`pygame` can be left out on a keyboard-only workstation.

For VPixx sessions, also install the lab's `pypixxlib` package and required VPixx drivers/libraries. `--no-vpixx` avoids loading `pypixxlib`; it does not change how the selected display presents the stimuli.

`requirements-original.txt` records the original environment rather than providing a portable installation recipe. It includes Linux-specific packages and a `pypixxlib` reference to a local archive. Adapt those entries before using it on another workstation. The supplied `.venv`, if present, comes from Linux/Python 3.12 and should be recreated for the target machine.

Run the commands below from the folder containing `retinotopy_scanner.py`. The default asset and output paths are relative to the script, so launching it from another working directory also works.

### Check a controller

For a GMPD3, set the Current Designs 932 interface to **USB joystick mode**. Connect the controller and run:

```sh
python controller_input.py
```

Press each button and check the printed control names. Exit with **Ctrl+C**. Two kinds are read, under fmri-gym's names:

- `current_designs_gamepad3`: a GMPD3, which SDL has no game-controller mapping for, by SDL button number:

  | SDL button index | Control name |
  | --- | --- |
  | 0 | `CONTROLLER_BUTTON_Y` |
  | 1 | `CONTROLLER_BUTTON_B` |
  | 2 | `CONTROLLER_BUTTON_X` |
  | 3 | `CONTROLLER_AXIS_TRIGGERLEFT` |
  | 4 | `CONTROLLER_BUTTON_A` |
  | 5 | `CONTROLLER_AXIS_TRIGGERRIGHT` |

- `xbox_controller`: any pad SDL maps as a game controller (Xbox, PlayStation, 8BitDo...): every `CONTROLLER_BUTTON_*`, and the two analog triggers, pressed past half their travel.

Only presses are recorded; stick movement and releases are ignored. Automatic selection requires one eligible controller. If selection fails or several devices are connected, use the index in the error's SDL device list, and `--kind` to choose between the two kinds:

```sh
python controller_input.py --gamepad-index 0
```

Use the same `--gamepad-index` when launching the experiment, or enter it in the configuration dialog. See [GMPD3_SETUP.md](GMPD3_SETUP.md) for lab notes.

## Quick start

### Validate a schedule and its assets

```sh
python retinotopy_scanner.py --validate-only --subject 1 --run 1
```

This checks schedule lengths and ID ranges, loads the images required by the selected run, and verifies their dimensions. It also checks the controls file and, with `--rig`, the rig file, and prints the settings they lead to. It needs NumPy and Pillow, but does not load PsychoPy, pygame, or VPixx, open a window, or write session files. Full-run validation preloads many images and can use substantial memory. For a short check:

```sh
python retinotopy_scanner.py --validate-only --subject 1 --run 1 --lead-in 2 --duration 5
```

### Preview without VPixx

```sh
python retinotopy_scanner.py --no-vpixx --windowed --subject 1 --run 1 --lead-in 2 --duration 30
```

Confirm the settings in the dialog, wait for loading and refresh measurement to finish, then press **Return**, and **Space** at the **Waiting for scanner** screen. This presents a 30-second, uncalibrated 1024 × 768 preview with two seconds of the initial baseline retained. The default controls file, `controls/keyboard.json`, makes Space the response too, so no controller is needed; add `--controls controls/gmpd3.json` to answer on a GMPD3, which must then remain connected. Press **Ctrl+Return** to end the run and save the available data ([Stopping a run](#stopping-a-run)).

### Run with VPixx scanner triggering

```sh
python retinotopy_scanner.py --subject 1 --run 1 --controls controls/gmpd3.json
```

VPixx triggering and fullscreen presentation are enabled by default without a rig file. In the dialog:

1. Select the subject, run, controls file, and projector display index.
2. Enter the physical full-display width and eye-to-display viewing distance in centimetres.
3. Keep **Use VPixx for scanner trigger** enabled and enter the lab's verified DIN bit, active level, and number of initial pulses to skip.
4. Leave duration blank and lead-in at `-1` for the full schedule.
5. When the console says `READY`, press **Return**. Start the acquisition once the screen reads **Waiting for scanner**: the VPixx input is armed at that moment, not before.

The default trigger is **DIN bit 4, active low**, with no pulses skipped. These defaults must match the actual wiring. After arming, the experiment ignores old events and requires a fresh active edge; a line already active at arming must return inactive first. With `--skip-triggers N`, it starts on fresh pulse **N + 1**. Later pulses are logged without restarting the stimulus schedule.

To inspect all 16 digital inputs before launching PsychoPy:

```sh
python scanner_input.py
```

This requires the VPixx hardware and `pypixxlib`. It prints timestamped rising and falling edges; exit with **Ctrl+C**.

### Run with a keyboard scanner pulse

For a scanner interface that sends the `5` key:

```sh
python retinotopy_scanner.py --no-vpixx --trigger 5 --skip-triggers 4 --subject 1 --run 1
```

This skips four key pulses and starts on the fifth. Subsequent `5` pulses are recorded in the response log as `trigger` events. The trigger key cannot also be a response in the controls file. In every mode, the operator can also start the run with a `controls_to_dismiss` control (Space by default) on one press, regardless of `--skip-triggers`; `_session.json` records what started it in `start_source` (`vpixx_ttl`, `trigger_key` or `operator`). After an operator start, later scanner pulses are logged as `subsequent`, never as the start. Other trigger interfaces require an adapter.

### Run from an fmri-gym rig file, without the dialog

```sh
python retinotopy_scanner.py --subject 1 --run 3 --rig ../fmri-gym/configs/BC/rigs/3T_MIT_GMPD3.json --controls controls/gmpd3.json
```

With `--subject`, `--run`, `--rig` and `--controls` all given, no settings dialog opens: the experiment window loads the stimuli, measures the refresh rate, and waits for the experimenter (the participant reads *Please keep your head as still as possible.*); the run, its calibration and the keys are printed to the console for the operator. On **Return** the screen reads **Waiting for scanner** and the console says what starts the run. Here the rig puts it fullscreen on display 1, calibrates the visual angle from the rig's 44.5 cm screen width at 122 cm, and starts on the scanner's `5` key or the operator's Space, whichever comes first. A rig starts the run on its own scanner key, so VPixx is off unless `--vpixx` is given.

### The experimenter's Return

A loaded run does not listen to the scanner yet. It shows the participant *Please keep your head as still as possible.* and prints `>>> READY ... Press RETURN to wait for the scanner` on the console. Scanner pulses that arrive now (the end of another sequence, a field map, a test of the trigger) start nothing and are not counted.

On **Return** the screen reads **Waiting for scanner**, the console prints `>>> WAITING for the scanner`, the VPixx input is armed, and `--skip-triggers` counts from there. These are the two steps of an fmri-gym run, with the same key.

### Stopping a run

| Keys | What stops | Exit status |
| --- | --- | --- |
| **Ctrl+Return** | The run. Its data are saved, and a session script goes on to its next line. | 0 |
| **Ctrl+Escape** | The run and the session. Its data are saved, and a session script that sets `set -e` stops. | 3 |
| Ctrl+C in the terminal | As Ctrl+Escape. | 3 |

Both work from the first screen on: while the images load, on the waiting screen, and during the run. Escape alone stops nothing, and Return alone only makes a loaded run wait for the scanner, so a stray press cannot end a run. These are the keys and the exit status of the other DBP tasks: Ctrl+Escape quits an fmri-gym run with status 3, and Ctrl+Return ends a DBP_CogTasks_fMRI run with status 0.

The settings dialog otherwise appears by default and can override command-line and rig values. Add `--no-dialog` to use the supplied arguments directly. A single launch presents one run; launch again for the next run.

## Controls and rig files

### Controls file (`--controls`)

```json
{
  "controls": {"CONTROLLER_BUTTON_A": 0},
  "controls_to_dismiss": ["SPACE"],
  "labels": {"CONTROLLER_BUTTON_A": "A"}
}
```

| Key | Meaning |
| --- | --- |
| `controls` | Required. Each control that counts as a fixation-task response, mapped to the integer action code logged with each press of it. Other presses are not recorded. |
| `controls_to_dismiss` | Default `["SPACE"]`. The operator's controls that dismiss the **Waiting for scanner** screen and start the run. The scanner's trigger starts it too, whichever comes first. A participant's button listed here could start the run before the scanner, so list only the operator's keys for scanner runs. |
| `labels` | Optional. How a control is named in the instructions ("Press A whenever its color changes"); otherwise its name without `CONTROLLER_BUTTON_`/`CONTROLLER_AXIS_`. |

Keys starting with `#` are comments. Control names are fmri-gym's ([`humans/inputs/control_names.py`](https://github.com/tomov/fmri-gym/blob/main/humans/inputs/control_names.py)): keys as `SPACE`, `5`, `EQUALS`, `KP5`; controller controls as `CONTROLLER_BUTTON_A` or `CONTROLLER_AXIS_TRIGGERRIGHT`. Case does not matter, and PsychoPy key names such as `space`, `equal` or `num_5` also work. As in fmri-gym, the experimenter's keys (Escape, Return, the modifier keys, F1–F12) cannot be bound, and stick directions are not read. A controller is opened only when a control the run reads is a controller's, so a keyboard-only file never needs one.

### Rig file (`--rig`)

An fmri-gym rig file, such as `configs/<team>/rigs/<rig>.json` in that repository. A command-line flag or a dialog edit wins over the rig; the rig wins over the built-in defaults. The run uses:

| Rig field | Retinotopy setting |
| --- | --- |
| `screen.monitor` | `--display` |
| `screen.is_fullscreen` | `--windowed` when `false`, with the window at `screen.size` |
| `screen.has_vsync` | PsychoPy `waitBlanking` |
| `screen.geometry.width_cm`, `distance_cm` | `--screen-width`, `--viewing-distance` for the 15° eccentricity. Without a geometry, the 30 cm and 50 cm defaults apply and a warning is printed. |
| `inputs` | Which controllers (`current_designs_gamepad3`, `xbox_controller`) may supply the controller controls the controls file binds |
| `triggers.sync` | `wait`: start on `sync.key` (fmri-gym default `EQUALS`) as `--trigger`, or on the operator's key; `none`: on the operator's key alone; `send` is refused |
| `data_root` | The data root, in which the run writes `sub-XX/ses-NNN/beh/` (see [Output files](#output-files)); a relative path is taken from this folder |
| `photodiode_patch` | A square in that corner of fmri-gym's `screen.size` canvas, scaled to the window as fmri-gym scales it: black on text screens, white and black in turn at each 15 Hz stimulus step |

`start_fixation` and `end_fixation` are not added: the schedules hold their own baseline, and extra seconds would shift every step against the scanner volumes. Audio, `response_keys`, EyeLink, DBP_MEG and measurement settings play no part. The rig file and where each setting came from (`sources`) are saved in `_session.json`.

## Runs and participant task

All six supplied schedules contain **4,500 steps at 15 Hz: 300 seconds (5 minutes) per run**, including baseline periods.

The table pairs the phase-encoding direction to select **on the scanner** with the run number to select **in PsychoPy**, following the acquisition protocol supplied for this experiment. Each run lasts **5 minutes**.

| Scanner run | Retinotopy stimulus | PsychoPy run | Phase encoding |
| --- | --- | --- | --- |
| RET1 | RETCCW · Counterclockwise wedge | `-r 3` | AP |
| RET2 | RETCW · Clockwise wedge | `-r 4` | PA |
| RET3 | RETEXP · Expanding ring | `-r 5` | AP |
| RET4 | RETCON · Contracting ring | `-r 6` | PA |
| RET5 | RETBAR1 · Multidirectional bar sweeps | `-r 1` | AP |
| RET6 | RETBAR2 · Same bar sweeps as RETBAR1 | `-r 2` | PA |

Set AP/PA in the scanner acquisition protocol. The PsychoPy `-r` argument selects the stimulus schedule and does not configure scanner phase encoding. The initial fixation baseline is 16 seconds for the bar runs and 22 seconds for the wedge and ring runs; these periods are included in the five-minute duration.

Once the trigger arrives, the run's clock starts and the instructions (for example "RETBAR1 | 300.0 seconds / Keep looking at the central dot. / Press Space whenever its color changes.", the response named by the controls file's labels) replace the fixation dot and grid for the first `--instructions-duration` seconds (default 5) of that baseline. They never extend past the baseline: with a shorter one left by `--lead-in`, they are shortened to fit, and `--instructions-duration 0` shows none. No stimulus step moves, so the run still lasts exactly as planned.

The two bar runs share the supplied mask schedule and use their respective subject-specific pattern and dot-color columns. Orders `0` through `100` have bundled files. A participant plays the order of the number in their name (`sub-BC03`: order 3; a name without a number: order 0), or the one given with `--order`. Another order requires a corresponding `sub-NNN_stimuliOrderRetinotopy.csv` file.

Participants keep looking at the central dot and press a response button whenever its color changes. Dot-color IDs are `0 = white`, `1 = black`, and `2 = red`. During blank mask periods, the fixation dot and grid remain visible, except under the instructions. A dot-color change hidden by the instructions is not counted as a change. Every press of a control bound in the controls file's `controls` is logged: one button, A, with `controls/gmpd3.json`, and Space with `controls/keyboard.json`. To answer with another button, bind it there in place of A ([Controls file](#controls-file---controls)); the program does not assign a correct button or calculate task accuracy.

### Stimulus motion

Both bar runs use the following sweep order:

1. Top → bottom
2. Right → left
3. Bottom → top
4. Left → right
5. Upper-right → lower-left
6. Lower-right → upper-left
7. Lower-left → upper-right
8. Upper-left → lower-right

These motion directions follow the supplied PNG masks and CSV playback order, with the top of the image treated as up. For the wedge masks, playback rotates opposite to the inherited `RETCCW`/`RETCW` labels in image coordinates; participant-view rotation depends on display mirroring. The acquisition table retains the protocol's stimulus names.

### Schedule format

- `assets/StimuliOrder/maskOrderRetinotopy.csv` supplies a column named for each run label, such as `RETBAR1`.
- Each subject file supplies `run1_pattern` through `run6_pattern` and `run1_dotColor` through `run6_dotColor`.
- For a selected run, mask, pattern, and dot schedules must be nonempty and have equal lengths.
- IDs are zero-based. Mask `-1` means blank; other mask IDs select the corresponding mask image. Pattern IDs range from `0` to `99`; dot-color IDs range from `0` to `2`.
- Image filenames are one-based: pattern ID `0` loads `pattern_0001.png`, for example.

`--lead-in` only shortens the existing initial blank period; it does not add baseline time. A negative value preserves it, and `0` removes it. `--duration` then truncates the remaining schedule, including any retained baseline. Both operations use the 15 Hz step grid. Omit these preview overrides for the supplied full protocol.

## Command-line reference

```sh
python retinotopy_scanner.py --help
```

| Option | Default | Meaning |
| --- | --- | --- |
| `-s`, `--subject` | `0` | Participant: `sub-BC03`, `BC03`, or a number (`3` is `sub-003`) |
| `--session` | None | Session: `ses-001`, `001` or `1`. Without it, the output has no `ses-` folder |
| `--order` | The number in the participant's name, else `0` | Which stimulus order file to play, `assets/StimuliOrder/sub-NNN_...csv` |
| `-r`, `--run` | `1` | Run number, `1`–`6` |
| `--controls` | `controls/keyboard.json` | Controls file: responses, the operator's start keys, labels |
| `--rig` | None | fmri-gym rig file; fills every setting below that is not given |
| `--assets` | Script's `assets/` | Asset directory |
| `--output` | `sub-XX/ses-NNN/beh/` in the rig's `data_root`, else in the script's `data/` | Folder for the run's files, used as it is; created if needed |
| `--screen-width` | Rig geometry, else `30` | Physical full-display width in cm |
| `--viewing-distance` | Rig geometry, else `50` | Eye-to-display distance in cm |
| `--display` | Rig monitor, else `0` | PsychoPy display index |
| `--windowed` | Rig `is_fullscreen`, else off | Uncalibrated preview in a window of the rig's size, else 1024 × 768 |
| `--lead-in` | `-1` | Initial baseline seconds to retain; negative preserves all |
| `--duration` | Full schedule | Maximum duration after baseline trimming, in seconds |
| `--instructions-duration` | `5` | Seconds of instructions after the trigger, in place of the fixation at the start of the initial baseline; `0` for none |
| `--vpixx` | On without a rig | Start on the VPixx DIN trigger, whatever the rig says |
| `--no-vpixx` | On with a rig | Start on a scanner keyboard pulse or the operator's key; alias: `--keyboard-preview` |
| `--gamepad-index` | `-1` | SDL joystick index of the controller; `-1` selects automatically |
| `--trigger-bit` | `4` | Zero-based VPixx DIN bit, `0`–`15` |
| `--trigger-level` | `0` | Active VPixx input level: `0` low, `1` high |
| `--skip-triggers` | `0` | Fresh scanner pulses to skip before the start pulse |
| `--trigger` | Rig `triggers.sync.key`, else blank | Non-VPixx scanner pulse key; blank: none, only the operator's key starts the run |
| `--no-dialog` | Off | Skip the configuration dialog; also skipped when `--subject`, `--run`, `--rig` and `--controls` are all given |
| `--validate-only` | Off | Check the selected schedule, required assets, controls and rig, then exit |

## Output files

A run writes into the BIDS tree the other DBP tasks use (fmri-gym, DBP_CogTasks_fMRI), under the rig's `data_root`, or under `data/` without a rig. Its files share a stem made of the participant, the session, the run label as the task, and the UTC timestamp:

```text
<data_root>/sub-BC03/ses-001/beh/sub-BC03_ses-001_task-RETBAR1_YYYYMMDDTHHMMSS_microsecondsZ_*
```

Without `--session` there is no `ses-` folder and no `ses-` in the names (`<data_root>/sub-003/beh/sub-003_task-RETBAR1_...`). `--output <folder>` writes the same file names straight into that folder.

| Suffix | Contents |
| --- | --- |
| `_session.json` | Settings, run status, planned/presented/skipped step counts, display geometry, refresh rate, and available device/timing metadata |
| `_steps.csv` | Every planned step, stimulus IDs, target and actual onset, onset error, whether the dot was visible (not under the instructions), dot change, and presentation status |
| `_responses.csv` | Presses of bound response controls, configured keyboard trigger events, and the experimenter's stop (`kind = abort`, the keys in `key`), with action codes and step and dot-change associations |
| `_flips.csv` | Display flip timestamps and intervals; `step_index = -1` marks stimulus removal; `photodiode_lit` with a rig photodiode patch |
| `_scanner.csv` | VPixx trigger and release edges, device/host timestamps, pulse numbers, and roles; written only with VPixx enabled |

Step status is `presented`, `skipped` when the elapsed-time schedule has passed a step, or `not_presented` for unreached steps after interruption. `source_row` preserves the zero-based position in the original schedule after baseline trimming. Session status can be `completed`, `aborted`, or `error`. A stop (`stopped_by` in `_session.json` names the keys) and errors inside the recording block save the data available so far; failures before that block may produce no files.

Response rows use `kind = response`, the fmri-gym control name in `key` (such as `CONTROLLER_BUTTON_A` or `SPACE`), and the controls file's code in `action`. Keyboard responses have `timing_source = psychopy_keyboard`; controller responses have `timing_source = host_poll`. `time_s` is relative to the first stimulus flip. `since_dot_change_s` measures time since the latest presented dot-color change, so it is not a scored or uniquely matched reaction time. Presses of unbound controls and mouse clicks are not recorded as fixation-task responses.

## Display and timing

The presentation loop follows elapsed time at a nominal 15 Hz and selects steps at the nearest display refresh. It skips missed schedule steps rather than extending the run to replay them. Startup requires a measured stable display refresh rate of at least 30 Hz.

Fullscreen geometry targets a 15° maximum eccentricity using the entered physical width and viewing distance. The stimulus diameter is clipped to the available display width and height, so the achieved eccentricity can be smaller. Inspect `actual_max_eccentricity_deg` in the session JSON. Windowed previews do not provide calibrated visual angles.

PsychoPy flip times describe software display flips, not measured physical light onset; a rig's photodiode patch lets a photodiode measure it. Controller times are host polling times, typically quantized by the presentation loop, rather than hardware button timestamps. VPixx retains digital edges with device timestamps between polls; the logged mapping to the first flip (`time_s_estimate` and related metadata) is an estimate based on a bracketed host/device clock sample. Physical scanner, display, and response timing need separate validation on the acquisition setup.

## Tests and troubleshooting

Run the existing synthetic tests with NumPy and Pillow installed:

```sh
python -m unittest -v test_scanner
```

The tests mock PsychoPy, controllers, and VPixx hardware. They cover button mapping, controls and rig files, setting precedence, input edges, buffer handling, trigger skipping, keyboard and controller starts, the dialog-free rig start, the photodiode patch, aborts, and output saving. They do not certify physical device or display timing.

| Problem | Check |
| --- | --- |
| PsychoPy or pygame cannot be imported | Run with the intended Python interpreter and install packages into that same environment. You can also open `retinotopy_scanner.py` in PsychoPy Coder and click Run. pygame is needed only when the controls file binds a controller. |
| No controller selected, or several devices listed | Check the 932's USB joystick mode, run `python controller_input.py`, and set `--gamepad-index` explicitly. |
| Linux: "libX11 library was not initialized for thread-safe mode" | Psychtoolbox's keyboard needs `XInitThreads()` before anything uses X11. The experiment calls it first thing (`xlib_threads_initialized` in `_session.json`); if the message persists, something imported before `retinotopy_scanner.py` ran already opened the display. Do not downgrade PsychoPy for it. |
| A controls or rig file is refused | The error names each problem. Run `--validate-only` with the same `--controls` and `--rig` to check them without hardware. |
| `pypixxlib` cannot load or PROPixx controller is missing | Check the VPixx installation and connection, or use `--no-vpixx` for a keyboard pulse or operator start. |
| Waiting indefinitely for a trigger | Check the DIN bit and polarity or keyboard pulse key, skipped-pulse count, and that pulses arrive after the ready screen. |
| No stable refresh rate | Check the chosen display, VSync, and workstation display settings. |
| Missing schedule/image or invalid dimensions | Check the subject's order file, asset path, folder spellings, and 768 × 768 image dimensions with `--validate-only`. |
| Slow loading or high memory use | Required patterns and masks are preloaded; full bar runs use over 1 GB of raw image arrays. Shorten a preview with `--duration` and `--lead-in`. |

## License and provenance

The experiment entry point identifies the port as **GPL-3.0-only**; see [LICENSE](LICENSE) for the license text. The source credits upstream copyright (2026) to Christophe Pallier and records upstream commit `be2ea4de40c66ff0f59f04a27b9ff54412559713`. This variant uses PsychoPy presentation, the supplied asset schedules, keyboard or controller participant input configured as in fmri-gym, and optional VPixx scanner-trigger logging.

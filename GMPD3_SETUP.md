# Retinotopy with the Current Designs GMPD3

Copy the Python application files and the `controls/` folder beside the existing assets folder in a copy of the retinotopy repository. `controls/gmpd3.json` makes A the response of the fixation task; to answer with another button, change its `controls` (README, Controls file). Set the Current Designs 932 interface to USB joystick mode. Install pygame 2 in the same Python environment that launches PsychoPy:

    python3 -m pip install "pygame>=2,<3"

Check the controller without starting PsychoPy or loading VPixx:

    python3 controller_input.py --kind current_designs_gamepad3

Press the six buttons, confirm CONTROLLER_BUTTON_Y, CONTROLLER_BUTTON_B, CONTROLLER_BUTTON_X, CONTROLLER_AXIS_TRIGGERLEFT, CONTROLLER_BUTTON_A and CONTROLLER_AXIS_TRIGGERRIGHT, then exit with Ctrl+C. The mapping follows https://github.com/tomov/fmri-gym/blob/main/humans/inputs/current_designs_gamepad3.py . SDL indices 0 through 5 correspond to those six controls respectively. Stick movement is ignored. For multiple eligible devices, specify the index printed in the device list with --gamepad-index N or in the experiment dialog.

    python3 retinotopy_scanner.py --controls controls/gmpd3.json --duration 30

At Glasgow, enable “Use VPixx for scanner trigger” and select the projector display and your validated DIN settings. At other labs, disable the checkbox, or pass an fmri-gym rig file with --rig, which sets the display, screen geometry and scanner key. Once the run is loaded, press Return: the screen reads Waiting for scanner, and the run starts on the scanner's trigger or the operator's Space (the file's controls_to_dismiss), whichever comes first. For scanners that emit keyboard pulses, enter the actual key (e.g. 5). Skip initial scanner pulses applies to TTL or a configured keyboard pulse, while the operator's start needs one press. Other trigger interfaces require their own adapter. Leave duration blank for a full run. With --subject, --run, --rig and --controls all given, no dialog opens: the run loads and waits for the experimenter's Return.

Participant presses appear in *_responses.csv with kind response, key naming the control, and action its code in controls/gmpd3.json (0 for A). A press of a button the file does not bind is not recorded. Time is the host polling time relative to the first flip, with frame-level timing quantisation. With VPixx enabled, *_scanner.csv records trigger edges. With a configured keyboard trigger, subsequent keyboard pulses appear in *_responses.csv as trigger events. The projector uses the normal PsychoPy display selection in either mode. Only VPixx sites require pypixxlib.

From the project folder, run the synthetic tests with python3 -m unittest -v test_scanner.

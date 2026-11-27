"""Game-controller input for a PsychoPy experiment, under tomov/fmri-gym's control names.

Two kinds, named as fmri-gym names them (humans/inputs/):

- ``current_designs_gamepad3``: Current Designs' GMPD3 on its 932 interface in USB
  joystick mode, which SDL has no mapping for; its six buttons by SDL's button
  number, as in fmri-gym's current_designs_gamepad3.py.
- ``xbox_controller``: any pad SDL has a game-controller mapping for (Xbox,
  PlayStation, 8BitDo...): its buttons, and its two analog triggers pressed past
  half their travel, as in fmri-gym's xbox_controller.py.

Only presses are read; stick directions are not (fmri-gym reads them through a
calibration file). pygame is imported only when a controller is opened, so a
keyboard-only session does not need it.
"""
import os
from time import monotonic, sleep

GMPD3 = "current_designs_gamepad3"
XBOX = "xbox_controller"
KINDS = (GMPD3, XBOX)
#: GMPD3: SDL's button number -> the control.
GMPD3_BUTTONS = {
    0: "CONTROLLER_BUTTON_Y",
    1: "CONTROLLER_BUTTON_B",
    2: "CONTROLLER_BUTTON_X",
    3: "CONTROLLER_AXIS_TRIGGERLEFT",
    4: "CONTROLLER_BUTTON_A",
    5: "CONTROLLER_AXIS_TRIGGERRIGHT",
}
#: Xbox layout: each button and trigger, under the name of pygame's constant for it.
XBOX_BUTTONS = tuple(f"CONTROLLER_BUTTON_{b}" for b in (
    "A", "B", "X", "Y", "BACK", "GUIDE", "START", "LEFTSTICK", "RIGHTSTICK",
    "LEFTSHOULDER", "RIGHTSHOULDER", "DPAD_UP", "DPAD_DOWN", "DPAD_LEFT", "DPAD_RIGHT"))
XBOX_TRIGGERS = ("CONTROLLER_AXIS_TRIGGERLEFT", "CONTROLLER_AXIS_TRIGGERRIGHT")
#: The controls each kind can press.
CONTROLS = {GMPD3: frozenset(GMPD3_BUTTONS.values()),
            XBOX: frozenset(XBOX_BUTTONS + XBOX_TRIGGERS)}
#: How far an Xbox trigger is pulled to press, and let go to release, of its travel.
TRIGGER_ON, TRIGGER_OFF = 0.5, 0.3


def kind_of(pygame, sdl_controller, index):
    """The kind of SDL joystick ``index``; ``None`` for neither."""
    if sdl_controller.is_controller(index):
        return XBOX
    stick = pygame.joystick.Joystick(index)
    if stick.get_numbuttons() >= len(GMPD3_BUTTONS) and stick.get_numaxes() >= 2:
        return GMPD3
    return None


class Controller:
    """One controller of ``kinds``: the only one plugged in, or the one at SDL index ``index``."""

    def __init__(self, kinds=KINDS, index=-1):
        unknown = [k for k in kinds if k not in KINDS]
        if unknown or not kinds:
            raise ValueError(f"Controller kinds {list(kinds)}: expected names from {KINDS}")
        os.environ.setdefault("SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS", "1")
        import pygame
        from pygame._sdl2 import controller as sdl_controller

        self.pg = pygame
        pygame.display.init()
        pygame.joystick.init()
        sdl_controller.init()
        deadline = monotonic() + 0.5
        while not pygame.joystick.get_count() and monotonic() < deadline:
            pygame.event.pump()
            sleep(0.02)
        found = [(i, kind_of(pygame, sdl_controller, i)) for i in range(pygame.joystick.get_count())]
        candidates = [(i, kind) for i, kind in found if kind in kinds and index in (-1, i)]
        if len(candidates) != 1:
            devices = [(i, pygame.joystick.Joystick(i).get_name(), kind) for i, kind in found]
            raise RuntimeError(
                f"Select one controller of {', '.join(kinds)} (a GMPD3 in 932 USB joystick mode, "
                f"or a pad SDL maps as a game controller). SDL devices (index, name, kind): "
                f"{devices}. Set the controller's index with --gamepad-index if needed.")
        self.index, self.kind = candidates[0]
        self.controls = CONTROLS[self.kind]
        self.held = set()
        if self.kind == XBOX:
            self.stick = sdl_controller.Controller(self.index)
            self.name = self.stick.name
            self.instance = self.stick.as_joystick().get_instance_id()
            self.buttons = {getattr(pygame, n): n for n in XBOX_BUTTONS}
            self.triggers = {getattr(pygame, n): n for n in XBOX_TRIGGERS}
        else:
            self.stick = pygame.joystick.Joystick(self.index)
            self.name = self.stick.get_name()
            self.instance = self.stick.get_instance_id()

    def read(self):
        """The controls pressed since the last read, in order.

        :raises RuntimeError: when the controller was unplugged.
        """
        pg = self.pg
        presses = []
        for event in pg.event.get():
            if getattr(event, "instance_id", None) != self.instance:
                continue
            if event.type in (pg.JOYDEVICEREMOVED, pg.CONTROLLERDEVICEREMOVED):
                raise RuntimeError(f"Controller disconnected: {self.name}")
            if self.kind == GMPD3:
                if event.type == pg.JOYBUTTONDOWN and event.button in GMPD3_BUTTONS:
                    presses.append(GMPD3_BUTTONS[event.button])
            elif event.type == pg.CONTROLLERBUTTONDOWN and event.button in self.buttons:
                presses.append(self.buttons[event.button])
            elif event.type == pg.CONTROLLERAXISMOTION and event.axis in self.triggers:
                trigger, value = self.triggers[event.axis], event.value / 32767
                if value >= TRIGGER_ON and trigger not in self.held:
                    self.held.add(trigger)
                    presses.append(trigger)
                elif value <= TRIGGER_OFF:
                    self.held.discard(trigger)
        return presses

    def close(self):
        self.stick.quit()


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Show controller presses by fmri-gym control "
                                                 "name. Ctrl+C exits.")
    parser.add_argument("--gamepad-index", type=int, default=-1)
    parser.add_argument("--kind", choices=KINDS, help="Only this kind (default: either)")
    args = parser.parse_args()
    pad = Controller((args.kind,) if args.kind else KINDS, args.gamepad_index)
    try:
        print(f"Ready: {pad.name} ({pad.kind}, index {pad.index})", flush=True)
        while True:
            for control in pad.read():
                print(control, flush=True)
            sleep(0.005)
    except KeyboardInterrupt:
        pass
    finally:
        pad.close()

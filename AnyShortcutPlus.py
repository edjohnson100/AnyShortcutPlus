#Author-Thomas Axelsson (original), Ed Johnson
#Description-Always-on command capture with persistent assigned shortcuts for Autodesk® Fusion™.

# This file is part of AnyShortcut+, a Fusion add-in for assigning
# shortcuts to commands. Fork of AnyShortcut by Thomas Axelsson.
#
# Copyright (c) 2020 Thomas Axelsson
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

import adsk.core, adsk.fusion, adsk.cam, traceback

from collections import deque
import json
import math
import os
import threading
import time

NAME = 'AnyShortcut+'
FILE_DIR = os.path.dirname(os.path.realpath(__file__))

# Import relative path to avoid namespace pollution
from .lib import utils
from .lib import events
from .lib import manifest
from .lib import error
from .lib import timeline

# Force modules to be fresh during development
import importlib
importlib.reload(lib.utils)
importlib.reload(lib.events)
importlib.reload(lib.manifest)
importlib.reload(lib.error)
importlib.reload(lib.timeline)

CLEAR_CMD_DEF_ID = 'thomasa88_anyShortcutClear'
DUMP_CMD_DEF_ID = 'thomasa88_anyShortcutDumpCommands'
MANAGE_ASSIGNED_CMD_DEF_ID = 'thomasa88_anyShortcutManageAssigned'
PAUSE_CMD_DEF_ID = 'thomasa88_anyShortcutPause'
PANEL_BTN_CMD_DEF_ID = 'thomasa88_anyShortcutPanelButton'
PANEL_ID = 'thomasa88_anyShortcutPanel'
TRACKING_DROPDOWN_ID = 'thomasa88_anyShortcutDropdown'
ASSIGNED_DROPDOWN_ID = 'thomasa88_anyShortcutAssignedDropdown'
BUILTIN_DROPDOWN_ID = 'thomasa88_anyShortcutPremadeDropdown'

HISTORY_LENGTH = 10
HISTORY_FILE = os.path.join(FILE_DIR, 'command_history.json')
DUMP_OUTPUT_FILE = os.path.join(FILE_DIR, 'available_commands.txt')

app_ = None
ui_ = None
error_catcher_ = lib.error.ErrorCatcher()
events_manager_ = lib.events.EventsManager(error_catcher_)
manifest_ = lib.manifest.read()

panel_ = None
tracking_dropdown_ = None
assigned_dropdown_ = None
builtin_dropdown_ = None
clear_cmd_def_ = None
dump_cmd_def_ = None
manage_assigned_cmd_def_ = None
panel_btn_cmd_def_ = None
pause_cmd_def_ = None

monitoring_enabled_ = True

cmd_def_history_ = deque()
# Keeping info in a separate container, as the search is much faster
# if we can do cmd_def in cmd_def_history, not making the GUI sluggish.
cmd_controls_ = deque()

assigned_cmd_ids_ = set()
assigned_controls_ = {}  # cmd_id -> CommandControl, for removal without editing JSON

termination_funcs_ = []
termination_handler_info_ = None


def _is_valid_command_definition(cmd_def):
    if cmd_def is None:
        return False
    try:
        return bool(getattr(cmd_def, 'isValid', True))
    except Exception:
        return False


def _get_command_definition_id(cmd_def):
    if not _is_valid_command_definition(cmd_def):
        return None
    try:
        return cmd_def.id
    except Exception:
        return None


def _get_command_definition_name(cmd_def):
    if not _is_valid_command_definition(cmd_def):
        return None
    try:
        return cmd_def.name
    except Exception:
        return None


def _prune_invalid_history():
    if not cmd_def_history_:
        return

    cleaned_history = deque()
    cleaned_controls = deque()

    for cmd_def, cmd_control in zip(cmd_def_history_, cmd_controls_):
        if not _is_valid_command_definition(cmd_def):
            try:
                if cmd_control is not None:
                    cmd_control.deleteMe()
            except Exception:
                pass
            continue
        cleaned_history.append(cmd_def)
        cleaned_controls.append(cmd_control)

    if len(cleaned_history) != len(cmd_def_history_) or len(cleaned_controls) != len(cmd_controls_):
        cmd_def_history_.clear()
        cmd_controls_.clear()
        cmd_def_history_.extend(cleaned_history)
        cmd_controls_.extend(cleaned_controls)


def _ensure_icon(cmd_def):
    # Commands without icons cannot have shortcuts, so add one if needed.
    # Maybe because the "Pin to" options in the same menu would fail?
    # Creds to u/lf_1 on reddit.
    try:
        _ = cmd_def.resourceFolder
    except:
        cmd_def.resourceFolder = './resources/noicon'


def save_history():
    _prune_invalid_history()

    command_ids = []
    for cmd_def in cmd_def_history_:
        cmd_id = _get_command_definition_id(cmd_def)
        if cmd_id:
            command_ids.append(cmd_id)

    data = {
        'version': 1,
        'command_ids': command_ids,
        'assigned_ids': list(assigned_cmd_ids_),
    }
    try:
        with open(HISTORY_FILE, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=2)
    except OSError as e:
        print(f'AnyShortcut+: failed to save history: {e}')


def load_history():
    if not os.path.exists(HISTORY_FILE):
        return
    try:
        with open(HISTORY_FILE, 'r', encoding='utf-8') as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        print(f'AnyShortcut+: failed to load history: {e}')
        return

    # Take only the most recent HISTORY_LENGTH entries
    for cmd_id in data.get('command_ids', [])[-HISTORY_LENGTH:]:
        cmd_def = ui_.commandDefinitions.itemById(cmd_id)
        if cmd_def is None:
            print(f'AnyShortcut+: skipping unknown command ID: {cmd_id}')
            continue
        if not _is_valid_command_definition(cmd_def):
            continue
        if cmd_def in cmd_def_history_:
            continue
        _ensure_icon(cmd_def)
        cmd_control = tracking_dropdown_.controls.addCommand(cmd_def)
        if cmd_control:
            cmd_def_history_.append(cmd_def)
            cmd_controls_.append(cmd_control)

    for cmd_id in data.get('assigned_ids', []):
        if cmd_id in assigned_cmd_ids_:
            continue
        cmd_def = ui_.commandDefinitions.itemById(cmd_id)
        if cmd_def is None:
            print(f'AnyShortcut+: skipping unknown assigned command ID: {cmd_id}')
            continue
        _ensure_icon(cmd_def)
        ctrl = assigned_dropdown_.controls.addCommand(cmd_def)
        if ctrl:
            assigned_cmd_ids_.add(cmd_id)
            assigned_controls_[cmd_id] = ctrl


def command_starting_handler(args):
    if not monitoring_enabled_:
        return

    event_args = adsk.core.ApplicationCommandEventArgs.cast(args)
    cmd_def = event_args.commandDefinition

    cmd_id = _get_command_definition_id(cmd_def)
    if cmd_id is None:
        return

    # Skip our own panel buttons and SelectCommand (Fusion auto-fires SelectCommand
    # when returning to idle/pointer mode after any command completes).
    if (cmd_id.startswith('thomasa88_anyShortcut') or
            cmd_id == 'SelectCommand'):
        return

    if cmd_def not in cmd_def_history_:
        _ensure_icon(cmd_def)
        cmd_control = tracking_dropdown_.controls.addCommand(cmd_def)
        if cmd_control:
            if len(cmd_def_history_) >= HISTORY_LENGTH:
                cmd_def_history_.popleft()
                cmd_controls_.popleft().deleteMe()
            cmd_def_history_.append(cmd_def)
            cmd_controls_.append(cmd_control)
            save_history()


def _add_to_assigned(cmd_def):
    _ensure_icon(cmd_def)
    ctrl = assigned_dropdown_.controls.addCommand(cmd_def)
    if ctrl:
        assigned_cmd_ids_.add(cmd_def.id)
        assigned_controls_[cmd_def.id] = ctrl


def _remove_from_assigned(cmd_id):
    ctrl = assigned_controls_.pop(cmd_id, None)
    if ctrl:
        ctrl.deleteMe()
    assigned_cmd_ids_.discard(cmd_id)


def _update_pause_button():
    if monitoring_enabled_:
        pause_cmd_def_.controlDefinition.name = 'Pause History Capture'
        pause_cmd_def_.resourceFolder = './resources/pause'
    else:
        pause_cmd_def_.controlDefinition.name = 'Resume History Capture'
        pause_cmd_def_.resourceFolder = './resources/resume'


def pause_cmd_created_handler(args):
    events_manager_.add_handler(args.command.execute, callback=pause_cmd_execute_handler)


def pause_cmd_execute_handler(args):
    global monitoring_enabled_
    monitoring_enabled_ = not monitoring_enabled_
    _update_pause_button()


def manage_assigned_created_handler(args):
    # Build sorted union of recent history + already-assigned commands.
    seen_ids = set()
    candidates = []
    for cmd_def in cmd_def_history_:
        if not _is_valid_command_definition(cmd_def):
            continue
        cmd_id = _get_command_definition_id(cmd_def)
        if cmd_id and cmd_id not in seen_ids:
            seen_ids.add(cmd_id)
            candidates.append(cmd_def)
    for cmd_id in assigned_cmd_ids_:
        if cmd_id not in seen_ids:
            cmd_def = ui_.commandDefinitions.itemById(cmd_id)
            if cmd_def:
                seen_ids.add(cmd_id)
                candidates.append(cmd_def)
    candidates.sort(key=lambda cd: (cd.name or cd.id or '').lower())

    inputs = args.command.commandInputs
    for i, cmd_def in enumerate(candidates):
        inputs.addBoolValueInput(f'cmd_{i}',
                                 cmd_def.name or cmd_def.id,
                                 True, '',
                                 cmd_def.id in assigned_cmd_ids_)

    def execute(args):
        event_args = adsk.core.CommandEventArgs.cast(args)
        cmd_inputs = event_args.command.commandInputs
        changed = False
        for i, cmd_def in enumerate(candidates):
            checked = cmd_inputs.itemById(f'cmd_{i}').value
            cmd_id = _get_command_definition_id(cmd_def)
            if cmd_id is None:
                continue
            if checked and cmd_id not in assigned_cmd_ids_:
                _add_to_assigned(cmd_def)
                changed = True
            elif not checked and cmd_id in assigned_cmd_ids_:
                _remove_from_assigned(cmd_id)
                changed = True
        if changed:
            save_history()

    events_manager_.add_handler(args.command.execute, callback=execute)


def clear_recorder_created_handler(args):
    events_manager_.add_handler(args.command.execute,
                                callback=clear_recorder_execute_handler)


def clear_recorder_execute_handler(args):
    for control in cmd_controls_:
        control.deleteMe()
    cmd_def_history_.clear()
    cmd_controls_.clear()
    save_history()


def dump_commands_created_handler(args):
    events_manager_.add_handler(args.command.execute,
                                callback=dump_commands_execute_handler)


def _build_cmd_location_map():
    """Walk all toolbar tabs/panels/dropdowns and return {cmd_id: [location, ...]}."""
    locations = {}

    def collect(controls, path):
        for i in range(controls.count):
            ctrl = controls.item(i)
            try:
                cmd_ctrl = adsk.core.CommandControl.cast(ctrl)
                if cmd_ctrl and cmd_ctrl.isValid:
                    cmd_id = cmd_ctrl.commandDefinition.id
                    locations.setdefault(cmd_id, []).append(path)
                    continue
                dd_ctrl = adsk.core.DropDownControl.cast(ctrl)
                if dd_ctrl and dd_ctrl.isValid:
                    collect(dd_ctrl.controls, path + ' > ' + (dd_ctrl.name or '?'))
            except Exception:
                pass

    for ti in range(ui_.allToolbarTabs.count):
        tab = ui_.allToolbarTabs.item(ti)
        try:
            tab_name = tab.name or tab.id or '?'
            for pi in range(tab.toolbarPanels.count):
                panel = tab.toolbarPanels.item(pi)
                try:
                    panel_path = tab_name + ' > ' + (panel.name or panel.id or '?')
                    collect(panel.controls, panel_path)
                except Exception:
                    pass
        except Exception:
            pass

    return locations


def dump_commands_execute_handler(args):
    location_map = _build_cmd_location_map()

    cmd_defs = ui_.commandDefinitions
    entries = []
    for i in range(cmd_defs.count):
        cd = cmd_defs.item(i)
        cmd_id = cd.id or ''
        name = cd.name or ''
        locs = location_map.get(cmd_id, [])
        entries.append((name, cmd_id, locs))
    entries.sort(key=lambda e: e[0].lower())

    hidden = [e for e in entries if not e[2]]
    in_menu = [e for e in entries if e[2]]

    try:
        with open(DUMP_OUTPUT_FILE, 'w', encoding='utf-8') as f:
            f.write(f'AnyShortcut+ — Available Commands ({len(entries)} total)\n')
            f.write(f'Toolbar scan found {len(in_menu)} commands in menus, '
                    f'{len(hidden)} with no toolbar location (context-menu / API only).\n\n')

            f.write('=' * 80 + '\n')
            f.write(f'NOT IN ANY TOOLBAR MENU — prime shortcut candidates ({len(hidden)})\n')
            f.write('=' * 80 + '\n')
            f.write('Name\tID\n')
            f.write('-' * 80 + '\n')
            for name, cmd_id, _ in hidden:
                f.write(f'{name}\t{cmd_id}\n')

            f.write('\n')
            f.write('=' * 80 + '\n')
            f.write(f'ALL COMMANDS WITH TOOLBAR LOCATIONS ({len(in_menu)})\n')
            f.write('=' * 80 + '\n')
            f.write('Name\tID\tLocations\n')
            f.write('-' * 80 + '\n')
            for name, cmd_id, locs in in_menu:
                f.write(f'{name}\t{cmd_id}\t{" | ".join(locs)}\n')

        ui_.messageBox(
            f'Wrote {len(entries)} commands to:\n{DUMP_OUTPUT_FILE}\n\n'
            f'{len(hidden)} commands have no toolbar location\n'
            f'(context-menu / API only — best shortcut candidates).',
            'AnyShortcut+ — Command List Dumped')
    except OSError as e:
        ui_.messageBox(f'Failed to write command list:\n{e}', 'AnyShortcut+ Error')


def clear_selections():
    # Workaround for RuntimeError: 2 : InternalValidationError : selecCmd
    # that sometimes happen when trying to do ui_.activeSelections.clear()
    ui_.activeSelections.all = adsk.core.ObjectCollection.create()

def look_at_sketch_handler(args: adsk.core.CommandCreatedEventArgs):
    # Look at is usually not added to the history - skip execution.
    # Avoid getting listed as a repeatable command.
    args.command.isRepeatable = False
    edit_object = app_.activeEditObject
    if edit_object.classType() == 'adsk::fusion::Sketch':
        # laughingcreek provided the way that Fusion actually does this "Look At"
        # https://forums.autodesk.com/t5/fusion-360-design-validate/shortcut-for-look-at/m-p/9517669/highlight/true#M217044
        clear_selections()
        ui_.activeSelections.add(edit_object)
        ui_.commandDefinitions.itemById('LookAtCommand').execute()

        # We must give the Look At command time to run. This seems to imitate the
        # way that Fusion does it.
        # Using lambda to get fresh/valid instance of activeSelections at the end of
        # the wait.
        on_command_terminate('LookAtCommand',
                             adsk.core.CommandTerminationReason.CancelledTerminationReason,
                             clear_selections)

def look_at_sketch_or_selected_handler(args: adsk.core.CommandCreatedEventArgs):
    # Look at is usually not added to the history - skip execution handler.
    # Avoid getting listed as a repeatable command.
    args.command.isRepeatable = False
    if ui_.activeSelections.count == 0:
        edit_object = app_.activeEditObject
        if edit_object.classType() == 'adsk::fusion::Sketch':
            look_at_sketch_handler(args)
    else:
        ui_.commandDefinitions.itemById('LookAtCommand').execute()

def activate_containing_component_handler(args: adsk.core.CommandCreatedEventArgs):
    args.command.isRepeatable = False
    if ui_.activeSelections.count == 1:
        selected = ui_.activeSelections[0].entity
        if selected.classType() not in ['adsk::fusion::Component', 'adsk::fusion::Occurrence']:
            # Component not selected. Select the component.
            clear_selections()
            if selected.assemblyContext is None:
                # Root component
                ui_.activeSelections.add(app_.activeProduct.rootComponent)
            else:
                ui_.activeSelections.add(selected.assemblyContext)
        ui_.commandDefinitions.itemById('FusionActivateLocalCompCmd').execute()
        ui_.commandDefinitions.itemById('FindInBrowser').execute()

def repeat_command_handler(args: adsk.core.CommandCreatedEventArgs):
    # Avoid getting picked up and repeated into eternity
    args.command.isRepeatable = False
    args.command.isExecutedWhenPreEmpted = False
    ui_.commandDefinitions.itemById('RepeatCommand').execute()

def create_roll_history_handler(move_function_name):
    # Cannot use select + the native FusionRollCommand, due to this bug (2020-08-02):
    # https://forums.autodesk.com/t5/fusion-360-api-and-scripts/cannot-select-object-in-component-using-activeselections/m-p/9653216

    def execute_handler(args: adsk.core.CommandEventArgs):
        timeline_status, timeline = lib.timeline.get_timeline()
        if timeline_status != lib.timeline.TIMELINE_STATUS_OK:
            args.executeFailed = True
            args.executeFailedMessage = 'Failed to get the timeline'
            return
        move_function = getattr(timeline, move_function_name)
        move_function()

    def created_handler(args: adsk.core.CommandCreatedEventArgs):
        args.command.isRepeatable = False
        events_manager_.add_handler(args.command.execute,
                                    callback=execute_handler)

    return created_handler

def create_view_orientation_handler(view_orientation_name):
    def created_handler(args: adsk.core.CommandCreatedEventArgs):
        # We don't want undo history, so no execute handler

        # Avoid getting listed as a repeatable command.
        args.command.isRepeatable = False

        camera_copy = app_.activeViewport.camera
        camera_copy.cameraType = adsk.core.CameraTypes.OrthographicCameraType #?
        camera_copy.viewOrientation = getattr(adsk.core.ViewOrientations,
                                              view_orientation_name + 'ViewOrientation')
        app_.activeViewport.camera = camera_copy

        # Must set the up vector after the orient rotation has been performed,
        # with a delay, for it to work correctly.

        # def rotate_up():
        #     camera_copy = app_.activeViewport.camera
        #     # defaultModelingOrientation does not give us the orientation for
        #     # the current document.
        #     # ---> We don't know which direction is up!
        #     # Create duplicate sets of commands?
        #     modeling_orientation = app_.preferences.generalPreferences.defaultModelingOrientation

        #     # Z-Up orientation:
        #     if view_orientation_name in ['Top', 'Bottom']:
        #         up = adsk.core.Vector3D.create(0.0, 1.0, 0.0)
        #     else:
        #         up = adsk.core.Vector3D.create(0.0, 0.0, 1.0)

        #     if camera_copy.upVector.angleTo(up) > (math.pi / 4.0):
        #         camera_copy.upVector = up
        #         app_.activeViewport.camera = camera_copy
        #     #app_.activeViewport.refresh() Use this?

        #events_manager_.delay(rotate_up, secs=1)

    return created_handler

def on_command_terminate(command_id, termination_reason, func):
    global termination_handler_info_
    if not termination_handler_info_:
        termination_handler_info_ = events_manager_.add_handler(ui_.commandTerminated,
                                                                callback=command_terminated_handler)

    termination_funcs_.append((command_id, termination_reason, func))

def command_terminated_handler(args):
    global termination_handler_info_

    args = adsk.core.ApplicationCommandEventArgs.cast(args)

    #print("TERM", args.commandId, args.terminationReason, app_.activeEditObject.classType())

    remove_indices = []
    for i, (command_id, termination_reason, func) in enumerate(termination_funcs_):
        if (command_id == args.commandId and
            (termination_reason is None or termination_reason == args.terminationReason)):
            remove_indices.append(i)
            func()

    for i in reversed(remove_indices):
        del termination_funcs_[i]

    if len(termination_funcs_) == 0:
        events_manager_.remove_handler(termination_handler_info_)
        termination_handler_info_ = None

def add_builtin_dropdown(parent):
    global builtin_dropdown_
    builtin_dropdown_ = parent.controls.itemById(BUILTIN_DROPDOWN_ID)
    if builtin_dropdown_:
            builtin_dropdown_.deleteMe()
    builtin_dropdown_ = parent.controls.addDropDown(f'Built-in Commands',
                                                    './resources/builtin',
                                                    BUILTIN_DROPDOWN_ID)

    def create(cmd_def_id, text, tooltip, resource_folder, handler):
        # The cmd_def_id must never change during development of the add-in
        # as users hotkeys will map to the command definition ID.

        cmd_def = ui_.commandDefinitions.itemById(cmd_def_id)
        if cmd_def:
            cmd_def.deleteMe()
        cmd_def = ui_.commandDefinitions.addButtonDefinition(
            cmd_def_id, text, tooltip, resource_folder)

        if not resource_folder:
            # Must have icon for the assign shortcut menu to appear
            cmd_def.resourceFolder = './resources/noicon'

        events_manager_.add_handler(cmd_def.commandCreated,
                                    callback=handler)
        return cmd_def

    c = create('thomasa88_anyShortcutListLookAtSketchCommand',
                'Look At Sketch',
                'Rotates the view to look at the sketch currently being edited. ' +
                'No action is performed if a sketch is not being edited.',
                './resources/lookatsketch',
                look_at_sketch_handler)
    builtin_dropdown_.controls.addCommand(c)

    c = create('thomasa88_anyShortcutListLookAtSketchOrSelectedCommand',
                'Look At Selected or Sketch',
                'Rotates the view to look at, in priority order:\n' +
                ' 1. The selected object, if any\n' +
                ' 2. The sketch being edited',
                './resources/lookatselectedorsketch',
                look_at_sketch_or_selected_handler)
    builtin_dropdown_.controls.addCommand(c)

    c = create('thomasa88_anyShortcutListActivateContainingOrComponentCommand',
                'Activate (containing) Component',
                'Activates the selected component. If no component is selected, '
                + 'the component directly containing the selected object is activated.',
                './resources/activate',
                activate_containing_component_handler)
    builtin_dropdown_.controls.addCommand(c)

    # For some reason, repeat captured using the tracking only works when clicking,
    # not with a keyboard shortcut.
    c = create('thomasa88_anyShortcutBuiltinRepeatCommand',
                'Repeat Last Command',
                '',
                './resources/repeat',
                repeat_command_handler)
    builtin_dropdown_.controls.addCommand(c)

    timeline_dropdown = builtin_dropdown_.controls.addDropDown('Timeline', './resources/timeline',
                                                               'thomasa88_anyShortcutBuiltinTimelineList')

    c = create('thomasa88_anyShortcutListRollToBeginning',
                'Roll History Marker to Beginning',
                '',
                './resources/timelinebeginning',
                create_roll_history_handler('moveToBeginning'))
    timeline_dropdown.controls.addCommand(c)

    c = create('thomasa88_anyShortcutListRollBack',
                'Roll History Marker Back',
                '',
                './resources/timelineback',
                create_roll_history_handler('moveToPreviousStep'))
    timeline_dropdown.controls.addCommand(c)

    c = create('thomasa88_anyShortcutListRollForward',
                'Roll History Marker Forward',
                '',
                './resources/timelineforward',
                create_roll_history_handler('movetoNextStep'))
    timeline_dropdown.controls.addCommand(c)

    c = create('thomasa88_anyShortcutListRollToEnd',
               'Roll History Marker to End',
               '',
               './resources/timelineend',
               create_roll_history_handler('moveToEnd'))
    timeline_dropdown.controls.addCommand(c)

    # timeline.play() just seems to skip to the end. Disabled.
    # c = create('thomasa88_anyShortcutListHistoryPlay',
    #     'Play History from Current Position',
    #     '',
    #     './resources/timelineplay',
    #     create_roll_history_handler('play'))
    # timeline_dropdown.controls.addCommand(c)

    view_dropdown = builtin_dropdown_.controls.addDropDown('View Orientation', './resources/viewfront',
                                                           'thomasa88_anyShortcutBuiltinViewList')
    for view in ['Front', 'Back', 'Top', 'Bottom', 'Left', 'Right']:
        c = create('thomasa88_anyShortcutBuiltinView' + view,
            'View ' + view,
            '',
            './resources/view' + view.lower(),
            create_view_orientation_handler(view))
        view_dropdown.controls.addCommand(c)

def run(context):
    global app_
    global ui_
    global tracking_dropdown_
    global assigned_dropdown_
    global builtin_dropdown_
    global panel_
    global clear_cmd_def_
    global dump_cmd_def_
    global manage_assigned_cmd_def_
    global panel_btn_cmd_def_
    global pause_cmd_def_
    global monitoring_enabled_
    with error_catcher_:
        monitoring_enabled_ = True
        app_ = adsk.core.Application.get()
        ui_ = app_.userInterface

        # Clean up command definitions left by older versions of this add-in.
        for old_id in ('thomasa88_anyShortcutList', 'thomasa88_anyShortcutMarkAssigned',
                       PAUSE_CMD_DEF_ID):
            old_def = ui_.commandDefinitions.itemById(old_id)
            if old_def:
                old_def.deleteMe()

        # Add the command to the tab.
        tab = ui_.allToolbarTabs.itemById('ToolsTab')

        panel_ = tab.toolbarPanels.itemById(PANEL_ID)
        if panel_:
            panel_.deleteMe()
        panel_ = tab.toolbarPanels.add(PANEL_ID, f'{NAME}')

        # Branded panel button — promoted to the toolbar as the main visible icon.
        # Opens the Manage Assigned Shortcuts dialog when clicked.
        panel_btn_cmd_def_ = ui_.commandDefinitions.itemById(PANEL_BTN_CMD_DEF_ID)
        if panel_btn_cmd_def_:
            panel_btn_cmd_def_.deleteMe()
        panel_btn_cmd_def_ = ui_.commandDefinitions.addButtonDefinition(
            PANEL_BTN_CMD_DEF_ID,
            'AnyShortcut+',
            'Manage Assigned Shortcuts and view recent commands.',
            './resources/anyshortcutplus')
        events_manager_.add_handler(event=panel_btn_cmd_def_.commandCreated,
                                    callback=manage_assigned_created_handler)
        panel_btn_control = panel_.controls.addCommand(panel_btn_cmd_def_)
        panel_btn_control.isPromoted = True
        panel_btn_control.isPromotedByDefault = True

        add_builtin_dropdown(panel_)

        # Assigned Shortcuts dropdown — shows commands the user has confirmed
        # they've assigned shortcuts to (user-driven, since Fusion's API doesn't
        # expose shortcut assignments programmatically).
        assigned_dropdown_ = panel_.controls.itemById(ASSIGNED_DROPDOWN_ID)
        if assigned_dropdown_:
            assigned_dropdown_.deleteMe()
        assigned_dropdown_ = panel_.controls.addDropDown('Assigned Shortcuts',
                                                         './resources/assigned',
                                                         ASSIGNED_DROPDOWN_ID)

        tracking_dropdown_ = panel_.controls.itemById(TRACKING_DROPDOWN_ID)
        if tracking_dropdown_:
            tracking_dropdown_.deleteMe()
        tracking_dropdown_ = panel_.controls.addDropDown('Recent Commands',
                                                         './resources/tracker',
                                                         TRACKING_DROPDOWN_ID)

        # Dialog to add/remove commands from Assigned Shortcuts
        manage_assigned_cmd_def_ = ui_.commandDefinitions.itemById(MANAGE_ASSIGNED_CMD_DEF_ID)
        if manage_assigned_cmd_def_:
            manage_assigned_cmd_def_.deleteMe()
        manage_assigned_cmd_def_ = ui_.commandDefinitions.addButtonDefinition(
            MANAGE_ASSIGNED_CMD_DEF_ID,
            'Manage Assigned Shortcuts...',
            'Add or remove commands from the Assigned Shortcuts list.',
            './resources/manage')
        events_manager_.add_handler(event=manage_assigned_cmd_def_.commandCreated,
                                    callback=manage_assigned_created_handler)
        assigned_dropdown_.controls.addCommand(manage_assigned_cmd_def_)

        # Clear recent history
        clear_cmd_def_ = ui_.commandDefinitions.itemById(CLEAR_CMD_DEF_ID)
        if clear_cmd_def_:
            clear_cmd_def_.deleteMe()
        clear_cmd_def_ = ui_.commandDefinitions.addButtonDefinition(
            CLEAR_CMD_DEF_ID,
            'Clear Recent History',
            'Remove all commands from the recent history list.',
            './resources/clearhistory')
        events_manager_.add_handler(event=clear_cmd_def_.commandCreated,
                                    callback=clear_recorder_created_handler)
        tracking_dropdown_.controls.addCommand(clear_cmd_def_)

        # Dump all available Fusion command definitions to a text file
        dump_cmd_def_ = ui_.commandDefinitions.itemById(DUMP_CMD_DEF_ID)
        if dump_cmd_def_:
            dump_cmd_def_.deleteMe()
        dump_cmd_def_ = ui_.commandDefinitions.addButtonDefinition(
            DUMP_CMD_DEF_ID,
            'Dump Command List...',
            f'Write all available Fusion command names and IDs to:\n{DUMP_OUTPUT_FILE}',
            './resources/export')
        events_manager_.add_handler(event=dump_cmd_def_.commandCreated,
                                    callback=dump_commands_created_handler)
        tracking_dropdown_.controls.addCommand(dump_cmd_def_)

        # Pause/resume history capture
        pause_cmd_def_ = ui_.commandDefinitions.addButtonDefinition(
            PAUSE_CMD_DEF_ID,
            'Pause History Capture',
            'Temporarily stop capturing commands so the current history is preserved.',
            './resources/pause')
        events_manager_.add_handler(event=pause_cmd_def_.commandCreated,
                                    callback=pause_cmd_created_handler)
        tracking_dropdown_.controls.addCommand(pause_cmd_def_)

        tracking_dropdown_.controls.addSeparator()

        # Always-on: capture every command the user runs, no start/stop needed.
        events_manager_.add_handler(ui_.commandStarting,
                                    callback=command_starting_handler)

        load_history()

def stop(context):
    with error_catcher_:
        events_manager_.clean_up()

        tracking_dropdown_.deleteMe()
        assigned_dropdown_.deleteMe()
        builtin_dropdown_.deleteMe()
        panel_.deleteMe()

"""Local-only incident reports for the maze monitor. Do not serialize result/config objects."""
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re

import cv2


# Only game screens with an automatic next step are candidates. Ticket dialogs,
# battle controls, paid exits, automatic rerolls and authentication have their own owners.
PLAY_PAGES = frozenset({
    'initial_role_select', 'event_role_select', 'role_3_choice', 'relic_3_choice',
    'attribute_3_choice', 'item_reward_popup', 'role_joined_popup', 'reward_pending',
    'team_setup', 'special_equipment_setup', 'auto_special_equipment_dialog',
    'normal_monster', 'ex_monster', 'elite_monster', 'boss', 'event',
    'shop', 'shop_refresh_confirm', 'shop_close_confirm', 'shop_purchase_confirm',
    'game_home', 'adventure_main', 'route_map', 'liming_main',
})
EQUIPMENT = frozenset({'special_equipment_setup', 'auto_special_equipment_dialog'})


def page_progress(state, result, previous=None):
    """Identity of the work in progress, independent of animation and retry counters."""
    if state == 'team_setup':
        # On a moving frame the monitor deliberately omits slot and grid
        # observations. Losing a measurement is not a change of lineup.
        if result.get('team_frame_stable') is False or result.get('reused'):
            return previous
        count, tab, rows, run, battle = previous or (None, None, (), None, None)
        current_run = result.get('team_api_run_token')
        current_battle = tuple(result.get('team_api_battle_key') or ())
        if len(current_battle) != 3 or not all(current_battle):
            current_battle = None
        if ((current_run and run and current_run != run)
                or (current_battle and battle and current_battle != battle)):
            count, tab, rows, run, battle = None, None, (), None, None
        current_tab = (result.get('boss_active_team_confirmed') or result.get('team_active_party')
                       or result.get('team_multi_boss_team'))
        if current_tab and current_tab != tab:
            count, tab, rows = None, current_tab, ()
        observed = result.get('team_selected_slot_count')
        if type(observed) is int and 0 <= observed <= 5:
            count = observed
        # Empty coverage is also the default before the tracker observes a
        # view. Only newly covered rows count as progress within the same tab.
        rows = tuple(sorted(set(rows).union(result.get('team_api_covered_rows') or ())))
        return count, tab, rows, current_run or run, current_battle or battle
    if state in ('initial_role_select', 'event_role_select'):
        return result.get('role_selection_counter')
    if state.startswith('shop'):
        return result.get('shop_purchase_dialog_kind'), result.get('shop_current_gold'), result.get('shop_api_reset_count')
    if state == 'event':
        return result.get('api_event_id'), result.get('event_type_id')
    return None


def party_check_timeout(watch, now, pending_since, blocked):
    """Require fresh failed checks spanning 12 s in this exact monitor window."""
    if not pending_since or pending_since <= 0 or pending_since > now:
        watch.pop('party_check', None)
        return False
    if not blocked:
        return False
    previous = watch.get('party_check')
    if previous is None or previous[0] != pending_since:
        watch['party_check'] = (pending_since, now)
        return False
    return now - previous[1] >= 12


def save_incident(log_root, serial, version, state, reason, result, last_input, frame, now):
    device = hashlib.sha256(serial.encode('utf-8')).hexdigest()[:12]
    folder = Path(log_root) / 'stalls' / device
    folder.mkdir(exist_ok=True, parents=True)
    stamp = datetime.now().astimezone()
    stem = f"stall_{stamp:%Y%m%d_%H%M%S_%f}_{os.getpid()}"
    path = folder / (stem + '.json')
    metadata = dict(time=stamp.isoformat(), version=version, state=state, reason=reason,
                    device=device, screenshot=None, last_input=None)
    for key in ('state_score', 'auto_guard_static_count', 'auto_guard_state_count',
                'auto_guard_diff', 'auto_state_confirmed', 'auto_page_stable',
                'team_selected_slot_count', 'stall_seconds'):
        if type(result.get(key)) in (float, int, bool):
            metadata[key] = result[key]
    if result.get('startup_stage') in ('enter_adventure', 'enter_liming', 'confirm_liming'):
        metadata['startup_stage'] = result['startup_stage']
    if result.get('shop_purchase_dialog_kind') in ('order', 'result'):
        metadata['shop_purchase_dialog_kind'] = result['shop_purchase_dialog_kind']
    if last_input and last_input[0] == serial:
        _, method, coordinates, at = last_input
        metadata['last_input'] = {'type': method, 'device_coordinates': coordinates,
                                  'seconds_ago': round(max(0, now - at), 2)}
    if frame is not None and (state in PLAY_PAGES or state == 'startup_navigation'):
        try:
            ok, png = cv2.imencode('.png', frame)
            if ok:
                picture = path.with_suffix('.png')
                picture.write_bytes(png.tobytes())
                metadata['screenshot'] = picture.name
        except (OSError, cv2.error):
            metadata['image_error'] = True
    path.write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding='utf-8')
    # Limit storage per emulator. Never prune other logs or foreign files.
    own = sorted(p for p in folder.glob('stall_*.json')
                 if re.fullmatch(r'stall_\d{8}_\d{6}_\d{6}_\d+\.json', p.name))
    for old in own[:-12]:
        try:
            old.with_suffix('.png').unlink(missing_ok=True)
            old.unlink(missing_ok=True)
        except OSError:
            pass
    return path


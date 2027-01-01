"""Identify when scrolling back a little could reveal a clipped Boss card.

The upper corner, including a possible exclusion badge, is outside the panel.
This evidence can request a scroll only. Never expose the crop as a tap target
or count a partial row as covered.
"""
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

from battle_role_rules import api_marker_names, role_unit_id
from lanly_integration import current_roster
from team_sort_controls import boss_sort_tab


@lru_cache(maxsize=512)
def _face(path, modified, size):
    icon = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)
    if icon is None:
        return None
    # Compare the visible center of an 82 px card, away from labels and stars.
    return cv2.resize(icon, (82, 82), interpolation=cv2.INTER_AREA)[25:59, 11:71].copy()


def _visible_face(img, y, icons, wanted):
    def best(x, templates):
        crop = img[y-21:y+23, x-35:x+35]
        score, error = -1., float('inf')
        for tile in templates:
            _, peak, _, (dx, dy) = cv2.minMaxLoc(cv2.matchTemplate(crop, tile, cv2.TM_CCOEFF_NORMED))
            if peak > score:
                score = peak
                error = cv2.absdiff(crop[dy:dy+34, dx:dx+60], tile).mean()
        return score, error

    # The target merely nominates a column. Require a unique match and a
    # margin against the entire pool, including NPCs, disabled roles and skins.
    found = []
    for col in range(8):
        x = round(95.5 + col * 91.7)
        score, error = best(x, icons[wanted])
        if score >= .90 and error <= 14:
            found.append((x, score))
    if len(found) != 1:
        return None
    x, score = found[0]
    runner, _ = best(x, (t for uid, items in icons.items() if uid != wanted for t in items))
    return x if runner >= 0 and score - runner >= .12 else None


def boss_edge_hint(img, engine, result, missing, *, normalize, disabled, metrics):
    """Identify clipped targets for a single reveal gesture, never for selection."""
    if (not missing or not metrics.get('detected') or not metrics.get('at_bottom')
            or result.get('state') != 'team_setup' or result.get('reused')
            or result.get('team_frame_stable') is not True or not result.get('team_api_roster_complete')
            or result.get('team_api_quest_kind') != 'boss'):
        return None
    tab = boss_sort_tab(img)
    if not tab or tab != result.get('boss_active_team_confirmed') or tab != result.get('team_multi_boss_team'):
        return None
    wanted = tuple(map(normalize, missing))
    targets = tuple(map(normalize, result.get('team_target_names', ())))
    groups = result.get('team_decision_parties')
    members = tuple(map(normalize, result.get('team_selected_names', ())))
    selected = set(members)
    if (not all(targets) or not 1 <= len(targets) <= 5 or len(set(targets)) != len(targets)
            or set(targets).intersection(disabled) or len(selected) != len(members)
            or result.get('team_selected_slot_count') != len(selected)
            or len(wanted) + len(selected) != len(targets) or set(wanted) != set(targets) - selected
            or (groups and (tab > len(groups) or tuple(map(normalize, groups[tab-1])) != targets))):
        return None

    progress = engine._api_progress_snapshot()
    roster = current_roster(engine, progress)
    if roster is None:
        return None
    quest = engine._api_battle_quest_snapshot() or {}
    key = tuple(progress.get(k) for k in ('enterId', 'blockId', 'questId'))
    if (not key[0] or not key[1] or key != tuple(result.get('team_api_battle_key', ()))
            or quest.get('kind') != 'boss' or not quest.get('questId')
            or quest['questId'] != result.get('team_api_quest_id') or (key[2] and key[2] != quest['questId'])
            or not roster.get('complete') or roster.get('enterId') != key[0] or not roster.get('runToken')
            or roster['runToken'] != result.get('team_api_run_token')):
        return None
    units = roster.get('ownedUnits') or []
    rows = result.get('team_api_visible_rows') or []
    # The bottom row is fully visible. Its measured center determines the
    # preceding row, whose top ~20 pixels are hidden behind the toolbar.
    if (len(units) <= 8 or len(units) != result.get('team_api_total_role_count')
            or len(rows) != 1 or not rows[0].get('complete')
            or rows[0].get('count') != (len(units) - 1) % 8 + 1):
        return None
    y = round((rows[0]['top'] + rows[0]['bottom']) / 2) - 96
    if not 177 <= y <= 182:
        return None
    kinds = {u['unitId']: u['unitType'] for u in units}
    configs = engine._role_configs_by_id()
    ids = {normalize(configs[uid]['name']): uid for uid in kinds if uid in configs}
    if (len(ids) != len(units) or any(kinds.get(ids.get(n)) != 1 for n in targets)
            or not api_marker_names(engine).isdisjoint(targets)):
        return None
    icons = {uid: [] for uid in kinds}
    try:
        for role, _, path in engine.fast_role_meta:
            uid = role_unit_id(role)
            if uid not in icons or ids.get(normalize(role['name'])) != uid:
                continue
            stat = Path(path).stat()
            tile = _face(path, stat.st_mtime_ns, stat.st_size)
            if tile is None:
                return None
            icons[uid].append(tile)
    except (OSError, cv2.error):
        return None
    if not all(icons.values()):
        return None
    # A single unambiguous match justifies revealing the row. Other missing
    # members may be on a different row and must still be found independently.
    hits = [name for name in wanted if _visible_face(img, y, icons, ids[name]) is not None]
    return '、'.join(hits) or None

"""Predict grid cells from the whole inventory. Never cache a screen coordinate."""
from functools import lru_cache
from math import isfinite

from team_grid_plan import (predict_star_grid, predict_team_grid, team_grid_all_filters,
                            team_grid_order_matches)


@lru_cache(maxsize=8)
def _layouts(key):
    # Only pure ID -> possible (row, column) tables are shared. No UI evidence,
    # user data or decisions may carry over to a subsequent device/run.
    units = [dict(unitId=i, unitType=t) for i, t in key]
    return predict_team_grid(units), predict_star_grid(units)


def prepare_grid(roster):
    """Warm both possible sorts on inventory updates, including non-pickable cards."""
    if not isinstance(roster, dict) or roster.get('complete') is not True:
        return None
    units = roster.get('ownedUnits')
    if not isinstance(units, list) or not 0 < len(units) <= 4096:
        return None
    if any(not isinstance(u, dict) or type(u.get('unitId')) is not int
           or type(u.get('unitType')) is not int or u['unitType'] not in (1, 2) for u in units):
        return None
    key = tuple(sorted((u['unitId'], u['unitType']) for u in units))
    if len({i for i, _ in key}) != len(key):
        return None
    width, stars = _layouts(key)
    if not width or len(width) != len(key) or len(stars) != len(key):
        return None
    return key, width, stars


def team_positions(prepared, configs, parties, normalize, *, by_stars=False):
    """Resolve every party in advance. Equal ranks remain a set of possible cells."""
    if not prepared or not 1 <= len(parties) <= 3:
        return None
    key, width, stars = prepared
    layout = stars if by_stars else width
    names = {normalize(configs.get(i, {}).get('name', '')): i for i, _ in key}
    if not all(names) or len(names) != len(key):
        return None
    owned = {i for i, t in key if t == 1}
    targets = [normalize(n) for party in parties for n in party]
    if (any(not 1 <= len(party) <= 5 for party in parties)
            or len(set(targets)) != len(targets) or any(names.get(n) not in owned for n in targets)):
        return None
    return dict(order='星级候选' if by_stars else '编组顺序', pool=key,
                positions={n: layout[i] for n, i in names.items()},
                groups=tuple(tuple(normalize(n) for n in party) for party in parties))


def grid_sort(img, boss_mode):
    if team_grid_order_matches(img, boss_mode=boss_mode):
        return 'width'
    if team_grid_all_filters(img, boss_mode=boss_mode):
        # A different sort can only be used as a hypothesis, verified anew
        # against separate cells and every target in the current viewport.
        return 'stars'
    return None


def locate_grid(plan, tab, rows, squares, probe, *, selected=()):
    """Read two reference cards and only the possible cells of the active party.

    probe(center) returns a normalized identity, score and margin, or None.
    Any inconsistency returns None so the caller can scan the current frame.
    """
    if not plan or not 1 <= tab <= len(plan['groups']) or not 1 <= len(rows) <= 2:
        return None
    targets = plan['groups'][tab - 1]
    # Already selected cards can be darkened or lose their white contour.
    # Only an exact, untied position may be masked. Never infer a missing
    # target's identity or use the bottom portraits as row anchors.
    masked = {}
    if selected and plan['order'] == '编组顺序' and set(selected) < set(targets):
        masked = {plan['positions'][n][0]: n for n in selected if len(plan['positions'][n]) == 1}
    centers = [(r['top'] + r['bottom']) / 2 for r in rows]
    if len(rows) == 2 and not 89 <= centers[1] - centers[0] <= 103:
        return None
    cells = {}
    for point, _, _ in squares:
        x, y = point
        col = round((x - 95) / 91.7)
        if not 0 <= col < 8 or abs(x - (95 + 91.7 * col)) > 8:
            continue
        for index, cy in enumerate(centers):
            if abs(y - cy) <= 7:
                # A checked card can retain its outer border but fail the
                # contrast test used to count complete portraits in the row.
                if masked and 'columns' in rows[index] and col + 1 not in rows[index]['columns']:
                    continue
                cell = (index, col + 1)
                if cell in cells:
                    return None
                cells[cell] = point
    if not cells:
        return None
    # Multiple members of the same tie group share candidate cells. Sample
    # each of those cells (including any anchor) once in this capture.
    sampled = {}
    def read(point):
        if point not in sampled:
            sampled[point] = probe(point)
        return sampled[point]

    # Start at opposite ends, preferably in different rows. A clipped or
    # ambiguous portrait cannot establish the global row by itself.
    keys = sorted(cells)
    seen = {}
    def confident(hit, score, margin):
        return (hit and isfinite(hit[1]) and isfinite(hit[2])
                and hit[1] >= score and hit[2] >= margin)

    first = None
    anchors = []
    samples = keys[:1] + keys[-1:] + keys[1:3] + keys[-3:-1]
    for cell in dict.fromkeys(samples + (keys if masked else [])):
        if first is not None and (first + cell[0], cell[1]) in masked:
            continue
        hit = read(cells[cell])
        if not confident(hit, .72, .045):
            continue
        name = hit[0]
        possibilities = plan['positions'].get(name, ())
        if len(possibilities) != 1:
            continue
        row, col = possibilities[0]
        if masked.get((row, col)) == name and col == cell[1]:
            continue
        origin = row - cell[0]
        if (origin < 1 or col != cell[1] or name in seen
                or (first is not None and origin != first)):
            return None
        first = origin
        seen[name] = cell
        anchors.append((name, row, col))
        if len(anchors) == 2:
            break
    if len(anchors) < 2:
        return None
    for index, row in enumerate(rows):
        expected = min(8, len(plan['pool']) - 8 * (first + index - 1))
        actual = {c for i, c in keys if i == index}
        required = set(range(1, expected + 1))
        if (not row.get('complete') or expected <= 0 or row['count'] != len(actual)
                or not actual <= required or any((first + index, col) not in masked for col in required - actual)):
            return None
    found = {}
    for name in targets:
        options = plan['positions'][name]
        if masked.get(options[0]) == name:
            continue
        for row, col in options:
            if not first <= row < first + len(centers):
                continue
            point = cells.get((row - first, col))
            hit = read(point) if point else None
            if (not confident(hit, .60, .02) or (row, col) not in plan['positions'].get(hit[0], ())
                    or seen.setdefault(hit[0], (row-first, col)) != (row-first, col)):
                return None
            if hit[0] == name:
                if name in found:
                    return None
                found[name] = point
        if name not in found and all(first <= r < first + len(centers) for r, _ in options):
            return None
    return dict(order=plan['order'], pool=plan['pool'], tab=tab, targets=targets,
                masked=tuple(sorted(masked.values())),
                groups=plan['groups'], anchors=tuple(anchors), points=found,
                rows=tuple((first + i, round(y)) for i, y in enumerate(centers)),
                positions={n: plan['positions'][n] for group in plan['groups'] for n in group})


def next_grid_move(grid, missing, *, boss_mode):
    """Visit the nearer end of the remaining range, then sweep to the other end."""
    # The maximum catalog rarity is not the user's displayed level or
    # rarity. It may help verify a visible card, never steer a gesture.
    if not missing or not grid or grid.get('order') != '编组顺序':
        return None
    rows = dict(grid['rows'])
    requested = set()
    for name in missing:
        options = grid['positions'].get(name, ())
        # Equal standing values can make a column ambiguous without making
        # the row ambiguous. A tie spanning rows still needs a normal scan.
        candidate_rows = {row for row, _ in options}
        if len(candidate_rows) != 1:
            return None
        requested.update(candidate_rows)
    if requested & rows.keys():
        return None
    cy = 240 if boss_mode else 212
    ends = (min(requested), max(requested))
    first = min(rows)
    target = min(ends, key=lambda row: abs(rows[first] + 96 * (row - first) - cy))
    delta = rows[first] + 96 * (target - first) - cy
    # Stay entirely inside the portrait panel. A drag is never evidence
    # that the requested row has arrived.
    distance = min(136 if boss_mode else 192, max(32, abs(delta)))
    return target, delta < 0, distance

"""Count geometric portrait rows actually visited by accepted list movements.

Names and drag counts never establish row coverage. A caller still owns the
final bottom probe; ``can_confirm_bottom`` only permits that probe to conclude.
"""
from __future__ import annotations

import math
from statistics import median

import numpy as np


def expected_row_count(total_count, columns=8):
    if type(columns) is not int or columns <= 0:
        raise ValueError('每行头像数量应为正整数')
    if type(total_count) is not int or not 0 <= total_count <= 4096:
        raise ValueError('接口角色总数应为0～4096的整数')
    return (total_count + columns - 1) // columns


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


class TeamScrollCoverage:
    def __init__(self, total_count=None, columns=8):
        expected_row_count(0, columns)
        self.columns = columns
        self.total_count = 0
        self.expected_rows = 0
        self.enabled = False
        self._reset()
        self.update_total(total_count)

    def _reset(self):
        self._seen = {}
        self._visible_last_count = 0
        self._offset = None
        self._origin = None
        self._pitch = None
        self._row_drag_distance = None
        self._last = None
        self._pending = None
        self._retry = None
        self.accepted_drags = 0
        self.actual_moves = 0
        self._stalls = 0
        self._unknown = 0
        self._rail_ratio = None
        self._rail_reading = None
        self._step_limit = None
        self._visible_rows = ()
        self._rail_consistent = None
        self._last_motion = 'none'
        self._position_uncertain = False
        self._visual_search = False
        self._visual_search_drags = 0

    def update_total(self, total_count, complete=True):
        """Return whether the row-count session reset; 43 -> 42 keeps six rows.

        Incomplete/invalid API inventories disable this tracker so callers can
        retain their existing visual strategy. Marked/NPC roles belong in the
        total too because their cards consume the same scrolling rows.
        """
        valid = complete is True and type(total_count) is int and 0 < total_count <= 4096
        rows = expected_row_count(total_count, self.columns) if valid else 0
        reset = rows != self.expected_rows or valid != self.enabled
        if reset:
            self._reset()
        self.enabled, self.expected_rows = valid, rows
        self.total_count = total_count if valid else 0
        return reset

    def record_drag(self, accepted, direction='down', *, scan_distance=None):
        """Only an actual accepted input spends budget; wait for its stable view."""
        if direction not in ('down', 'up'):
            raise ValueError('滚动方向应为down或up')
        if not self.enabled or accepted is not True or self._pending is not None:
            return False
        self.accepted_drags += 1
        self._pending = dict(before=self._last, direction=direction,
                             scan_distance=scan_distance, rail=self._rail_reading)
        return True

    def record_visual_search_drag(self, before, *, scan_distance=None):
        """A further downward gesture crossed an unmeasured gap. Track only local motion."""
        if not self.record_drag(True, scan_distance=scan_distance):
            return False
        self._pending['before'] = dict(frame=np.asarray(before, dtype=np.float32).copy())
        self._visual_search = True
        self._visual_search_drags += 1
        self._retry = None
        return True

    def seek_top(self):
        """Invalidate the current position while keeping visited rows and the input budget."""
        self._offset = self._origin = self._last = self._pending = self._retry = None
        self._position_uncertain = self._visual_search = False
        self._visual_search_drags = self._unknown = self._stalls = 0
        self._visible_last_count = 0
        self._visible_rows = ()
        self._rail_reading = None

    def scan_distance(self, configured, *, boss_mode, rescan):
        """Only adjust a search step. Never change a configured gesture or a verified seek."""
        if rescan:
            configured = min(configured, 44 if boss_mode else 64)
        return min(configured, self._step_limit or configured)

    def _learn_step_limit(self, pending, height, pitch, motion):
        # A complete 86px portrait can only be seen over height-86 pixels of
        # travel. On fast lists an 80px swipe may translate the content by 110px.
        distance = pending.get('scan_distance')
        if pending['direction'] != 'down' or not _number(distance) or distance <= 24:
            return
        travel = motion
        before, after = pending.get('rail'), self._rail_reading
        if before and after and abs(before[1]-after[1]) <= 2 and abs(before[2]-after[2]) <= 2:
            # The thumb may suggest a *shorter gesture* after an ambiguous
            # frame. It must never grant coverage, authorize a tap or prove motion.
            extent = self.expected_rows * pitch
            if abs(extent * after[2] / after[1] - height) <= height * .16:
                travel = max(travel, (after[0]-before[0]) * (extent-height))
        window = height - 86
        if window > 0 and travel > window:
            limit = max(24, int(distance * window * .8 / travel))
            self._step_limit = min(limit, self._step_limit or limit)

    @staticmethod
    def _motion(before, after, direction, height, pitch):
        if before is None or after is None or before.shape != after.shape:
            return 'unknown', 0.0
        base = float(np.mean(np.abs(before - after)))
        if base <= .8:
            return 'still', 0.0
        if min(float(np.std(before)), float(np.std(after))) < 4:
            return 'unknown', 0.0
        h = before.shape[0]
        limit = min(h - 8, max(1, int(math.ceil(1.5 * pitch / height * h))))
        scores = []
        # A 44px drag becomes 13.538 observation pixels in a 208px viewport,
        # or 18.526 in the 152px Boss viewport. Integer-only matching can
        # reject a real motion before a later delta refinement ever runs.
        # Evaluate fractional alignment itself before applying the unchanged
        # error/improvement/uniqueness thresholds.
        for quarter in range(4, limit * 4 + 1):
            whole, fraction = divmod(quarter, 4)
            shift = quarter / 4.0
            count = h - int(math.ceil(shift))
            weight = fraction / 4.0
            source = before if direction == 'down' else after
            aligned = source[whole:whole+count]
            if fraction:
                aligned = aligned * (1-weight) + source[whole+1:whole+count+1] * weight
            a, b = ((aligned, after[:count]) if direction == 'down'
                    else (before[:count], aligned))
            scores.append((float(np.mean(np.abs(a - b))), shift))
        if not scores:
            return 'unknown', 0.0
        score, shift = min(scores)
        distant = [value for value, at in scores if abs(at - shift) > 1]
        if score > 8 or base - score < 2 or (distant and min(distant) - score < .75):
            return 'unknown', 0.0
        return 'moved', shift / h * height * (1 if direction == 'down' else -1)

    def observe(self, *, rows, viewport, frame, row_pitch=None, row_drag_distance=None, scrollbar=None,
                at_top=False, stable=True):
        if not self.enabled or stable is not True:
            return self.status()
        if _number(row_drag_distance) and 3 <= row_drag_distance <= 120:
            self._row_drag_distance = row_drag_distance
        try:
            top, bottom = map(float, viewport)
            if not all(map(math.isfinite, (top, bottom))) or bottom <= top:
                raise ValueError
            geometry = []
            for row in rows or ():
                if (isinstance(row, dict) and _number(row.get('top')) and _number(row.get('bottom'))
                        and row['bottom'] > row['top'] and type(row.get('count')) is int
                        and 0 <= row['count'] <= self.columns):
                    geometry.append(dict(top=float(row['top']), bottom=float(row['bottom']),
                                         count=row['count'], complete=row.get('complete', True) is True))
            geometry.sort(key=lambda row: row['top'])
            pitch = float(row_pitch) if _number(row_pitch) and row_pitch > 8 else self._pitch
            if pitch is None and len(geometry) > 1:
                gaps = [b['top'] - a['top'] for a, b in zip(geometry, geometry[1:])
                        if b['top'] - a['top'] > 8]
                pitch = median(gaps) if gaps else None
            image = np.asarray(frame, dtype=np.float32)
            if image.ndim != 2 or min(image.shape) < 12 or not np.isfinite(image).all():
                image = None
            else:
                image = image.copy()
        except (TypeError, ValueError, OverflowError):
            return self.status()

        pending, self._pending = self._pending, None
        first_observation = pending is not None
        if pending is None and self._position_uncertain and not self._visual_search:
            pending = self._retry
        can_anchor = at_top is True and geometry and geometry[0]['complete'] and geometry[0]['top'] >= top - 3
        anchoring_now = bool(can_anchor and not self._visual_search and (self._offset is None or self.actual_moves == 0
                                            or (pending and pending['direction'] == 'up')))
        if anchoring_now:
            self._offset, self._origin = 0.0, geometry[0]['top'] - top
            self._position_uncertain = False
            self._stalls = self._unknown = 0
            self._retry = None
        if pending:
            before = pending['before']
            kind, delta = self._motion(before['frame'] if before else None, image,
                                       pending['direction'], bottom-top, pitch or 96)
            self._last_motion = kind
            if kind == 'moved' and pitch:
                self.actual_moves += 1
                self._stalls = self._unknown = 0
                self._position_uncertain = False
                self._retry = None
                if self._offset is not None and not self._visual_search:
                    # A newly confirmed top already establishes the position.
                    if not (anchoring_now and pending['direction'] == 'up'):
                        self._offset = max(0.0, min(float(self.expected_rows), self._offset + delta / pitch))
            elif kind == 'still':
                self._stalls += 1
                self._unknown = 0
                self._position_uncertain = False
                self._retry = None
            elif not anchoring_now:
                self._unknown += 1
                self._stalls = 0
                self._position_uncertain = True
                self._retry = pending
        self._pitch = pitch
        # A failed image comparison must not replace the last known position.
        # A later accepted recovery drag can compare to this original view and
        # establish its total real displacement, rather than count attempts.
        if not self._position_uncertain:
            self._last = dict(frame=image)
        self._rail_ratio = self._rail_consistent = None
        self._rail_reading = None
        rail = scrollbar if isinstance(scrollbar, dict) else {}
        if rail.get('detected') and _number(rail.get('ratio')) and 0 <= rail['ratio'] <= 1:
            self._rail_ratio = float(rail['ratio'])
            track_h, thumb_h = rail.get('travel'), rail.get('thumb_h')
            if _number(track_h) and _number(thumb_h) and track_h > 0 and thumb_h > 0:
                self._rail_reading = (self._rail_ratio, track_h + thumb_h, thumb_h)
            if pitch and self._offset is not None and not self._visual_search and not self._position_uncertain:
                track_top, track_bottom = rail.get('track_y1', top), rail.get('track_y2', bottom)
                track_h = track_bottom - track_top if _number(track_top) and _number(track_bottom) else 0
                thumb_h = rail.get('thumb_h')
                view_rows = ((self.expected_rows * thumb_h / track_h)
                             if _number(track_h) and _number(thumb_h) and 0 < thumb_h <= track_h
                             else (bottom-top) / pitch)
                estimate = self._rail_ratio * max(0.0, self.expected_rows-view_rows)
                self._rail_consistent = abs(estimate-self._offset) <= .55
        if first_observation and pitch:
            self._learn_step_limit(pending, bottom-top, pitch, delta if kind == 'moved' else 0)
        self._visible_last_count = 0
        visible_rows = []
        if pitch and self._offset is not None and self._origin is not None and not self._position_uncertain and not self._visual_search:
            for row in geometry:
                if not row['complete'] or row['top'] < top - 3 or row['bottom'] > bottom + 3:
                    continue
                coordinate = self._offset + (row['top'] - top - self._origin) / pitch
                index = int(round(coordinate)) + 1
                if 1 <= index <= self.expected_rows and abs(coordinate-(index-1)) <= .30:
                    self._seen[index] = max(self._seen.get(index, 0), row['count'])
                    visible_rows.append(index)
                    if index == self.expected_rows:
                        self._visible_last_count = max(self._visible_last_count, row['count'])
        self._visible_rows = tuple(visible_rows)
        return self.status()

    def status(self):
        covered = [index for index in range(1, self.expected_rows + 1)
                   if self._seen.get(index, 0) >= min(self.columns, self.total_count-(index-1)*self.columns)]
        complete = self.enabled and len(covered) == self.expected_rows
        # A short configured gesture may take many inputs to traverse one row.
        # This sizes only the search budget. Coverage still requires observed pixels.
        steps_per_row = 2
        if self._row_drag_distance:
            steps_per_row = max(steps_per_row, math.ceil((self._pitch or 96) / self._row_drag_distance))
        search_limit = self.expected_rows * steps_per_row + 2
        max_drags = max(12, self.expected_rows * (steps_per_row * 2 + 2) + 6)
        reason, recovery_kind = '', ''
        if self.enabled:
            if self.accepted_drags >= max_drags and (not complete or self._position_uncertain):
                recovery_kind = 'budget'
                detail = '未完成' if not complete else '但当前位置未确认'
                reason = f'本轮滚动预算已用尽，覆盖{len(covered)}/{self.expected_rows}行{detail}，不能认定到底'
            elif self._offset is None:
                recovery_kind = 'unanchored'
                reason = '顶部行定位未确认，需要归顶后重新确认'
            elif self._visual_search:
                recovery_kind = 'visual_search'
                reason = '行号待定位，逐屏查找剩余目标，保留已确认的覆盖行'
            elif self._position_uncertain:
                recovery_kind = 'unknown'
                reason = '实际位移未确认，需要恢复列表定位，不能增加覆盖行数'
            elif self._unknown >= 3:
                recovery_kind = 'unknown'
                reason = '连续滚动未能确认实际位移，需要恢复列表定位'
            elif self._stalls >= 3 and not complete:
                recovery_kind = 'stalled'
                reason = '覆盖行数不足且连续滚动无位移，需要恢复，不能认定到底'
        anchored = self._offset is not None
        last_visible = self._visible_last_count >= self.total_count - (self.expected_rows-1)*self.columns
        positioned = anchored and not self._position_uncertain and not self._visual_search
        return dict(enabled=self.enabled, expected_rows=self.expected_rows, covered_rows=covered,
                    visible_rows=self._visible_rows, step_limit=self._step_limit,
                    coverage_complete=bool(complete),
                    can_confirm_bottom=bool(complete and positioned and last_visible),
                    needs_recovery=bool(reason), reason=reason, accepted_drags=self.accepted_drags,
                    actual_moves=self.actual_moves, offset_rows=None if self._visual_search else self._offset, motion=self._last_motion,
                    anchored=anchored, position_confirmed=bool(positioned),
                    visual_search=self._visual_search, visual_search_drags=self._visual_search_drags,
                    visual_search_limit=search_limit,
                    max_drags=max_drags, recovery_kind=recovery_kind,
                    awaiting_observation=self._pending is not None, rail_ratio=self._rail_ratio,
                    rail_consistent=self._rail_consistent)

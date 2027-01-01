"""Match a selected card by its complete colour appearance and local alignment.

Candidates come from the current usable owned/NPC pool. No recommended-team
names are accepted by this module, so a real wrong member stays a competitor.
"""
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np


@lru_cache(maxsize=1024)
def _templates(path, modified, size, revision):
    try:
        image = cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)
    except (OSError, ValueError, cv2.error):
        return ()
    if image is None or image.size == 0:
        return ()
    prepared = []
    # Half-resolution equivalents of 74..94 pixel cards. Keep the complete
    # face, hair and costume, excluding only the outside border/star footer.
    for side in range(37, 48, 2):
        tile = cv2.resize(image, (side, side), interpolation=cv2.INTER_AREA)
        begin, end = int(side*.08), int(side*.90)
        core = tile[begin:end, begin:end].copy()
        core.setflags(write=False)
        # A level label and animated badges can cover the upper and lower
        # parts of a selected portrait. Reuse the same scaled pixels for a
        # second, narrower comparison only when the full card is uncertain.
        middle = core[int(side*.20)-begin:int(side*.80)-begin]
        prepared.append((core, middle))
    return tuple(prepared)


@lru_cache(maxsize=32)
def _outside_slot(height, width, template_height, template_width):
    yy, xx = np.indices((height-template_height+1, width-template_width+1))
    # The search never reaches another bottom slot, whose centre is 95px away.
    return ((xx+template_width/2-width/2)**2
            + (yy+template_height/2-height/2)**2) > 7.5**2


def _correlation(search, template):
    scores = cv2.matchTemplate(search, template, cv2.TM_CCOEFF_NORMED)
    scores[_outside_slot(55, 55, *template.shape[:2])] = -1.
    return scores


def _label_occlusion(search, key, score):
    """Check for the level and attribute badges at the full-card alignment."""
    for full, _ in _templates(*key[2:]):
        _, peak, _, (x, y) = cv2.minMaxLoc(_correlation(search, full))
        if abs(peak - score) > 1e-5:
            continue
        side = len(full)
        patch = search[y:y+side, x:x+side]
        error = cv2.absdiff(patch, full)
        edge, half = side // 8, side // 2
        # Require the actual colours across both halves of the face. A
        # similarly shaped portrait of a different colour can correlate well.
        face = error[edge+1:-edge-1]
        if max(face[:, :half].mean(), face[:, half:].mean()) > 12:
            return False
        # The two overlays occupy opposite corners, not entire horizontal bars.
        top, bottom = error[:edge], error[-edge:]
        return (top[:, :half].mean() >= max(40, 2 * top[:, half:].mean())
                and bottom[:, half:].mean() >= max(40, 2 * bottom[:, :half].mean()))
    return False


def _rank(search_bytes, keys, context, middle=False):
    search = np.frombuffer(search_bytes, np.uint8).reshape(55, 55, 3)
    by_identity = {}
    for key in keys:
        name, star, path, modified, size, revision = key
        best = -1.
        for full, central in _templates(path, modified, size, revision):
            template = central if middle else full
            score = float(_correlation(search, template).max())
            if np.isfinite(score):
                best = max(best, score)
        previous = by_identity.get(name)
        if previous is None or best > previous[1]:
            by_identity[name] = key, best
    ordered = sorted(by_identity.values(), key=lambda item: item[1], reverse=True)
    if not ordered:
        return None
    return ordered[0][0], ordered[0][1], ordered[1][1] if len(ordered) > 1 else -1.


class SelectedPortraitMatcher:
    """Keep observation results private to one engine/account context."""

    def __init__(self):
        self._rank = lru_cache(maxsize=32)(_rank)
        self._candidate_signature = None
        self._prepared_candidates = None

    def match(self, frame, center, candidates, *, context=(), template_context=None, min_score=.60, min_gap=.06):
        signature = (template_context, tuple((id(role), str(role.get('name', '')), str(star), str(path))
                     for role, star, path in candidates))
        if signature != self._candidate_signature:
            self._prepared_candidates = _candidate_keys(candidates, repr(template_context))
            self._candidate_signature = signature
        return match_selected_portrait(frame, center, candidates, context=context,
                                       min_score=min_score, min_gap=min_gap, _ranker=self._rank,
                                       _prepared=self._prepared_candidates)


def _candidate_keys(candidates, revision='standalone'):
    keys, roles = [], {}
    for role, star, path_text in candidates:
        if not isinstance(role, dict) or not role.get('name') or not path_text:
            continue
        try:
            path = Path(path_text).resolve()
            stat = path.stat()
        except (OSError, ValueError):
            continue
        key = (str(role['name']), str(star), str(path), stat.st_mtime_ns, stat.st_size, revision)
        roles[key] = role
        keys.append(key)
    return tuple(sorted(set(keys))), roles


def match_selected_portrait(frame, center, candidates, *, context=(), min_score=.60, min_gap=.06, _ranker=None, _prepared=None):
    """Return (role, star, best, runner-up), or None for an uncertain slot."""
    if frame is None or frame.ndim != 3 or frame.shape[2] != 3 or frame.dtype != np.uint8:
        return None
    cx, cy = (int(value) for value in center)
    if cx-55 < 0 or cy-55 < 0 or cx+55 > frame.shape[1] or cy+55 > frame.shape[0]:
        return None
    roi = frame[cy-55:cy+55, cx-55:cx+55]
    if float(cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY).std()) < 12:
        return None
    search = cv2.resize(roi, (55, 55), interpolation=cv2.INTER_AREA)
    keys, roles = _prepared if _prepared is not None else _candidate_keys(candidates)
    rank = _ranker or _rank
    pixels = search.tobytes()
    ranked = rank(pixels, keys, context)
    if ranked is None:
        return None
    key, score, runner_up = ranked
    if runner_up >= 0 and score-runner_up < min_gap:
        return None
    if score < min_score:
        # Never disambiguate a close race by removing pixels, or relax an
        # explicitly stricter full-card threshold. Compare ALL candidates
        # again and require the very same winning template, including star.
        if min_score > .60 or runner_up < 0 or score-runner_up < .08:
            return None
        occluded = score < .52
        if occluded and (score < .45 or score-runner_up < .10 or len(keys) < 2
                         or not _label_occlusion(search, key, score)):
            return None
        second = rank(pixels, keys, context, True)
        if second is None:
            return None
        winner, score, runner_up = second
        if (winner != key or score < (.87 if occluded else .85) or runner_up < 0
                or score-runner_up < max(.20 if occluded else .12, min_gap)):
            return None
    return roles[key], key[1], score, runner_up

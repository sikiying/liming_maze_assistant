"""Read the local selected/required UI counter without starting an OCR model.

The API supplies the required quota and identities. This small image check
confirms which taps the game has accepted; it never overrides the API quota.
"""
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np


@lru_cache(maxsize=4)
def _templates(directory):
    rows = []
    for total in (1, 2, 3):
        for selected in range(total + 1):
            path = Path(directory) / f'{selected}_{total}.png'
            if not path.is_file():
                continue
            template = cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), cv2.IMREAD_GRAYSCALE)
            if template is not None:
                rows.append(((selected, total), template))
    return rows


def read_selection_counter(frame, template_directory):
    """Return a confident counter from an 833x469 current frame, else None."""
    if frame is None or frame.shape[:2] != (469, 833):
        return None
    # Exclude the blue caption, dotted lower border and gold dialog edge.
    crop = frame[59:78, 777:810]
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    if float(np.mean(gray >= 225)) < 0.65 or int(np.min(gray)) > 160:
        return None
    scores = []
    for counter, template in _templates(str(template_directory)):
        best = 0.0
        for scale in (0.90, 0.95, 1.0, 1.05, 1.10):
            scaled = cv2.resize(template, None, fx=scale, fy=scale,
                                interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC)
            if scaled.shape[0] > gray.shape[0] or scaled.shape[1] > gray.shape[1]:
                continue
            match = cv2.matchTemplate(gray, scaled, cv2.TM_CCOEFF_NORMED)
            best = max(best, float(cv2.minMaxLoc(match)[1]))
        scores.append((best, counter))
    scores.sort(reverse=True)
    if not scores or scores[0][0] < 0.90:
        return None
    if len(scores) > 1 and scores[0][0] - scores[1][0] < 0.045:
        return None
    return scores[0][1]

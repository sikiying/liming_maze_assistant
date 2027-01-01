"""Short-lived evidence for one editor tab. No screen coordinates survive a scroll."""
from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np


SLOTS = (82, 177, 271, 366, 461)


@dataclass(frozen=True, eq=False)
class PickReceipt:
    scope: tuple
    targets: tuple
    samples: dict
    at: float

    def current(self, scope, targets, now):
        return (scope is not None and self.scope == scope and self.targets == tuple(targets)
                and 0 <= now - self.at <= 35)

    @classmethod
    def capture(cls, previous, scope, targets, committed, batch, points, image, now):
        """Only called with the actual successful taps on independently verified cells."""
        if (not scope or not batch or len(set(batch)) != len(batch) or not set(batch) <= set(targets)
                or set(batch) & committed or len(set(targets)) != len(targets)
                or not 1 <= len(targets) <= 5 or image.shape != (469, 833, 3)):
            return None
        samples = {}
        if committed:
            if (not previous or not previous.current(scope, targets, now)
                    or set(previous.samples) != committed):
                return None
            samples.update(previous.samples)
        if any(name not in points for name in batch) or len({points[n] for n in batch}) != len(batch):
            return None
        for name in batch:
            x, y = points[name]
            if not 72 <= x <= 760 or not 134 <= y <= 298:
                return None
            # Exclude the level label, stars, position badge and card border.
            core = image[y-20:y+20, x-28:x+28].copy()
            if cv2.cvtColor(core, cv2.COLOR_BGR2GRAY).std() < 15:
                return None
            samples[name] = core
        return cls(scope, tuple(targets), samples, now)

    def locate(self, image, occupied, *, min_score=.90, min_gap=.10):
        """Prove that each tapped tile appeared once. The game reorders members.

        Compare only the clicked crops, never use the intended order as the
        identity of a slot. A mismatch returns control to full-pool recognition.
        """
        if (image.shape != (469, 833, 3) or not self.samples
                or tuple(occupied) != tuple(range(1, len(self.samples)+1))):
            return None
        seen = set()
        result = []
        for slot in occupied:
            x = SLOTS[slot-1]
            patch = image[366:426, x-38:x+38]
            scores = sorted(((float(cv2.matchTemplate(patch, sample, cv2.TM_CCOEFF_NORMED).max()), name)
                             for name, sample in self.samples.items()), reverse=True)
            best, name = scores[0]
            gap = best - scores[1][0] if len(scores) > 1 else 1.
            if name in seen or not (best >= min_score and gap >= min_gap):
                return None
            seen.add(name)
            result.append((name, (x, 396), best, gap))
        return result

"""Plan a content drag in base coordinates, preserving its requested length."""


def plan_team_scroll(point, distance, *, boss_mode=False, toward_top=False, recovery=False):
    """Translate the whole segment into the list; do not shorten valid settings.

    UI distances 3..120 fit both viewports. Only requests longer than the
    viewport itself are limited. A scrollbar point is never a content point.
    """
    top, bottom = (172 if boss_mode else 116), 308
    requested = int(distance)
    effective = max(3, min(bottom-top, requested))
    point = point if isinstance(point, dict) else {}
    point_adjusted = False
    try:
        configured_x = int(point.get('x', 748))
    except (TypeError, ValueError, OverflowError):
        configured_x = 748
        point_adjusted = True
    try:
        configured_y = int(point.get('y', top+12 if toward_top else bottom-12))
    except (TypeError, ValueError, OverflowError):
        configured_y = top+12 if toward_top else bottom-12
        point_adjusted = True
    sx = configured_x if 55 <= configured_x <= 774 else 748
    sy = configured_y
    if recovery:
        sx, sy = 400, top+12 if toward_top else bottom-12
    if toward_top:
        sy = max(top, min(bottom-effective, sy))
        end_y = sy + effective
    else:
        sy = max(top+effective, min(bottom, sy))
        end_y = sy - effective
    return dict(start=(sx, sy), end=(sx, end_y), viewport=(top, bottom),
                requested_distance=requested, distance=abs(end_y-sy),
                adjusted=(point_adjusted or sx != configured_x or sy != configured_y or effective != requested),
                limited_by_viewport=requested > bottom-top)

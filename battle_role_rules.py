"""Per-profile exclusions for battle formation only. Keep the full game roster intact."""
from __future__ import annotations

import re


def role_unit_id(role: dict) -> int | None:
    """Use the exact variant's database ID, including for older portrait-only rows."""
    for value in (role.get('db_unit_id'), role.get('unit_id'), role.get('角色编号'), role.get('name')):
        raw = str(value or '').strip()
        if raw.isascii() and raw.isdigit() and 4 <= len(raw) <= 7:
            return int(raw) if len(raw) >= 6 else int(raw) * 100 + 1
    templates = role.get('templates')
    paths = list(templates.values()) if isinstance(templates, dict) else []
    for path in [*paths, role.get('template')]:
        match = re.search(r'icon_unit_([0-9]{4,5})(?:11|31|61)\.png$', str(path), re.I)
        if match:
            return int(match[1]) * 100 + 1
    return None


def normalized_disabled_ids(values) -> list[int]:
    if not isinstance(values, list) or any(type(uid) is not int or uid <= 0 for uid in values):
        raise ValueError('禁用角色列表格式无效，请检查账号配置')
    return sorted(set(values))


def disabled_role_ids(cfg) -> frozenset[int]:
    profile = getattr(cfg, '_managed_play_profile', None)
    return frozenset(profile.get('disabled_role_ids', ())) if isinstance(profile, dict) else frozenset()


def disabled_role_names(cfg, normalize) -> set[str]:
    disabled = disabled_role_ids(cfg)
    if not disabled:
        return set()
    return {normalize(role['name']) for role in cfg.data.get('roles', ())
            if isinstance(role, dict) and role.get('name') and role_unit_id(role) in disabled}


def api_marker_names(engine):
    """Explicit candidateUnits whiteMarker flags only. Never cache a visual veto in a plan."""
    marked = getattr(engine, 'api_marked_role_names', None)
    return set(marked) if isinstance(marked, (set, frozenset, list, tuple)) else set()

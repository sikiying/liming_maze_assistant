"""Built-in Labyrinth starting rosters and migration of old custom guild presets.

The bundled rosters come from labyrinth_enter_guild.guild_master_id ->
unit_profile.guild_id, joined with labyrinth_npc_unit_data. unit_data.guild_id
uses a different, older grouping and must not be used for these pools.
Keep these IDs bundled so packaged clients do not require an external database.
"""
from __future__ import annotations

import copy
import re
from collections.abc import Iterable, Mapping

from labyrinth_guilds import (DEFAULT_GUILD_OPTIONS, GUILD_NAMES, GUILD_INITIAL_UNIT_IDS,
                              GUILD_INITIAL_ITEM_IDS, GUILD_UNIT_NAMES)


GUILD_INITIAL_CONFIG_FILE = "guild_initial_roles.json"
GUILD_INITIAL_CONFIG_KEYS = ("guild_initial_profiles", "guild_initial_runtime")



INITIAL_TICKET_GUILD_IDS = GUILD_INITIAL_ITEM_IDS
_FALLBACK_NAMES = GUILD_UNIT_NAMES



def _name_key(value) -> str:
    return re.sub(r"\s+", "", str(value or "").replace("（", "(").replace("）", ")")).casefold()


def _icon_id(value) -> str:
    """Accept icon IDs, full DB unit IDs and role dictionaries."""
    if isinstance(value, Mapping):
        return (_icon_id(value.get("unit_id")) or _icon_id(value.get("unitId"))
                or _icon_id(value.get("db_unit_id")))
    text = str(value or "").strip()
    if not text.isdigit():
        return ""
    if len(text) == 6:
        return str(int(text) // 100)
    return text if len(text) == 4 else ""


def guild_initial_roles(guild_id, roles=()) -> list[dict]:
    """Return every available portrait for one guild, retaining custom names."""
    try:
        guild_id = int(guild_id)
    except (TypeError, ValueError):
        return []
    by_id = {_icon_id(role): role for role in roles if isinstance(role, Mapping)}
    result = []
    for unit_id in GUILD_INITIAL_UNIT_IDS.get(guild_id, ()):
        role = copy.deepcopy(dict(by_id.get(unit_id, {})))
        role.update(unit_id=unit_id, db_unit_id=int(unit_id) * 100 + 1)
        role["name"] = str(role.get("name") or _FALLBACK_NAMES[unit_id])
        templates = role.get("templates")
        templates = dict(templates) if isinstance(templates, Mapping) else {}
        for star, suffix in (("1", "11"), ("3", "31"), ("6", "61")):
            # get_role_template_map resolves these portable paths in the same
            # way as the role editor; nonexistent stars are ignored there.
            if not templates.get(star):
                templates[star] = f"unit/icon_unit_{unit_id}{suffix}.png"
        role["templates"] = templates
        role.setdefault("template", templates["3"])
        result.append(role)
    return result


def _role_id_map(roles) -> dict[str, set[str]]:
    names: dict[str, set[str]] = {}
    for unit_id, name in _FALLBACK_NAMES.items():
        names.setdefault(_name_key(name), set()).add(unit_id)
    for role in roles:
        if not isinstance(role, Mapping):
            continue
        unit_id = _icon_id(role)
        if not unit_id:
            continue
        values = [role.get("name"), role.get("hoshino_name")]
        for key in ("aliases", "hoshino_names"):
            raw = role.get(key)
            if isinstance(raw, str):
                values.extend(re.split(r"[,，;；\n]", raw))
            elif isinstance(raw, (list, tuple)):
                values.extend(raw)
        for value in values:
            if _name_key(value):
                names.setdefault(_name_key(value), set()).add(unit_id)
    return names


def infer_initial_guild(unit_ids_or_names, roles=()) -> int | None:
    """Identify a pool only when all supplied characters belong to one guild.

    A partial list is sufficient because the starting pools are disjoint.
    Unknown or mixed characters deliberately fail closed so an unrelated
    invitation/battle roster cannot activate an arbitrary guild preset.
    """
    if isinstance(unit_ids_or_names, (str, int, Mapping)):
        unit_ids_or_names = [unit_ids_or_names]
    if not isinstance(unit_ids_or_names, Iterable):
        return None
    names = _role_id_map(roles)
    pools = {guild: set(ids) for guild, ids in GUILD_INITIAL_UNIT_IDS.items()}
    candidates = set(pools)
    found = False
    for value in unit_ids_or_names:
        if value is None or (isinstance(value, str) and not value.strip()):
            continue
        unit_id = _icon_id(value)
        if unit_id:
            ids = {unit_id}
        else:
            name = value.get("name") if isinstance(value, Mapping) else value
            ids = names.get(_name_key(name), set())
        if not ids:
            return None
        found = True
        candidates &= {guild for guild, pool in pools.items() if ids & pool}
        if not candidates:
            return None
    return next(iter(candidates)) if found and len(candidates) == 1 else None


def _profile_guild(profile, roles) -> tuple[int | None, int]:
    try:
        guild_id = int(profile.get("guild_id"))
        if guild_id in GUILD_INITIAL_UNIT_IDS:
            return guild_id, 3
    except (ValueError, TypeError):
        pass
    name = str(profile.get("name") or "").strip()
    if name in GUILD_NAMES:
        return GUILD_NAMES.index(name) + 1, 2
    guild_id = infer_initial_guild(profile.get("roles", ()), roles)
    return guild_id, 1 if guild_id else 0


def ensure_guild_initial_profiles(data: dict) -> list[dict]:
    """Migrate custom rows into the built-in guilds without losing old settings.

    Full legacy rows are retained in guild_initial_runtime.legacy_profiles;
    that section is persisted in the dedicated guild settings file. Explicit
    guild IDs and official names take precedence over inferred custom rows.
    """
    rows = data.get("guild_initial_profiles")
    rows = rows if isinstance(rows, list) else []
    roles = data.get("roles", ())
    roles = roles if isinstance(roles, list) else []
    runtime = data.get("guild_initial_runtime")
    if not isinstance(runtime, dict):
        runtime = {}
        data["guild_initial_runtime"] = runtime
    backups = runtime.get("legacy_profiles")
    backups = backups if isinstance(backups, list) else []
    matched = {}
    for row in rows:
        if not isinstance(row, dict):
            if row not in backups:
                backups.append(copy.deepcopy(row))
            continue
        guild_id, priority = _profile_guild(row, roles)
        fixed = (guild_id is not None and row.get("id") == f"guild_{guild_id}"
                 and row.get("guild_id") == guild_id and row.get("name") == GUILD_NAMES[guild_id - 1])
        if not fixed and row not in backups:
            backups.append(copy.deepcopy(row))
        if guild_id is not None:
            previous = matched.get(guild_id)
            priority += int(fixed)
            if previous is None or priority > previous[0]:
                if previous is not None and previous[1] not in backups:
                    backups.append(copy.deepcopy(previous[1]))
                matched[guild_id] = priority, row
            elif row != previous[1] and row not in backups:
                backups.append(copy.deepcopy(row))
    result = []
    for guild_id, name in DEFAULT_GUILD_OPTIONS:
        source = matched.get(guild_id, (0, {}))[1]
        allowed = guild_initial_roles(guild_id, roles)
        allowed_names = {_name_key(role["name"]): role["name"] for role in allowed}
        allowed_ids = {role["unit_id"]: role["name"] for role in allowed}
        old_roles = source.get("roles", [])
        old_roles = old_roles if isinstance(old_roles, list) else []
        name_ids = _role_id_map(roles)
        selected = []
        for old_name in old_roles:
            key = _name_key(old_name)
            current = allowed_names.get(key)
            if not current:
                ids = name_ids.get(key, set()) & set(allowed_ids)
                if len(ids) == 1:
                    current = allowed_ids[next(iter(ids))]
            if current and current not in selected:
                selected.append(current)
            if len(selected) == 3:
                break
        normalized = {"id": f"guild_{guild_id}", "guild_id": guild_id, "name": name,
                      "enabled": bool(source.get("enabled", True)),
                      "roles": selected + [""] * (3 - len(selected))}
        # Retain live references held by the picker and engine on repeated
        # normalization, and preserve unknown per-profile fields.
        if source:
            if source != {**source, **normalized} and source not in backups:
                backups.append(copy.deepcopy(source))
            source.update(normalized)
            normalized = source
        result.append(normalized)
    if backups:
        runtime["legacy_profiles"] = backups
    runtime.pop("active_profile_id", None)
    data["guild_initial_profiles"] = result
    return result

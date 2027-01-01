"""Write analysis formation bundles and merge them into a local client.

Only the client's role table and shared formation file are read.  Unit IDs are
matched exactly through ``db_unit_id``; short icon IDs and names are not used as
fallbacks when installing a formation.
"""
from __future__ import annotations

import copy
from datetime import datetime
import json
import os
from pathlib import Path
import re
import unicodedata
import uuid

from preset_sync import validate_presets


def _json_bytes(value) -> bytes:
    try:
        return (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ValueError(f"编队导出内容不是有效的 JSON：{exc}") from exc


def _name(value) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(value or ""))).casefold()


def _unit_id(value) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, str) and re.fullmatch(r"[0-9]+", value.strip()):
        number = int(value.strip())
        return number if number > 0 else None
    return None


def _result_parts(result: dict) -> tuple[dict, dict, list[dict]]:
    if not isinstance(result, dict) or not isinstance(result.get("payload"), dict):
        raise ValueError("缺少编队导出的 payload")
    if not isinstance(result.get("manifest"), dict):
        raise ValueError("缺少编队导出的 manifest")
    payload = copy.deepcopy(result["payload"])
    teams = validate_presets(payload)
    if not teams:
        raise ValueError("没有可导出的编队")
    payload["preset_teams"] = teams
    payload.setdefault("schemaVersion", 1)
    manifest = copy.deepcopy(result["manifest"])
    # Serialize both before creating a destination or changing any files.
    _json_bytes(payload)
    _json_bytes(manifest)
    return payload, manifest, teams


def _read_snapshot(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _atomic_replace_bytes(path: Path, content: bytes, expected: bytes | None,
                          backup_dir: Path, backup_prefix: str) -> Path | None:
    """Replace one complete file after checking that its source is unchanged."""
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    backup = None
    try:
        with temporary.open("xb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        if _read_snapshot(path) != expected:
            raise ValueError(f"文件在导入期间已被修改，请重新导入：{path.name}")
        if expected is not None:
            backup_dir.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
            backup = backup_dir / f"{backup_prefix}_{stamp}_{uuid.uuid4().hex}.json"
            with backup.open("xb") as stream:
                stream.write(expected)
                stream.flush()
                os.fsync(stream.fileno())
        # Check again after saving the backup, since that can take time.
        if _read_snapshot(path) != expected:
            raise ValueError(f"文件在导入期间已被修改，请重新导入：{path.name}")
        os.replace(temporary, path)
        return backup
    finally:
        temporary.unlink(missing_ok=True)


def write_export_bundle(result: dict, destination: Path) -> dict:
    """Write portable presets plus their unit-ID manifest into a directory.

    Each file is replaced atomically. Existing files receive byte-for-byte,
    uniquely named backups under ``destination/backups``.
    """
    payload, manifest, teams = _result_parts(result)
    destination = Path(destination).expanduser().resolve()
    if destination.exists() and not destination.is_dir():
        raise ValueError("导出位置必须是文件夹")
    files = [(destination / "team_presets.json", _json_bytes(payload)),
             (destination / "formation_manifest.json", _json_bytes(manifest))]
    snapshots = [(path, content, _read_snapshot(path)) for path, content in files]
    destination.mkdir(parents=True, exist_ok=True)
    backups = []
    for path, content, expected in snapshots:
        backup = _atomic_replace_bytes(path, content, expected, destination / "backups",
                                       f"{path.stem}_before_export")
        if backup is not None:
            backups.append(backup)
    return {"directory": destination, "path": files[0][0], "manifest_path": files[1][0],
            "backups": backups, "count": len(teams)}


def _client_config_dir(client_dir: Path) -> Path:
    candidate = Path(client_dir).expanduser().resolve()
    if (candidate / "config" / "role_weights.json").is_file():
        return candidate / "config"
    if candidate.name.casefold() == "config" and (candidate / "role_weights.json").is_file():
        return candidate
    raise ValueError("未找到客户端 config/role_weights.json；请选择客户端程序文件夹或它的 config 文件夹")


def _load_client_roles(path: Path) -> dict[int, str]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"无法读取客户端角色表：{exc}") from exc
    roles = payload.get("roles") if isinstance(payload, dict) else None
    if not isinstance(roles, list):
        raise ValueError("客户端角色表缺少 roles 列表")
    result = {}
    for role in roles:
        if not isinstance(role, dict):
            continue
        unit = _unit_id(role.get("db_unit_id"))
        name = role.get("name")
        if unit is None or not isinstance(name, str) or not name.strip():
            continue
        name = name.strip()
        if unit in result and _name(result[unit]) != _name(name):
            raise ValueError(f"客户端角色表的完整单位 ID {unit} 对应多个名称，请先修正角色表")
        result[unit] = name
    if not result:
        raise ValueError("客户端角色表没有可用的 db_unit_id 完整单位 ID，无法安全匹配编队")
    return result


def _manifest_unit_ids(values, field: str) -> list[int]:
    if not isinstance(values, list):
        raise ValueError(f"编队 manifest 的 {field} 必须为单位 ID 列表")
    units = [_unit_id(value) for value in values]
    if any(value is None for value in units) or len(set(units)) != len(units):
        raise ValueError(f"编队 manifest 的 {field} 含无效或重复单位 ID")
    return units


def _remap_teams(teams: list[dict], manifest: dict, roles: dict[int, str]) -> tuple[list[dict], list[dict], list[dict]]:
    entries = manifest.get("presets")
    if not isinstance(entries, dict):
        raise ValueError("编队 manifest 缺少按编队 ID 索引的 presets")
    remapped, skipped, removed = [], [], []
    for team in teams:
        entry = entries.get(team["id"])
        if not isinstance(entry, dict):
            raise ValueError(f"编队「{team['name']}」缺少单位 ID 清单")
        required = _manifest_unit_ids(entry.get("requiredUnitIds"), "requiredUnitIds")
        groups = entry.get("selectionGroups")
        if not isinstance(groups, list) or len(groups) != len(team["selection_groups"]):
            raise ValueError(f"编队「{team['name']}」的候选分组与单位 ID 清单不一致")
        parsed_groups = []
        for index, (group, source) in enumerate(zip(groups, team["selection_groups"]), 1):
            if not isinstance(group, dict):
                raise ValueError(f"编队「{team['name']}」的选择框 {index} 清单无效")
            take = group.get("take_count")
            if isinstance(take, bool) or not isinstance(take, int) or take != source["take_count"]:
                raise ValueError(f"编队「{team['name']}」的选择框 {index} 人数与清单不一致")
            parsed_groups.append((_manifest_unit_ids(group.get("unitIds"), f"selectionGroups[{index}].unitIds"), take))
        if len(required) != len(team["required_roles"]) or len(required) + sum(take for _, take in parsed_groups) != 5:
            raise ValueError(f"编队「{team['name']}」的必要角色和选择框人数合计必须为 5")
        missing = [unit for unit in required if unit not in roles]
        detail = {"id": team["id"], "name": team["name"]}
        if missing:
            skipped.append({**detail, "reason": "客户端缺少必要角色的完整单位 ID", "missing_unit_ids": missing})
            continue
        mapped = copy.deepcopy(team)
        mapped["required_roles"] = [roles[unit] for unit in required]
        used = {_name(name) for name in mapped["required_roles"]}
        if len(used) != len(required):
            skipped.append({**detail, "reason": "必要角色在客户端映射到重复名称"})
            continue
        mapped["selection_groups"] = []
        reason = ""
        replaceable = False
        team_removed = []
        for index, (units, take) in enumerate(parsed_groups, 1):
            candidates = []
            keys = set()
            missing_units = []
            overlapping_units = []
            for unit in units:
                if unit not in roles:
                    missing_units.append(unit)
                    continue
                key = _name(roles[unit])
                if key in used or key in keys:
                    overlapping_units.append(unit)
                    continue
                keys.add(key)
                candidates.append(roles[unit])
            if missing_units or overlapping_units:
                team_removed.append({**detail, "group": index, "missing_unit_ids": missing_units,
                                     "overlapping_unit_ids": overlapping_units,
                                     "unit_ids": missing_units + overlapping_units})
            if len(candidates) < take:
                reason = f"选择框 {index} 在客户端仅剩 {len(candidates)} 名候选，少于需要的 {take} 名"
                break
            replaceable = replaceable or (take > 0 and len(candidates) > take)
            mapped["selection_groups"].append({"roles": candidates, "take_count": take})
            # Disjoint candidate pools ensure earlier score-based groups cannot
            # consume a later group's only selectable members.
            used.update(keys)
        if not reason and not replaceable:
            reason = "候选移除后已没有可替换角色，会退化为固定五人阵容"
        if reason:
            skipped.append({**detail, "reason": reason})
            continue
        remapped.append(mapped)
        removed.extend(team_removed)
    return remapped, skipped, removed


def install_client_presets(result: dict, client_dir: Path) -> dict:
    """Install reusable formations while preserving every other client setting.

    The client should be stopped before installation and restarted afterwards;
    its running in-memory formation and manual selection are not changed here.
    """
    _payload, manifest, teams = _result_parts(result)
    config_dir = _client_config_dir(client_dir)
    roles = _load_client_roles(config_dir / "role_weights.json")
    incoming, skipped, removed = _remap_teams(teams, manifest, roles)
    if not incoming:
        reasons = "；".join(f"{item['name']}：{item['reason']}" for item in skipped[:5])
        raise ValueError(f"没有可直接使用的可替换编队，客户端文件未修改。{reasons}")
    # Validate canonical names and all strategy fields after pruning candidates.
    incoming = validate_presets({"preset_teams": incoming})
    path = config_dir / "team_presets.json"
    original = _read_snapshot(path)
    if original is None:
        local = {}
    else:
        try:
            local = json.loads(original.decode("utf-8-sig"))
        except (ValueError, UnicodeError) as exc:
            raise ValueError("客户端 team_presets.json 不是有效 JSON，原文件未修改") from exc
        if not isinstance(local, dict):
            raise ValueError("客户端 team_presets.json 顶层必须为对象，原文件未修改")
    old_teams = local.get("preset_teams", [])
    if not isinstance(old_teams, list) or any(not isinstance(team, dict) for team in old_teams):
        raise ValueError("客户端 preset_teams 必须为编队对象列表，原文件未修改")
    ids = {team["id"] for team in incoming}
    old_ids = {str(team.get("id", "")) for team in old_teams}
    retained = [copy.deepcopy(team) for team in old_teams if str(team.get("id", "")) not in ids]
    merged = incoming + retained
    names = {}
    for team in merged:
        name = _name(team.get("name"))
        if name in names and names[name] != team.get("id"):
            raise ValueError(f"编队「{team.get('name', '')}」与客户端阵容重名但 ID 不同；请修改名称后重试，原配置未修改")
        names[name] = team.get("id")
    # Validation checks the full merged list, while retaining the exact local
    # objects so unrelated, locally supported strategy data is not discarded.
    validate_presets({"preset_teams": merged})
    local["preset_teams"] = merged
    content = _json_bytes(local)
    backup = _atomic_replace_bytes(path, content, original, config_dir / "backups", "team_presets_before_analysis")
    updated = sum(team["id"] in old_ids for team in incoming)
    return {"path": path, "backup": backup, "added": len(incoming) - updated,
            "updated": updated, "count": len(incoming), "total_count": len(merged),
            "skipped": skipped, "skipped_count": len(skipped),
            "removed_candidates": removed,
            "removed_candidate_count": sum(len(item["unit_ids"]) for item in removed),
            "requires_restart": True}

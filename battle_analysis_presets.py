"""Build flexible client presets from the fastest observed successful teams.

Timing ranks complete observed teams.  The exported alternatives are a synthesis
of those teams, so their unobserved combinations carry no predicted clear time.
Only IDs and catalog metadata define roles; names in battle uploads are ignored.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Mapping
import hashlib
import json
import math
from statistics import median
import unicodedata

from preset_sync import validate_presets


ELEMENTS = ("火", "水", "风", "光", "暗")
# Preserve the public five-element constant used by older integrations.
ATTRIBUTES = ELEMENTS
EXPORT_ATTRIBUTES = (*ELEMENTS, "混合属性")
DAMAGE_TYPES = ("物理", "法术", "混合")
PROFESSIONS = {"输出", "破防", "增益", "弱体", "充能", "治疗", "坦克", "干扰"}
FILTERS = {"kind", "stage", "machine", "attribute", "damage_type"}


def _positive_seconds(value):
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) and number > 0 else None


def _unit_id(value):
    if isinstance(value, bool):
        return None
    try:
        number = int(value)
        return number if number > 0 and float(value) == number else None
    except (TypeError, ValueError, OverflowError):
        return None


def _name_key(name):
    return "".join(unicodedata.normalize("NFKC", name).split()).casefold()


def _identifier(stage_name, attribute, damage_type):
    text = json.dumps([stage_name, attribute, damage_type], ensure_ascii=False, separators=(",", ":"))
    return "analysis_" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:24]


def _classification(ids, catalog):
    entries = [catalog.get(unit, {}) for unit in ids]
    attrs = [entry.get("attribute") for entry in entries]
    if any(attr not in ELEMENTS for attr in attrs):
        return None, None
    attribute, count = Counter(attrs).most_common(1)[0]
    if count < 3:
        attribute = "混合属性"
    if any(entry.get("profession") not in PROFESSIONS for entry in entries):
        return attribute, None
    attacks = {entry.get("attackType") for entry in entries
               if entry["profession"] not in {"坦克", "治疗"}}
    if not attacks or not attacks <= {"physical", "magic"}:
        return attribute, None
    return attribute, "混合" if len(attacks) == 2 else "物理" if "physical" in attacks else "法术"


def _signature(unit, attribute, catalog):
    entry = catalog[unit]
    profession = entry["profession"]
    attribute_slot = entry["attribute"] if attribute == "混合属性" else entry["attribute"] == attribute
    return (attribute_slot, profession,
            "" if profession in {"坦克", "治疗"} else entry["attackType"])


def _synthesize(selected, attribute, catalog, names):
    """Keep every legal choice in the reference team's classification."""
    reference = selected[0]
    required = set(reference["unitIds"])
    for source_team in selected[1:]:
        required.intersection_update(source_team["unitIds"])
    required_ids = sorted(required)
    template_counts = Counter(_signature(unit, attribute, catalog) for unit in reference["unitIds"]
                              if unit not in required)
    frequency = Counter(unit for source_team in selected for unit in source_team["unitIds"])
    best_time = {}
    for source_team in selected:
        for unit in source_team["unitIds"]:
            best_time[unit] = min(best_time.get(unit, float("inf")), source_team["medianSeconds"])
    pools = defaultdict(set)
    discarded_ids = set()
    for unit in frequency:
        if unit in required:
            continue
        signature = _signature(unit, attribute, catalog)
        if signature in template_counts:
            pools[signature].add(unit)
        else:
            discarded_ids.add(unit)
    groups = []
    group_details = []
    for signature, take in sorted(template_counts.items()):
        candidates = sorted(pools[signature], key=lambda unit: (-frequency[unit], best_time[unit], unit))
        groups.append({"roles": [names[unit] for unit in candidates], "take_count": take})
        signature_detail = {"profession": signature[1], "attackType": signature[2] or None}
        if attribute == "混合属性":
            signature_detail.update(attributeMode="exact", attribute=signature[0], mainAttribute=None)
        else:
            signature_detail.update(attributeMode="majority", mainAttribute=signature[0])
        group_details.append({
            "unitIds": candidates, "roles": [names[unit] for unit in candidates], "take_count": take,
            "signature": signature_detail,
            "candidates": [{"unitId": unit, "name": names[unit], "teamFrequency": frequency[unit],
                            "bestTeamMedianSeconds": best_time[unit]} for unit in candidates],
        })
    return required_ids, groups, group_details, sorted(discarded_ids)


def build_flexible_presets(store, filters=None, top_n=5, min_samples=1, metric="game"):
    """Return client ``payload``, preview ``rows`` and an auditable ``manifest``.

    One preset is made per stage name, attribute class and damage type (at
    most 18 per stage). Same-name quest IDs compete by their fastest team's
    median; the first safely flexible group wins. They never share samples or
    alternative pools. ``game`` exclusively
    uses gameSeconds; ``api`` exclusively uses seconds.  The manifest keeps
    unit IDs for remapping to the receiving client's role names.
    """
    if metric not in {"game", "api"}:
        raise ValueError("速度口径必须为 game 或 api")
    if isinstance(top_n, bool) or not isinstance(top_n, int) or not 1 <= top_n <= 100:
        raise ValueError("候选阵容数必须为 1～100 的整数")
    if isinstance(min_samples, bool) or not isinstance(min_samples, int) or min_samples < 1:
        raise ValueError("最低样本数必须为正整数")
    if filters is None:
        filters = {}
    if not isinstance(filters, Mapping) or set(filters) - FILTERS:
        raise ValueError("筛选条件仅支持类型、关卡、设备、属性及物法")
    if any(not isinstance(value, str) for value in filters.values()):
        raise ValueError("筛选条件必须为文本")
    filters = dict(filters)
    catalog = {unit: dict(entry) for raw, entry in getattr(store, "unit_catalog", {}).items()
               if (unit := _unit_id(raw)) is not None and isinstance(entry, Mapping)}
    names = {unit: str(name).strip() for raw, name in getattr(store, "names", {}).items()
             if (unit := _unit_id(raw)) is not None and isinstance(name, str) and name.strip()}
    for unit, entry in catalog.items():
        if isinstance(entry.get("name"), str) and entry["name"].strip():
            names[unit] = entry["name"].strip()

    manifest = {
        "schemaVersion": 1, "top_n": top_n, "min_samples": min_samples,
        "metric": metric, "timeField": "gameSeconds" if metric == "game" else "seconds",
        "filters": filters, "catalogSource": {
            "metadata": "AnalysisStore.unit_catalog", "names": "AnalysisStore.names + unit_catalog.name",
            "unitCount": len(catalog)},
        "semantics": {
            "ranking": "同关卡ID、同分类、相同五人队的有效通关耗时中位数，越小越好",
            "alternatives": "最快若干不同队伍合成共同必要角色与可替换角色池；新组合未经实战验证",
            "referenceTime": "仅为最快来源队伍的中位数，不是合成组合的预测耗时",
            "damage": "仅排除坦克与治疗，其余职业均参与物理/法术判定",
            "frequency": "候选角色在所选不同阵容中的出现次数",
            "structure": "固定最快模板的职业及参判攻击类型名额；五属性保留主属性人数，混合属性逐元素保留人数（各不超过2人）",
            "stage": "同名不同关卡ID按速度依次尝试，选首个有安全替换的组，不合并难度或计时样本",
            "attributes": "火、水、风、光、暗以至少3人同属性归类；五人属性均已知且各属性均不超过2人归为混合属性",
        },
        "presets": {}, "skipped": [], "skippedDetails": [],
    }
    skip_counts = Counter()

    def skip(reason, **detail):
        skip_counts[reason] += 1
        manifest["skippedDetails"].append(dict(reason=reason, **detail))

    grouped = defaultdict(list)
    records = store.speed_records(**filters)
    manifest["sourceRecordCount"] = len(records)
    field = manifest["timeField"]
    for record in records:
        stage_name, stage_key = record.get("stageName"), record.get("stage")
        detail = {"stageName": stage_name or "", "stage": stage_key or ""}
        if not isinstance(stage_name, str) or not stage_name.strip() or not stage_key:
            skip("缺少关卡名称或关卡ID", **detail)
            continue
        stage_name = stage_name.strip()
        detail["stageName"] = stage_name
        if len(stage_name) > 200:
            skip("关卡名称过长", **detail)
            continue
        # EX is known single-wave in AnalysisStore, including upgraded caches.
        # Boss records require explicit proof; no guess from an available clock.
        if record.get("waveCount") != 1:
            skip("多波Boss或未确认单队战斗", **detail)
            continue
        team = record.get("team")
        ids = [(_unit_id(member.get("unitId")) if isinstance(member, Mapping) else None)
               for member in team] if isinstance(team, list) else []
        if len(ids) != 5 or None in ids or len(set(ids)) != 5:
            skip("非完整五人阵容", **detail)
            continue
        ids = tuple(sorted(ids))
        attribute, damage_type = _classification(ids, catalog)
        # Recheck catalog metadata rather than trusting uploaded labels.
        if (attribute not in EXPORT_ATTRIBUTES or damage_type not in DAMAGE_TYPES
                or record.get("attribute") != attribute or record.get("damageType") != damage_type):
            skip("未知或不一致的属性物法分类", **detail)
            continue
        detail.update(attribute=attribute, damageType=damage_type)
        if any(not names.get(unit) or len(names[unit]) > 150 for unit in ids):
            skip("缺少可用的客户端角色名称", **detail)
            continue
        seconds = _positive_seconds(record.get(field))
        if seconds is None:
            skip("缺少有效" + ("游戏内耗时" if metric == "game" else "API间隔"), **detail)
            continue
        grouped[(stage_name, attribute, damage_type, stage_key, ids)].append(seconds)

    buckets = defaultdict(list)
    for (stage_name, attribute, damage_type, stage_key, ids), times in grouped.items():
        detail = dict(stageName=stage_name, attribute=attribute, damageType=damage_type, stage=stage_key)
        if len(times) < min_samples:
            skip("未达到每套阵容最低计时样本数", **detail, unitIds=list(ids), count=len(times))
            continue
        buckets[(stage_name, attribute, damage_type, stage_key)].append({
            "unitIds": list(ids), "count": len(times), "medianSeconds": median(times),
            "minimumSeconds": min(times), "maximumSeconds": max(times),
        })

    by_classification = defaultdict(list)
    for (stage_name, attribute, damage_type, stage_key), teams in buckets.items():
        teams.sort(key=lambda item: (item["medianSeconds"], -item["count"], item["unitIds"]))
        by_classification[(stage_name, attribute, damage_type)].append((stage_key, teams))

    payload = {"schemaVersion": 1, "preset_teams": []}
    rows = []
    for (stage_name, attribute, damage_type), quests in sorted(by_classification.items()):
        quests.sort(key=lambda item: (item[1][0]["medianSeconds"], -item[1][0]["count"], str(item[0])))
        source_attempts = []
        for quest_index, (stage_key, available) in enumerate(quests):
            selected = available[:top_n]
            detail = dict(stageName=stage_name, attribute=attribute, damageType=damage_type, stage=stage_key)
            required_ids, groups, group_details, discarded_ids = _synthesize(selected, attribute, catalog, names)
            attempt = dict(stage=stage_key, fastestMedianSeconds=selected[0]["medianSeconds"],
                           sourceTeams=len(selected), availableTeams=len(available))
            if not any(len(group["roles"]) > group["take_count"] for group in groups):
                skip("无可替换样本", **detail, sourceTeams=len(selected))
                source_attempts.append(dict(attempt, status="skipped", reason="无可替换样本"))
                continue
            all_ids = required_ids + [unit for group in group_details for unit in group["unitIds"]]
            if len({_name_key(names[unit]) for unit in all_ids}) != len(all_ids):
                skip("不同角色ID对应重名，无法安全导入", **detail)
                source_attempts.append(dict(attempt, status="skipped", reason="不同角色ID对应重名，无法安全导入"))
                continue
            source_attempts.append(dict(attempt, status="selected"))
            for other_key, other_teams in quests[quest_index + 1:]:
                skip("同名关卡保留更快关卡ID", **dict(detail, stage=other_key),
                     selectedStage=stage_key, fastestMedianSeconds=other_teams[0]["medianSeconds"])
            break
        else:
            continue
        reference = selected[0]
        if len(required_ids) + sum(group["take_count"] for group in groups) != 5:
            raise ValueError("合成编队名额未保持五人")
        preset_id = _identifier(stage_name, attribute, damage_type)
        reference_label = "接口参考" if metric == "api" else "参考"
        suffix = f"｜{reference_label}{reference['medianSeconds']:.2f}秒"
        display_damage = "混合输出" if damage_type == "混合" else damage_type
        prefix = f"{attribute}｜{display_damage}｜"
        display_stage = stage_name[:150 - len(prefix) - len(suffix)]
        name = prefix + display_stage + suffix
        preset = {
            "id": preset_id, "name": name, "enabled": True, "kind": "EX对策", "ex_stage": stage_name,
            "required_roles": [names[unit] for unit in required_ids],
            "min_required_role_count": len(required_ids), "profession_minimums": {},
            "selection_groups": groups,
        }
        payload["preset_teams"].append(preset)
        choices_text = "；".join(f"{len(group['roles'])}选{group['take_count']}：" + "、".join(group["roles"])
                                for group in groups)
        rows.append(dict(detail, id=preset_id, name=name, medianSeconds=reference["medianSeconds"],
                         count=reference["count"], sourceTeams=len(selected),
                         required="、".join(preset["required_roles"]) or "无", choices=choices_text))
        manifest["presets"][preset_id] = dict(
            detail, id=preset_id, name=name, metric=metric, requiredUnitIds=required_ids,
            requiredRoles=preset["required_roles"], selectionGroups=group_details,
            templateUnitIds=reference["unitIds"], medianSeconds=reference["medianSeconds"],
            count=reference["count"], sourceTeams=selected,
            sourceCounts=sum(team["count"] for team in selected),
            availableTeams=len(available), discardedSignatureUnitIds=sorted(discarded_ids),
            selectedSourceStage=stage_key, sourceSelectionAttempts=source_attempts,
            discardedSignatureReason="与最快模板的属性、职业、攻击类型名额不一致，避免改变分类及坦克治疗配比",
        )
    # The client tries matching presets in order: the faster reference comes first.
    payload["preset_teams"].sort(key=lambda item: (
        item["ex_stage"], manifest["presets"][item["id"]]["medianSeconds"], item["id"]))
    rows.sort(key=lambda item: (EXPORT_ATTRIBUTES.index(item["attribute"]), DAMAGE_TYPES.index(item["damageType"]),
                                item["stageName"], item["medianSeconds"]))
    manifest["skipped"] = [{"reason": reason, "count": count} for reason, count in sorted(skip_counts.items())]
    manifest["exportedPresets"] = len(rows)
    validate_presets(payload)
    return {"payload": payload, "rows": rows, "manifest": manifest}

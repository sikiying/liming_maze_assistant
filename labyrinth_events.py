# -*- coding: utf-8 -*-
"""Editable API event choices, independent from image event recognition."""
from __future__ import annotations

import copy


POSITION_NAMES = {"left": "左", "middle": "中", "right": "右"}

# These choices open a battle while the map position remains an event node.
EVENT_BATTLE_CHOICES = {
    11051: "normal", 11052: "ex", 11091: "normal", 11092: "ex",
    11131: "normal", 11132: "ex", 11171: "normal", 11172: "ex",
}


def _event(event_id, name, options, click_type=""):
    positions = ("middle",) if len(options) == 1 else (("left", "right") if len(options) == 2 else ("left", "middle", "right"))
    return {
        "event_id": event_id, "name": name, "selected_choice_id": None,
        "click_type": click_type,
        "options": [{"choice_id": choice_id, "text": text, "position": position}
                    for (choice_id, text), position in zip(options, positions)],
    }


DEFAULT_API_EVENTS = [
    _event(1101, "公会管理协会", [(11011, "坦克型随机印记×2＋金币200"), (11012, "治疗型随机印记×2＋金币200")], "guild_partner"),
    _event(1102, "公会管理协会", [(11021, "强化型随机印记×2＋金币200"), (11022, "增益型随机印记×2＋金币200")], "guild_partner"),
    _event(1103, "公会管理协会", [(11031, "减益型随机印记×2＋金币200"), (11032, "干扰型随机印记×2＋金币200")], "guild_partner"),
    _event(1104, "公会管理协会", [(11041, "攻击型随机印记×2＋金币200"), (11042, "破防型随机印记×2＋金币200")], "guild_partner"),
    _event(1105, "魔物斗技场", [(11051, "挑战普通战斗＋金币200"), (11052, "挑战极难战斗＋金币300")], "arena"),
    _event(1107, "不可思议的石板", [(11073, "金币1500或2000，各50%"), (11072, "随机职能选择印记×1或全体选择印记×1，各50%"), (11071, "★2或★3迷宫遗物×1，各50%")], "mysterious_slab"),
    _event(1108, "地下城迷路", [(11082, "走左边，金币1000"), (11081, "走右边，★1迷宫遗物×1或随机职能随机印记×2，各50%")], "dungeon_lost"),
    _event(1109, "魔物斗技场", [(11091, "挑战普通战斗＋金币300"), (11092, "挑战极难战斗＋金币450")], "arena"),
    _event(1110, "石头剪刀布", [(11101, "石头；胜利获得金币3000，失败获得金币1000"), (11102, "剪刀；胜利获得金币3000，失败获得金币1000"), (11103, "布；胜利获得金币3000，失败获得金币1000")], "rock_paper_scissors"),
    _event(1111, "箱子传出声音", [(11111, "“弟弟，这边这边”，金币2000"), (11112, "“哥哥，在这边哦”，★1～3迷宫遗物×1")], "voice_from_chest"),
    _event(1112, "活动会场出现魔物", [(11121, "“见识下御久间流的剑术吧”，金币2000"), (11122, "“这里就交给我们吧”，纯成为伙伴＋全体随机印记×2～4")], "activity_monster"),
    _event(1113, "魔物斗技场", [(11131, "挑战普通战斗＋金币400"), (11132, "挑战极难战斗＋金币600")], "arena"),
    _event(1117, "魔物斗技场", [(11171, "挑战普通战斗＋金币500"), (11172, "挑战极难战斗＋金币750")], "arena"),
    _event(1314, "发现钓鱼地点", [(13141, "悠闲钓鱼；50%获得★1迷宫遗物×1，并进入下一个事件")], "fishing_spot"),
    _event(1315, "郊游好天气", [(13151, "一起做料理；50%进入下一个事件")]),
    _event(1316, "老虎机", [(13161, "挑战；50%获得金币2000，并进入下一个事件")], "slot_machine_gamble_stage_1"),
    _event(2314, "再钓一次", [(23141, "再挑战一次；25%获得★2迷宫遗物×1，并进入下一个事件")], "fishing_spot"),
    _event(2315, "料理完成，食材剩余", [(23152, "已经足够；随机职能随机印记×2"), (23151, "还没吃够；50%进入下一个事件")]),
    _event(2316, "老虎机再挑战", [(23162, "到这里就行了；挑战结束"), (23161, "继续；50%获得金币4000，并进入下一个事件")], "slot_machine_gamble_stage_2"),
    _event(3314, "最后一次钓鱼", [(33141, "最后再挑战一次；10%获得★3迷宫遗物×1")], "fishing_spot"),
    _event(3315, "料理完美，食材仍剩余", [(33152, "吃不完了；随机职能选择印记×2"), (33151, "再一下就好；50%获得全体选择印记×2")]),
    _event(3316, "老虎机最后一发", [(33162, "放弃；挑战结束"), (33161, "继续；50%获得金币8000")], "slot_machine_gamble_stage_3"),
]


def validate_api_events(rows):
    """Validate the whole table before committing a settings change."""
    if not isinstance(rows, list):
        raise ValueError("接口事件设置必须是列表")
    result = copy.deepcopy(rows)
    event_ids = set()
    for row in result:
        if not isinstance(row, dict):
            raise ValueError("每个事件必须包含ID、名称和选项")
        try:
            event_id = int(row.get("event_id"))
            if event_id <= 0:
                raise ValueError
        except (TypeError, ValueError):
            raise ValueError("事件ID必须是大于0的整数") from None
        if event_id in event_ids:
            raise ValueError(f"事件ID {event_id} 重复")
        event_ids.add(event_id)
        row["event_id"] = event_id
        row["name"] = str(row.get("name", "") or "").strip()
        if not row["name"]:
            raise ValueError(f"事件 {event_id} 未填写名称")
        options = row.get("options")
        if not isinstance(options, list) or not 1 <= len(options) <= 3:
            raise ValueError(f"事件 {event_id} 需要1～3个选项")
        choice_ids, positions = set(), set()
        for option in options:
            if not isinstance(option, dict):
                raise ValueError(f"事件 {event_id} 的选项格式不正确")
            try:
                choice_id = int(option.get("choice_id"))
                if choice_id <= 0:
                    raise ValueError
            except (TypeError, ValueError):
                raise ValueError("选项ID必须是大于0的整数") from None
            if choice_id in choice_ids:
                raise ValueError(f"选项ID {choice_id} 重复")
            choice_ids.add(choice_id)
            option["choice_id"] = choice_id
            option["text"] = str(option.get("text", "") or "").strip()
            if not option["text"]:
                raise ValueError(f"选项 {choice_id} 未填写内容")
            position = str(option.get("position", "") or "")
            allowed = ("middle",) if len(options) == 1 else (("left", "right") if len(options) == 2 else tuple(POSITION_NAMES))
            if position not in allowed or position in positions:
                raise ValueError(f"事件 {event_id} 的按钮位置必须各不相同")
            positions.add(position)
        selected = row.get("selected_choice_id")
        if selected in (None, "", 0, "0"):
            row["selected_choice_id"] = None
        else:
            try:
                selected = int(selected)
            except (TypeError, ValueError):
                raise ValueError(f"事件 {event_id} 的选择ID无效") from None
            if selected not in choice_ids:
                raise ValueError(f"事件 {event_id} 的已选选项不存在")
            row["selected_choice_id"] = selected
    return result


def resolve_api_event(rows, event_id):
    try:
        wanted = int(event_id)
    except (TypeError, ValueError):
        return None
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        try:
            if int(row.get("event_id")) == wanted:
                return row
        except (TypeError, ValueError):
            continue
    return None


def selected_event_option(row):
    if not isinstance(row, dict):
        return None
    for option in row.get("options", []):
        if isinstance(option, dict) and str(option.get("choice_id")) == str(row.get("selected_choice_id")):
            return option
    return None


def event_button_slot(row, option):
    if not isinstance(row, dict) or not isinstance(option, dict):
        return None
    count = len(row.get("options", []))
    slots = {"middle": 0} if count == 1 else ({"left": 0, "right": 1} if count == 2 else {"left": 0, "middle": 1, "right": 2})
    return slots.get(option.get("position"))

"""Translate database role labels to the editor's stable profession names."""

PROFESSION_DB_NAME_MAP = {
    'アタッカー': '输出', 'ブレイカー': '破防', 'バッファー': '增益', 'デバッファー': '弱体',
    'ブースター': '充能', 'ヒーラー': '治疗', 'タンク': '坦克', 'ジャマー': '干扰',
    'Attacker': '输出', 'Breaker': '破防', 'Buffer': '增益', 'Debuffer': '弱体',
    'Booster': '充能', 'Healer': '治疗', 'Tank': '坦克', 'Jammer': '干扰',
    '攻击型': '输出', '破防型': '破防', '增益型': '增益', '减益型': '弱体',
    '强化型': '充能', '治疗型': '治疗', '坦克型': '坦克', '干扰型': '干扰',
}


def normalize_role_profession(value):
    if isinstance(value, str):
        value = value.strip()
        return PROFESSION_DB_NAME_MAP.get(value, value)
    return value

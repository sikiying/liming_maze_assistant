"""Incremental roster additions from the CN Labyrinth master database."""
from unicodedata import normalize


CN_ROLE_ADDITIONS = (
    (202611301950, 136401),
    (202612111851, 136301),
    (202612311604, 137601),
    (202612311604, 136501),
)
CN_ROLE_CATALOG_VERSION = CN_ROLE_ADDITIONS[-1][0]
CN_ANALYSIS_UNITS = {
    136401: dict(name="优衣（圣诞节）", attribute="火", attackType="magic", profession="坦克"),
    136301: dict(name="美空（圣诞节）", attribute="水", attackType="magic", profession="增益"),
    137601: dict(name="可可萝（向导幼君）", attribute="风", attackType="magic", profession="增益"),
    136501: dict(name="静流（新年）", attribute="风", attackType="physical", profession="坦克"),
}


def needs_cn_role_update(payload):
    version = payload.get("cn_role_catalog_version")
    return isinstance(payload.get("roles"), list) and (
        type(version) is not int or version < CN_ROLE_CATALOG_VERSION
    )


def _merge_unit(roles, db_id, *, allow_append):
    unit = CN_ANALYSIS_UNITS[db_id]
    short_id = str(db_id // 100)
    defaults = dict(name=unit["name"], unit_id=short_id, db_unit_id=db_id,
                    attr=unit["attribute"], profession=unit["profession"], weight=50.0,
                    aliases="", hoshino_name="", hoshino_names="", name_source="主DB",
                    rarity=3, guild_id=0, original_unit_id=0, labyrinth_enhance_id=1001,
                    templates={"1": rf"unit\icon_unit_{short_id}11.png",
                               "3": rf"unit\icon_unit_{short_id}31.png", "6": ""})
    for row in roles:
        if not isinstance(row, dict):
            continue
        identifiers = {str(row.get(key) or "").strip() for key in ("db_unit_id", "unit_id")} - {""}
        if identifiers:
            matches = bool(identifiers.intersection({short_id, str(db_id)}))
        else:
            matches = normalize("NFKC", str(row.get("name", ""))).strip() == normalize("NFKC", unit["name"])
        if matches:
            for key, value in defaults.items():
                row.setdefault(key, value)
            return True
    if allow_append:
        roles.append(defaults)
    return allow_append


def merge_cn_role_update(payload):
    """Apply only newer additions, respecting earlier removals and hand-built rosters."""
    if not needs_cn_role_update(payload):
        return False
    roles = payload["roles"]
    version = payload.get("cn_role_catalog_version")
    # Filling a DB ID on a hand-built entry must not enable unrelated additions.
    db_backed = any(isinstance(row, dict) and row.get("db_unit_id") for row in roles)
    merged = False
    for added, db_id in CN_ROLE_ADDITIONS:
        if type(version) is not int or added > version:
            if _merge_unit(roles, db_id, allow_append=db_backed):
                merged = True
    if not merged:
        return False
    payload["cn_role_catalog_version"] = CN_ROLE_CATALOG_VERSION
    return True

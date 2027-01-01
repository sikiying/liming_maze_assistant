"""Public CN 202612311604 roster deltas relative to the verified V5.1.7 distribution."""
import ast
from copy import deepcopy
import marshal

from archive_full import DIST, OLD, ROOT, check, read, sha256


BASE = DIST / OLD
CATALOG = 202612311604
DATABASE_SHA256 = '44dbbe2f7fdbdc78796929944241d5aeacbf6452f77abd42a7bfb29f606bfbb7'
UNITS = {
    137601: dict(name='可可萝（向导幼君）', attribute='风', attackType='magic', profession='增益'),
    136501: dict(name='静流（新年）', attribute='风', attackType='physical', profession='坦克'),
}


def public_roles():
    """Independently constrain migration to two rows and one catalogue marker."""
    from cn_role_updates import CN_ANALYSIS_UNITS, merge_cn_role_update

    previous = read(BASE / 'config/role_weights.json')
    check(len(previous['roles']) == 310 and previous['cn_role_catalog_version'] == 202612111851,
          'Wrong CN roster baseline')
    expected = deepcopy(previous)
    expected['cn_role_catalog_version'] = CATALOG
    for uid, unit in UNITS.items():
        short = str(uid // 100)
        check(CN_ANALYSIS_UNITS[uid] == unit, 'Wrong CN analysis data: ' + short)
        expected['roles'].append(dict(
            name=unit['name'], unit_id=short, db_unit_id=uid, attr=unit['attribute'],
            profession=unit['profession'], weight=50.0, aliases='', hoshino_name='',
            hoshino_names='', name_source='主DB', rarity=3, guild_id=0, original_unit_id=0,
            labyrinth_enhance_id=1001,
            templates={'1': rf'unit\icon_unit_{short}11.png', '3': rf'unit\icon_unit_{short}31.png', '6': ''},
        ))
    check(merge_cn_role_update(previous) and previous == expected, 'Unexpected role migration')
    check(not merge_cn_role_update(previous) and previous == expected, 'Role migration is not idempotent')
    return expected


def public_analysis():
    data = read(BASE / 'config/battle_analysis_units.json')
    check(not ({str(uid) for uid in UNITS} & data['units'].keys()), 'New roles already exist in baseline')
    data['units'].update({str(uid): unit for uid, unit in UNITS.items()})
    data['source']['supplementalSources'].append(dict(
        database='priconne_cn_202612311604.db', region='cn', unitIds=list(UNITS),
        tables=['unit_data', 'labyrinth_npc_unit_data', 'unit_talent', 'unit_role_data', 'unit_role_type'],
        reason='CN Labyrinth NPCs available from 2026-12-30 09:00 (137601) and 2027-01-02 18:00 (136501).',
    ))
    check(data == read(ROOT / 'config/battle_analysis_units.json'), 'Unexpected battle analysis catalogue')
    return data


def public_sync(target):
    from config_data_sync import public_bundle, seed_baseline
    result = dict(schema=1, datasets=seed_baseline(public_bundle(target)['datasets']))
    prior = deepcopy(result)
    for uid in UNITS:
        del prior['datasets']['roles'][str(uid // 100)]
    check(prior == read(BASE / 'config/data_sync_baseline.json'), 'An existing sync entry changed')
    return result


def guild_data(path):
    keys = {'DATABASE_VERSION', 'UPSTREAM_COMMIT', 'GUILD_NAMES', 'GUILD_INITIAL_UNIT_IDS',
            'GUILD_INITIAL_ITEM_IDS', 'GUILD_UNIT_NAMES'}
    result = {node.targets[0].id: ast.literal_eval(node.value) for node in ast.parse(path.read_bytes()).body
              if isinstance(node, ast.Assign) and getattr(node.targets[0], 'id', None) in keys}
    check(set(result) == keys, 'Missing guild catalogue key')
    return result


def verify_cn(target):
    """Check guild membership, grid widths, rarities, role data, sync and portrait files."""
    import team_grid_plan as grid

    roles = public_roles()
    check(read(target / 'config/role_weights.json') == roles, 'Unexpected role weights or private roster state')
    check(read(target / 'config/battle_analysis_units.json') == public_analysis(), 'Wrong battle analysis entries')
    check(read(target / 'config/data_sync_baseline.json') == public_sync(target), 'Wrong sync baseline')
    check(grid.DATABASE_VERSION == str(CATALOG) and grid.DATABASE_SHA256 == DATABASE_SHA256,
          'Wrong team grid DB reference')
    code = marshal.loads((BASE / '_internal/team_grid_plan.pyc').read_bytes()[16:])
    old_grid, = [row for row in code.co_consts if isinstance(row, tuple) and len(row) == 310]
    expected = tuple(sorted(old_grid + ((136501, 151, 5), (137601, 733, 5))))
    check(grid._CATALOG == expected and set(grid.SEARCH_AREA_WIDTH) == {r['db_unit_id'] for r in roles['roles']},
          'Unexpected grid order, width, rarity or NPC IDs')
    expected_guilds = guild_data(BASE / 'labyrinth_guilds.py')
    expected_guilds['DATABASE_VERSION'] = str(CATALOG)
    pools = expected_guilds['GUILD_INITIAL_UNIT_IDS']
    for guild, anchor, short in ((1, '1253', '1376'), (5, '1200', '1365')):
        offset = pools[guild].index(anchor) + 1
        pools[guild] = pools[guild][:offset] + (short,) + pools[guild][offset:]
    expected_guilds['GUILD_UNIT_NAMES'].update({str(uid // 100): row['name'] for uid, row in UNITS.items()})
    path = target / 'labyrinth_guilds.py'
    check(sha256(path) == sha256(ROOT / path.name), 'Guild sidecar differs from source')
    actual = guild_data(path)
    for name in expected_guilds:
        check(expected_guilds[name] == actual[name], 'Unexpected guild change: ' + name)
    portraits = {}
    for uid in UNITS:
        for suffix in ('11', '31'):
            name = f'unit/icon_unit_{uid // 100}{suffix}.png'
            portraits[name] = sha256(target / name)
            check(portraits[name] == sha256(BASE / name) == sha256(ROOT / name), 'Changed CN portrait: ' + name)
    return dict(database_version=CATALOG, database_sha256=DATABASE_SHA256, portraits=portraits,
                roles=len(roles['roles']), added=list(UNITS), sync_entries_added=2, grid_rows=len(expected))

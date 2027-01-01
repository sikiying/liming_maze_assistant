"""Lightweight split configuration ownership shared by loading and migration."""
from guild_initial_roles import GUILD_INITIAL_CONFIG_FILE, GUILD_INITIAL_CONFIG_KEYS

CONFIG_SECTION_FILES = {
    'system': 'system.json',
    'role_weights': 'role_weights.json',
    'relic_catalog': 'relic_catalog.json',
    'team_presets': 'team_presets.json',
    'guild_initial': GUILD_INITIAL_CONFIG_FILE,
    'shop_character_products': 'shop_character_products.json',
    'battle_quests': 'battle_quests.json',
    'api_events': 'api_events.json',
    'autopcr': 'autopcr.json',
}
CONFIG_SECTION_KEYS = {
    'system': ('route_plan', 'database', 'monitor', 'menu_visibility'),
    'role_weights': ('roles', 'cn_role_catalog_version', 'attribute_weights', 'profession_rules',
                     'profession_owned_counts', 'owned_role_keys'),
    'relic_catalog': ('relic_catalog', 'relic_strategies', 'relic_strategy_runtime', 'shop_runtime'),
    'team_presets': ('preset_teams', 'preset_team_runtime', 'preset_sync'),
    'guild_initial': GUILD_INITIAL_CONFIG_KEYS,
    'shop_character_products': ('shop_character_products',),
    'battle_quests': ('battle_quest_mappings',),
    'api_events': ('api_event_settings',),
    'autopcr': ('autopcr',),
}

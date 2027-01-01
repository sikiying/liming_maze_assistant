"""User-defined end-score estimate at the completed final shop."""
from __future__ import annotations

import hashlib
import math


def target_score(value):
    """A disabled/empty target is 0; reject decimals, negatives and coercions."""
    if isinstance(value, bool):
        return 0
    text = str(value).strip()
    return int(text) if text.isascii() and text.isdigit() and len(text) <= 9 and int(text) > 0 else 0


def is_final_shop_node(snapshot):
    if snapshot.area != 5:
        return False
    nodes = {node.block_id: node for node in snapshot.map_nodes}
    node = nodes.get(snapshot.current_block_id)
    columns = sorted({item.column for item in nodes.values() if item.area == 5})
    if (node is None or node.area != 5 or node.block_type != 7 or len(columns) < 2
            or node.column != columns[-2]):
        return False
    return any(nodes[next_id].area == 5 and nodes[next_id].column == columns[-1]
               and nodes[next_id].block_type == 8
               for next_id in node.next_block_id_list if next_id in nodes)


def is_final_shop_map(snapshot):
    return is_final_shop_node(snapshot) and snapshot.current_status_type == 0


def estimate_final_score(snapshot, *, fresh_after):
    if not is_final_shop_map(snapshot):
        return None
    stamp = snapshot.inventory_observed_at
    if (type(stamp) not in (int, float) or not math.isfinite(stamp)
            or not fresh_after <= stamp <= snapshot.observed_at):
        return None
    units, relics = snapshot.owned_unit_count, snapshot.owned_relic_count
    if not all(type(n) is int and 0 <= n <= 10000 for n in (units, relics)):
        return None
    return (units * 100 + relics * 200 + 15200) * 2


def score_run_key(serial, snapshot):
    # Map contents distinguish openings when an opaque request omits enter_id.
    nodes = sorted((n.block_id, n.area, n.column, n.row, n.block_type, n.quest_id,
                    tuple(n.next_block_id_list)) for n in snapshot.map_nodes)
    digest = hashlib.sha256(repr(nodes).encode()).hexdigest()
    return str(serial), snapshot.enter_id, digest

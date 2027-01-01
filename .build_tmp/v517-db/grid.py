"""Compare catalog and role IDs to the two verified China-region master databases."""
import ast
from contextlib import closing
from datetime import datetime
import hashlib
import json
from pathlib import Path
import sqlite3

root = Path(__file__).resolve().parents[2]
release = "V5.1.7"

def read(path):
    return json.loads((root / path).read_text("utf-8-sig"))

def sha(path):
    return hashlib.sha256((root / path).read_bytes()).hexdigest()

source = "team_grid_plan.py"
catalog = {
    node.targets[0].id: ast.literal_eval(node.value)
    for node in ast.parse((root / source).read_text("utf-8-sig")).body
    if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", None) in ("_CATALOG", "DATABASE_VERSION", "DATABASE_SHA256")
}
review = f".build_tmp/v517-db/cn-review.json"
cn = read(review)
assert catalog["DATABASE_VERSION"] == cn["baseline_version"]
assert catalog["DATABASE_SHA256"] == cn["baseline_database_sha256"]
rows = catalog["_CATALOG"]
ids = {item[0] for item in rows}
assert len(rows) == len(ids) == 310
result = dict(release=release, file=source, sha256=sha(source), catalog_count=len(rows),
              cn_review=review, cn_review_sha256=sha(review),
              columns=["unit_data.unit_id", "unit_data.search_area_width", "MAX(unit_rarity.rarity)"],
              role_weights=[], resources=[])
for config in ("config/role_weights.json", "dist/V5.1.6/config/role_weights.json"):
    config_ids = [int(role["db_unit_id"]) for role in read(config)["roles"]]
    assert len(config_ids) == len(rows) and set(config_ids) == ids
    result["role_weights"].append(dict(file=config, sha256=sha(config), matched=len(config_ids)))
for resource in cn["resources"]:
    file = resource["database"]
    assert sha(file) == resource["database_sha256"]
    with closing(sqlite3.connect((root / file).as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        actual = {row[0]:row for row in db.execute("""SELECT u.unit_id, u.search_area_width, MAX(r.rarity)
            FROM unit_data u JOIN unit_rarity r ON u.unit_id=r.unit_id GROUP BY u.unit_id""")}
        npc = {v for v, in db.execute("SELECT unit_id FROM labyrinth_npc_unit_data")}
    missing = sorted(npc - ids)
    extra = sorted(ids - npc)
    differences = [dict(catalog=row, database=actual.get(row[0])) for row in rows if actual.get(row[0]) != row]
    result["resources"].append(dict(version=resource["version"], source=file, database_sha256=sha(file),
                                    matched=len(rows)-len(differences), mismatches=differences,
                                    npc_missing_from_catalog=missing, catalog_not_in_npc=extra))
result["checked_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
assert result["resources"]
out = root / f".build_tmp/v517-db/cn-grid-review.json"
out.write_text(json.dumps(result, indent=2, ensure_ascii=False)+"\n", encoding="utf-8")
print(result)
assert all(not any(item[key] for key in ("mismatches", "npc_missing_from_catalog", "catalog_not_in_npc"))
           for item in result["resources"])

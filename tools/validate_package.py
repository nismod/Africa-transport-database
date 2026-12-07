"""Check package completeness, schemas, IDs and network endpoints against v3, and
the core/minor road datasets (disjoint layers, resolved endpoints).

Row counts and file checksums may differ for a refreshed input snapshot.
"""

import argparse
import csv
import json
import sqlite3
from pathlib import Path

FILES = [
    *(
        f"africa_{mode}_network.gpkg"
        for mode in ("airport", "railways", "maritime", "iww", "roads")
    ),
    "africa_multimodal.gpkg",
    "africa_airport_ourairport.gpkg",
    "africa_corridors_costs.csv",
    "africa_rails_costs.csv",
    "METADATA.xlsx",
]


def database(path):
    return sqlite3.connect(f"file:{path.resolve()}?immutable=1", uri=True)


def identifier(name):
    return '"' + name.replace('"', '""') + '"'


def columns(connection, layer):
    return {
        row[1] for row in connection.execute(f"PRAGMA table_info({identifier(layer)})")
    }


IGNORED_COLUMNS = {"fid", "geom", "geometry"}
_COST = [f"{k}_{s}_usd" for k in ("replacement", "{x}", "maintenance") for s in ("min", "median", "max")]
COST_TABLE_COLUMNS = {
    "africa_corridors_costs.csv": ["corridor_name", "length_km", "price_year"]
    + [c.format(x="upgrade") for c in _COST],
    "africa_rails_costs.csv": ["line", "status", "length_km", "price_year"]
    + [c.format(x="investment") for c in _COST],
}


def dictionary_names(path):
    """Every text cell of the package METADATA.xlsx (column names among them)."""
    import openpyxl

    workbook = openpyxl.load_workbook(path, read_only=True)
    return {
        cell.strip()
        for sheet in workbook
        for row in sheet.iter_rows(values_only=True)
        for cell in row
        if isinstance(cell, str)
    }


def undocumented_columns(package):
    """Shipped columns that METADATA.xlsx does not name, by file/layer."""
    names = dictionary_names(package / "METADATA.xlsx")
    missing = {}
    for path in sorted(package.glob("*.gpkg")):
        with database(path) as connection:
            for (layer,) in connection.execute("SELECT table_name FROM gpkg_contents"):
                absent = sorted(columns(connection, layer) - IGNORED_COLUMNS - names)
                if absent:
                    missing[f"{path.name}/{layer}"] = absent
    for path in sorted(package.glob("*.csv")):
        with path.open(newline="") as stream:
            header = next(csv.reader(stream), [])
        absent = sorted({c for c in header if c} - names)
        if absent:
            missing[path.name] = absent
    return missing


DATASETS = ("africa_roads_edges", "africa_roads_nodes")


def check_road_datasets(package, report):
    """The core/minor road datasets: both layers, one schema, disjoint IDs,
    every edge endpoint a node, core equal to the road GeoPackage."""
    import pyarrow.compute as pc
    import pyarrow.dataset as ds

    record = report["files"].setdefault("road_datasets", {})
    errors = report["errors"]
    if not all((package / name).is_dir() for name in DATASETS):
        errors.append("Missing road datasets " + ", ".join(DATASETS))
        return
    ids = {}
    for name in DATASETS:
        dataset = ds.dataset(package / name, format="parquet", partitioning="hive")
        table = dataset.to_table(columns=["id", "layer"] + (
            ["from_id", "to_id", "length_m"] if name.endswith("edges") else []))
        layers = table["layer"]
        entry = {}
        for layer in ("core", "minor"):
            part = table.filter(pc.equal(layers, layer))
            entry[layer] = {"rows": len(part)}
            if name.endswith("edges"):
                entry[layer]["km"] = round(pc.sum(part["length_m"]).as_py() / 1000)
            if len(part) == 0:
                errors.append(f"{name}: empty layer {layer}")
        if pc.count_distinct(table["id"]).as_py() != len(table):
            errors.append(f"{name}: an ID is in both layers or repeated")
        ids[name] = table
        record[name] = entry
    nodes = ids["africa_roads_nodes"]["id"]
    edges = ids["africa_roads_edges"]
    for endpoint in ("from_id", "to_id"):
        missing = pc.sum(pc.invert(pc.is_in(edges[endpoint], value_set=nodes))).as_py()
        record[f"unresolved_{endpoint}"] = missing
        if missing:
            errors.append(f"road datasets: {missing} unresolved {endpoint} endpoints")
    with database(package / "africa_roads_network.gpkg") as connection:
        gpkg_edges = connection.execute("SELECT count(*) FROM edges").fetchone()[0]
    if gpkg_edges != record["africa_roads_edges"]["core"]["rows"]:
        errors.append("road datasets: core layer differs from africa_roads_network.gpkg")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package", type=Path, default=Path("data/zenodo/next"))
    parser.add_argument("--reference", type=Path, default=Path("data/zenodo/v3"))
    parser.add_argument(
        "--output", type=Path, default=Path("results/package-validation.json")
    )
    args = parser.parse_args()
    report = {
        "package": str(args.package),
        "reference": str(args.reference),
        "files": {},
        "errors": [],
    }
    all_node_ids = set()
    for name in FILES:
        path, reference = args.package / name, args.reference / name
        record = {"exists": path.is_file()}
        report["files"][name] = record
        if not path.is_file():
            report["errors"].append(f"Missing {name}")
            continue
        record["bytes"] = path.stat().st_size
        if path.suffix == ".gpkg":
            with database(path) as connection, database(reference) as baseline:
                record["quick_check"] = connection.execute(
                    "PRAGMA quick_check"
                ).fetchone()[0]
                if record["quick_check"] != "ok":
                    report["errors"].append(f"{name}: database integrity check failed")
                layers = connection.execute(
                    "SELECT table_name,column_name,srs_id FROM gpkg_geometry_columns"
                ).fetchall()
                expected_layers = {
                    row[0]
                    for row in baseline.execute(
                        "SELECT table_name FROM gpkg_geometry_columns"
                    )
                }
                if {row[0] for row in layers} != expected_layers:
                    report["errors"].append(f"{name}: layer names differ from v3")
                record["layers"] = {}
                for layer, geometry, srs_id in layers:
                    table = identifier(layer)
                    actual_columns = columns(connection, layer)
                    expected_columns = columns(baseline, layer) - {
                        "fid",
                        "geom",
                        "geometry",
                    }
                    missing = sorted(expected_columns - actual_columns)
                    entry = {
                        "rows": connection.execute(
                            f"SELECT count(*) FROM {table}"
                        ).fetchone()[0],
                        "srs_id": srs_id,
                        "missing_columns": missing,
                    }
                    record["layers"][layer] = entry
                    if missing:
                        report["errors"].append(
                            f"{name}/{layer}: missing columns {missing}"
                        )
                    if entry["rows"] == 0:
                        report["errors"].append(f"{name}/{layer}: empty layer")
                    nulls = connection.execute(
                        f"SELECT count(*) FROM {table} WHERE {identifier(geometry)} IS NULL"
                    ).fetchone()[0]
                    entry["null_geometries"] = nulls
                    if nulls:
                        report["errors"].append(
                            f"{name}/{layer}: {nulls} null geometries"
                        )
                    if "id" in actual_columns:
                        unique, nonnull = connection.execute(
                            f"SELECT count(DISTINCT id),count(id) FROM {table}"
                        ).fetchone()
                        entry["unique_ids"] = unique
                        if unique != entry["rows"] or nonnull != entry["rows"]:
                            report["errors"].append(
                                f"{name}/{layer}: duplicate or null IDs"
                            )
                    if layer == "nodes" and "id" in actual_columns:
                        all_node_ids.update(
                            row[0]
                            for row in connection.execute(f"SELECT id FROM {table}")
                        )
                    if layer == "edges" and "nodes" in {row[0] for row in layers}:
                        entry["missing_endpoints"] = {}
                        for endpoint in ("from_id", "to_id"):
                            if endpoint not in actual_columns:
                                continue
                            count = connection.execute(
                                f"SELECT count(*) FROM edges e LEFT JOIN nodes n ON e.{endpoint}=n.id WHERE n.id IS NULL"
                            ).fetchone()[0]
                            entry["missing_endpoints"][endpoint] = count
                            if count:
                                report["errors"].append(
                                    f"{name}: {count} unresolved {endpoint} endpoints"
                                )
        elif path.suffix == ".csv":
            with (
                path.open(newline="") as stream,
                reference.open(newline="") as reference_stream,
            ):
                reader, baseline_reader = (
                    csv.DictReader(stream),
                    csv.DictReader(reference_stream),
                )
                # The cost tables were redefined after v3 (see METADATA "Costs").
                expected = COST_TABLE_COLUMNS.get(name, baseline_reader.fieldnames or [])
                record["missing_columns"] = sorted(
                    set(expected) - set(reader.fieldnames or [])
                )
                record["rows"] = sum(1 for _ in reader)
                if record["missing_columns"] or record["rows"] == 0:
                    report["errors"].append(f"{name}: empty table or missing columns")
    check_road_datasets(args.package, report)
    multimodal = args.package / "africa_multimodal.gpkg"
    if multimodal.exists():
        with database(multimodal) as connection:
            unresolved = sum(
                a not in all_node_ids or b not in all_node_ids
                for a, b in connection.execute("SELECT from_id,to_id FROM edges")
            )
            report["files"][multimodal.name]["unresolved_intermodal_edges"] = unresolved
            if unresolved:
                report["errors"].append(
                    f"Multimodal: {unresolved} edges reference absent mode nodes"
                )
    if (args.package / "METADATA.xlsx").exists():
        undocumented = undocumented_columns(args.package)
        report["undocumented_columns"] = undocumented
        for where, names in undocumented.items():
            report["errors"].append(f"{where}: columns missing from METADATA {names}")
    report["passed"] = not report["errors"]
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n")
    print(
        json.dumps({"passed": report["passed"], "errors": report["errors"]}, indent=2)
    )
    raise SystemExit(0 if report["passed"] else 1)


if __name__ == "__main__":
    main()

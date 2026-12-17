"""Compare two road topology builds edge for edge and node for node.

Checks that a new build (e.g. tools/road_topology) matches a reference build
(scripts/preprocess/osm_road_network.py): the same edge IDs, the same end
nodes, lengths within --tolerance-m, the same tags and derived attributes, and
the same geometry. Geometry that differs only by repeated consecutive vertices
is reported separately. Country codes are compared when both builds have them.

Usage:
    python tools/compare_road_topology.py --old-edges A --old-nodes B \
        --new-edges C --new-nodes D [--report results/road-topology-comparison.json]
Exits non-zero if any edge or node mismatches.
"""

import json
from pathlib import Path

import click
import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq
import shapely

EDGE_COLUMNS = [
    "from_id", "to_id", "osm_way_id", "segment_id", "tag_highway", "tag_surface",
    "tag_bridge", "tag_maxspeed", "tag_lanes", "bridge", "paved", "material",
    "lanes", "asset_type",
]


def pair_rows(old, new):
    """Row positions of shared IDs, and the IDs only in one table."""
    left = pa.table({"id": old["id"], "old": pa.array(np.arange(len(old)))})
    right = pa.table({"id": new["id"], "new": pa.array(np.arange(len(new)))})
    joined = left.join(right, "id", join_type="full outer")
    only_old = joined.filter(pc.is_null(joined["new"]))["id"]
    only_new = joined.filter(pc.is_null(joined["old"]))["id"]
    both = joined.filter(pc.and_(pc.is_valid(joined["old"]), pc.is_valid(joined["new"])))
    return both["old"], both["new"], both["id"], only_old, only_new


def differs(a, b):
    """Null-aware inequality of two equal-length arrays."""
    equal = pc.or_kleene(pc.equal(a, b), pc.and_(pc.is_null(a), pc.is_null(b)))
    return pc.invert(pc.fill_null(equal, False))


def deduplicated(wkb):
    """Coordinates with consecutive repeats removed, per geometry."""
    out = []
    for geometry in shapely.from_wkb(wkb):
        xy = shapely.get_coordinates(geometry)
        keep = np.r_[True, np.any(xy[1:] != xy[:-1], axis=1)]
        out.append(xy[keep])
    return out


def compare_geometry(old_wkb, new_wkb, ids, limit=10):
    mismatch = differs(old_wkb, new_wkb)
    count = pc.sum(mismatch).as_py() or 0
    result = {"exact_mismatches": count, "mismatches_beyond_repeated_vertices": 0, "examples": []}
    if not count:
        return result
    a = pc.filter(old_wkb, mismatch).to_pylist()
    b = pc.filter(new_wkb, mismatch).to_pylist()
    names = pc.filter(ids, mismatch).to_pylist()
    for name, x, y in zip(names, deduplicated(a), deduplicated(b)):
        if x.shape != y.shape or not np.array_equal(x, y):
            result["mismatches_beyond_repeated_vertices"] += 1
            if len(result["examples"]) < limit:
                result["examples"].append(name)
    return result


def compare_edges(old_path, new_path, tolerance):
    columns = ["id", *EDGE_COLUMNS, "length_m", "from_iso_a3", "to_iso_a3"]
    old = pq.read_table(old_path, columns=columns)
    new = pq.read_table(new_path, columns=columns)
    old_rows, new_rows, ids, only_old, only_new = pair_rows(old, new)
    report = {
        "old_edges": len(old), "new_edges": len(new), "shared_ids": len(ids),
        "only_old": len(only_old), "only_new": len(only_new),
        "only_old_examples": only_old[:10].to_pylist(),
        "only_new_examples": only_new[:10].to_pylist(),
        "column_mismatches": {},
    }
    for column in EDGE_COLUMNS:
        mismatch = differs(old[column].take(old_rows), new[column].take(new_rows))
        count = pc.sum(mismatch).as_py() or 0
        if count:
            report["column_mismatches"][column] = {
                "count": count, "examples": pc.filter(ids, mismatch)[:10].to_pylist()
            }
    difference = pc.abs(pc.subtract(old["length_m"].take(old_rows), new["length_m"].take(new_rows)))
    report["max_length_difference_m"] = pc.max(difference).as_py()
    report["length_beyond_tolerance"] = pc.sum(pc.greater(difference, tolerance)).as_py() or 0
    for column in ("from_iso_a3", "to_iso_a3"):
        if new[column].null_count < len(new) and old[column].null_count < len(old):
            mismatch = differs(old[column].take(old_rows), new[column].take(new_rows))
            report[f"{column}_mismatches"] = pc.sum(mismatch).as_py() or 0
    del old, new
    # Over 2 GiB of WKB: gather through large_binary.
    def geometry(path, rows):
        column = pq.read_table(path, columns=["geometry"])["geometry"].cast(pa.large_binary())
        return column.take(rows).combine_chunks()

    report["geometry"] = compare_geometry(
        geometry(old_path, old_rows), geometry(new_path, new_rows), ids.combine_chunks()
    )
    return report


def compare_nodes(old_path, new_path):
    old = pq.read_table(old_path)
    new = pq.read_table(new_path)
    old_rows, new_rows, ids, only_old, only_new = pair_rows(old, new)
    report = {
        "old_nodes": len(old), "new_nodes": len(new), "shared_ids": len(ids),
        "only_old": len(only_old), "only_new": len(only_new),
        "only_old_examples": only_old[:10].to_pylist(),
        "only_new_examples": only_new[:10].to_pylist(),
    }
    mismatch = differs(old["geometry"].take(old_rows), new["geometry"].take(new_rows))
    report["geometry_mismatches"] = pc.sum(mismatch).as_py() or 0
    if new["iso_a3"].null_count < len(new):
        a, b = old["iso_a3"].take(old_rows), new["iso_a3"].take(new_rows)
        mismatch = differs(a, b)
        report["iso_a3_mismatches"] = pc.sum(mismatch).as_py() or 0
        changes = pa.table({"old": pc.filter(a, mismatch), "new": pc.filter(b, mismatch)})
        counts = changes.group_by(["old", "new"]).aggregate([([], "count_all")])
        report["iso_a3_changes"] = sorted(
            ([r["old"], r["new"], r["count_all"]] for r in counts.to_pylist()),
            key=lambda r: -r[2],
        )[:30]
        report["iso_a3_change_examples"] = pc.filter(ids, mismatch)[:10].to_pylist()
    return report


@click.command()
@click.option("--old-edges", required=True, type=click.Path(exists=True))
@click.option("--old-nodes", required=True, type=click.Path(exists=True))
@click.option("--new-edges", required=True, type=click.Path(exists=True))
@click.option("--new-nodes", required=True, type=click.Path(exists=True))
@click.option("--tolerance-m", default=0.01, show_default=True)
@click.option("--report", type=click.Path())
def main(old_edges, old_nodes, new_edges, new_nodes, tolerance_m, report):
    result = {
        "edges": compare_edges(old_edges, new_edges, tolerance_m),
        "nodes": compare_nodes(old_nodes, new_nodes),
    }
    text = json.dumps(result, indent=2, ensure_ascii=False)
    print(text)
    if report:
        Path(report).parent.mkdir(parents=True, exist_ok=True)
        Path(report).write_text(text + "\n")
    edges, nodes = result["edges"], result["nodes"]
    failed = (
        edges["only_old"] or edges["only_new"] or edges["column_mismatches"]
        or edges["length_beyond_tolerance"]
        or edges["geometry"]["mismatches_beyond_repeated_vertices"]
        or nodes["only_old"] or nodes["only_new"] or nodes["geometry_mismatches"]
    )
    raise SystemExit(1 if failed else 0)


if __name__ == "__main__":
    main()

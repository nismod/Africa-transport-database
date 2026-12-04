"""Report corridor waypoint connectivity without inventing links between OSM components.

Each waypoint pair (workbook row) is snapped to its nearest road node at both
ends. A pair passes only if both ends snap within ``--max-snap-m`` (geodesic),
the ends snap to different nodes, and both nodes are in the same network
component. Counting only unreachable pairs hides legs whose ends snap tens of
kilometres away (the corridor road is absent there) or to one node.

Writes a JSON summary and a per-leg CSV. With ``--strict`` the exit status is
non-zero when any primary-corridor leg fails.
"""

import json
import sys
from pathlib import Path

import click
import geopandas as gpd
import pandas as pd
import pyarrow.parquet as pq
from pyproj import Geod

from aftdb.corridors import exclude_rows

GEOD = Geod(ellps="WGS84")
CORRIDORS = ("primary", "Lobito", "MDG", "NS", "TA", "TSH")


def snap(points, nodes):
    """Nearest node for each point, with geodesic snap distance in metres."""
    nearest = gpd.sjoin_nearest(points.to_crs(3395), nodes.to_crs(3395), how="left")
    nearest = (
        nearest.reset_index()
        .sort_values(["index", "id"])
        .drop_duplicates("index")
        .sort_values("index")
        .reset_index(drop=True)
    )
    node_points = nodes.set_index("id").geometry.to_crs(4326)
    targets = node_points.loc[nearest.id]
    _, _, distance = GEOD.inv(
        points.geometry.x.values,
        points.geometry.y.values,
        targets.x.values,
        targets.y.values,
    )
    nearest["snap_distance_m"] = distance
    return nearest


def classify(row, max_snap_m):
    if max(row.source_snap_distance_m, row.target_snap_distance_m) > max_snap_m:
        return "far_snap"
    if row.source_id == row.target_id:
        return "same_node"
    if row.source_component != row.target_component:
        return "unreachable"
    return "ok"


@click.command()
@click.option(
    "--waypoints-dir",
    default="incoming/opsis_aftdb_preparation/corridors",
    type=click.Path(exists=True),
)
@click.option("--infrastructure", default="data/infrastructure", type=click.Path())
@click.option("--max-snap-m", default=2000.0, show_default=True)
@click.option("--output-json", default="results/road-corridor-connectivity.json")
@click.option("--output-legs", default="results/road-corridor-legs.csv")
@click.option("--authored-edits", default="manual_edits/authored_edits.json")
@click.option("--strict", is_flag=True, help="Exit 1 if a primary leg fails.")
def main(
    waypoints_dir,
    infrastructure,
    max_snap_m,
    output_json,
    output_legs,
    authored_edits,
    strict,
):
    root = Path(waypoints_dir)
    infrastructure = Path(infrastructure)
    exclusions = json.loads(Path(authored_edits).read_text()).get(
        "road_corridor_exclusions", []
    )
    reports = {}
    legs = []
    for name in CORRIDORS:
        suffix = "withcorridors" if name == "primary" else f"PROVA_{name}_corridor"
        nodes = gpd.read_parquet(
            infrastructure / f"africa_roads_nodes_{suffix}.geoparquet",
            columns=["id", "component", "geometry"],
        )
        workbook = (
            "road_corridors.xlsx" if name == "primary" else f"{name}_corridor.xlsx"
        )
        waypoints = exclude_rows(pd.read_excel(root / workbook), exclusions, workbook)
        ends = {}
        for endpoint in ("start", "end"):
            points = gpd.GeoDataFrame(
                geometry=gpd.points_from_xy(
                    waypoints[f"{endpoint}_longitude"],
                    waypoints[f"{endpoint}_latitude"],
                ),
                crs=4326,
            )
            ends[endpoint] = snap(points, nodes).set_index(waypoints.index)
        source, target = ends["start"], ends["end"]
        frame = pd.DataFrame(
            {
                "corridor_set": name,
                "workbook_row": waypoints.index + 2,
                "corridor_name": waypoints["corridor_name"],
                "start_location": waypoints["start_location"].astype(str),
                "end_location": waypoints["end_location"].astype(str),
                "source_id": source.id,
                "target_id": target.id,
                "source_component": source.component,
                "target_component": target.component,
                "source_snap_distance_m": source.snap_distance_m.round(1),
                "target_snap_distance_m": target.snap_distance_m.round(1),
            }
        )
        frame["status"] = frame.apply(classify, axis=1, max_snap_m=max_snap_m)
        legs.append(frame)
        counts = frame.status.value_counts()
        reports[name] = {
            "waypoint_pairs": len(frame),
            "ok_pairs": int(counts.get("ok", 0)),
            "same_node_pairs": int(counts.get("same_node", 0)),
            "far_snap_pairs": int(counts.get("far_snap", 0)),
            "unreachable_pairs": int(counts.get("unreachable", 0)),
            "failed_rows": frame.loc[frame.status != "ok", "workbook_row"].tolist(),
        }
        print(f"{name}: {counts.to_dict()}", flush=True)
    legs = pd.concat(legs, ignore_index=True)
    final_nodes = infrastructure / "africa_roads_nodes_FINAL.geoparquet"
    if final_nodes.exists():
        table = pq.read_table(final_nodes, columns=["id", "component"])
        components = dict(zip(table["id"].to_pylist(), table["component"].to_pylist()))
        legs["connected_in_final"] = [
            components.get(a) is not None and components.get(a) == components.get(b)
            for a, b in zip(legs.source_id, legs.target_id)
        ]
    report = {"max_snap_m": max_snap_m, "corridors": reports}
    Path(output_json).parent.mkdir(parents=True, exist_ok=True)
    Path(output_json).write_text(json.dumps(report, indent=2) + "\n")
    legs.to_csv(output_legs, index=False)
    if strict and reports["primary"]["failed_rows"]:
        sys.exit(1)


if __name__ == "__main__":
    main()

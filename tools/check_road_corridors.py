"""Report waypoint connectivity without inventing links between OSM components."""

import json
from pathlib import Path

import geopandas as gpd
import pandas as pd
import pyarrow.parquet as pq


def main():
    root = Path("incoming/opsis_aftdb_preparation/corridors")
    infrastructure = Path("data/infrastructure")
    reports = {}
    for name in ("primary", "Lobito", "MDG", "NS", "TA", "TSH"):
        suffix = "withcorridors" if name == "primary" else f"PROVA_{name}_corridor"
        nodes = gpd.read_parquet(
            infrastructure / f"africa_roads_nodes_{suffix}.geoparquet",
            columns=["id", "component", "geometry"],
        ).to_crs(3395)
        workbook = (
            "road_corridors.xlsx" if name == "primary" else f"{name}_corridor.xlsx"
        )
        waypoints = pd.read_excel(root / workbook)
        snaps = []
        for endpoint in ("start", "end"):
            points = gpd.GeoDataFrame(
                geometry=gpd.points_from_xy(
                    waypoints[f"{endpoint}_longitude"],
                    waypoints[f"{endpoint}_latitude"],
                ),
                crs=4326,
            ).to_crs(3395)
            nearest = gpd.sjoin_nearest(
                points, nodes, how="left", distance_col="snap_distance_m"
            ).reset_index()
            snaps.append(
                nearest.sort_values(["index", "id"])
                .drop_duplicates("index")
                .sort_values("index")
                .reset_index(drop=True)
            )
        source, target = snaps
        connected = source.component.eq(target.component)
        gaps = []
        for index in waypoints.index[~connected]:
            gaps.append(
                {
                    "workbook_row": int(index) + 2,
                    "corridor_name": waypoints.loc[index, "corridor_name"],
                    "start_location": str(waypoints.loc[index, "start_location"]),
                    "end_location": str(waypoints.loc[index, "end_location"]),
                    "source_id": source.loc[index, "id"],
                    "target_id": target.loc[index, "id"],
                    "source_snap_distance_m": float(
                        source.loc[index, "snap_distance_m"]
                    ),
                    "target_snap_distance_m": float(
                        target.loc[index, "snap_distance_m"]
                    ),
                }
            )
        reports[name] = {
            "waypoint_pairs": len(waypoints),
            "connected_pairs": int(connected.sum()),
            "same_node_pairs": int(source.id.eq(target.id).sum()),
            "unreachable_pairs": gaps,
        }
        print(
            f"{name}: {int(connected.sum())}/{len(waypoints)} pairs connected",
            flush=True,
        )
    final_nodes = infrastructure / "africa_roads_nodes_FINAL.geoparquet"
    if final_nodes.exists():
        table = pq.read_table(final_nodes, columns=["id", "component"])
        components = dict(zip(table["id"].to_pylist(), table["component"].to_pylist()))
        for gap in reports["primary"]["unreachable_pairs"]:
            a, b = components.get(gap["source_id"]), components.get(gap["target_id"])
            gap["connected_after_supplementary_merge"] = a is not None and a == b
    Path("results/road-corridor-connectivity.json").write_text(
        json.dumps(reports, indent=2) + "\n"
    )


if __name__ == "__main__":
    main()

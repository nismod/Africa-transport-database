"""Public-API reproducer: equal-measure cuts depend on node-table order.

The source visits IDs 10 -> 8 -> 6 -> 4. The first three share XY, so both
named cuts have measure zero. After zero-length pieces are discarded, the
positive segment should start at the last visited node (6), independently of
the order of rows in the nodes table. Use --assert-fixed to test a remedy.
"""

import argparse
import json
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import snkit
from shapely.geometry import LineString, Point


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--assert-fixed", action="store_true")
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("results/snkit-commit-evaluation/equal-measure-reproducer.json"),
    )
    args = parser.parse_args()
    observations = []
    for order in ([10, 8, 6, 4, 20], [6, 20, 10, 8, 4]):
        xy = {10: (0, 0), 8: (0, 0), 6: (0, 0), 4: (1, 0), 20: (0, 1)}
        nodes = gpd.GeoDataFrame(
            {"id": np.asarray(order, dtype="uint64")},
            geometry=[Point(xy[i]) for i in order],
            crs=3395,
        )
        edges = gpd.GeoDataFrame(
            {"id": [10], "from_id": [10], "to_id": [4]},
            geometry=[LineString([(0, 0), (0, 0), (0, 0), (1, 0)])],
            crs=3395,
        )
        network = snkit.from_topology(nodes, edges)
        result = snkit.split_edges(
            network,
            pd.DataFrame({"edge": [10, 10], "measure": [0.0, 0.0], "node": [8, 6]}),
        )
        positive = result.edges.loc[result.edges.length > 0]
        observations.append(
            {
                "node_table_order": order,
                "positive_from_ids": [int(i) for i in positive.from_id],
                "expected_positive_from_ids": [6],
            }
        )
    resolved = all(r["positive_from_ids"] == [6] for r in observations)
    report = {
        "resolved": resolved,
        "observations": observations,
        "requested_capability": "Preserve source cut occurrence/order, e.g. public vertex-index locations or explicit tie ordering; otherwise reject ambiguous equal-measure named cuts.",
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))
    if args.assert_fixed:
        assert resolved, "Equal-measure named cuts remain dependent on node-table order"


if __name__ == "__main__":
    main()

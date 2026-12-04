"""Stream a road-only OSM extract into topology-aware GeoParquet files."""

import json
import multiprocessing
import os
import shutil
from collections import deque
from pathlib import Path

import click
import geopandas as gpd
import numpy as np
import osmium
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import snkit
from pyproj import CRS
from shapely import points, to_wkb
from shapely.geometry import LineString

from aftdb.osm import ReferenceCounter
from aftdb.utils import geodesic_lengths


def geo_schema(fields, geometry_type):
    return pa.schema(
        [*fields, ("geometry", pa.binary())],
        metadata={
            b"geo": json.dumps(
                {
                    "version": "1.0.0",
                    "primary_column": "geometry",
                    "columns": {
                        "geometry": {
                            "encoding": "WKB",
                            "geometry_types": [geometry_type],
                            "crs": CRS(4326).to_json_dict(),
                        }
                    },
                }
            ).encode()
        },
    )


NODE_SCHEMA = geo_schema([("id", pa.string()), ("iso_a3", pa.string())], "Point")
EDGE_SCHEMA = geo_schema(
    [
        ("id", pa.string()),
        ("from_id", pa.string()),
        ("to_id", pa.string()),
        ("osm_way_id", pa.int64()),
        ("segment_id", pa.int32()),
        ("from_iso_a3", pa.string()),
        ("to_iso_a3", pa.string()),
        ("tag_highway", pa.string()),
        ("tag_surface", pa.string()),
        ("tag_bridge", pa.string()),
        ("tag_maxspeed", pa.string()),
        ("tag_lanes", pa.string()),
        ("bridge", pa.bool_()),
        ("paved", pa.bool_()),
        ("material", pa.string()),
        ("lanes", pa.int32()),
        ("asset_type", pa.string()),
        ("length_m", pa.float64()),
    ],
    "LineString",
)

# Initialized once per process. Spawn avoids inheriting native Rayon threads;
# workers do not inherit the large pyosmium location index.
_SHARED = None
_COUNTRIES = None
_COUNTRIES_M = None


def initialize_worker(countries, shared):
    global _SHARED, _COUNTRIES, _COUNTRIES_M
    os.environ.setdefault("RAYON_NUM_THREADS", "1")
    # Keep the Parquet int64 representation, rather than millions of Python
    # integers in a GC-traversed frozenset. It is also much smaller to send
    # to native-safe spawned workers.
    _SHARED = np.asarray(
        shared if isinstance(shared, np.ndarray) else sorted(shared), dtype="int64"
    )
    if len(_SHARED) > 1 and np.any(_SHARED[:-1] > _SHARED[1:]):
        _SHARED = np.sort(_SHARED)
    _SHARED.flags.writeable = False
    _COUNTRIES = (
        gpd.read_file(countries)[["ADM0_A3", "geometry"]]
        .rename(columns={"ADM0_A3": "iso_a3"})
        .to_crs(4326)
    )
    _COUNTRIES_M = _COUNTRIES.to_crs(3395)


def convert_batch(ways):
    """Adapt ordered OSM references to snkit's named-node split operation.

    The source determines *where* and *which node* to cut; snkit owns the
    topology and geometry edit. No spatial inference joins coincident IDs.
    """
    rows, coordinates, cuts = [], {}, []
    for way_id, nodes, tags in ways:
        xy = np.asarray([(lon, lat) for _, lon, lat in nodes], dtype=float)
        # snkit locations are distances in the input CRS. Prefix measures
        # distinguish repeated visits to one coordinate on a looping way.
        measure = np.r_[0.0, np.hypot(*np.diff(xy, axis=0).T).cumsum()]
        if measure[-1] == 0:
            continue
        refs = np.fromiter((node[0] for node in nodes), dtype="int64", count=len(nodes))
        positions = np.searchsorted(_SHARED, refs)
        present = positions < len(_SHARED)
        present[present] = _SHARED[positions[present]] == refs[present]
        present[0] = present[-1] = True
        for position, (ref, lon, lat) in enumerate(nodes):
            if present[position]:
                coordinates[ref] = (lon, lat)
                if 0 < position < len(nodes) - 1:
                    cuts.append(
                        {"edge": way_id, "measure": measure[position], "node": ref}
                    )
        highway = tags["highway"].removesuffix("_link")
        surface, bridge = tags["surface"], tags["bridge"]
        paved = surface in {"asphalt", "concrete", "paved"} or (
            not surface and highway in {"motorway", "trunk", "primary"}
        )
        default_lanes = 2 if highway in {"motorway", "trunk", "primary"} else 1
        try:
            lanes = max(1, int(tags["lanes"] or ""))
            if lanes > 2**31 - 1:
                lanes = default_lanes
        except ValueError:
            lanes = default_lanes
        rows.append(
            {
                "id": way_id,
                "from_id": nodes[0][0],
                "to_id": nodes[-1][0],
                "osm_way_id": way_id,
                "tag_highway": highway,
                "tag_surface": surface,
                "tag_bridge": bridge,
                "tag_maxspeed": tags["maxspeed"],
                "tag_lanes": tags["lanes"],
                "bridge": bridge == "yes",
                "paved": paved,
                "material": "asphalt"
                if paved and surface in {None, "paved"}
                else (surface or "gravel"),
                "lanes": lanes,
                "asset_type": "road_bridge"
                if bridge == "yes"
                else ("road_paved" if paved else "road_unpaved"),
                "geometry": LineString(xy),
            }
        )
    if not rows:
        return [], []
    references = list(coordinates)
    source_nodes = gpd.GeoDataFrame(
        {"id": np.asarray(references, dtype="uint64")},
        geometry=points(list(coordinates.values())),
        crs=4326,
    )
    network = snkit.from_topology(
        source_nodes, gpd.GeoDataFrame(rows, geometry="geometry", crs=4326)
    )
    if cuts:
        locations = pd.DataFrame(cuts)
        # Equal measures cannot encode the source order of distinct refs on
        # zero-length coordinate runs. snkit currently breaks these ties by
        # internal node position, which can depend on other ways in the batch.
        # Refuse ambiguous input until its public cut API can carry vertex
        # occurrence/order; never fall back to a second local splitter.
        ambiguous = locations.groupby(["edge", "measure"], sort=False).node.nunique()
        if (ambiguous > 1).any():
            ways = sorted({int(edge) for edge, _ in ambiguous.index[ambiguous > 1]})
            raise ValueError(
                f"snkit cannot safely order equal-measure OSM cuts for ways {ways[:10]}; "
                "source vertex/order support is required (see snkit equal-measure reproducer)"
            )
        network = snkit.split_edges(network, locations)
    edges = network.edges.copy()
    edges["length_m"] = geodesic_lengths(edges.geometry)
    edges = edges.loc[edges.length_m > 0].copy()
    if edges.empty:
        return [], []
    edges["segment_id"] = edges.groupby("osm_way_id", sort=False).cumcount()
    edges["id"] = (
        "road_w" + edges.osm_way_id.astype(str) + "_" + edges.segment_id.astype(str)
    )
    needed = set(edges.from_id) | set(edges.to_id)
    frame = source_nodes.loc[source_nodes.id.isin(needed)].rename(columns={"id": "ref"})
    references = frame.ref.tolist()
    point_geometry = frame.geometry.array
    matched = gpd.sjoin(frame, _COUNTRIES, how="left", predicate="within")
    missing = frame.loc[~frame.ref.isin(matched.loc[matched.iso_a3.notna(), "ref"])]
    if not missing.empty:
        nearest = gpd.sjoin_nearest(missing.to_crs(3395), _COUNTRIES_M, how="left")
        matched = pd.concat(
            [
                matched.loc[matched.iso_a3.notna(), ["ref", "iso_a3"]],
                nearest[["ref", "iso_a3"]],
            ]
        )
    country = (
        matched.sort_values(["ref", "iso_a3"])
        .drop_duplicates("ref")
        .set_index("ref")
        .iso_a3.to_dict()
    )
    output_nodes = [
        {"ref": ref, "id": f"road_n{ref}", "iso_a3": country[ref], "geometry": wkb}
        for ref, wkb in zip(references, to_wkb(point_geometry))
    ]
    edges["from_iso_a3"] = edges.from_id.map(country)
    edges["to_iso_a3"] = edges.to_id.map(country)
    edges["from_id"] = "road_n" + edges.from_id.astype(str)
    edges["to_id"] = "road_n" + edges.to_id.astype(str)
    records = pd.DataFrame(edges)
    records["geometry"] = to_wkb(edges.geometry.array)
    return records.to_dict("records"), output_nodes


class NetworkWriter(osmium.SimpleHandler):
    def __init__(self, countries, shared, edges, nodes, processes):
        super().__init__()
        self.processes = processes
        self.pool = None
        if processes > 1:
            self.pool = multiprocessing.get_context("spawn").Pool(
                processes, initializer=initialize_worker, initargs=(countries, shared)
            )
        else:
            initialize_worker(countries, shared)
        self.edge_path = Path(edges)
        self.edge_writer = pq.ParquetWriter(edges, EDGE_SCHEMA, compression="zstd")
        self.node_writer = pq.ParquetWriter(nodes, NODE_SCHEMA, compression="zstd")
        self.batch, self.pending = [], deque()
        self.batch_nodes = 0
        self.written_nodes = set()
        self.edge_count = self.way_count = 0

    def way(self, way):
        if not way.tags.get("highway") or len(way.nodes) < 2:
            return
        nodes = [(node.ref, node.lon, node.lat) for node in way.nodes]
        tags = {
            key: way.tags.get(key)
            for key in ("highway", "surface", "bridge", "maxspeed", "lanes")
        }
        self.batch.append((way.id, nodes, tags))
        self.batch_nodes += len(nodes)
        self.way_count += 1
        if len(self.batch) >= 5000 or self.batch_nodes >= 150_000:
            self.submit()

    def submit(self):
        if not self.batch:
            return
        if self.pool:
            self.pending.append(self.pool.apply_async(convert_batch, (self.batch,)))
            if len(self.pending) >= 2 * self.processes:
                self.write(self.pending.popleft().get())
        else:
            self.write(convert_batch(self.batch))
        self.batch, self.batch_nodes = [], 0

    def write(self, result):
        edges, nodes = result
        if not edges:
            return
        if shutil.disk_usage(self.edge_path.parent).free < 10 * 1024**3:
            raise RuntimeError(
                "Less than 10 GiB free; stopping before writing more road data"
            )
        fresh = []
        for node in nodes:
            ref = node.pop("ref")
            if ref not in self.written_nodes:
                self.written_nodes.add(ref)
                fresh.append(node)
        self.edge_writer.write_table(pa.Table.from_pylist(edges, schema=EDGE_SCHEMA))
        if fresh:
            self.node_writer.write_table(
                pa.Table.from_pylist(fresh, schema=NODE_SCHEMA)
            )
        previous = self.edge_count
        self.edge_count += len(edges)
        if self.edge_count // 100_000 != previous // 100_000:
            print(
                f"Wrote {self.edge_count:,} edges and {len(self.written_nodes):,} nodes; read {self.way_count:,} ways",
                flush=True,
            )

    def finish(self):
        self.submit()
        while self.pending:
            self.write(self.pending.popleft().get())
        if not self.edge_count:
            raise click.ClickException("No roads in the input extract")
        print(
            f"Completed {self.way_count:,} ways: {self.edge_count:,} edges and {len(self.written_nodes):,} nodes",
            flush=True,
        )

    def close(self):
        if self.pool:
            self.pool.terminate()
            self.pool.join()
        self.edge_writer.close()
        self.node_writer.close()


@click.command()
@click.option("--pbf", required=True, type=click.Path(exists=True))
@click.option("--countries", required=True, type=click.Path(exists=True))
@click.option("--references", type=click.Path(exists=True))
@click.option("--processes", default=1, type=click.IntRange(1, 16), show_default=True)
@click.option("--output-edges", required=True, type=click.Path())
@click.option("--output-nodes", required=True, type=click.Path())
def main(pbf, countries, references, processes, output_edges, output_nodes):
    """Split ways at shared OSM nodes; preserve grade-separated crossings."""
    if references:
        shared = (
            pq.read_table(references, use_threads=False)["osm_node_id"]
            .combine_chunks()
            .to_numpy()
        )
    else:
        counter = ReferenceCounter()
        counter.apply_file(pbf)
        shared = np.asarray(
            sorted(ref for ref, count in counter.references.items() if count > 1),
            dtype="int64",
        )
        del counter
    for output in (output_edges, output_nodes):
        Path(output).parent.mkdir(parents=True, exist_ok=True)
    writer = NetworkWriter(countries, shared, output_edges, output_nodes, processes)
    try:
        writer.apply_file(pbf, locations=True, idx="flex_mem")
        writer.finish()
    finally:
        writer.close()


if __name__ == "__main__":
    main()

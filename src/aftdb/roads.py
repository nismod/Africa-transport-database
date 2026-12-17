"""The published road schema, shared by the core and minor layers.

Both layers have the same columns and Arrow types, so the partitioned
datasets (``africa_roads_edges/layer=core|minor``) read as one table. Minor
edges leave the network-derived columns (component, corridor_name,
access_for) and the cost columns null. Both carry the Planet surface columns
(aftdb.surface) and the terrain metrics (aftdb.terrain).
"""

import json

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import shapely

from aftdb.costs import cost_columns
from aftdb.terrain import COLUMNS as TERRAIN_COLUMNS

COST_COLUMNS = cost_columns(["replacement", "upgrade", "maintenance"])

_STRING, _FLOAT, _INT = pa.string(), pa.float64(), pa.int64()
EDGE_FIELDS = [
    ("id", _STRING), ("from_id", _STRING), ("to_id", _STRING), ("from_iso3", _STRING),
    ("to_iso3", _STRING), ("component", _INT), ("border_road", _INT),
    ("corridor_name", _STRING), ("access_for", _STRING), ("length_m", _FLOAT),
    ("osm_way_id", _INT), ("tag_highway", _STRING), ("tag_surface", _STRING),
    ("tag_bridge", _STRING), ("tag_maxspeed", _FLOAT), ("tag_lanes", _FLOAT),
    ("bridge", pa.bool_()), ("paved", pa.bool_()), ("material", _STRING),
    ("lanes", pa.int32()), ("asset_type", _STRING), ("surface_source", _STRING),
    ("planet_surface_2024", _STRING), ("planet_surface_2020", _STRING),
    ("planet_width_class", _INT),
    *((c, pa.float32()) for c in TERRAIN_COLUMNS),
    *((c, _FLOAT) for c in COST_COLUMNS),
    ("source", _STRING), ("geometry", pa.binary()),
]
NODE_FIELDS = [
    ("id", _STRING), ("iso3", _STRING), ("component", _INT), ("source", _STRING),
    ("geometry", pa.binary()),
]


def _schema(fields, geometry_type):
    geo = {
        "version": "1.0.0",
        "primary_column": "geometry",
        # No "crs": GeoParquet's default, OGC:CRS84 (lon/lat WGS84).
        "columns": {"geometry": {"encoding": "WKB", "geometry_types": [geometry_type]}},
    }
    return pa.schema(fields, metadata={b"geo": json.dumps(geo).encode()})


EDGE_SCHEMA = _schema(EDGE_FIELDS, "LineString")
NODE_SCHEMA = _schema(NODE_FIELDS, "Point")
EDGE_COLUMNS = [name for name, _ in EDGE_FIELDS]
NODE_COLUMNS = [name for name, _ in NODE_FIELDS]

CORRIDOR_SOURCES = [
    "AfDB. Cross-border Road Corridors: The Quest to Integrate Africa.(2019)",
    "Expanding Market Access in Africa and Nurturing Continental Integration. (2023).",
    "Tripartite Transport and Transit Facilitation Programme (TTTFP). https://tttfp.org/corridors/all-corridors/ (2019).",
]


def osm_source(osm_snapshot):
    return (
        f"OpenStreetMap contributors. OSM planet snapshot {osm_snapshot}. "
        "https://planet.openstreetmap.org/"
    )


def tidy_edges(edges, osm_snapshot):
    """Topology edges (GeoDataFrame) in the published schema; absent columns null."""
    edges = edges.rename(columns={"from_iso_a3": "from_iso3", "to_iso_a3": "to_iso3"})
    # Numeric tag fields as published; text values (e.g. "signals", "2;3")
    # remain in OpenStreetMap.
    edges["tag_maxspeed"] = pd.to_numeric(edges["tag_maxspeed"], errors="coerce")
    lanes = pd.to_numeric(edges["tag_lanes"], errors="coerce")
    edges["tag_lanes"] = lanes.where(lanes.mod(1).eq(0))
    edges["border_road"] = (edges.from_iso3 != edges.to_iso3).astype("int64")
    osm = osm_source(osm_snapshot)
    other = str([osm, "Modelled"])
    if "corridor_name" in edges:
        corridor = str(CORRIDOR_SOURCES + [osm, "Modelled"])
        edges["source"] = np.where(edges.corridor_name.notna(), corridor, other)
    else:
        edges["source"] = other
    for name, kind in EDGE_FIELDS:
        if name not in edges:
            floating = kind in (_FLOAT, pa.float32())
            edges[name] = pd.Series(
                np.nan if floating else None, index=edges.index,
                dtype="float64" if floating else ("Int64" if kind == _INT else object),
            )
    return edges[EDGE_COLUMNS]


def add_attributes(edges, planet, terrain):
    """Planet surface columns (with the surface fill) and terrain metrics.

    ``terrain`` is a DataFrame with ``id`` and the terrain columns, or None.
    """
    from aftdb.surface import add_surface

    edges = add_surface(edges, planet)
    if terrain is not None:
        values = terrain.set_index("id").reindex(edges.id)
        for name in TERRAIN_COLUMNS:
            edges[name] = values[name].to_numpy()
    return edges


def tidy_nodes(nodes, osm_snapshot):
    nodes = nodes.rename(columns={"iso_a3": "iso3"})
    nodes["source"] = str([osm_source(osm_snapshot), "Modelled"])
    if "component" not in nodes:
        nodes["component"] = pd.Series(pd.NA, index=nodes.index, dtype="Int64")
    return nodes[NODE_COLUMNS]


def to_table(frame, schema):
    """A GeoDataFrame as an Arrow table with ``schema`` (WKB geometry)."""
    data = pd.DataFrame(frame.drop(columns="geometry"))
    data["geometry"] = shapely.to_wkb(frame.geometry.values)
    for name in data.columns:
        if schema.field(name).type == _INT and data[name].dtype == object:
            data[name] = data[name].astype("Int64")
    return pa.Table.from_pandas(data, schema=schema, preserve_index=False)


def write_geoparquet(frame, path, schema):
    pq.write_table(to_table(frame, schema), path, compression="zstd")

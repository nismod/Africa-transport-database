# road_topology

Builds the routable road topology from the filtered OSM roads extract
(`incoming/osm/africa-roads-<snapshot>.osm.pbf`). It is a C++ port of
`scripts/preprocess/osm_road_network.py` (pyosmium + snkit) with the same
output, edge for edge:

- A node referenced more than once by road ways (by two ways, or twice by
  one) is shared. Each way is cut at its interior shared nodes; way ends are
  always nodes.
- Pieces of zero geodesic length are dropped. The rest are numbered along
  the way: edge `road_w<way>_<n>`, end nodes `road_n<ref>`.
- Lengths are geodesic (WGS84, PROJ's geodesic routines, as in pyproj).
- Tags and derived attributes (`paved`, `material`, `lanes`, `asset_type`)
  follow the Python script.

It writes GeoParquet edges and nodes with null country codes.
`scripts/preprocess/road_topology_countries.py` then adds ISO3 codes with
`aftdb.boundaries.assign_iso3`, the same country lookup every other mode uses,
and sorts edges by `(from_iso_a3, to_iso_a3)` and nodes by `iso_a3`, in row
groups of about a million rows.

## Build

The tool is compiled outside Snakemake, in its own environment:

```sh
micromamba create -f tools/road_topology/environment.yml   # env: aftdb-cpp
micromamba run -n aftdb-cpp cmake -S tools/road_topology -B tools/road_topology/build -G Ninja
micromamba run -n aftdb-cpp cmake --build tools/road_topology/build
```

## Run

```sh
tools/road_topology/build/road_topology ROADS.osm.pbf EDGES.parquet NODES.parquet
python scripts/preprocess/road_topology_countries.py --edges EDGES.parquet \
    --nodes NODES.parquet --countries data/boundaries/africa_adm0.gpkg \
    --output-edges OUT_EDGES.parquet --output-nodes OUT_NODES.parquet
```

## Check against the Python build

```sh
python tools/compare_road_topology.py --old-edges PY_EDGES --old-nodes PY_NODES \
    --new-edges CPP_EDGES --new-nodes CPP_NODES --report results/road-topology-comparison.json
```

It exits non-zero if any edge ID, end node, tag, length (beyond 1 cm),
geometry or node differs.

Three derived attributes now differ from the retired Python build on purpose:
`surface=unpaved` gives material `gravel` (it was `unpaved`, which has no cost
rate), and a `lanes` tag over 8 falls back to the class default (Python took
the previous row's value). `paved` follows HeiGIT's paved grouping of surface
values (paving_stones, sett, cobblestone, chipseal, ... are paved; Python
counted only asphalt, concrete and paved). Expect `material`, `lanes` and
`paved` differences only.

The Snakemake rule `road_topology` runs both steps; it uses the binary at
`tools/road_topology/build/road_topology`, or `road_topology_bin` in
`config.json`, and stops with an error if the binary is missing.

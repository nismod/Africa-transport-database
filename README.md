# The African Transport Systems Database  - a geospatial database of multi-modal connected networks

We present the first comprehensive geolocated multi-modal transport database for
the whole continent of Africa, the **African Transport Systems Database
(AfTS-Db)**, including road, rail, aviation, maritime and inland waterway
networks. To do so, we created and standardized asset and network data across
all transport modes, including inter-modal connections, attributes of road and
rail corridors and estimated annual statistics for airports and ports.

The African Transport Systems Database includes:
- airports including their airline routes
- maritime ports and their connections with each other
- inland ports and docking sites with river and lake connections
- railway stations connected across rail lines
- roads mainly comprised of all motorways, trunk roads, primary and secondary
  routes across Africa and some local roads that connect to other transport
  modes

The AfTS-Db provides key information for transport planning, resilience
assessments, asset management and development of transport models and
applications. Furthermore, we expect the data will also be of relevance for
environmental, health, social and economic studies.

The data description paper is published in Scientific Data at
[DOI:10.1038/s41597-025-06483-7](https://doi.org/10.1038/s41597-025-06483-7)

> Colombo, S., Pant, R., Young, M. et al. The African Transport Systems Database
> - a geospatial database of multi-modal connected networks. Sci Data 13, 166
> (2026). https://doi.org/10.1038/s41597-025-06483-7

The data record is on Zenodo at
[DOI:10.5281/zenodo.15527231](https://doi.org/10.5281/zenodo.15527231)

> Colombo, S., Pant, R., Young, M., Thomas, F., Russell, T., Verschuur, J., &
> Hall, J. W. (2025). The African Transport Systems Database - a geospatial
> database of multi-modal connected networks [Data set]. Zenodo.
> https://doi.org/10.5281/zenodo.15527231


This GitHub folder contains the scripts that have been used to create the
database, of particular importance the road network creation and the multimodal
edges creation ones.

The codes for operationalization for downloading and creating network
representations from OSM raw data, via the Open-Gira repository, are available
here: https://github.com/nismod/open-gira. Further Open-Gira documentation is
provided here:
https://nismod.github.io/open-gira/user-guide/usage/network-creation/road.html
and
https://nismod.github.io/open-gira/user-guide/usage/network-creation/rail.html.

The spatially explicit, harmonized AfTS-Db is publicly available and can be
explored [here](https://zenodo.org/uploads/17593244). These files can be easily
accessed, visualized, and manipulated using standard GIS applications such as
QGIS or ArcGIS.

This research has been supported by the **Climate Compatible Growth (CCG)**
program funded by the UK Foreign, Commonwealth and Development Office
([FCDO](https://devtracker.fcdo.gov.uk/programme/GB-GOV-1-300125/summary)).

## Workflow

The workflow is split into stages, one rule file per stage:

1. `rules/download.smk`: fetch the incoming data that can be fetched
2. `rules/process.smk`: build the database from the incoming data
3. `rules/validate.smk`: compare the database against reference datasets
4. `rules/plot.smk`: map and chart the finished database
5. `rules/package.smk`: assemble the local Zenodo package

The contents of `workflow_tree.txt` show the files read and written by the
entire workflow. Regenerate it after changing any rule:

```bash
python tools/workflow_tree.py --output workflow_tree.txt
```

All the scripts used to create the datasets are called by the workflow rules,
can be found in [`./scripts `](./scripts).

These scripts are particularly important to creating the database:
- [road_selection.py](./scripts/preprocess/road_selection.py)
- [multi_modal_edges_creation.py](./scripts/preprocess/multi_modal_edges_creation.py)

### Road network creation

1. `filter_osm_roads` keeps the 13 highway classes (and their link roads) from
   the Africa OSM extract.
2. `road_topology` runs the C++ tool in `tools/road_topology`, which cuts every
   road way at the nodes it shares with other ways, then adds country codes
   (`road_topology_countries.py`). This full topology is sorted by country.
3. `road_selection` selects the core network: motorway to tertiary roads, the
   whole road network of the small island groups flagged `full_road_network`
   in `africa_scope.json`, and the shortest path over the full topology from
   every city, port, airport and rail station to those roads.
4. `facility_access` adds the access roads of airports and ports.
5. `road_corridors` routes the corridor waypoints of all six corridor
   workbooks on the full topology and adds the routes.
6. `glo30_slope` derives slope tiles once from the Copernicus GLO-30 DEM (all
   tiles in a box around Africa; Horn, with borders from neighbouring tiles);
   `road_terrain` splits every topology edge at the DEM cells (nismod-snail)
   and computes length-weighted slope (mean, 95th
   percentile, max), elevation range, end elevations, end-to-end gradient,
   along-road grade over 150 m windows (p95, max) and roadside slope at right
   angles to the road, from the road to 50 m out, on its left and right facing
   from `from_id` to `to_id` (mean, 5th and 95th percentiles).
7. `road_core` joins the HeiGIT Planet Road Surface classes (by OSM way), fills
   missing OSM surface tags from Planet 2024, adds terrain, components and
   costs; `road_layers` writes the core and minor layers with the same columns.

Steps 3-5 each build one continent-wide graph (`aftdb.roadgraph`) and read
back only the rows they use.

The road network is published in two layers, as GeoParquet datasets
partitioned on `layer` (`africa_roads_edges/layer=core|minor`, and the same
for nodes). `core` is the network above (also shipped as
`africa_roads_network.gpkg`, as in v3); `minor` is every other edge and node
of the topology, with the same columns (network columns and costs null).
Appending minor to core gives the full routable network:

```python
import geopandas as gpd
core = gpd.read_parquet("africa_roads_edges/layer=core")
full = gpd.read_parquet("africa_roads_edges")  # both layers, with a layer column
```

The C++ tool is compiled outside Snakemake, in its own environment (see
`tools/road_topology/README.md`):

```bash
micromamba create -f tools/road_topology/environment.yml
micromamba run -n aftdb-cpp cmake -S tools/road_topology -B tools/road_topology/build -G Ninja
micromamba run -n aftdb-cpp cmake --build tools/road_topology/build
```

Set `road_topology_bin` in `config.json` to use a binary elsewhere.


### Multimodal links creation

The multimodal network creation constists of:

1. Input the different point location data from all the transport datasets:
   airports, maritime ports, inland ports, railway stations and points of
   interest, road nodes
2. Connect the different nodes to the ground transport network (road and rail
   nodes)
3. Differentiate the connection between freight transport (specific rail-road
   connection based on the facility specifics of the rail node) and general
   freight/passenger transport (the rest of the connections, if not specified)
4. The resulting dataset will include edges identified by unique IDs, along with
   references to the source and target nodes they connect, as well as details
   about the link and its usage (freigth or freight/transport)


## Development setup

The scripts are in the process of being developed into an open-source
[snakemake](https://snakemake.readthedocs.io/en/stable/) workflow. This aims to
improve the ease of re-running the scripts to reproduce and update dataset.

The repository comes with a `environment.yml` file describing the `conda` and
`PyPI` packages required to run the workflow. We recommend using
[micromamba](https://mamba.readthedocs.io/en/latest/user_guide/micromamba.html#micromamba)
to install and manage these packages.

Create the environment (once per machine):

```bash
micromamba env create -f environment.yml -y
```

Activate the environment (once per work session):

```bash
micromamba activate aftdb
```

Reinstall or update the environment (after adding or updating dependencies):

```bash
micromamba install -f environment.yml -y
```

### Lint and format

Use [ruff](https://docs.astral.sh/ruff/) to format and check scripts and source
code:

```bash
ruff format
ruff check
```

### Configure the data paths

Copy `config.template.json` to `config.json` and edit the four paths in it to
point at your local data directories. The workflow reads that file and passes
the resolved paths to the scripts, so the config is the single place where the
data directories are set. Relative paths are relative to the repository root,
which is where snakemake runs.

### Run the workflow

```bash
snakemake --dry-run                       # what would run, and why
snakemake --cores 1                       # build the published network layers
snakemake --cores 1 plot_roads_typology   # run a single rule or create an output file
snakemake --list                          # list each rule
```

The default target assembles the ten files from Zenodo record
[17861120 (v3)](https://zenodo.org/records/17861120) in `data/zenodo/next/`:
six network GeoPackages, `africa_airport_ourairport.gpkg`, two cost CSVs,
and `METADATA.xlsx`, plus the road datasets `africa_roads_edges/` and
`africa_roads_nodes/` (core and minor layers). The networks and cost tables come from the processing
rules. `METADATA.xlsx` is generated by `scripts/preprocess/build_metadata.py`
from the tracked v3 workbook: it corrects and extends the column dictionary
and adds Version, Scope and methods, Costs and Known limitations sheets
(set `package_metadata` in `config.json` to ship another workbook).
`tools/validate_package.py` fails when a shipped column is not in the
dictionary, so add a row in `build_metadata.py` with every new column. Using
updated inputs does not imply identical data or checksums to the historical
release.

### Method changes since v3

- **Scope.** `africa_scope.json` lists the countries and island parts added
  to Natural Earth's Africa (Mauritius, Seychelles, Saint Helena, Réunion,
  Mayotte, Canaries, Madeira, Ceuta, Melilla). All modes attribute countries
  with one boundary layer, `data/boundaries/africa_adm0.gpkg`.
- **Lengths.** Every `length_m` and maritime `distance_km` is WGS84
  geodesic; v3 used World Mercator, which overstates lengths by up to 18%.
  Snap thresholds are geodesic too, except the 6 km snkit snap of IWW ports
  and source-harmonisation matches in `ports_data_cleaning.py`.
- **Roads.** Tertiary roads are included, and the whole road network of the
  small island groups. Points of interest join the main roads by their
  shortest path. All six corridor workbooks are routed in one step on the full
  OSM topology; `results/road-corridor-routing.csv` and
  `tools/check_road_corridors.py` report each leg. The rest of the OSM road
  network ships as the minor layer.
- **Facility access.** Airports and ports are matched to OSM areas
  (`scripts/preprocess/facility_access.py`) and linked to every road that
  crosses the area boundary (or, if none does, every road within 250 m). Ports without an OSM area use the v3
  authored access points in `manual_edits/port_access_points.json`;
  mismatches are listed in `results/port-anchor-review.csv` with how to fix
  them. Airports and ports keep one rail link (nearest within 3 km).
- **Surface and terrain.** Roads without an OSM `surface` tag take Planet
  2024's paved/unpaved class where HeiGIT classify the way (motorway to
  secondary), before the class default; `surface_source` says which applied.
  `road_surface_comparison` compares OSM, Planet and Mapillary surfaces by
  country (`results/road-surface-comparison*.csv`). Every road edge has GLO-30
  terrain metrics (`terrain_*`).
- **Authored edits.** `manual_edits/authored_edits.json` holds guarded rail
  deletions, clips, statuses and connectors, record patches and corridor
  row exclusions. Remaining rail gaps are in `results/rail-connectivity-gaps.csv`.

### Costs (provisional)

> **The cost tables are provisional.** The cost workbooks cite their sources
> only by codes 1-5, with no reference list. Treat every cost as indicative
> until the references are recorded in `cost_parameters.json`.

The method is in `src/aftdb/costs.py`, with parameters in `cost_parameters.json`:

- Prices are escalated to 2025 with the US BEA GDP implicit price deflator
  (FRED `A191RD3A086NBEA`): 2020 rates ×1.223, 2010 rates ×1.438. These
  replace v3's uncited factors of 1.37 and 1.8.
- Capital is counted once. O&M is an annual cost for 2026-2050,
  discounted at 2% to 2025. Roads also pay Reconstruction/Upgrade every
  4 years. In v3, capital was multiplied by the discount-factor sum.
- Roads carry three cost sets on every edge and per corridor:
  - `replacement_*`: construction on every km.
  - `upgrade_*`: construction on unpaved km only.
  - `maintenance_*`: the discounted O&M and reconstruction above.
- Railways have three cost sets per line and status:
  - `replacement_*`: construction on every km.
  - `investment_*`: construction on construction, planned, proposed and
    rehabilitation lines.
  - `maintenance_*`: the discounted O&M above.

  Railways use the 2020 construction rate only.
- Each cost set has min, median and max columns in USD at 2025 prices.

The workflow still requires manual source data and some intermediate datasets
without producer rules. In particular, the rail project geometries, corrected
maritime edges, IWW port workbook, and cost
spreadsheets must be available at the paths
declared in `rules/process.smk`. Published v3 network files are reference
outputs, not substitutes for these inputs. A missing-input error must be
resolved before the full package can be rebuilt.

Treat `archive/` as a read-only reference to previous preparation work. Stage
the essential legacy inputs with:

```bash
python tools/stage_preparation.py
```

This copies small source files into `incoming/opsis_aftdb_preparation/` and
records their source paths, sizes, and SHA-256 checksums in `provenance.json`.
Re-run it as the archive finishes syncing. Missing, recently modified, corrupt,
or actively journalled files stay pending. Existing staged files are preserved
if an archive source differs. The Snakemake workflow reads the staged files;
it has no dependency on the archive directory. Large historical road networks
and published network outputs are excluded from this staging step.

If the separate rail editing files are absent, run
`python tools/recover_preparation.py` in the workflow environment after staging.
It recovers minimal Togo, Kinshasa–Ilebo and Tanzania SGR project geometries
from the staged legacy preparation network, and selects explicitly named main
and new Suez Canal features from the Egypt waterways extract. These decisions
and input hashes are recorded in `derived-provenance.json`. This recovers
existing authored edits; it does not independently reproduce their research.
The legacy network copy in `rail_reference/` is used only for this recovery.

Rail project source files stay under the preparation directory; generated
project networks are written to `data/rail_projects/`. The Suez connections
use the current canal nodes nearest to the selected port/maritime anchors,
rather than assuming that historical sequential canal IDs still match.
Published speed and lane tag columns are nullable numbers; raw tag strings
remain in the topology (`data/road_topology/`).

Inland waterways have separate river-topology, port-attachment and final-routing
rules. A failure or edit in final routing therefore does not discard the
expensive river topology. River and port network construction can use multiple
Snakemake cores through `RAYON_NUM_THREADS`. The pinned snkit commit ignores
the older `SNKIT_PROCESSES` setting.

`environment.yml` pins snkit to commit
`794b8935055b094b4ec961dcfbd412eae3dee0a1` (`2.0.0a1`) and includes Rust for
the source build. This machine's evaluation wheel is installed in
`.workflow-deps`, leaving the shared base environment intact. Use
`PYTHONPATH=src:.workflow-deps` with the available workflow Python, as in the
recorded run commands. Installation provenance and measurements are in
`results/snkit-commit-evaluation/`; see
[the evaluation and remaining gaps](docs/snkit-794b893-evaluation.txt).

The rail base omits four node records referenced by its edges. Those node
locations are recovered from consistent incident edge endpoints and receive
modelled provenance.

The curated preparation bundle also includes
`incoming/opsis_aftdb_preparation/manual_edits/legacy_edits.json`. This small
recipe preserves supported v3 authorship: 12 rail facility labels, a rail
comment, the Mwanza ferry-terminal line's operating status, five yacht-club
spelling corrections, and the additional NBJ airport. NBJ uses the configured
OurAirports name/location; LAD and its source-derived flights remain separate.
The rail and IWW edits run before costs and intermodal processing. Stable IDs,
normalized geometry and expected values guard each field edit; conflicts stop
the run rather than silently imposing stale values. Edited records cite the
recovered curation. `results/railways-manual-edits.json` and
`results/iww-manual-edits.json` record application.

`tools/extract_manual_edits.py` created this recipe once by comparing the first
refreshed package with `archive/results`, with original rail inputs as evidence
for the operating-status correction. It refuses to overwrite an existing
recipe and is not a build dependency. Keep the recipe with the essential
preparation inputs. Source updates, rail alignment/length discrepancies and
ambiguous port renamings are not automatically replayed as manual edits.
See `results/manual-edit-audit.json` for the extraction's review findings.

The initial airport network is rebuilt from the World Bank locations and
route data. Source country labels are classified with `country_converter`,
including African island territories. Airport coordinates and names are refined
using IATA matches to active OurAirports records when available. Routes are
retained when both endpoints are African airports. This reconstruction may
differ from the undocumented historical selection; the archived airport
network is not used as a build input.

Validate the completed package with:

```bash
python tools/validate_package.py
python tools/validate_manual_edits.py
python tools/check_road_corridors.py
python tools/write_run_manifest.py
```

The JSON report in `results/package-validation.json` checks the ten-file
inventory, the road datasets (both layers present, no edge or node in both,
every endpoint resolved, core equal to the GeoPackage), required v3 columns and layers, database integrity, nonempty layers,
geometry presence, ID uniqueness, and within-mode and intermodal endpoints.
It allows changed row counts and checksums. Running the checker on the v3
reference itself also reports unresolved rail and road endpoints; these are
data integrity issues rather than requirements to preserve in a rebuilt package.
After validation passes, the run manifest records code and package SHA-256
hashes, the execution environment, and staged/recovered input provenance in
`results/rebuild-manifest.json`.
The corridor report records waypoint pairs that cross disconnected road
components; they are listed in `results/road-corridor-connectivity.json`, and
unrouted legs in `results/road-corridor-routing.csv`.

For visual review, `snakemake --cores 8 review_maps` draws:

- `figures/facility_access/<mode>/<id>.png`: a satellite close-up of every
  airport, sea port, IWW facility and rail station, with its OSM areas, anchor
  node, access links and access paths (tiles cached in
  `incoming/map_tiles`);
- `figures/corridor_review/`: the supplementary corridor routes before (plain
  length) and after (class penalty), from `results/road-corridor-review.gpkg`.

Each rule runs one script, and passes every file that script reads or writes as
a command line argument. The scripts take those paths with
[click](https://click.palletsprojects.com/), so any of them can also be run on
its own - `python "scripts/plot/africa_maps_roads.py" --help` lists what a
script needs.


### Work in progress

`explore/` holds investigations that are not part of the workflow yet.
`explore/rail_network_port` is exploring rebuilding the rail network from
OpenStreetMap and applying `trg-rail` edits where they remain necessary.

The history of the road topology (the earlier snkit implementation, now
replaced by `tools/road_topology`) is recorded in
[the implementation log](docs/road-topology-implementation.txt), with
[notes towards a snkit issue](docs/snkit-road-topology-issue.txt).
[The standalone benchmark](benchmarks/road_topology.py) compares endpoint
assignment, source-aware splitting and component labelling, with synthetic
fixtures and an optional read-only GeoParquet sample. Its correctness checks
distinguish source identity from geometry-only matching. Benchmark JSON, CSV
summaries and exportable plots are written under `results/snkit-benchmark/`.

## Acknowlegments, License, Funding

If using the data or this workflow, cite the data description paper from
Scientific Data,
[DOI:10.1038/s41597-025-06483-7](https://doi.org/10.1038/s41597-025-06483-7)

> Colombo, S., Pant, R., Young, M. et al. The African Transport Systems Database
> - a geospatial database of multi-modal connected networks. Sci Data 13, 166
> (2026). https://doi.org/10.1038/s41597-025-06483-7

This code is made available open-source under the [MIT License](./LICENSE),
Copyright (c) 2024-2026 Raghav Pant, Silvia Colombo, Tom Russell and
contributors.

This research received funding from the UK FCDO Climate Compatible Growth
Programme,
[`GB-GOV-1-300125`](https://devtracker.fcdo.gov.uk/programme/GB-GOV-1-300125/summary).
The views expressed here do not necessarily reflect the UK government's official
policies.

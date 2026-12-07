# Planet Road Surface Enrichment

Adds 11 `planet_*` attributes to AfTS-Db road edges using OSM way IDs. Original input files are preserved.

## 1. Create the environment

Run from the repository root:

```bash
conda env create -f environment.yml
conda activate aftdb
```

If the environment already exists with the required dependencies, only run the activation command.

## 2. Prepare AfTS-Db

The workflow automatically downloads the published road network from:

https://zenodo.org/records/17861120

The file is saved to the configured `aftsdb_roads` path and verified using its MD5 checksum. An existing file is reused if its checksum matches.

## 3. Configure paths

Copy `config.template.json` to `config.json` if it does not exist. Otherwise, retain your existing settings and add `aftsdb_roads` and `planet_raw` as needed. For example:

```json
{
    "paths": {
        "incoming_data": "./incoming_data",
        "data": "./processed_data",
        "figures": "./figures",
        "results": "./results",
        "aftsdb_roads": "./incoming_data/aftsdb_zenodo_17861120/africa_roads_network.gpkg",
        "planet_raw": "./incoming_data/planet_roadsurface/planet_raw"
    }
}
```

For these scripts, relative paths are resolved from the repository root.

The target country/territory list is included in `config/aftsdb_countries.json`.

## 4. Run

From the repository root:

```bash
snakemake --snakefile scripts/planet_roadsurface/Snakefile --cores 1
```

Add `--dry-run` to preview the planned steps.

The workflow downloads AfTS-Db, queries and downloads Planet data, reports matches, generates the enriched road layer, and checks that original road attributes and geometries are preserved.

Planet files are saved under the configured `planet_raw` directory. Existing Planet files are skipped without checking for online updates.

## Outputs

Outputs are saved under the configured `data` directory in `planet_roadsurface/`:

- `planet_catalog_manifest.json`: download links.
- `match_statistics.csv`: matching statistics.
- `AfTSDb_Africa_enriched_with_Planet.gpkg`: enriched road edges.
- `AfTSDb_Africa_enriched_with_Planet.fields.csv`: field descriptions.
- `validation_report.json`: network-preservation checks and attribute coverage.

The GeoPackage contains only `edges_enriched`; the original nodes are not included. All AfTS-Db edges are retained. Planet fields may be empty where no match exists or where the source attribute is missing.

The enrichment script's printed percentage is based on non-null `planet_rw_class` values, not the overall OSM way-ID match rate.

Rerunning can overwrite outputs with the same names.

## Current scope

The workflow runs locally through Snakemake. A complete run using existing input data passed validation for 2,246,823 road edges. Downloading all Planet files from an empty directory has not yet been tested.

Validation checks preservation of the original road network, not Planet classification accuracy or every transferred attribute value. GitHub Actions is not yet configured.

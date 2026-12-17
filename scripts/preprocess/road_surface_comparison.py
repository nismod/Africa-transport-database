"""Compare road surface classes from OSM, Planet and Mapillary, per country.

Three sources classify the same OSM ways as paved or unpaved:

- OSM: the way's ``surface`` tag (``tag_surface``), classed with HeiGIT's
  OSM paved/unpaved grouping (OSM_PAVED, OSM_UNPAVED; other values and
  missing tags are "none");
- Planet: HeiGIT Planet Road Surface 2024 (PlanetScope imagery; arterial
  roads, motorway to secondary), ``planet_surface_2024`` on the road layers;
- Mapillary: HeiGIT road surface from Mapillary street-level imagery
  (Randhawa et al. 2025), its model prediction ``pred_class`` per OSM way.

Reads both road layers (core and minor) and joins Mapillary on
``osm_way_id``. Writes, by country and road class, the length (km) in each
class of each source and the length-weighted agreement of each pair where
both are paved/unpaved; the effect of filling missing OSM surfaces from
Planet (``surface_source``); and a chart of agreement by country.
"""

from pathlib import Path

import json

import click
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
import pyarrow.dataset as ds  # noqa: E402
import pyogrio  # noqa: E402

OSM_PAVED = {
    "paved", "asphalt", "chipseal", "concrete", "concrete:lanes", "concrete:plates",
    "paving_stones", "paving_stones:lanes", "grass_paver", "sett", "unhewn_cobblestone",
    "cobblestone", "bricks", "metal", "metal_grid", "wood", "stepping_stones", "rubber",
    "tiles",
}
OSM_UNPAVED = {
    "unpaved", "compacted", "fine_gravel", "gravel", "shells", "rock", "pebblestone",
    "ground", "dirt", "earth", "grass", "mud", "sand", "woodchips", "snow", "ice", "salt",
}
CLASSES = ["paved", "unpaved"]
PAIRS = [("osm", "planet"), ("osm", "mapillary"), ("planet", "mapillary")]
LABELS = {"osm": "OSM tag", "planet": "Planet 2024", "mapillary": "Mapillary"}


def osm_class(tags):
    return np.select([tags.isin(OSM_PAVED), tags.isin(OSM_UNPAVED)], CLASSES, "none")


def read_mapillary(manifest_path):
    manifest = json.loads(Path(manifest_path).read_text())
    frames = []
    for country in manifest["countries"]:
        path = Path(manifest_path).parent / country["file"]
        frame = pyogrio.read_dataframe(path, columns=["osm_id", "osm_type", "pred_class"],
                                       read_geometry=False)
        frame = frame[frame.osm_type.astype(str).str.startswith("way") & frame.osm_id.notna()]
        frames.append(pd.DataFrame({"osm_way_id": frame.osm_id.astype("int64"),
                                    "mapillary": frame.pred_class}))
    table = pd.concat(frames, ignore_index=True)
    table = table[table.mapillary.isin(CLASSES)]
    return table.drop_duplicates("osm_way_id").set_index("osm_way_id").mapillary


def summarise(frame, keys):
    rows = []
    for key, group in frame.groupby(keys, observed=True):
        km = group.length_m / 1000
        row = dict(zip(keys, key if isinstance(key, tuple) else (key,)))
        row["km"] = km.sum()
        for source in LABELS:
            for value in CLASSES:
                row[f"{source}_{value}_km"] = km[group[source] == value].sum()
        for a, b in PAIRS:
            both = group[a].isin(CLASSES) & group[b].isin(CLASSES)
            row[f"{a}_{b}_compared_km"] = km[both].sum()
            row[f"{a}_{b}_agree_pct"] = (
                100 * km[both & (group[a] == group[b])].sum() / km[both].sum()
                if km[both].sum() > 0 else np.nan
            )
        for source in ("OSM surface tag", "Planet 2024", "class default"):
            row[f"source_{source.replace(' ', '_').lower()}_km"] = km[group.surface_source == source].sum()
        filled = group.surface_source == "Planet 2024"
        row["filled_paved_km"] = km[filled & group.paved].sum()
        row["filled_unpaved_km"] = km[filled & ~group.paved].sum()
        rows.append(row)
    return pd.DataFrame(rows).round(2)


@click.command()
@click.option("--road-edges", required=True, type=click.Path(exists=True), help="Road edges dataset (core and minor)")
@click.option("--mapillary-manifest", required=True, type=click.Path(exists=True))
@click.option("--output-table", required=True, type=click.Path())
@click.option("--output-countries", required=True, type=click.Path())
@click.option("--output-figure", required=True, type=click.Path())
def main(road_edges, mapillary_manifest, output_table, output_countries, output_figure):
    columns = ["osm_way_id", "from_iso3", "tag_highway", "tag_surface", "length_m", "paved",
               "surface_source", "planet_surface_2024"]
    dataset = ds.dataset(road_edges, format="parquet", partitioning="hive")
    frame = dataset.to_table(columns=columns + ["layer"]).to_pandas()
    frame["osm"] = osm_class(frame.tag_surface)
    frame["planet"] = frame.planet_surface_2024.where(frame.planet_surface_2024.isin(CLASSES), "none")
    mapillary = read_mapillary(mapillary_manifest)
    frame["mapillary"] = frame.osm_way_id.map(mapillary).fillna("none")
    frame = frame.rename(columns={"from_iso3": "iso3"})
    print(f"{len(frame):,} edges; {len(mapillary):,} Mapillary ways", flush=True)

    by_class = summarise(frame, ["iso3", "layer", "tag_highway"])
    by_class.to_csv(output_table, index=False)
    countries = summarise(frame, ["iso3"])
    countries.to_csv(output_countries, index=False)
    total = summarise(frame.assign(all="all"), ["all"])
    print(total.T.to_string())

    # Agreement by country, one panel per pair (countries with 100+ km compared).
    fig, axes = plt.subplots(1, 3, figsize=(13, 12), sharey=True)
    order = countries.sort_values("iso3", ascending=False)
    for ax, (a, b) in zip(axes, PAIRS):
        compared = order[f"{a}_{b}_compared_km"]
        agree = order[f"{a}_{b}_agree_pct"].where(compared >= 100)
        ax.barh(order.iso3, agree, color="#257de0", height=0.7)
        ax.set_xlim(0, 100)
        ax.set_title(f"{LABELS[a]} vs {LABELS[b]}", fontsize=10, color="#191919")
        ax.set_xlabel("length agreeing, % of length both classify", fontsize=8, color="#666666")
        ax.grid(axis="x", color="#e6e6e6", linewidth=0.6)
        ax.set_axisbelow(True)
        for side in ("top", "right"):
            ax.spines[side].set_visible(False)
        ax.tick_params(labelsize=7, colors="#666666")
    fig.suptitle("Road surface: agreement between sources by country "
                 "(paved/unpaved; blank where under 100 km compared)", fontsize=11, x=0.01, ha="left")
    fig.tight_layout()
    Path(output_figure).parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(output_figure, dpi=150)


if __name__ == "__main__":
    main()

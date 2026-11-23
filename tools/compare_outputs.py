"""Compare the rebuilt package with archive/results and draw exportable maps.

Run with the workflow Python environment. All baseline databases are opened
immutable/read-only. Road density assigns each edge's stored length to its
midpoint cell; it is a display aggregate, not a spatial accuracy assessment.
"""

import csv
import hashlib
import json
import sqlite3
from pathlib import Path

import geopandas as gpd
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import shapely
from matplotlib.colors import LogNorm, TwoSlopeNorm
from matplotlib.lines import Line2D

OUT = Path("results/comparison")
PACKAGES = {"Archive": Path("archive/results"), "Rebuilt": Path("data/zenodo/next")}
MODES = ("roads", "railways", "maritime", "iww", "airport", "multimodal")
COLORS = {"Archive": "#c87820", "Rebuilt": "#007f86"}


def database(path):
    return sqlite3.connect(f"file:{path.resolve()}?immutable=1", uri=True)


def filename(mode):
    return (
        "africa_multimodal.gpkg"
        if mode == "multimodal"
        else f"africa_{mode}_network.gpkg"
    )


def summary(path):
    result = {"bytes": path.stat().st_size, "layers": {}}
    with path.open("rb") as stream:
        result["sha256"] = hashlib.file_digest(stream, "sha256").hexdigest()
    with database(path) as connection:
        for (layer,) in connection.execute(
            "SELECT table_name FROM gpkg_geometry_columns"
        ):
            cols = [r[1] for r in connection.execute(f'PRAGMA table_info("{layer}")')]
            record = {
                "rows": connection.execute(
                    f'SELECT count(*) FROM "{layer}"'
                ).fetchone()[0]
            }
            for measure, scale in (("length_m", 0.001), ("distance_km", 1)):
                if measure in cols:
                    record["stored_edge_km"] = (
                        connection.execute(
                            f'SELECT sum("{measure}") FROM "{layer}"'
                        ).fetchone()[0]
                        * scale
                    )
            if "component" in cols:
                record["components"] = connection.execute(
                    f'SELECT count(DISTINCT component) FROM "{layer}"'
                ).fetchone()[0]
            if "source" in cols:
                record["missing_sources"] = connection.execute(
                    f"SELECT count(*) FROM \"{layer}\" WHERE source IS NULL OR source=''"
                ).fetchone()[0]
            result["layers"][layer] = record
    return result


def road_tables(path):
    with database(path) as connection:
        classes = connection.execute(
            "SELECT tag_highway,count(*),sum(length_m)/1000 FROM edges GROUP BY tag_highway"
        ).fetchall()
        countries = connection.execute(
            "SELECT from_iso3,to_iso3,sum(length_m)/1000 FROM edges GROUP BY from_iso3,to_iso3"
        ).fetchall()
        corridors = connection.execute(
            "SELECT corridor_name,count(*),sum(length_m)/1000 FROM edges "
            "WHERE corridor_name IS NOT NULL AND corridor_name!='' GROUP BY corridor_name"
        ).fetchall()
    lengths = {}
    for a, b, km in countries:
        for code in (a, b):
            lengths[code] = lengths.get(code, 0) + km / 2
    return {"classes": classes, "country_km": lengths, "corridors": corridors}


def road_density(path):
    longitude = np.arange(-20, 60.5, 0.5)
    latitude = np.arange(-36, 40.5, 0.5)
    density = np.zeros((len(longitude) - 1, len(latitude) - 1))
    # GeoPackage header length depends on its envelope flag (OGC binary format).
    envelope_bytes = {0: 0, 1: 32, 2: 48, 3: 48, 4: 64}
    with database(path) as connection:
        geometry_column = connection.execute(
            "SELECT column_name FROM gpkg_geometry_columns WHERE table_name='edges'"
        ).fetchone()[0]
        cursor = connection.execute(f'SELECT "{geometry_column}",length_m FROM edges')
        scanned = 0
        while rows := cursor.fetchmany(25000):
            wkbs = [blob[8 + envelope_bytes[(blob[3] >> 1) & 7] :] for blob, _ in rows]
            geometries = shapely.from_wkb(wkbs)
            midpoint = shapely.line_interpolate_point(geometries, 0.5, normalized=True)
            density += np.histogram2d(
                shapely.get_x(midpoint),
                shapely.get_y(midpoint),
                bins=(longitude, latitude),
                weights=[km / 1000 for _, km in rows],
            )[0]
            scanned += len(rows)
            if scanned % 500000 == 0:
                print(f"Road map {path.parent}: {scanned:,} edges", flush=True)
    return longitude, latitude, density.T


def basemap(ax, countries):
    countries.plot(ax=ax, color="#f1f1ec", edgecolor="#bbbcb8", linewidth=0.35)
    ax.set(xlim=(-20, 60), ylim=(-36, 40), xlabel="Longitude", ylabel="Latitude")
    ax.set_aspect("equal")
    ax.tick_params(labelsize=8)
    for spine in ax.spines.values():
        spine.set_visible(False)


def save(fig, stem):
    fig.savefig(OUT / f"{stem}.png", dpi=200, bbox_inches="tight", facecolor="white")
    fig.savefig(OUT / f"{stem}.pdf", bbox_inches="tight", facecolor="white")
    plt.close(fig)


def maps(roads, countries):
    grids = {
        label: road_density(root / filename("roads"))
        for label, root in PACKAGES.items()
    }
    fig, axes = plt.subplots(1, 3, figsize=(16, 7), layout="constrained")
    maximum = max(float(values[2].max()) for values in grids.values())
    for ax, (label, (x, y, grid)) in zip(axes[:2], grids.items()):
        basemap(ax, countries)
        raster = ax.pcolormesh(
            x,
            y,
            np.ma.masked_less_equal(grid, 0),
            cmap="viridis",
            norm=LogNorm(1, maximum),
            rasterized=True,
        )
        ax.set_title(label)
    fig.colorbar(
        raster,
        ax=list(axes[:2]),
        shrink=0.55,
        label="Stored edge-km per 0.5° midpoint cell",
    )
    ax = axes[2]
    basemap(ax, countries)
    delta = grids["Rebuilt"][2] - grids["Archive"][2]
    limit = max(1, float(np.quantile(np.abs(delta[delta != 0]), 0.99)))
    changed = ax.pcolormesh(
        x,
        y,
        np.ma.masked_where(np.abs(delta) < 0.1, delta),
        cmap="BrBG",
        norm=TwoSlopeNorm(0, -limit, limit),
        rasterized=True,
    )
    ax.set_title("Rebuilt − archive")
    fig.colorbar(
        changed,
        ax=ax,
        shrink=0.55,
        extend="both",
        label="Change in stored edge-km per cell",
    )
    fig.suptitle("Road coverage: published networks", fontsize=17)
    fig.supxlabel(
        "Length is the stored projected edge length. Midpoint allocation approximates local coverage; change colours clip at the 99th percentile.",
        fontsize=9,
    )
    save(fig, "roads-comparison")

    fig, axes = plt.subplots(2, 2, figsize=(13, 12), layout="constrained")
    differences = {}
    for ax, mode in zip(axes.flat, ("railways", "iww", "maritime", "airport")):
        basemap(ax, countries)
        geometries = {}
        for label, root in PACKAGES.items():
            frame = gpd.read_file(
                root / filename(mode), layer="edges", columns=[]
            ).to_crs(4326)
            # Ignore line direction and sub-metre rounding for the display overlay.
            normal = shapely.normalize(
                shapely.set_precision(frame.geometry.array, 0.000001)
            )
            geometries[label] = dict(zip(shapely.to_wkb(normal), frame.geometry))
        old, new = set(geometries["Archive"]), set(geometries["Rebuilt"])
        differences[mode] = {
            "common_unique_geometries": len(old & new),
            "archive_only_unique_geometries": len(old - new),
            "rebuilt_only_unique_geometries": len(new - old),
        }
        for keys, lookup, color, width in (
            (old & new, geometries["Rebuilt"], "#b9bbb8", 0.45),
            (old - new, geometries["Archive"], COLORS["Archive"], 0.8),
            (new - old, geometries["Rebuilt"], COLORS["Rebuilt"], 0.7),
        ):
            if keys:
                gpd.GeoSeries([lookup[key] for key in sorted(keys)], crs=4326).plot(
                    ax=ax, color=color, linewidth=width, rasterized=True
                )
        if mode == "airport":
            for label, root in PACKAGES.items():
                nodes = gpd.read_file(
                    root / filename(mode), layer="nodes", columns=[]
                ).to_crs(4326)
                nodes.plot(
                    ax=ax, color=COLORS[label], markersize=4, alpha=0.6, rasterized=True
                )
        ax.set_title(
            {
                "railways": "Rail",
                "iww": "Inland waterways",
                "maritime": "Maritime",
                "airport": "Air routes and airports",
            }[mode]
        )
        ax.set(xlim=(-20, 60), ylim=(-36, 40))
    fig.legend(
        handles=[
            Line2D([0], [0], color=c, label=l)
            for l, c in (
                ("Common geometry", "#b9bbb8"),
                ("Archive only", COLORS["Archive"]),
                ("Rebuilt only", COLORS["Rebuilt"]),
            )
        ],
        loc="lower center",
        ncol=3,
        bbox_to_anchor=(0.5, -0.025),
    )
    fig.suptitle("Transport geometry comparison", fontsize=17)
    fig.supxlabel(
        "Geometry normalized for direction and rounded to 0.000001°. Coordinate changes count as changed geometry; grey does not imply identical attributes.",
        fontsize=9,
    )
    save(fig, "transport-comparison")
    return differences


def count_chart(stats):
    fig, axes = plt.subplots(1, 2, figsize=(12, 5), layout="constrained")
    for ax, layer in zip(axes, ("nodes", "edges")):
        modes = [m for m in MODES if layer in stats["Archive"][m]["layers"]]
        y = np.arange(len(modes))
        for shift, (label, records) in zip((-0.18, 0.18), stats.items()):
            counts = [records[m]["layers"][layer]["rows"] for m in modes]
            ax.barh(y + shift, counts, height=0.35, label=label, color=COLORS[label])
        ax.set_yticks(y, modes)
        ax.set_xscale("log")
        ax.set_title(f"Published {layer} (log scale)")
        ax.grid(axis="x", alpha=0.2)
    axes[1].legend()
    save(fig, "network-counts")


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    stats, roads = {}, {}
    for label, root in PACKAGES.items():
        stats[label], roads[label] = {}, road_tables(root / filename("roads"))
        for mode in MODES:
            print(f"Summarizing {label}: {mode}", flush=True)
            stats[label][mode] = summary(root / filename(mode))
        stats[label]["airport_supplement"] = summary(
            root / "africa_airport_ourairport.gpkg"
        )
    with (OUT / "network-metrics.csv").open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(
            [
                "mode",
                "layer",
                "measure",
                "archive",
                "rebuilt",
                "difference",
                "percent_change",
            ]
        )
        for mode in stats["Archive"]:
            for layer, old in stats["Archive"][mode]["layers"].items():
                new = stats["Rebuilt"][mode]["layers"][layer]
                for key in sorted(old.keys() & new.keys()):
                    a, b = old[key], new[key]
                    writer.writerow(
                        [mode, layer, key, a, b, b - a, 100 * (b - a) / a if a else ""]
                    )
    with (OUT / "road-country-lengths.csv").open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(
            [
                "iso3",
                "archive_stored_edge_km",
                "rebuilt_stored_edge_km",
                "change_km",
                "percent_change",
            ]
        )
        for code in sorted(
            set(roads["Archive"]["country_km"]) | set(roads["Rebuilt"]["country_km"])
        ):
            a, b = [roads[label]["country_km"].get(code, 0) for label in PACKAGES]
            writer.writerow([code, a, b, b - a, 100 * (b - a) / a if a else ""])
    countries = gpd.read_file(
        "incoming/natural_earth/ne_110m_admin_0_countries.shp"
    ).to_crs(4326)
    differences = maps(roads, countries)
    count_chart(stats)
    report = {
        "baseline": "archive/results",
        "rebuilt": "data/zenodo/next",
        "statistics": stats,
        "roads": roads,
        "geometry_overlay": differences,
        "notes": [
            "Counts measure published records, not independent physical assets.",
            "Stored edge-km may include both directions and inherit each workflow's length method; they are not geodesic measurements.",
            "Road country lengths allocate half of each edge length to each endpoint country.",
            "Road IDs and segmentation differ, so ID turnover is not interpreted as physical construction or removal.",
            "Geometry overlays normalize direction and round to 0.000001 degrees; changed coordinates count as changed geometry.",
        ],
    }
    (OUT / "comparison.json").write_text(json.dumps(report, indent=2) + "\n")
    print("Comparison maps and metrics complete.", flush=True)


if __name__ == "__main__":
    main()

"""Before/after maps of the supplementary corridor routes.

Reads the route review GeoPackage written by road_corridors.py. For each
corridor in the supplementary workbooks (all but road_corridors.xlsx), draws
its legs routed by plain length (before) and with the road-class penalty
(after), with the waypoints as given and as snapped, on a light basemap.
One PNG per corridor, plus ``summary.csv`` with per-leg lengths and overlap.
"""

from pathlib import Path

import click
import contextily as ctx
import geopandas as gpd
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import pandas as pd  # noqa: E402
from matplotlib.lines import Line2D  # noqa: E402

WEB = 3857


@click.command()
@click.option("--review", required=True, type=click.Path(exists=True))
@click.option("--output-dir", required=True, type=click.Path())
@click.option("--tile-cache", type=click.Path())
def main(review, output_dir, tile_cache):
    if tile_cache:
        Path(tile_cache).mkdir(parents=True, exist_ok=True)
        ctx.set_cache_dir(tile_cache)
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    before = gpd.read_file(review, layer="before_plain_length").to_crs(WEB)
    after = gpd.read_file(review, layer="after_class_penalty").to_crs(WEB)
    waypoints = gpd.read_file(review, layer="waypoints").to_crs(WEB)
    keys = ["workbook", "workbook_row"]
    after = after.merge(before[keys], on=keys)

    for (workbook, corridor), legs in before.groupby(["workbook", "corridor_name"]):
        routed = after[(after.workbook == workbook) & (after.corridor_name == corridor)]
        ends = waypoints[(waypoints.workbook == workbook) & (waypoints.corridor_name == corridor)]
        fig, ax = plt.subplots(figsize=(10, 10))
        frames = [f for f in (legs, routed, ends) if f.geometry.notna().any()]
        bounds = pd.concat([f.geometry.dropna() for f in frames]).total_bounds
        pad = 0.05 * max(bounds[2] - bounds[0], bounds[3] - bounds[1], 20_000)
        if legs.geometry.notna().any():
            legs.dropna(subset=["geometry"]).plot(ax=ax, color="#1565c0", linewidth=5, alpha=0.55, zorder=3)
        if routed.geometry.notna().any():
            routed.dropna(subset=["geometry"]).plot(ax=ax, color="#d81b60", linewidth=1.8, zorder=4)
        snapped = ends.dropna(subset=["geometry"])
        if len(snapped):
            snapped.plot(ax=ax, color="black", linewidth=1, zorder=5)
            given = gpd.GeoSeries([g.interpolate(0) for g in snapped.geometry], crs=WEB)
            given.plot(ax=ax, color="white", edgecolor="black", markersize=40, zorder=6)
            for point, label in zip(given, snapped.location):
                ax.annotate(label, (point.x, point.y), fontsize=7, xytext=(4, 4),
                            textcoords="offset points", zorder=7)
        ax.set_xlim(bounds[0] - pad, bounds[2] + pad)
        ax.set_ylim(bounds[1] - pad, bounds[3] + pad)
        try:
            ctx.add_basemap(ax, crs=f"EPSG:{WEB}", source=ctx.providers.Esri.WorldGrayCanvas,
                            attribution_size=6)
        except Exception as error:
            print(f"{corridor}: no basemap tiles ({error})")
        ax.set_axis_off()
        lines = [
            f"{r.start_location} – {r.end_location}: before {r.route_km:,.1f} km, "
            f"after {a:,.1f} km, {r.overlap_pct if pd.notna(r.overlap_pct) else 0:.0f}% shared"
            for r, a in zip(legs.itertuples(), legs.merge(routed[keys + ['route_km']], on=keys,
                                                           how='left', suffixes=('', '_after')).route_km_after)
        ]
        ax.set_title(f"{corridor} ({workbook})\n" + "\n".join(lines), fontsize=8, loc="left")
        ax.legend(handles=[
            Line2D([], [], color="#1565c0", linewidth=5, alpha=0.55, label="before: plain length"),
            Line2D([], [], color="#d81b60", linewidth=1.8, label="after: class penalty"),
            Line2D([], [], color="black", marker="o", markerfacecolor="white", label="waypoint → snapped node"),
        ], loc="lower left", fontsize=8)
        name = f"{Path(workbook).stem}_{corridor}".replace("/", "_").replace(" ", "_")
        fig.savefig(out / f"{name}.png", dpi=130, bbox_inches="tight")
        plt.close(fig)

    summary = before.drop(columns="geometry").merge(
        after.drop(columns="geometry")[keys + ["route_km"]], on=keys, suffixes=("_before", "_after")
    )
    summary.to_csv(out / "summary.csv", index=False)
    print(summary.to_string())


if __name__ == "__main__":
    main()

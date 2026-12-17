"""Close-up maps of how each airport, port and rail station joins the road network.

One PNG per facility, on a satellite background (Esri World Imagery, via
contextily), showing:

- the facility's related OSM areas: for airports and ports the matched area
  (bold) and the other areas of the same kind nearby; for rail stations the
  ``rail_station`` areas within 300 m;
- the source point and the anchor node (airports are moved to a terminal);
- the access links (straight lines from the anchor to the road nodes they join);
- the access path added by facility_access.py (edges whose ``access_for``
  names the facility);
- the path road_selection.py took from the nearest road node to the main
  road network (``path_edge_ids`` in the POI access table), which may run
  over minor roads;
- the core road network in view.

Images go to ``<output-dir>/<mode>/<id>.png``; ``index.csv`` lists them.
Tiles are cached in ``--tile-cache``.
"""

import os
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import click
import contextily as ctx
import geopandas as gpd
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
from matplotlib.lines import Line2D  # noqa: E402
from shapely.geometry import Point, box  # noqa: E402

WEB = 3857
STATION_AREA_M = 300
MIN_HALF_M = 400
PAD_M = 150
AREA_KINDS = {"air": ["aerodrome"], "sea": ["port_area"], "IWW": ["port_area"],
              "rail": ["rail_station"]}
MODES = {"air": "airports", "sea": "sea_ports", "IWW": "iww_facilities", "rail": "rail_stations"}

STYLE = {
    "core": dict(color="#ffd54f", linewidth=0.8, alpha=0.7),
    "selection_path": dict(color="#ff9800", linewidth=3.2, alpha=0.95),
    "access_path": dict(color="#e040fb", linewidth=2.4, alpha=0.95),
    "link": dict(color="#ffffff", linewidth=1.4, linestyle="--"),
}


def window(geometries, scale):
    """A square window around ``geometries`` (EPSG:3857), padded."""
    x0, y0, x1, y1 = gpd.GeoSeries(geometries, crs=WEB).total_bounds
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    half = max((x1 - x0) / 2, (y1 - y0) / 2) + PAD_M * scale
    half = max(half, MIN_HALF_M * scale)
    return cx - half, cy - half, cx + half, cy + half


def draw(job):
    """Draw one facility map; ``job`` holds only EPSG:3857 geometries."""
    out = Path(job["path"])
    if out.exists() and not job["overwrite"]:
        return str(out), "kept"
    fig, ax = plt.subplots(figsize=(8, 8))
    x0, y0, x1, y1 = job["bounds"]
    ax.set_xlim(x0, x1)
    ax.set_ylim(y0, y1)
    for name in ("core", "selection_path", "access_path", "link"):
        geoms = job[name]
        if len(geoms):
            gpd.GeoSeries(geoms, crs=WEB).plot(ax=ax, zorder=3, **STYLE[name])
    if len(job["areas"]):
        gpd.GeoSeries(job["areas"], crs=WEB).boundary.plot(
            ax=ax, color="#00e5ff", linewidth=1.0, linestyle=":", zorder=2)
    if job["area"] is not None:
        gpd.GeoSeries([job["area"]], crs=WEB).boundary.plot(
            ax=ax, color="#00e5ff", linewidth=2.2, zorder=2)
    if job["source"] is not None:
        ax.scatter(*job["source"], marker="x", s=90, color="white", linewidths=2.2, zorder=5)
    if job["snap"] is not None:
        ax.scatter(*job["snap"], marker="o", s=55, facecolor="#ff9800", edgecolor="black", zorder=5)
    ax.scatter(*job["anchor"], marker="*", s=320, color="#ff1744", edgecolor="white", zorder=6)
    try:
        ctx.add_basemap(ax, crs=f"EPSG:{WEB}", source=ctx.providers.Esri.WorldImagery,
                        attribution_size=6, zoom_adjust=0)
        background = "ok"
    except Exception as error:  # Tiles unavailable: keep the map without them.
        ax.set_facecolor("#333333")
        background = f"no tiles: {error}"
    ax.set_xlim(x0, x1)
    ax.set_ylim(y0, y1)
    ax.set_axis_off()
    handles = [
        Line2D([], [], marker="*", color="#ff1744", markeredgecolor="white", linestyle="", markersize=14, label="anchor node"),
        Line2D([], [], marker="x", color="white", linestyle="", markersize=9, markeredgewidth=2, label="source point"),
        Line2D([], [], marker="o", color="#ff9800", markeredgecolor="black", linestyle="", markersize=8, label="nearest road node"),
        Line2D([], [], color="#00e5ff", linewidth=2.2, label="matched OSM area"),
        Line2D([], [], color="#00e5ff", linewidth=1.0, linestyle=":", label="other OSM areas"),
        Line2D([], [], label="access link", **STYLE["link"]),
        Line2D([], [], label="access path (facility_access)", **STYLE["access_path"]),
        Line2D([], [], label="path to main road (road_selection)", **STYLE["selection_path"]),
        Line2D([], [], label="core roads", **STYLE["core"]),
    ]
    ax.legend(handles=handles, loc="upper center", bbox_to_anchor=(0.5, -0.01), ncol=3,
              fontsize=7, frameon=False)
    ax.set_title(job["title"], fontsize=9, loc="left")
    out.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out, dpi=110, bbox_inches="tight")
    plt.close(fig)
    return str(out), background


def ids_by_facility(edges, column):
    """Map each facility ID in a "/"-joined column to its edges' positions."""
    named = edges[column].dropna()
    exploded = named.str.split("/").explode()
    return exploded.groupby(exploded).groups


@click.command()
@click.option("--anchors", required=True, type=click.Path(exists=True))
@click.option("--links", required=True, type=click.Path(exists=True))
@click.option("--poi-access", required=True, type=click.Path(exists=True))
@click.option("--road-edges", required=True, type=click.Path(exists=True), help="Core road edges")
@click.option("--areas", required=True, type=click.Path(exists=True))
@click.option("--output-dir", required=True, type=click.Path())
@click.option("--tile-cache", type=click.Path(), help="Directory to cache map tiles in")
@click.option("--mode", "modes", multiple=True, type=click.Choice(sorted(MODES)),
              help="Only these modes (repeatable; default all)")
@click.option("--limit", type=int, help="At most this many maps per mode (for testing)")
@click.option("--workers", default=4, show_default=True)
@click.option("--overwrite/--keep-existing", default=True, show_default=True)
def main(anchors, links, poi_access, road_edges, areas, output_dir, tile_cache, modes,
         limit, workers, overwrite):
    modes = modes or tuple(MODES)
    if tile_cache:
        Path(tile_cache).mkdir(parents=True, exist_ok=True)
        os.environ["CONTEXTILY_CACHE"] = str(tile_cache)
        ctx.set_cache_dir(tile_cache)

    anchors = pd.read_csv(anchors)
    links = gpd.read_file(links).to_crs(WEB)
    poi = gpd.read_parquet(poi_access).to_crs(WEB)
    areas = gpd.read_parquet(areas).to_crs(WEB)
    areas = areas[areas.geometry.geom_type.isin(["Polygon", "MultiPolygon"])].reset_index(drop=True)
    edges = gpd.read_parquet(road_edges, columns=["id", "access_for", "geometry"]).to_crs(WEB)
    edge_position = pd.Series(np.arange(len(edges)), index=edges.id)
    access_paths = ids_by_facility(edges, "access_for")
    edge_tree = edges.sindex
    area_by_id = areas.set_index("osm_id").geometry
    area_tree = areas.sindex

    # One record per facility: airports, ports and IWW from the anchors table,
    # rail stations from the POI access table.
    facilities = anchors.rename(columns={"lon": "x", "lat": "y"})
    stations = poi[poi.kind == "rail station"]
    stations = pd.DataFrame({
        "id": stations.id, "mode": "rail", "anchor_source": "station node",
        "name": stations["name"].fillna(""), "links": 0,
    })
    facilities = pd.concat([facilities, stations], ignore_index=True)
    facilities = facilities[facilities["mode"].isin(modes)]
    if limit:
        facilities = facilities.groupby("mode").head(limit)
    poi = poi.drop_duplicates("id").set_index("id")
    link_groups = links.groupby("from_id").groups

    def to_web(lon, lat):
        return gpd.GeoSeries([Point(lon, lat)], crs=4326).to_crs(WEB).iloc[0]

    jobs = []
    for row in facilities.itertuples():
        record = poi.loc[row.id] if row.id in poi.index else None
        if row.mode == "rail":
            if record is None:
                continue
            anchor = record.geometry
            source = None
        else:
            anchor = to_web(row.x, row.y)
            source = to_web(row.source_lon, row.source_lat)
            if source.distance(anchor) < 1:
                source = None
        latitude_scale = 1 / np.cos(np.radians(gpd.GeoSeries([anchor], crs=WEB).to_crs(4326).iloc[0].y))
        area = None
        if isinstance(row.area_osm_id, str) and row.area_osm_id in area_by_id.index:
            area = area_by_id.loc[row.area_osm_id]
            if isinstance(area, gpd.GeoSeries):
                area = area.iloc[0]
        link_lines = links.geometry.loc[link_groups[row.id]].tolist() if row.id in link_groups else []
        access = edges.geometry.loc[list(access_paths[row.id])].tolist() if row.id in access_paths else []
        selection, snap = [], None
        if record is not None:
            known = [e for e in record.path_edge_ids if e in edge_position.index]
            selection = edges.geometry.iloc[edge_position.loc[known]].tolist()
            snap = to_web(record.node_lon, record.node_lat)
        if row.mode == "rail":
            near = areas.iloc[area_tree.query(anchor.buffer(STATION_AREA_M * latitude_scale), predicate="intersects")]
            near = near[near.kind == "rail_station"]
            if len(near):
                containing = near[near.contains(anchor)]
                area = (containing if len(containing) else near).geometry.iloc[0]
        parts = [anchor] + ([source] if source is not None else []) + ([area] if area is not None else [])
        parts += [snap] if snap is not None else []
        parts += link_lines + access + selection
        bounds = window(parts, latitude_scale)
        view = box(*bounds)
        core = edges.geometry.iloc[edge_tree.query(view, predicate="intersects")].tolist()
        others = areas.iloc[area_tree.query(view, predicate="intersects")]
        others = others[others.kind.isin(AREA_KINDS[row.mode])].geometry.tolist()
        title = (
            f"{row.name}  [{row.id}]\n{MODES[row.mode].replace('_', ' ')}"
            f"{' · ' + str(row.iso3) if isinstance(row.iso3, str) else ''} · anchor: {row.anchor_source}"
            f" · links: {int(row.links)}"
        )
        if record is not None:
            title += f"\nnearest road node {record.node_id} at {record.snap_m:,.0f} m; {record.access}"
            if record.path_m:
                title += f" ({record.path_m / 1000:,.2f} km)"
        safe = str(row.id).replace("/", "_")
        jobs.append({
            "path": str(Path(output_dir) / MODES[row.mode] / f"{safe}.png"),
            "overwrite": overwrite, "bounds": bounds, "anchor": (anchor.x, anchor.y),
            "source": (source.x, source.y) if source is not None else None,
            "snap": (snap.x, snap.y) if snap is not None else None,
            "area": area, "areas": [a for a in others if area is None or not a.equals(area)],
            "core": core, "selection_path": selection, "access_path": access, "link": link_lines,
            "title": title, "id": row.id, "mode": row.mode,
        })
    print(f"Drawing {len(jobs):,} maps", flush=True)

    index = []
    with ProcessPoolExecutor(workers) as pool:
        for job, (path, background) in zip(jobs, pool.map(draw, jobs, chunksize=4)):
            index.append({"id": job["id"], "mode": job["mode"], "path": path, "background": background})
            if len(index) % 250 == 0:
                print(f"{len(index):,} maps", flush=True)
    Path(output_dir).mkdir(parents=True, exist_ok=True)
    index = pd.DataFrame(index)
    index.to_csv(Path(output_dir) / "index.csv", index=False)
    failed = index[~index.background.isin(["ok", "kept"])]
    print(f"Wrote {len(index):,} maps; {len(failed)} without background tiles")


if __name__ == "__main__":
    main()

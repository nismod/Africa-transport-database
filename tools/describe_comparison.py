"""Add cost, topology and route comparisons and write the map report."""

import json

import igraph as ig
import pandas as pd
from compare_outputs import MODES, OUT, PACKAGES, database, filename


def graph_metrics(path):
    with database(path) as connection:
        edges = connection.execute("SELECT from_id,to_id FROM edges").fetchall()
    graph = ig.Graph.TupleList(edges, directed=False)
    sizes = graph.connected_components().sizes()
    return {
        "components_in_edge_graph": len(sizes),
        "endpoint_vertices": graph.vcount(),
        "largest_component_vertices": max(sizes),
        "largest_component_vertex_percent": 100 * max(sizes) / graph.vcount(),
    }


def main():
    comparison = json.loads((OUT / "comparison.json").read_text())
    details = {"graphs": {}, "costs": {}}
    for label, root in PACKAGES.items():
        details["graphs"][label] = {}
        for mode in MODES:
            print(f"Checking edge graph: {label} {mode}", flush=True)
            details["graphs"][label][mode] = graph_metrics(root / filename(mode))
    route_sets, airport_sets = {}, {}
    for label, root in PACKAGES.items():
        with database(root / filename("airport")) as connection:
            route_sets[label] = set(connection.execute("SELECT Orig,Dest FROM edges"))
            airport_sets[label] = {
                r[0] for r in connection.execute("SELECT iata_code FROM nodes")
            }
    a, b = route_sets.values()
    details["air_routes"] = {
        "common_directed_routes": len(a & b),
        "archive_only": sorted(a - b),
        "rebuilt_only": sorted(b - a),
    }
    a, b = airport_sets.values()
    details["airports"] = {
        "common_iata_codes": len(a & b),
        "archive_only": sorted(a - b),
        "rebuilt_only": sorted(b - a),
    }
    for name, keys in (
        ("africa_corridors_costs.csv", ["corridor_name"]),
        ("africa_rails_costs.csv", ["line", "status"]),
    ):
        frames = [
            pd.read_csv(root / name).drop(columns=["Unnamed: 0"], errors="ignore")
            for root in PACKAGES.values()
        ]
        # Group repeated labels so record order or duplicate keys cannot misalign.
        grouped = [f.groupby(keys, dropna=False).sum(numeric_only=True) for f in frames]
        joined = (
            grouped[0]
            .add_suffix("_archive")
            .join(grouped[1].add_suffix("_rebuilt"), how="outer")
        )
        for measure in frames[0].select_dtypes("number").columns:
            joined[f"{measure}_change"] = (
                joined[f"{measure}_rebuilt"] - joined[f"{measure}_archive"]
            )
        joined.to_csv(OUT / name.replace(".csv", "-comparison.csv"))
        details["costs"][name] = {
            "archive_rows": len(frames[0]),
            "rebuilt_rows": len(frames[1]),
            "archive_total_length_km": float(frames[0].length_km.sum()),
            "rebuilt_total_length_km": float(frames[1].length_km.sum()),
        }
    # Locate the rail projects driving a disproportionate change in stored length.
    frames = []
    for root in PACKAGES.values():
        with database(root / filename("railways")) as connection:
            frame = (
                pd.read_sql(
                    "SELECT line,sum(length_m)/1000 km FROM edges GROUP BY line",
                    connection,
                )
                .set_index("line")
                .km
            )
            frames.append(frame)
    changes = pd.concat(frames, axis=1, keys=["archive", "rebuilt"]).fillna(0)
    changes["delta"] = changes.rebuilt - changes.archive
    changes = changes.reindex(changes.delta.abs().sort_values(ascending=False).index)
    changes.to_csv(OUT / "rail-line-length-changes.csv")
    details["rail_largest_length_changes"] = (
        changes.head(10).reset_index().to_dict("records")
    )
    (OUT / "comparison-details.json").write_text(json.dumps(details, indent=2) + "\n")

    stats = comparison["statistics"]
    rows = []
    labels = {
        "roads": "Roads",
        "railways": "Rail",
        "maritime": "Maritime",
        "iww": "Inland waterways",
        "airport": "Air",
        "multimodal": "Intermodal links",
    }
    for mode in MODES:
        old, new = [stats[label][mode]["layers"] for label in PACKAGES]
        a, b = old["edges"]["rows"], new["edges"]["rows"]
        nodes = (
            "—"
            if "nodes" not in old
            else f"{old['nodes']['rows']:,} → {new['nodes']['rows']:,}"
        )
        length = (
            "—"
            if "stored_edge_km" not in old["edges"]
            else f"{100 * (new['edges']['stored_edge_km'] / old['edges']['stored_edge_km'] - 1):+.2f}%"
        )
        rows.append(
            f"<tr><td>{labels[mode]}</td><td>{nodes}</td><td>{a:,} → {b:,}</td><td>{100 * (b / a - 1):+.2f}%</td><td>{length}</td></tr>"
        )
    routes = details["air_routes"]
    air = details["airports"]
    graph_rows = []
    for mode in MODES:
        old, new = [details["graphs"][label][mode] for label in PACKAGES]
        graph_rows.append(
            f"<tr><td>{labels[mode]}</td><td>{old['components_in_edge_graph']:,} → {new['components_in_edge_graph']:,}</td><td>{old['largest_component_vertex_percent']:.2f}% → {new['largest_component_vertex_percent']:.2f}%</td></tr>"
        )
    top_rail = changes.head(6).round(1).to_html(border=0, classes="numbers")
    old, new = stats["Archive"], stats["Rebuilt"]
    road_count_change = 100 * (
        new["roads"]["layers"]["edges"]["rows"]
        / old["roads"]["layers"]["edges"]["rows"]
        - 1
    )
    road_km_change = 100 * (
        new["roads"]["layers"]["edges"]["stored_edge_km"]
        / old["roads"]["layers"]["edges"]["stored_edge_km"]
        - 1
    )
    transfer_count_change = (
        new["multimodal"]["layers"]["edges"]["rows"]
        - old["multimodal"]["layers"]["edges"]["rows"]
    )
    transfer_km_change = 100 * (
        new["multimodal"]["layers"]["edges"]["stored_edge_km"]
        / old["multimodal"]["layers"]["edges"]["stored_edge_km"]
        - 1
    )
    cost_rail = details["costs"]["africa_rails_costs.csv"]
    cost_road = details["costs"]["africa_corridors_costs.csv"]
    report = f"""<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Rebuilt transport package compared with archive/results</title>
<style>:root{{--radius:10px;--font-sans:system-ui,sans-serif}}body{{font-family:var(--font-sans);color:var(--foreground,#172b32);margin:0;line-height:1.55}}h1{{font-size:25px;line-height:1.25}}h2{{font-size:20px;margin-top:24px}}p{{max-width:85ch}}table{{border-collapse:collapse;width:100%;font-size:13px;font-variant-numeric:tabular-nums}}th,td{{text-align:right;padding:7px;border-bottom:1px solid var(--border,#ccd7db)}}th:first-child,td:first-child{{text-align:left}}img{{display:block;width:100%;height:auto}}figure{{margin:16px 0}}figcaption,.muted{{font-size:13px;color:var(--muted-foreground,#50636b)}}summary{{cursor:pointer;font-weight:650;padding:10px 0}}.scroll{{overflow-x:auto}}a{{color:var(--primary,#007f86)}}code{{font-size:0.9em}}</style>
<h1>Rebuilt package compared with archive/results</h1>
<p class="muted">9 November 2026 · Configured OSM snapshot: 28 September 2026 · Local package: <code>data/zenodo/next</code></p>
<p>The rebuild reproduces the broad network footprint, with a {road_count_change:.2f}% change in road edge records and a {road_km_change:.2f}% change in stored road edge length. This is a comparison with the actual <code>archive/results</code> files, not an expectation of historical checksum equality. Changes combine refreshed sources, reconstructed preparation inputs, recovered authored edits and repaired workflow behavior.</p>
<div class="scroll"><table><thead><tr><th>Mode</th><th>Nodes: archive → rebuilt</th><th>Edges: archive → rebuilt</th><th>Edge count</th><th>Stored edge-km</th></tr></thead><tbody>{"".join(rows)}</tbody></table></div>
<figure><img src="roads-comparison.png" alt="Archive and rebuilt road length density maps, and a map of the difference"><figcaption>Roads: stored edge-km assigned to the midpoint of each edge in 0.5° cells. Colours share a scale for archive and rebuild. Brown indicates lower density and green higher density in the difference map. This is approximate coverage, not a map of road construction or removal.</figcaption></figure>
<details open><summary>Interpretation and important differences</summary>
<p><b>Roads.</b> The continental pattern remains similar. The largest undirected edge component contains 97.23% of endpoint vertices, versus 94.91% in the archive, even though the number of components rises from 409 to 458. These percentages exclude isolated published nodes. Endpoint-country allocation gives changes of +3,882 stored edge-km for MAR, −2,468 for ESH and −5,202 for ESP. These are geographic scope/classification review flags, not evidence of real-world road loss. Mayotte, Réunion and Saint Helena have no roads in the new configured clip, versus about 244, 1,440 and 414 stored edge-km in the archive. Country changes also include +2,582 km for Mali and +1,791 km for Gabon. The separate CSV gives every endpoint-country total; border edges are split equally between their two country labels.</p>
<p><b>Rail.</b> Edge counts change little (+130), but stored length increases by 5,643 km. Much of the increase sits in East African project lines. Mtwara rises from 917 to 1,834 km; Morogoro–Makutupora from 344 to 688 km; Dar es Salaam–Morogoro from 194 to 387 km. Possible overlap, repeated alignments or inconsistent historical length treatment require review before interpreting this as extra coverage. These project files include recovered authored preparation, rather than a new independent infrastructure survey. Recomputed edge-graph components increase from 64 to 81, and the largest component shares 58.76% of endpoint vertices versus 60.53% previously; this needs connectivity review alongside the length changes.</p>
<p><b>Air.</b> Airports change from {old["airport"]["layers"]["nodes"]["rows"]} to {new["airport"]["layers"]["nodes"]["rows"]} and directed routes from {old["airport"]["layers"]["edges"]["rows"]:,} to {new["airport"]["layers"]["edges"]["rows"]:,}. IATA comparisons identify {air["common_iata_codes"]} shared airports, {len(air["archive_only"])} archive-only and {len(air["rebuilt_only"])} rebuilt-only codes. The archived NBJ selection has been restored as an additional airport alongside LAD, using configured OurAirports metadata without redirecting LAD flights. The separate OurAirports supplement has {old["airport_supplement"]["layers"]["nodes"]["rows"]} → {new["airport_supplement"]["layers"]["nodes"]["rows"]} records. There are {routes["common_directed_routes"]} common directed Orig/Dest pairs, {len(routes["archive_only"])} archive-only and {len(routes["rebuilt_only"])} rebuilt-only routes. No normalized route geometries match exactly: coordinates were refined with current local OurAirports data. A changed line in the overlay therefore need not mean a changed route.</p>
<p><b>Maritime and waterways.</b> Maritime has 48 more nodes and 92 more directed edge records; changes include the port merge and regenerated Suez connections. The map alone cannot attribute every change to a source or method. Inland waterways are closer: +15 nodes, +17 edges, +0.50% stored edge-km. Intermodal links change by {transfer_count_change:+,} records and their stored total length changes by {transfer_km_change:+.2f}%; changed nearest-facility geometry and network nodes merit inspection.</p>
<p><b>Recovered authorship.</b> An explicit staged recipe replays 19 guarded field edits: 12 rail facility labels, one rail comment, the Mwanza ferry-terminal line status and five yacht-club spelling corrections. Edits must match feature IDs, normalized geometry and expected values. The NBJ selection is an additional recipe item. Alternate port names and a Nairobi name at a matching location but different feature ID remain review-only candidates. These preserve historical author choices; they are not independent verification of present-day operating status.</p>
<p><b>Integrity and remaining gaps.</b> The rebuilt package passes the structural checks with zero unresolved endpoints and no missing source citations in its network layers. The archive has 5,933 unresolved road from-endpoints and 5,933 to-endpoints, plus seven unresolved rail endpoint references involving four missing nodes. It lacks the metadata workbook. The rebuilt workbook is copied from the reference and still needs a content refresh. Six primary Madagascar waypoint pairs remain disconnected; all 19 supplementary pairs connect.</p>
</details>
<details><summary>Transport geometry overlays</summary><figure><img src="transport-comparison.png" alt="Rail, inland waterway, maritime and air geometry comparison maps"><figcaption>Grey: common normalized geometry. Orange: archive-only geometry. Teal: rebuilt-only geometry. Direction is ignored and coordinates rounded to 0.000001°. Differently split lines and small coordinate shifts can appear changed. Airport nodes are also overlaid. The view is cropped to Africa and nearby waters; off-map routes still count in the metrics.</figcaption></figure></details>
<details><summary>Record-count chart</summary><figure><img src="network-counts.png" alt="Archive and rebuilt node and edge counts by transport mode on logarithmic axes"></figure></details>
<details><summary>Connectivity, costs and rail review detail</summary>
<p>These component counts are recomputed from published edge endpoints as an undirected graph. They exclude published isolated nodes and include endpoint IDs missing from an archived node layer. This avoids treating differently assigned stored component labels as directly comparable. The intermodal graph here contains transfer edges alone, not the union of every transport mode.</p>
<table><tr><th>Mode</th><th>Edge-graph components</th><th>Vertices in largest component</th></tr>{"".join(graph_rows)}</table>
<p>Road costs have {cost_road["archive_rows"]} → {cost_road["rebuilt_rows"]} rows; rail costs have {cost_rail["archive_rows"]:,} → {cost_rail["rebuilt_rows"]:,} rows. Summed road-corridor length changes from {cost_road["archive_total_length_km"]:,.0f} to {cost_road["rebuilt_total_length_km"]:,.0f} km ({100 * (cost_road["rebuilt_total_length_km"] / cost_road["archive_total_length_km"] - 1):+.2f}%). Corridors can share roads, so this sum is not a unique physical network length. Cost comparisons join by corridor name or rail line/status, grouping repeated labels and ignoring serialized row indices. These are modeled outputs in USD 2025 as labelled in the source tables, not current quotes. Lengths, road condition mix, recovered projects and route selection can change the cost estimates. The two detailed cost CSV comparisons retain every numeric measure for review.</p>
<p>Rail lines with the largest absolute stored-length changes (km):</p><div class="scroll">{top_rail}</div>
</details>
<details><summary>Files, method and follow-up plan</summary>
<p>Exportable maps are available as PNG and PDF: <a href="roads-comparison.pdf">roads</a>, <a href="transport-comparison.pdf">other transport modes</a>, <a href="network-counts.pdf">counts</a>. Tables: <a href="network-metrics.csv">network metrics</a>, <a href="road-country-lengths.csv">country road lengths</a>, <a href="africa_corridors_costs-comparison.csv">road costs</a>, <a href="africa_rails_costs-comparison.csv">rail costs</a>. Machine-readable evidence: <a href="comparison.json">comparison</a>, <a href="comparison-details.json">details</a>, <a href="archive-validation.json">archive integrity</a>.</p>
<p>All archive access was read-only. Network file hashes identify the exact baseline and rebuild. Count changes measure records, not independent physical assets; directed or overlapping edges can count the same physical alignment more than once. Stored length values retain each workflow’s measurement method and are not an independently recomputed geodesic estimate. Geometry overlays compare normalized coordinate sequences, not spatial proximity or topology. The road density difference scale clips at the 99th percentile and masks changes below 0.1 km per cell.</p>
<p>The prioritized backlog is <code>follow-up-plan.txt</code> in the project root. Highest-priority review covers rail overlap/length accounting, Madagascar routing, geographic scope, recovered authored edits and updated metadata. Simplifications include persistent selected-road IDs, smaller corridor intermediates, shared routing helpers and workflow-integrated validation.</p>
<p>Reproduce with the workflow environment: <code>python tools/compare_outputs.py</code>, then <code>python tools/describe_comparison.py</code>.</p>
</details></html>"""
    (OUT / "report.html").write_text(report)
    print("Written results/comparison/report.html", flush=True)


if __name__ == "__main__":
    main()

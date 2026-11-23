"""Recover narrowly evidenced authored edits, without treating the full diff as edits.

This is a one-time extraction, not a build dependency. Refuse to overwrite an
existing recipe so re-running against an already curated build cannot erase it.
"""

import hashlib
import json
from pathlib import Path

import geopandas as gpd
import pandas as pd
import shapely

DESTINATION = Path("incoming/opsis_aftdb_preparation/manual_edits/legacy_edits.json")


def geometry_key(geometry):
    return shapely.to_wkb(
        shapely.normalize(shapely.set_precision(geometry, 0.000001)), hex=True
    )


def clean(value):
    return None if pd.isna(value) else value


def geometry_only_names(old_path, new_path):
    frames = []
    for path in (old_path, new_path):
        frame = gpd.read_file(path, layer="nodes")
        frame["geometry_key"] = shapely.to_wkb(
            shapely.normalize(shapely.set_precision(frame.geometry.array, 0.000001)),
            hex=True,
        )
        frames.append(
            frame.loc[~frame.geometry_key.duplicated(False)].set_index("geometry_key")
        )
    old, new = frames
    candidates = []
    for key in old.index.intersection(new.index):
        a, b = old.loc[key], new.loc[key]
        if a.id != b.id and clean(a["name"]) is not None and clean(b["name"]) is None:
            candidates.append(
                {
                    "mode": "railways",
                    "layer": "nodes",
                    "archive_id": a.id,
                    "refreshed_id": b.id,
                    "field": "name",
                    "archive_value": a["name"],
                    "refreshed_value": None,
                    "geometry_wkt": a.geometry.wkt,
                    "reason": "Location matches, but feature IDs differ. Left for topology review rather than assigning a name to a potentially different vertex.",
                }
            )
    return candidates


def main():
    if DESTINATION.exists():
        raise SystemExit(f"Preserving existing recipe: {DESTINATION}")
    old_root, new_root = Path("archive/results"), Path("data/zenodo/next")
    patches, review, sources = [], [], []
    for mode, layer, fields in (
        ("railways", "nodes", ("name", "infra", "facility", "comment")),
        ("railways", "edges", ("status",)),
        ("iww", "nodes", ("infra",)),
        ("maritime", "nodes", ("name", "fullname")),
    ):
        paths = [root / f"africa_{mode}_network.gpkg" for root in (old_root, new_root)]
        frames = [gpd.read_file(path, layer=layer).set_index("id") for path in paths]
        sources.extend(paths)
        old, new = frames
        for node_id in old.index.intersection(new.index):
            a, b = old.loc[node_id], new.loc[node_id]
            if geometry_key(a.geometry) != geometry_key(b.geometry):
                continue
            for field in fields:
                before, after = clean(b[field]), clean(a[field])
                if before == after:
                    continue
                candidate = {
                    "mode": mode,
                    "layer": layer,
                    "id": node_id,
                    "geometry_wkb_hex": geometry_key(b.geometry),
                    "field": field,
                    "expected": before,
                    "value": after,
                }
                if (
                    mode == "railways"
                    and layer == "nodes"
                    and after is not None
                    and field in {"name", "facility", "comment"}
                    and (
                        before is None
                        or (
                            field == "facility"
                            and before == "port"
                            and str(after).startswith("port (")
                        )
                    )
                ):
                    candidate["reason"] = (
                        "Stable ID and geometry; archive preserves a specific authored name/facility/comment absent or less specific in the refreshed base."
                    )
                    patches.append(candidate)
                    continue
                if (
                    mode == "iww"
                    and before == "IWW yatch club"
                    and after == "IWW yacht club"
                ):
                    candidate["reason"] = (
                        "Localized spelling correction present in v3; retain node identity and geometry."
                    )
                    patches.append(candidate)
                    continue
                # A conflicting operating status needs the original raw input
                # as evidence, rather than assuming the older result is right.
                if (
                    mode == "railways"
                    and layer == "edges"
                    and node_id == "raile_666602220874"
                    and before == "disused"
                    and after == "open"
                ):
                    raw = Path(
                        "archive/incoming_data/new_rail_developments/africa_rail_network/network_data/africa_rail_network.geojson"
                    )
                    original = gpd.read_file(raw)
                    match = original.loc[
                        original.oid.astype(str) == node_id.removeprefix("raile_")
                    ]
                    if (
                        len(match) == 1
                        and match.iloc[0].status == before
                        and geometry_key(match.iloc[0].geometry)
                        == candidate["geometry_wkb_hex"]
                    ):
                        candidate["reason"] = (
                            "Archived original rail input says disused, while v3 deliberately marks this unchanged Mwanza-Lake Ferries Terminal edge open."
                        )
                        sources.append(raw)
                        patches.append(candidate)
                        continue
                candidate["reason"] = (
                    "Ambiguous conflict, clearing of source attributes, or naming alternative; not automatically restored."
                )
                review.append(candidate)
    old_air = gpd.read_file(old_root / "africa_airport_network.gpkg", layer="nodes")
    new_air = gpd.read_file(new_root / "africa_airport_network.gpkg", layer="nodes")
    reference_path = Path("incoming/airports/africa_airports_ourairport.gpkg")
    reference = gpd.read_file(reference_path)
    additions = []
    if "NBJ" in set(old_air.iata_code) - set(new_air.iata_code):
        archived = old_air.loc[old_air.iata_code == "NBJ"].iloc[0]
        current = reference.loc[reference.iata_code == "NBJ"]
        assert len(current) == 1 and current.iloc[0]["type"] != "closed"
        assert "LAD" in set(old_air.iata_code) & set(new_air.iata_code)
        additions.append(
            {
                "iata_code": "NBJ",
                "country": archived.country,
                "iso3": archived.iso3,
                "archive_id": archived.id,
                "archive_name": archived["name"],
                "archive_geometry_wkt": archived.geometry.wkt,
                "reference_id": int(current.iloc[0].id),
                "reason": "Explicit additional airport in v3, absent from World Bank route nodes. Retain LAD and all its routes. Prefer configured OurAirports name/coordinates for NBJ; do not invent flights.",
            }
        )
    sources.extend(
        [
            old_root / "africa_airport_network.gpkg",
            new_root / "africa_airport_network.gpkg",
            reference_path,
        ]
    )
    recipe = {
        "schema_version": 1,
        "source_record": "Zenodo 17861120 v3, local archive/results",
        "matching": "Stable feature ID and normalized geometry rounded to 0.000001 degrees; apply-time expected-value guards.",
        "patches": patches,
        "add_airports": additions,
        "source_sha256": {},
    }
    for path in sorted(set(sources)):
        with path.open("rb") as stream:
            recipe["source_sha256"][str(path)] = hashlib.file_digest(
                stream, "sha256"
            ).hexdigest()
    DESTINATION.parent.mkdir(parents=True, exist_ok=True)
    DESTINATION.write_text(json.dumps(recipe, indent=2) + "\n")
    report = {
        "accepted_field_edits": len(patches),
        "airport_additions": len(additions),
        "review_only_differences": review,
        "deferred_geometry_only_matches": geometry_only_names(
            old_root / "africa_railways_network.gpkg",
            new_root / "africa_railways_network.gpkg",
        ),
        "interpretation": "Recovered historical authorship, not independent verification of present-day operating status. NBJ is additional to LAD, not a substitution.",
        "not_inferred": [
            "Road segment/geometry differences: refreshed OSM and segmentation are not evidence of authored edits. Corridor workbook edits are already staged as inputs.",
            "East African rail geometry/length discrepancies: possible overlapping project inputs, requiring separate geometry review.",
            "Bulk airport coordinate differences and maritime port statistics: source updates are not automatically reverted.",
        ],
    }
    Path("results/manual-edit-audit.json").write_text(
        json.dumps(report, indent=2) + "\n"
    )
    print(
        f"Extracted {len(patches)} field edits and {len(additions)} airport additions; {len(review)} differences left for review."
    )


if __name__ == "__main__":
    main()

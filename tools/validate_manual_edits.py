"""Verify recovered edits and citations survive into the published package."""

import json
from pathlib import Path

import geopandas as gpd
import shapely


def main():
    recipe = json.loads(
        Path(
            "incoming/opsis_aftdb_preparation/manual_edits/legacy_edits.json"
        ).read_text()
    )
    package = Path("data/zenodo/next")
    frames, errors, verified = {}, [], []
    for patch in recipe["patches"]:
        key = patch["mode"], patch["layer"]
        if key not in frames:
            frames[key] = gpd.read_file(
                package / f"africa_{key[0]}_network.gpkg", layer=key[1]
            ).set_index("id")
        frame = frames[key]
        if patch["id"] not in frame.index:
            errors.append(f"Missing edited ID: {patch['id']}")
            continue
        row = frame.loc[patch["id"]]
        geometry = shapely.to_wkb(
            shapely.normalize(shapely.set_precision(row.geometry, 0.000001)), hex=True
        )
        if (
            row[patch["field"]] != patch["value"]
            or geometry != patch["geometry_wkb_hex"]
        ):
            errors.append(
                f"Edited value/geometry not preserved: {patch['id']}/{patch['field']}"
            )
        elif "Authored preparation edits recovered" not in row.source:
            errors.append(f"Missing edit citation: {patch['id']}/{patch['field']}")
        else:
            verified.append(
                {"id": patch["id"], "field": patch["field"], "value": patch["value"]}
            )
    nodes = gpd.read_file(package / "africa_airport_network.gpkg", layer="nodes")
    edges = gpd.read_file(package / "africa_airport_network.gpkg", layer="edges")
    supplement = gpd.read_file(
        package / "africa_airport_ourairport.gpkg", layer="nodes"
    )
    for addition in recipe["add_airports"]:
        code = addition["iata_code"]
        match = nodes.loc[nodes.iata_code == code]
        if (
            len(match) != 1
            or "Authored preparation edits recovered" not in match.iloc[0].source
        ):
            errors.append(f"Curated airport/citation missing or ambiguous: {code}")
        if code not in set(supplement.iata_code):
            errors.append(
                f"Curated airport missing from OurAirports supplement: {code}"
            )
    # NBJ was a separate authored selection, never a LAD route substitution.
    if any(a["iata_code"] == "NBJ" for a in recipe["add_airports"]):
        codes = nodes.set_index("iata_code")
        if (
            not {"LAD", "NBJ"}.issubset(codes.index)
            or codes.loc["LAD", "id"] == codes.loc["NBJ", "id"]
        ):
            errors.append("LAD and NBJ must remain distinct")
        elif (
            (edges.Orig == "LAD") & (edges.from_id != codes.loc["LAD", "id"])
        ).any() or (
            (edges.Dest == "LAD") & (edges.to_id != codes.loc["LAD", "id"])
        ).any():
            errors.append("LAD route endpoints were redirected")
    report = {
        "passed": not errors,
        "verified_field_edits": verified,
        "airport_additions": recipe["add_airports"],
        "errors": errors,
    }
    Path("results/manual-edit-validation.json").write_text(
        json.dumps(report, indent=2) + "\n"
    )
    print(
        json.dumps(
            {
                "passed": not errors,
                "verified_field_edits": len(verified),
                "errors": errors,
            },
            indent=2,
        )
    )
    raise SystemExit(bool(errors))


if __name__ == "__main__":
    main()

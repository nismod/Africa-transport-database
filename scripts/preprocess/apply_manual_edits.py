"""Apply explicit, guarded legacy attribute edits before downstream processing."""

import json
from pathlib import Path

import click
import geopandas as gpd
import pandas as pd
import shapely


def apply_patches(frame, patches):
    result = frame.copy()
    for patch in patches:
        matches = result.index[result.id == patch["id"]]
        if len(matches) != 1:
            raise ValueError(f"Manual edit ID is missing or ambiguous: {patch['id']}")
        index = matches[0]
        geometry = shapely.to_wkb(
            shapely.normalize(
                shapely.set_precision(result.at[index, "geometry"], 0.000001)
            ),
            hex=True,
        )
        if geometry != patch["geometry_wkb_hex"]:
            raise ValueError(f"Manual edit geometry conflict: {patch['id']}")
        field = patch["field"]
        if field not in {"name", "facility", "comment", "status", "infra"}:
            raise ValueError(f"Unsupported manual edit field: {field}")
        actual = result.at[index, field]
        actual = None if pd.isna(actual) else actual
        if actual not in (patch["expected"], patch["value"]):
            raise ValueError(
                f"Manual edit value conflict: {patch['id']}/{field}: {actual!r}"
            )
        result.at[index, field] = patch["value"]
    return result


@click.command()
@click.option("--network", required=True, type=click.Path(exists=True))
@click.option("--edits", required=True, type=click.Path(exists=True))
@click.option("--mode", required=True, type=click.Choice(["railways", "iww"]))
@click.option("--output-network", required=True, type=click.Path())
@click.option("--report", required=True, type=click.Path())
def main(network, edits, mode, output_network, report):
    recipe = json.loads(Path(edits).read_text())
    patches = [p for p in recipe["patches"] if p["mode"] == mode]
    frames = {}
    for layer in ("nodes", "edges"):
        frame = gpd.read_file(network, layer=layer)
        frames[layer] = apply_patches(
            frame, [p for p in patches if p["layer"] == layer]
        )
    if mode == "iww":
        infra = frames["nodes"].set_index("id").infra
        for endpoint in ("from", "to"):
            frames["edges"][f"{endpoint}_infra"] = frames["edges"][
                f"{endpoint}_id"
            ].map(infra)
    # Validate all patches before starting a new output file.
    for layer, frame in frames.items():
        frame.to_file(output_network, layer=layer, driver="GPKG")
    Path(report).parent.mkdir(parents=True, exist_ok=True)
    Path(report).write_text(
        json.dumps(
            {"mode": mode, "applied_field_edits": len(patches), "edits": patches},
            indent=2,
        )
        + "\n"
    )
    print(f"Applied {len(patches)} guarded {mode} field edits")


if __name__ == "__main__":
    main()

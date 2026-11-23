"""Recover minimal authored rail project inputs and a named Suez selection.

The legacy rail network is used only to recover project-level preparation
geometries whose separate editing files are absent. The new rail network is
rebuilt from the pinned base network and these project inputs. This is not an
independent reproduction of the recovered hand edits.
"""

import hashlib
import json
import tempfile
from pathlib import Path

import geopandas as gpd

ROOT = Path("incoming/opsis_aftdb_preparation")


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def main():
    source = ROOT / "rail_reference/legacy_network.gpkg"
    entries = []
    if source.exists():
        edges = gpd.read_file(source, layer="edges")
        nodes = gpd.read_file(source, layer="nodes")
        selections = {
            "togo_lines.gpkg": edges.line == "Lomé – Cinkassé Railway",
            "kinsasha_rail.gpkg": edges.line == "Kinshasa - Ilebo Railway",
            "tanzania_sgr_lines.gpkg": (
                (edges.country == "Tanzania")
                & (edges.gauge.astype(str) == "1435")
                & (edges.line != "Isaka - Kigali - Gitega Standard Gauge Railway")
            ),
        }
        source_digest = digest(source)
        for name, selection in selections.items():
            target = ROOT / "rail_projects" / name
            lines = edges.loc[selection].copy()
            if lines.empty:
                raise ValueError(f"No legacy project geometries for {name}")
            point_ids = set(lines.from_id) | set(lines.to_id)
            points = nodes.loc[nodes.id.isin(point_ids)].copy()
            points = points.rename(columns={"infra": "type"})
            points = points[
                [c for c in ("name", "type", "facility", "geometry") if c in points]
            ]
            lines = lines[
                ["country", "line", "status", "mode", "gauge", "comment", "geometry"]
            ]
            if not target.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
                    temporary = Path(tmp) / name
                    lines.to_file(temporary, layer="lines", driver="GPKG")
                    if name != "kinsasha_rail.gpkg":
                        points.to_file(temporary, layer="nodes", driver="GPKG")
                    temporary.replace(target)
            entries.append(
                {
                    "source": str(source),
                    "source_sha256": source_digest,
                    "destination": str(target),
                    "sha256": digest(target),
                    "selection": sorted(lines.line.unique().tolist()),
                    "edges": len(lines),
                    "nodes": len(points),
                    "method": "Recover authored project geometry/attributes from the legacy preparation network; rebuild topology downstream",
                }
            )
            print(f"Recovered {name}: {len(lines)} project line segments")
    waterways = Path("incoming/osm/egypt-latest-free.shp/gis_osm_waterways_free_1.shp")
    target = ROOT / "suez/suez_canal_ids.csv"
    if waterways.exists():
        frame = gpd.read_file(waterways)
        # An explicit name allowlist avoids including the separately named
        # freshwater canal. Retain both the main and new navigation channels.
        names = {"قناة السويس", "قناة السويس الجديدة", "Suez Canal", "New Suez Canal"}
        selected = frame.loc[(frame.fclass == "canal") & frame.name.isin(names)]
        if selected.empty:
            raise ValueError("No explicitly named Suez Canal waterways found")
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            selected[["osm_id"]].drop_duplicates().sort_values("osm_id").to_csv(
                target, index=False
            )
        entries.append(
            {
                "source": str(waterways),
                "source_sha256": digest(waterways),
                "destination": str(target),
                "sha256": digest(target),
                "method": "Select canal features using the explicit main/new Suez Canal name allowlist",
                "names": sorted(names),
                "selected_osm_ids": selected.osm_id.tolist(),
            }
        )
        print(f"Selected {len(selected)} named Suez Canal segments")
    ROOT.mkdir(parents=True, exist_ok=True)
    (ROOT / "derived-provenance.json").write_text(
        json.dumps(entries, indent=2, ensure_ascii=False) + "\n"
    )


if __name__ == "__main__":
    main()

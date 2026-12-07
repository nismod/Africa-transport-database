"""Copy essential legacy inputs without modifying the syncing archive.

Run again as more files arrive. The workflow reads the staged copies only.
Large road extracts are deliberately excluded: they need a separate source
and snapshot decision rather than silently replacing the configured OSM data.
"""

import argparse
import hashlib
import json
import shutil
import sqlite3
import tempfile
import time
import zipfile
from pathlib import Path

SOURCES = {
    "rail_reference/legacy_network.gpkg": "processed_data/infrastructure/africa_railways_network.gpkg",
    "rail_reference/Togo.gpkg": "incoming_data/new_rail_developments/gpkg/Togo.gpkg",
    "ports/edges_maritime_corrected.gpkg": "incoming_data/ports/global_ports/edges_maritime_corrected.gpkg",
    "ports/africa_ports.gpkg": "incoming_data/ports/africa_ports.gpkg",
    "ports/all_ports_matches.xlsx": "incoming_data/ports/all_ports_matches.xlsx",
    "ports/port_utilization.csv": "incoming_data/Global port supply-chains/Port_statistics/Port_statistics/port_utilization.csv",
    "admin_boundaries/un_pop_df.gpkg": "processed_data/admin_boundaries/un_urban_population/un_pop_df.gpkg",
    "admin_boundaries/ccg_country_codes.csv": "processed_data/admin_boundaries/ccg_country_codes.csv",
    "IWW_ports/africa_IWW_ports.xlsx": "incoming_data/IWW_ports/africa_IWW_ports.xlsx",
    "costs/Roads_Costs.xlsx": "incoming_data/Roads_Costs.xlsx",
    "costs/Rail_Costs.xlsx": "incoming_data/Rail_Costs.xlsx",
    **{
        f"corridors/{name}.xlsx": f"incoming_data/{name}.xlsx"
        for name in (
            "road_corridors",
            "Lobito_corridor",
            "TA_corridor",
            "TSH_corridor",
            "NS_corridor",
            "MDG_corridor",
        )
    },
    **{
        f"portwatch/{name}_average_2019-2024.csv": f"incoming_data/Global port supply-chains/Ports Updated 2025/{name}_average_2019-2024.csv"
        for name in ("port_calls", "port_capacity_called", "port_turn_around_time")
    },
    **{
        f"rail_projects/{name}.gpkg": f"incoming_data/new_rail_developments/gpkg/{name}.gpkg"
        for name in (
            "17D.1",
            "togo_lines",
            "Team",
            "Dar_es",
            "eastafrica_rail",
            "kinsasha_rail",
            "tanzania_sgr_lines",
        )
    },
    **{
        f"rail_projects/guinea_rail.{ext}": f"incoming_data/new_rail_developments/guinea_rail.{ext}"
        for ext in ("shp", "shx", "dbf", "prj", "cpg")
    },
    "suez/suez_canal_ids.csv": "incoming_data/egypt-latest-free.shp/suez_canal_ids.csv",
}


def signature(path):
    stat = path.stat()
    return stat.st_size, stat.st_mtime_ns


def checksum(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def stage(source, destination):
    before = signature(source)
    if not before[0] or time.time() - source.stat().st_mtime < 30:
        raise ValueError("empty or recently modified; retry after syncing")
    wal = Path(str(source) + "-wal")
    if wal.exists() and wal.stat().st_size:
        raise ValueError("nonempty SQLite WAL; wait for a complete database export")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as temp:
        copied = Path(temp) / destination.name
        shutil.copyfile(source, copied)
        digest = checksum(copied)
        if (
            signature(source) != before
            or checksum(source) != digest
            or signature(source) != before
        ):
            raise ValueError("source changed while copying; retry after syncing")
        if copied.suffix == ".xlsx":
            with zipfile.ZipFile(copied) as workbook:
                if workbook.testzip() is not None:
                    raise ValueError("incomplete workbook")
        elif copied.suffix == ".gpkg":
            with sqlite3.connect(f"file:{copied}?immutable=1", uri=True) as database:
                if database.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise ValueError("incomplete GeoPackage")
        if destination.exists():
            if checksum(destination) != digest:
                raise ValueError(
                    "staged file differs; preserve it and review the source change"
                )
        else:
            copied.replace(destination)
    return {"bytes": before[0], "sha256": digest}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, default=Path("archive"))
    parser.add_argument(
        "--destination", type=Path, default=Path("incoming/opsis_aftdb_preparation")
    )
    args = parser.parse_args()
    archive = args.archive.resolve()
    destination = args.destination.resolve()
    if destination == archive or archive in destination.parents:
        parser.error("destination must be outside the read-only archive")
    inventory = []
    derived_path = destination / "derived-provenance.json"
    derived = (
        {
            str(Path(entry["destination"]).resolve()): entry
            for entry in json.loads(derived_path.read_text())
        }
        if derived_path.exists()
        else {}
    )
    for target, relative in SOURCES.items():
        source = archive / relative
        entry = {"source": str(source), "destination": str(destination / target)}
        try:
            entry.update(stage(source, destination / target))
            entry["status"] = "staged"
        except (
            OSError,
            ValueError,
            sqlite3.DatabaseError,
            zipfile.BadZipFile,
        ) as error:
            entry.update(status="pending", reason=str(error))
            recovered = derived.get(str(destination / target))
            if (
                not source.exists()
                and recovered
                and (destination / target).exists()
                and checksum(destination / target) == recovered["sha256"]
            ):
                entry.update(status="recovered", derivation=str(derived_path))
                entry.pop("reason", None)
        inventory.append(entry)
        print(entry["status"], target)
    destination.mkdir(parents=True, exist_ok=True)
    (destination / "provenance.json").write_text(json.dumps(inventory, indent=2) + "\n")
    print(
        f"Ready {sum(e['status'] in {'staged', 'recovered'} for e in inventory)}/{len(inventory)} inputs"
    )


if __name__ == "__main__":
    main()

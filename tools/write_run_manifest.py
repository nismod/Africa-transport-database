"""Record source, preparation and output hashes for a validated rebuild."""

import argparse
import hashlib
import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path

from validate_package import FILES


def checksum(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read_json(path):
    return json.loads(Path(path).read_text())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package", type=Path, default=Path("data/zenodo/next"))
    parser.add_argument(
        "--validation", type=Path, default=Path("results/package-validation.json")
    )
    parser.add_argument(
        "--output", type=Path, default=Path("results/rebuild-manifest.json")
    )
    args = parser.parse_args()
    validation = read_json(args.validation)
    if not validation.get("passed"):
        raise SystemExit(
            "Package validation must pass before recording a completed rebuild"
        )
    code = [
        Path(name)
        for name in ("Snakefile", "environment.yml", "pyproject.toml", "config.json")
    ]
    for folder in ("rules", "scripts", "src", "tools"):
        code.extend(p for p in Path(folder).rglob("*") if p.suffix in {".py", ".smk"})
    config = read_json("config.json")
    manifest = {
        "created_utc": datetime.now(UTC).isoformat(),
        "reference": "https://zenodo.org/records/17861120",
        "configuration": {
            key: config[key]
            for key in ("paths", "osm_snapshot", "package_metadata")
            if key in config
        },
        "git_head": subprocess.check_output(
            ["git", "rev-parse", "HEAD"], text=True
        ).strip(),
        "uncommitted_tracked_changes": subprocess.check_output(
            ["git", "diff", "--name-only"], text=True
        ).splitlines(),
        "code_sha256": {str(path): checksum(path) for path in sorted(set(code))},
        "execution_environment": read_json("results/execution-environment.json"),
        "preparation_inputs": read_json(
            "incoming/opsis_aftdb_preparation/provenance.json"
        ),
        "recovered_preparation": read_json(
            "incoming/opsis_aftdb_preparation/derived-provenance.json"
        ),
        "legacy_edit_recipe": read_json(
            "incoming/opsis_aftdb_preparation/manual_edits/legacy_edits.json"
        ),
        "legacy_edit_application": {
            mode: read_json(f"results/{mode}-manual-edits.json")
            for mode in ("railways", "iww")
        },
        "legacy_edit_validation": read_json("results/manual-edit-validation.json"),
        "osm_road_extract": read_json("results/osm-roads-info.json"),
        "osm_road_references": read_json("data/road_topology/reference_counts.json"),
        "road_corridor_connectivity": read_json(
            "results/road-corridor-connectivity.json"
        ),
        "package": {
            name: {
                "bytes": (args.package / name).stat().st_size,
                "sha256": checksum(args.package / name),
            }
            for name in FILES
        },
        "validation": validation,
        "method_notes": [
            "Road topology is rebuilt from the configured OSM snapshot using shared OSM node references.",
            "Country labels are normalized before road connectivity; caches preserve border edges in both countries.",
            "Missing rail editing files are recovered as project-level subsets of the legacy preparation network, not independently researched.",
            "Airports use World Bank country labels and routes, refined with matching OurAirports locations and names.",
            "Nineteen guarded legacy field edits are replayed before downstream processing. NBJ is restored as an additional curated airport using configured OurAirports metadata, without redirecting LAD routes or inventing flights.",
            "Suez connection endpoints are located on the regenerated named canal network rather than historical sequential IDs.",
            "The reference package defines expected files and schemas; refreshed row counts and checksums are allowed to differ.",
            "Road coverage follows the configured OSM geographic extract; Mayotte, Reunion and Saint Helena have transport facilities but no source roads in this extract.",
            "Six primary Madagascar corridor waypoint pairs cross disconnected road components; all 19 supplementary pairs are connected. Details are recorded in road_corridor_connectivity.",
        ],
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(manifest, indent=2) + "\n")
    print(f"Wrote {args.output}")


if __name__ == "__main__":
    main()

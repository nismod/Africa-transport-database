"""Download HeiGIT's Planet Road Surface GeoPackages for the in-scope countries.

HeiGIT publish one dataset per country on HDX (organization
heidelberg-institute-for-geoinformation-technology, title "Planet Road
Surface"): AI-derived surface class (2020, 2024), road width class and a
passability index for arterial OSM ways, from PlanetScope imagery. One
package_search call lists them all; each package's GeoPackage resource is
downloaded for the requested ISO3 codes.

A country is downloaded again only when HDX reports a newer
``last_modified`` than the manifest, or its file is missing. The manifest
records, per country, the HDX package, resource URL, ``last_modified``,
file, bytes and SHA-256, and lists requested countries without a dataset.

Licence (HDX): non-commercial use only; contains derivatives of PlanetScope
imagery; redistribution subject to Planet Labs PBC licensing terms.
"""

import json
from pathlib import Path

import click
import requests

from aftdb.downloads import USER_AGENT, fetch

HDX_SEARCH = "https://data.humdata.org/api/3/action/package_search"
QUERY = 'organization:heidelberg-institute-for-geoinformation-technology AND title:"Planet Road Surface"'


def catalog():
    response = requests.get(
        HDX_SEARCH, params={"q": QUERY, "rows": 1000},
        headers={"User-Agent": USER_AGENT}, timeout=60,
    )
    response.raise_for_status()
    entries = {}
    for package in response.json()["result"]["results"]:
        groups = package.get("groups") or []
        url = next((r["url"] for r in package.get("resources", [])
                    if (r.get("format") or "").lower() == "geopackage"), None)
        if not groups or not url:
            continue
        entries[groups[0]["name"].upper()] = {
            "iso3": groups[0]["name"].upper(),
            "country": groups[0]["title"],
            "hdx_package": package["name"],
            "url": url,
            "last_modified": package.get("last_modified"),
            "license": package.get("license_other") or package.get("license_title"),
        }
    return entries


@click.command()
@click.option("--iso3", "codes", required=True, help="Comma-separated ISO3 codes to fetch")
@click.option("--output-dir", required=True, type=click.Path())
@click.option("--manifest", "manifest_path", required=True, type=click.Path())
def main(codes, output_dir, manifest_path):
    codes = sorted(set(codes.split(",")))
    output_dir = Path(output_dir)
    previous = {}
    if Path(manifest_path).exists():
        previous = {c["iso3"]: c for c in json.loads(Path(manifest_path).read_text())["countries"]}
    available = catalog()
    print(f"{len(available)} Planet Road Surface datasets on HDX", flush=True)
    records, missing = [], []
    for iso3 in codes:
        entry = available.get(iso3)
        if entry is None:
            missing.append(iso3)
            continue
        path = output_dir / f"{iso3}.gpkg"
        known = previous.get(iso3)
        if (known and path.exists() and known["last_modified"] == entry["last_modified"]
                and path.stat().st_size == known["bytes"]):
            records.append(known)
            print(f"{iso3}: unchanged", flush=True)
            continue
        record = fetch(entry["url"], path)
        records.append({**entry, "file": path.name, **record})
        print(f"{iso3}: {record['bytes'] / 1e6:,.1f} MB", flush=True)
    Path(manifest_path).write_text(json.dumps(
        {"source": HDX_SEARCH, "query": QUERY, "countries": records,
         "requested_without_dataset": missing},
        indent=1, ensure_ascii=False,
    ))
    print(f"{len(records)} countries; no dataset for {', '.join(missing) or 'none'}")


if __name__ == "__main__":
    main()

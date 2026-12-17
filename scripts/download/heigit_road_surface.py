"""Download one of HeiGIT's per-country road surface datasets from HDX.

HeiGIT publish one HDX dataset per country (organization
heidelberg-institute-for-geoinformation-technology), titled
"{Country}: {title}". Two are used here:

- "Planet Road Surface, Width, and Passability Data": AI-derived surface
  class (2020, 2024), road width class and passability for arterial OSM
  ways, from PlanetScope imagery. Licence (HDX): non-commercial use only;
  contains derivatives of PlanetScope imagery; redistribution subject to
  Planet Labs PBC licensing terms.
- "Road Surface Data": surface predicted from Mapillary street-level
  imagery (Randhawa et al. 2025, https://doi.org/10.1016/j.isprsjprs.2025.02.020).

One package_search call lists the datasets; each one's GeoPackage resource
is downloaded for the requested ISO3 codes. A country is downloaded again
only when HDX reports a newer ``last_modified`` than the manifest, or its
file is missing or changed size. A file already on disk with no manifest
record is adopted (and hashed) if its size matches the server's.

The manifest records, per country, the HDX package, resource URL,
``last_modified``, licence, file, bytes and SHA-256, and lists requested
countries without a dataset.
"""

import json
from pathlib import Path

import click
import requests

from aftdb.downloads import USER_AGENT, fetch, sha256

HDX_SEARCH = "https://data.humdata.org/api/3/action/package_search"
ORGANIZATION = "heidelberg-institute-for-geoinformation-technology"


def catalog(title):
    query = f'organization:{ORGANIZATION} AND title:"{title}"'
    response = requests.get(
        HDX_SEARCH, params={"q": query, "rows": 1000},
        headers={"User-Agent": USER_AGENT}, timeout=60,
    )
    response.raise_for_status()
    entries = {}
    for package in response.json()["result"]["results"]:
        if not package["title"].endswith(f": {title}"):
            continue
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
    return query, entries


def remote_size(url):
    response = requests.head(url, allow_redirects=True, timeout=60,
                             headers={"User-Agent": USER_AGENT})
    response.raise_for_status()
    length = response.headers.get("Content-Length")
    return int(length) if length else None


@click.command()
@click.option("--title", required=True, help='HDX dataset title after "{Country}: "')
@click.option("--iso3", "codes", required=True, help="Comma-separated ISO3 codes to fetch")
@click.option("--file-name", default="{ISO3}.gpkg", show_default=True,
              help="Local file name; {ISO3} and {iso3} are replaced")
@click.option("--output-dir", required=True, type=click.Path())
@click.option("--manifest", "manifest_path", required=True, type=click.Path())
def main(title, codes, file_name, output_dir, manifest_path):
    codes = sorted(set(codes.split(",")))
    output_dir = Path(output_dir)
    previous = {}
    if Path(manifest_path).exists():
        previous = {c["iso3"]: c for c in json.loads(Path(manifest_path).read_text())["countries"]}
    query, available = catalog(title)
    print(f'{len(available)} "{title}" datasets on HDX', flush=True)
    records, missing = [], []
    for iso3 in codes:
        entry = available.get(iso3)
        if entry is None:
            missing.append(iso3)
            continue
        path = output_dir / file_name.format(ISO3=iso3, iso3=iso3.lower())
        known = previous.get(iso3)
        if (known and path.exists() and known["last_modified"] == entry["last_modified"]
                and path.stat().st_size == known["bytes"]):
            records.append(known)
            print(f"{iso3}: unchanged", flush=True)
            continue
        if not known and path.exists() and path.stat().st_size == remote_size(entry["url"]):
            record = {"bytes": path.stat().st_size, "sha256": sha256(path)}
            print(f"{iso3}: adopted existing file", flush=True)
        else:
            record = fetch(entry["url"], path)
            print(f"{iso3}: {record['bytes'] / 1e6:,.1f} MB", flush=True)
        records.append({**entry, "file": path.name, **record})
    Path(manifest_path).write_text(json.dumps(
        {"source": HDX_SEARCH, "query": query, "countries": records,
         "requested_without_dataset": missing},
        indent=1, ensure_ascii=False,
    ))
    print(f"{len(records)} countries; no dataset for {', '.join(missing) or 'none'}")


if __name__ == "__main__":
    main()

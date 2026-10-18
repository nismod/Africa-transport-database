"""Download and verify the published AfTS-Db road network."""

import argparse
import hashlib
from pathlib import Path

import requests


RECORD_ID = "17861120"
FILENAME = "africa_roads_network.gpkg"
DOWNLOAD_URL = (
    f"https://zenodo.org/records/{RECORD_ID}/files/{FILENAME}?download=1"
)
EXPECTED_MD5 = "36d858f938395f7fbfc270e35977f56c"
CHUNK_SIZE = 1024 * 1024


def calculate_md5(path: Path) -> str:
    digest = hashlib.md5()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(CHUNK_SIZE), b""):
            digest.update(chunk)
    return digest.hexdigest()


def download_aftsdb(output: Path) -> None:
    output = output.expanduser().resolve()

    if output.exists():
        print(f"Checking existing file: {output}", flush=True)
        if calculate_md5(output) != EXPECTED_MD5:
            raise ValueError(
                "Existing file does not match the selected Zenodo release. "
                "It has not been changed. Choose another output path "
                "or inspect the existing file."
            )
        print("Checksum passed. Reusing existing file.")
        return

    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_name(output.name + ".part")

    if temporary.exists():
        raise FileExistsError(
            f"Temporary file already exists: {temporary}. "
            "Check whether another download is running before removing it."
        )

    print(f"Downloading AfTS-Db from Zenodo record {RECORD_ID}", flush=True)
    digest = hashlib.md5()
    downloaded = 0
    next_report = 100 * CHUNK_SIZE

    try:
        with temporary.open("xb") as destination:
            with requests.get(
                DOWNLOAD_URL,
                stream=True,
                timeout=(30, 120),
            ) as response:
                response.raise_for_status()

                for chunk in response.iter_content(chunk_size=CHUNK_SIZE):
                    if not chunk:
                        continue

                    destination.write(chunk)
                    digest.update(chunk)
                    downloaded += len(chunk)

                    if downloaded >= next_report:
                        print(
                            f"Downloaded {downloaded / CHUNK_SIZE:.0f} MiB",
                            flush=True,
                        )
                        next_report += 100 * CHUNK_SIZE

        if digest.hexdigest() != EXPECTED_MD5:
            raise ValueError("Downloaded file failed the MD5 checksum check.")

        if output.exists():
            raise FileExistsError(
                f"Output appeared during download; refusing to replace: {output}"
            )

        temporary.rename(output)

    except Exception:
        temporary.unlink(missing_ok=True)
        raise

    print(f"Checksum passed. Saved: {output}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        required=True,
        type=Path,
        help="Destination path for the AfTS-Db road GeoPackage.",
    )
    args = parser.parse_args()
    download_aftsdb(args.output)


if __name__ == "__main__":
    main()
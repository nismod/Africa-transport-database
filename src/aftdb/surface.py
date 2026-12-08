"""Planet road surface attributes, and filling missing OSM surface tags.

HeiGIT's Planet Road Surface datasets classify arterial OSM ways (motorway to
secondary) from PlanetScope imagery. Each way's classes are joined to every
topology edge cut from it (``osm_way_id``):

- ``planet_surface_2024``, ``planet_surface_2020``: paved, unpaved or unknown;
- ``planet_width_class``: road width class (1 narrowest to 3 widest).

Where the OSM way has no ``surface`` tag and Planet 2024 says paved or
unpaved, that class sets ``paved``, ``material`` (asphalt or gravel, as for
OSM ``surface=paved|unpaved``) and ``asset_type``, in place of the class
default (motorway, trunk and primary paved; others unpaved).
``surface_source`` records which applied: "OSM surface tag", "Planet 2024"
or "class default".
"""

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pyogrio

PLANET_COLUMNS = {
    "DL_road_class_2024": "planet_surface_2024",
    "DL_road_class_2020": "planet_surface_2020",
    "rw_class": "planet_width_class",
}
SURFACE_SOURCES = ("OSM surface tag", "Planet 2024", "class default")


def read_planet(manifest_path):
    """One row per OSM way: ``osm_way_id`` and the three Planet columns."""
    manifest = json.loads(Path(manifest_path).read_text())
    frames = []
    for country in manifest["countries"]:
        frame = pyogrio.read_dataframe(
            Path(manifest_path).parent / country["file"],
            columns=["osm_id", *PLANET_COLUMNS], read_geometry=False,
        )
        frames.append(frame)
    if not frames:
        frames = [pd.DataFrame({"osm_id": pd.Series(dtype=object),
                                **{c: pd.Series(dtype=object) for c in PLANET_COLUMNS}})]
    planet = pd.concat(frames, ignore_index=True).rename(columns=PLANET_COLUMNS)
    ways = planet.osm_id.str.startswith("way/")
    planet = planet[ways].assign(osm_way_id=planet.osm_id[ways].str[4:].astype("int64"))
    planet["planet_width_class"] = planet.planet_width_class.astype("Int64")
    return planet.drop(columns="osm_id").drop_duplicates("osm_way_id").reset_index(drop=True)


def add_surface(edges, planet):
    """Join the Planet columns to ``edges`` and fill missing OSM surfaces."""
    joined = edges.drop(columns=[c for c in PLANET_COLUMNS.values() if c in edges]).merge(
        planet, on="osm_way_id", how="left"
    )
    joined.index = edges.index
    tagged = joined.tag_surface.notna() & joined.tag_surface.ne("")
    known = joined.planet_surface_2024.isin(["paved", "unpaved"])
    fill = ~tagged & known
    paved = joined.planet_surface_2024.eq("paved")
    joined["paved"] = np.where(fill, paved, joined.paved.astype(bool))
    joined["material"] = np.where(fill, np.where(paved, "asphalt", "gravel"), joined.material)
    joined["asset_type"] = np.where(
        joined.bridge.astype(bool), "road_bridge",
        np.where(joined.paved, "road_paved", "road_unpaved"),
    )
    joined["surface_source"] = np.select([tagged, fill], SURFACE_SOURCES[:2], SURFACE_SOURCES[2])
    return joined

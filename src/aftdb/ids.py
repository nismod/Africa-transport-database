"""Identifier prefixes for every published node and edge, in one place.

IDs are ``<prefix><number or code>``. Road IDs carry OSM identifiers and are
stable across builds of the same snapshot; generated numbers (ports, IWW,
rail, intermodal) are not stable across builds, so never join builds on them.
"""

import pandas as pd

AIRPORT = "airport_"  # + IATA code
AIR_ROUTE = "airroute_"  # + ORIG_DEST
PORT = "port_"
MARITIME_NODE = "maritime_"
MARITIME_ROUTE = "maritimeroute_"
RAIL_NODE = "railn_"
RAIL_EDGE = "raile_"
IWW_NODE = "iwwn_"
IWW_EDGE = "iwwe_"
ROAD_NODE = "road_n"  # + OSM node ID
ROAD_EDGE = "road_w"  # + OSM way ID + "_" + segment number
INTERMODAL_EDGE = "intermodale_"

# Source IDs written without the underscore (Verschuur ports, Suez nodes).
_UNDERSCORE = r"^(port|maritime)(?=\d)"


def prefixed(prefix, values):
    """``prefix`` + each value, as strings (vectorised)."""
    return prefix + pd.Series(values).astype(str).to_numpy().astype(object)


def underscore_ids(series):
    """``port12`` -> ``port_12``; IDs that already have the underscore are kept."""
    return series.str.replace(_UNDERSCORE, r"\1_", regex=True)

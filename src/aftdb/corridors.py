"""Corridor waypoint routing helpers (scripts/preprocess/road_corridors.py).

Corridor legs are routed on the full OSM road topology (aftdb.roadgraph). Lower
road classes are penalised so a corridor follows the main road where one
exists, and uses tertiary/unclassified roads only where the main road is
missing (e.g. Madagascar RN12a, reclassified to tertiary in OSM in 2026).
"""



# Cost multiplier on length by OSM class (link variants share their parent's).
CLASS_PENALTY = {
    "motorway": 1.0,
    "trunk": 1.0,
    "primary": 1.0,
    "secondary": 1.0,
    "tertiary": 1.2,
    "unclassified": 1.5,
    "residential": 2.0,
    "living_street": 2.0,
    "service": 3.0,
    "track": 3.0,
}
DEFAULT_PENALTY = 3.0


def exclude_rows(waypoints, exclusions, workbook):
    """Drop authored waypoint-row exclusions, checking each row still matches."""
    drop = []
    for exclusion in exclusions:
        if exclusion["workbook"] != workbook:
            continue
        index = exclusion["row"] - 2
        if index not in waypoints.index:
            raise ValueError(f"Corridor exclusion guard: no row {exclusion['row']}")
        row = waypoints.loc[index]
        for column in ("corridor_name", "start_location", "end_location"):
            if str(row[column]) != exclusion[column]:
                raise ValueError(
                    f"Corridor exclusion guard: {workbook} row {exclusion['row']} "
                    f"{column} is {row[column]!r}, expected {exclusion[column]!r}"
                )
        drop.append(index)
    return waypoints.drop(index=drop)


def routing_cost(edges):
    penalty = edges.tag_highway.map(CLASS_PENALTY).fillna(DEFAULT_PENALTY)
    return edges.length_m * penalty



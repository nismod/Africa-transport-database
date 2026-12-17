"""Shared cost method for road corridors, road edges and railway lines.

Parameters live in the tracked ``cost_parameters.json``: GDP-deflator price
escalation to the price year, discount rate and horizon. Capital is counted
once; O&M is an annual stream and (roads) Reconstruction/Upgrade a 4-yearly
one, both discounted to the base year. Every cost is in USD at price-year
prices with min/median/max columns.
"""

import json
from pathlib import Path

import numpy as np
import pandas as pd

STATS = ("min", "median", "max")
COST_CLASSES = ["trunk", "motorway", "primary", "secondary", "tertiary", "bridge"]


def cost_groups(edges):
    """Add ``length_km`` and a cost class (bridges, unlisted classes as tertiary)."""
    edges = edges.copy()
    edges["length_km"] = edges["length_m"] / 1000
    edges["cost_tag"] = np.where(
        edges["asset_type"] == "road_bridge", "bridge", edges["tag_highway"]
    )
    edges.loc[~edges.cost_tag.isin(COST_CLASSES), "cost_tag"] = "tertiary"
    return edges


def load_parameters(path="cost_parameters.json"):
    return json.loads(Path(path).read_text())


def escalator(parameters, year):
    """Factor from ``year`` prices to the price year (GDP implicit deflator)."""
    index = parameters["deflator"]["index"]
    return index[str(parameters["price_year"])] / index[str(int(year))]


def present_value_factors(parameters):
    """(annual, periodic) sums of discount factors over the horizon."""
    discounting = parameters["discounting"]
    rate = discounting["rate_percent"] / 100.0
    base = discounting["base_year"]
    years = np.arange(base + 1, discounting["end_year"] + 1)
    factors = (1.0 + rate) ** -(years - base)
    interval = discounting["periodic_reconstruction_interval_years"]
    periodic = factors[(years - base) % interval == 0]
    return float(factors.sum()), float(periodic.sum())


def rate(table, cost_type, stat, tag=None, paved=None):
    """One rate (USD per unit at source-year prices) and its source year."""
    rows = table[table.cost_type == cost_type]
    if tag is not None:
        rows = rows[rows.tag_highway == tag]
    if paved is not None:
        rows = rows[rows.paved == paved]
    if rows.empty:
        raise ValueError(f"No {cost_type} rate for {tag}/{paved}")
    row = rows.iloc[0]
    return float(row[f"cost_{stat}"]), int(row["year"])


def road_costs(groups, sheets, parameters):
    """Costs for road groups with ``cost_tag``, ``paved``, ``lanes``, ``length_km``.

    replacement_*: construction on every km (what the road would cost to
        rebuild), from the construction rate of its class.
    upgrade_*: the ``Roads_Costs`` sheet, which charges construction on
        unpaved km only (paved roads count as built).
    maintenance_*: discounted annual O&M plus 4-yearly Reconstruction/Upgrade
        on every km; one rate for all classes (the workbook has no per-class
        O&M).
    """
    upgrade_sheet = sheets["Roads_Costs"]
    building = upgrade_sheet[upgrade_sheet.cost_type == "construction and upgrading"]
    annual, periodic = present_value_factors(parameters)
    result = groups.copy()
    lane_km = (result.length_km * result.lanes).to_numpy()
    full = building[building.paved == False].set_index("tag_highway")  # noqa: E712
    keyed = building.set_index(["tag_highway", "paved"])
    keys = pd.MultiIndex.from_arrays([result.cost_tag, result.paved.astype(bool)])
    for stat in STATS:
        column = f"cost_{stat}"
        replacement = full[column] * full.year.map(lambda y: escalator(parameters, y))
        upgrade = keyed[column] * keyed.year.map(lambda y: escalator(parameters, y))
        om, om_year = rate(upgrade_sheet, "O&M", stat)
        reconstruction, re_year = rate(upgrade_sheet, "Reconstruction/Upgrade", stat)
        maintenance = (
            om * escalator(parameters, om_year) * annual
            + reconstruction * escalator(parameters, re_year) * periodic
        )
        result[f"replacement_{stat}_usd"] = lane_km * result.cost_tag.map(replacement).to_numpy()
        result[f"upgrade_{stat}_usd"] = lane_km * upgrade.reindex(keys).to_numpy()
        result[f"maintenance_{stat}_usd"] = lane_km * maintenance
    return result


def rail_costs(lines, table, parameters, priced_statuses):
    """Costs for railway groups with ``status`` and ``length_km``.

    replacement_*: construction on every km. investment_*: construction on
    lines with a priced status only (new or rehabilitated track).
    maintenance_*: discounted annual O&M on every km. Rail uses the 2020
    construction row only; the 2010 row is ignored.
    """
    annual, _ = present_value_factors(parameters)
    construction = table[table.cost_type == "construction and upgrading"]
    construction = construction[construction.year == 2020]
    result = lines.copy()
    priced = result.status.isin(priced_statuses)
    for stat in STATS:
        value, year = rate(construction, "construction and upgrading", stat)
        capital = result.length_km * value * escalator(parameters, year)
        om, om_year = rate(table, "O&M", stat)
        result[f"replacement_{stat}_usd"] = capital
        result[f"investment_{stat}_usd"] = capital.where(priced, 0.0)
        result[f"maintenance_{stat}_usd"] = (
            result.length_km * om * escalator(parameters, om_year) * annual
        )
    return result


def cost_columns(prefixes):
    return [f"{p}_{s}_usd" for p in prefixes for s in STATS]


def describe(parameters):
    annual, periodic = present_value_factors(parameters)
    return pd.Series(
        {
            "escalator_2010": escalator(parameters, 2010),
            "escalator_2020": escalator(parameters, 2020),
            "annual_pv_factor": annual,
            "periodic_pv_factor": periodic,
        }
    )

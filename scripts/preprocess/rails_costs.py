"""Replacement, investment and maintenance costs per railway line and status.

Method and parameters: aftdb.costs and cost_parameters.json.
"""

import click
import geopandas as gpd
import pandas as pd

from aftdb.costs import cost_columns, load_parameters, rail_costs

PRICED_STATUSES = ["construction", "planned", "proposed", "rehabilitation"]


@click.command()
@click.option("--rail-network", required=True, type=click.Path(exists=True))
@click.option("--costs", required=True, type=click.Path(exists=True))
@click.option("--parameters", required=True, type=click.Path(exists=True))
@click.option("--output-costs", required=True, type=click.Path())
def main(rail_network, costs, parameters, output_costs):
    """Estimate replacement, investment and maintenance costs per railway line"""
    parameters = load_parameters(parameters)
    edges = gpd.read_file(rail_network, layer="edges", ignore_geometry=True)
    edges["length_km"] = edges["length_m"] / 1000
    edges["line"] = edges["line"].fillna("")
    lines = edges.groupby(["line", "status"])["length_km"].sum().reset_index()
    priced = rail_costs(lines, pd.read_excel(costs), parameters, PRICED_STATUSES)
    priced = priced[["line", "status", "length_km"] + cost_columns(
        ["replacement", "investment", "maintenance"]
    )]
    priced["price_year"] = parameters["price_year"]
    priced["status_note"] = parameters["status"]
    priced.to_csv(output_costs, index=False)


if __name__ == "__main__":
    main()

"""Replacement, upgrade and maintenance costs per road corridor.

Method and parameters: aftdb.costs and cost_parameters.json. An edge shared by
several corridors is counted once in each.
"""

import click
import geopandas as gpd
import numpy as np
import pandas as pd

from aftdb.costs import cost_columns, load_parameters, road_costs

COST_CLASSES = ["trunk", "motorway", "primary", "secondary", "tertiary", "bridge"]


def cost_groups(edges):
    """Lane-km groups with a cost class (bridges and unlisted classes mapped)."""
    edges = edges.copy()
    edges["length_km"] = edges["length_m"] / 1000
    edges["cost_tag"] = np.where(
        edges["asset_type"] == "road_bridge", "bridge", edges["tag_highway"]
    )
    edges.loc[~edges.cost_tag.isin(COST_CLASSES), "cost_tag"] = "tertiary"
    return edges


@click.command()
@click.option("--road-network", required=True, type=click.Path(exists=True))
@click.option("--costs", required=True, type=click.Path(exists=True))
@click.option("--parameters", required=True, type=click.Path(exists=True))
@click.option("--output-merged-costs", required=True, type=click.Path())
@click.option("--output-corridor-costs", required=True, type=click.Path())
def main(road_network, costs, parameters, output_merged_costs, output_corridor_costs):
    """Estimate replacement, upgrade and maintenance costs per road corridor"""
    parameters = load_parameters(parameters)
    sheets = pd.read_excel(costs, sheet_name=None)
    edges = gpd.read_file(road_network, layer="edges", ignore_geometry=True)
    edges = edges[~edges["corridor_name"].isna()]
    edges = cost_groups(edges)
    edges["corridor_name"] = edges["corridor_name"].str.split("/")
    exploded = edges.explode("corridor_name", ignore_index=True)
    grouped = (
        exploded.groupby(["corridor_name", "cost_tag", "lanes", "paved"])["length_km"]
        .sum()
        .reset_index()
    )
    priced = road_costs(grouped, sheets, parameters)
    priced.to_csv(output_merged_costs, index=False)
    columns = cost_columns(["replacement", "upgrade", "maintenance"])
    corridors = (
        priced.groupby("corridor_name")[["length_km"] + columns].sum().reset_index()
    )
    corridors["price_year"] = parameters["price_year"]
    corridors["status"] = parameters["status"]
    corridors.to_csv(output_corridor_costs, index=False)


if __name__ == "__main__":
    main()

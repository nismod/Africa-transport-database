"""Replacement, upgrade and maintenance costs per road corridor.

Method and parameters: aftdb.costs and cost_parameters.json. An edge shared by
several corridors is counted once in each.
"""

import click
import pandas as pd

from aftdb.costs import cost_columns, cost_groups, load_parameters, road_costs


@click.command()
@click.option("--road-edges", required=True, type=click.Path(exists=True))
@click.option("--costs", required=True, type=click.Path(exists=True))
@click.option("--parameters", required=True, type=click.Path(exists=True))
@click.option("--output-corridor-costs", required=True, type=click.Path())
def main(road_edges, costs, parameters, output_corridor_costs):
    """Estimate replacement, upgrade and maintenance costs per road corridor"""
    parameters = load_parameters(parameters)
    sheets = pd.read_excel(costs, sheet_name=None)
    edges = pd.read_parquet(
        road_edges,
        columns=["corridor_name", "length_m", "asset_type", "tag_highway", "lanes", "paved"],
    )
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
    columns = cost_columns(["replacement", "upgrade", "maintenance"])
    corridors = (
        priced.groupby("corridor_name")[["length_km"] + columns].sum().reset_index()
    )
    corridors["price_year"] = parameters["price_year"]
    corridors["status"] = parameters["status"]
    corridors.to_csv(output_corridor_costs, index=False)


if __name__ == "__main__":
    main()

"""Read and write network layers as GeoPackage layers or one GeoParquet per layer.

A network argument is either a ``.gpkg`` path (layers ``nodes``/``edges``) or a
template containing ``{layer}``, e.g. ``data/airports/airport_{layer}_routes.geoparquet``,
which names one GeoParquet file per layer. Workflow intermediates use
templates; published package files stay GeoPackages.
"""

from pathlib import Path

import geopandas as gpd

LAYER = "{layer}"


def layer_path(network, layer):
    """The file holding ``layer`` of ``network``."""
    network = str(network)
    return network.replace(LAYER, layer) if LAYER in network else network


def is_geopackage(network):
    return str(network).lower().endswith(".gpkg")


def read_layer(network, layer, **kwargs):
    """``layer`` of ``network`` as a GeoDataFrame."""
    if is_geopackage(network):
        return gpd.read_file(network, layer=layer, **kwargs)
    return gpd.read_parquet(layer_path(network, layer), **kwargs)


def write_layer(frame, network, layer):
    """Write ``frame`` as ``layer`` of ``network`` (replacing that layer)."""
    if is_geopackage(network):
        frame.to_file(network, layer=layer, driver="GPKG")
        return
    path = Path(layer_path(network, layer))
    path.parent.mkdir(parents=True, exist_ok=True)
    # Like a GeoPackage layer, keep no index: readers get a fresh RangeIndex.
    frame.to_parquet(path, index=False)

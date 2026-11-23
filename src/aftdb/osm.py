"""Identify shared OSM node references for topological road segmentation."""

from collections import Counter

import osmium


class ReferenceCounter(osmium.SimpleHandler):
    def __init__(self):
        super().__init__()
        self.references = Counter()
        self.highways = Counter()
        self.ways = 0

    def way(self, way):
        highway = way.tags.get("highway")
        if highway:
            self.references.update(node.ref for node in way.nodes)
            self.highways[highway.removesuffix("_link")] += 1
            self.ways += 1
            if self.ways % 1_000_000 == 0:
                print(f"Counted references for {self.ways:,} road ways", flush=True)

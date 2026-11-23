#!/usr/bin/env python3
"""Benchmark public snkit APIs (pinned 2.0 API or --legacy compatibility API).

The former Python topology prototypes were removed after migration. Historical
measurements and source hashes remain under results/snkit-benchmark/.

python benchmarks/road_topology.py --sizes 10 30 60 --components 10 100 1000
python benchmarks/road_topology.py --sizes 225 --operations topology --legacy
"""

from snkit_api_evaluation import main

if __name__ == "__main__":
    main()

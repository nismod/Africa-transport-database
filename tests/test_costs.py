"""Unit checks for the cost method (aftdb.costs)."""

import unittest

import pandas as pd

from aftdb.costs import escalator, present_value_factors, rail_costs, road_costs

PARAMETERS = {
    "price_year": 2025,
    "status": "provisional",
    "deflator": {"index": {"2010": 50.0, "2020": 100.0, "2025": 200.0}},
    "discounting": {"rate_percent": 0.0, "base_year": 2025, "end_year": 2033,
                    "periodic_reconstruction_interval_years": 4},
}


def sheet(rows):
    return pd.DataFrame(rows, columns=["tag_highway", "paved", "cost_type", "cost_min",
                                       "cost_median", "cost_max", "year"])


class CostTests(unittest.TestCase):
    def test_escalation_and_present_value(self):
        self.assertEqual(escalator(PARAMETERS, 2020), 2.0)
        self.assertEqual(escalator(PARAMETERS, 2010), 4.0)
        # Undiscounted: 8 annual payments (2026-2033), 2 periodic (2029, 2033).
        self.assertEqual(present_value_factors(PARAMETERS), (8.0, 2.0))

    def test_road_replacement_upgrade_and_maintenance(self):
        roads = sheet([
            ("primary", True, "construction and upgrading", 0, 0, 0, 2020),
            ("primary", False, "construction and upgrading", 10, 10, 10, 2020),
            ("x", True, "O&M", 1, 1, 1, 2010),
            ("x", True, "Reconstruction/Upgrade", 3, 3, 3, 2010),
        ])
        groups = pd.DataFrame({"cost_tag": ["primary", "primary"], "paved": [True, False],
                               "lanes": [2, 1], "length_km": [1.0, 1.0]})
        result = road_costs(groups, {"Roads_Costs": roads}, PARAMETERS)
        # 2 lane-km x 10 x 2.0 escalation, whether paved or not.
        self.assertEqual(result.replacement_median_usd.tolist(), [40.0, 20.0])
        self.assertEqual(result.upgrade_median_usd.tolist(), [0.0, 20.0])
        # (1 x 4 x 8 + 3 x 4 x 2) per lane-km.
        self.assertEqual(result.maintenance_median_usd.tolist(), [112.0, 56.0])

    def test_rail_capital_once_and_investment_only_for_priced_status(self):
        table = pd.DataFrame({
            "cost_type": ["construction and upgrading", "construction and upgrading", "O&M"],
            "cost_min": [10, 99, 1], "cost_median": [10, 99, 1], "cost_max": [10, 99, 1],
            "year": [2020, 2010, 2010]})
        lines = pd.DataFrame({"status": ["open", "planned"], "length_km": [1.0, 2.0]})
        result = rail_costs(lines, table, PARAMETERS, ["planned"])
        self.assertEqual(result.replacement_median_usd.tolist(), [20.0, 40.0])
        self.assertEqual(result.investment_median_usd.tolist(), [0.0, 40.0])
        self.assertEqual(result.maintenance_median_usd.tolist(), [32.0, 64.0])


if __name__ == "__main__":
    unittest.main()

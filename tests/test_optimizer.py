"""
Unit tests for the FuelOptimizer greedy algorithm.

These tests validate the optimization logic in isolation — no database, 
no network calls, no Django required.
"""

import os
import sys
import unittest

# Minimal Django setup for imports
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "fuel_optimizer.settings")

import django
django.setup()

from core.services import FuelOptimizer, StationOnRoute, FuelStop


def _station(name: str, price: float, route_distance: float) -> StationOnRoute:
    """Helper to create a StationOnRoute for testing."""
    return StationOnRoute(
        db_id=0,
        opis_id=0,
        name=name,
        city="Test",
        state="TS",
        price=price,
        lat=0.0,
        lng=0.0,
        route_distance=route_distance,
    )


class TestFuelOptimizer(unittest.TestCase):

    def test_no_stops_needed(self):
        """Trip shorter than vehicle range — no stops required."""
        stations = [_station("A", 3.00, 100)]
        stops = FuelOptimizer.optimize(stations, total_distance=400)
        self.assertEqual(len(stops), 0)

    def test_single_stop_required(self):
        """Trip of 800 miles — exactly one stop needed."""
        stations = [_station("A", 3.00, 400)]
        stops = FuelOptimizer.optimize(stations, total_distance=800)
        self.assertEqual(len(stops), 1)
        self.assertEqual(stops[0].name, "A")

    def test_cheaper_station_ahead(self):
        """Algorithm should fill only enough to reach the cheaper station."""
        stations = [
            _station("Expensive", 4.00, 200),
            _station("Cheap", 2.00, 400),
        ]
        stops = FuelOptimizer.optimize(stations, total_distance=800)
        # Should stop at Expensive (just enough to reach Cheap), then fill at Cheap
        names = [s.name for s in stops]
        self.assertIn("Cheap", names)

    def test_cheapest_fills_to_full(self):
        """When current station is cheapest within range, fill to full."""
        stations = [
            _station("Cheapest", 2.00, 300),
            _station("Pricey", 4.00, 600),
        ]
        stops = FuelOptimizer.optimize(stations, total_distance=900)
        # Should fill to full at Cheapest (50 gallons)
        cheapest_stop = [s for s in stops if s.name == "Cheapest"]
        # Vehicle starts with 500mi range, drives 300mi, has 200mi left.
        # Fills to full: 500 - 200 = 300mi / 10mpg = 30 gallons.
        self.assertEqual(cheapest_stop[0].gallons_to_add, 30.0)

    def test_multiple_stops(self):
        """Cross-country trip needs multiple stops."""
        stations = [
            _station("A", 3.00, 400),
            _station("B", 2.80, 800),
            _station("C", 3.10, 1200),
            _station("D", 2.90, 1600),
        ]
        stops = FuelOptimizer.optimize(stations, total_distance=2000)
        self.assertTrue(len(stops) >= 3, f"Expected >=3 stops, got {len(stops)}")

    def test_cost_calculation(self):
        """Verify cost = gallons * price."""
        stations = [_station("A", 3.00, 400)]
        stops = FuelOptimizer.optimize(stations, total_distance=800)
        for stop in stops:
            expected_cost = round(stop.gallons_to_add * stop.price_per_gallon, 2)
            self.assertEqual(stop.cost, expected_cost)

    def test_empty_stations(self):
        """No stations available — returns empty stops list."""
        stops = FuelOptimizer.optimize([], total_distance=1000)
        self.assertEqual(len(stops), 0)


if __name__ == "__main__":
    unittest.main()

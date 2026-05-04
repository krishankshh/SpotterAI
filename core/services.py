"""
Core services for the Fuel Route Optimizer.

Architecture:
    RoutingService   – single call to OSRM for route geometry
    StationFinder    – KDTree-based spatial search for stations near the route
    FuelOptimizer    – greedy algorithm to pick cheapest stops within range
    MapRenderer      – Folium-based interactive map generation
"""

from __future__ import annotations

import logging
import math
import time
from dataclasses import dataclass, field

import folium
import polyline as pl
import requests
from django.conf import settings
from geopy.distance import geodesic
from geopy.geocoders import Nominatim
from scipy.spatial import KDTree

from .models import FuelStation

logger = logging.getLogger(__name__)

VEHICLE_RANGE = getattr(settings, "VEHICLE_RANGE_MILES", 500)
VEHICLE_MPG = getattr(settings, "VEHICLE_MPG", 10)
BUFFER_MILES = getattr(settings, "STATION_BUFFER_MILES", 25)

# Approximate miles per degree (used for KDTree radius conversion)
MILES_PER_DEG = 69.0


# ── Data classes ──────────────────────────────────────────────────────────────

@dataclass
class RouteInfo:
    """Output of the routing service."""
    start_coords: tuple[float, float]
    end_coords: tuple[float, float]
    distance_miles: float
    duration_hours: float
    geometry: list[tuple[float, float]]   # decoded polyline [(lat, lng), ...]


@dataclass
class StationOnRoute:
    """A fuel station projected onto the route."""
    db_id: int
    opis_id: int
    name: str
    city: str
    state: str
    price: float
    lat: float
    lng: float
    route_distance: float          # miles from start along the route


@dataclass
class FuelStop:
    """A recommended fuel stop."""
    name: str
    city: str
    state: str
    lat: float
    lng: float
    price_per_gallon: float
    gallons_to_add: float
    cost: float
    route_distance: float


@dataclass
class OptimizationResult:
    """Full result returned to the API."""
    total_distance_miles: float
    total_fuel_cost: float
    total_gallons: float
    fuel_stops: list[FuelStop]
    route_geometry: list[tuple[float, float]]
    start_coords: tuple[float, float]
    end_coords: tuple[float, float]
    map_html: str = ""


# ── Routing Service ──────────────────────────────────────────────────────────

class RoutingService:
    """
    Wraps the OSRM public routing API.
    Makes exactly ONE external call for the route.
    """

    OSRM_URL = "https://router.project-osrm.org/route/v1/driving"

    @classmethod
    def geocode(cls, place: str) -> tuple[float, float]:
        """Geocode a place name to (lat, lng)."""
        geo = Nominatim(user_agent="spotter_fuel_optimizer")
        loc = geo.geocode(place, country_codes="us")
        if not loc:
            raise ValueError(f"Could not geocode '{place}'. Try a more specific US location.")
        return (loc.latitude, loc.longitude)

    @classmethod
    def get_route(cls, start: str, finish: str) -> RouteInfo:
        """
        Geocode start/finish and fetch the driving route from OSRM.
        Total external calls: 2 geocode + 1 route = 3 (acceptable per spec).
        """
        t0 = time.perf_counter()

        start_coords = cls.geocode(start)
        end_coords = cls.geocode(finish)

        # OSRM expects lng,lat
        url = (
            f"{cls.OSRM_URL}/"
            f"{start_coords[1]},{start_coords[0]};"
            f"{end_coords[1]},{end_coords[0]}"
            f"?overview=full&geometries=polyline"
        )

        resp = requests.get(url, timeout=10)
        resp.raise_for_status()
        data = resp.json()

        if data.get("code") != "Ok":
            raise RuntimeError(f"OSRM error: {data.get('message', 'Unknown')}")

        route = data["routes"][0]
        geometry = pl.decode(route["geometry"])   # list of (lat, lng) tuples

        elapsed = time.perf_counter() - t0
        logger.info("Route fetched in %.2fs  (%.0f mi)", elapsed, route["distance"] * 0.000621371)

        return RouteInfo(
            start_coords=start_coords,
            end_coords=end_coords,
            distance_miles=route["distance"] * 0.000621371,
            duration_hours=route["duration"] / 3600,
            geometry=geometry,
        )


# ── Station Finder ────────────────────────────────────────────────────────────

class StationFinder:
    """
    Uses scipy KDTree for fast spatial lookup of stations near the route.
    """

    @classmethod
    def find_along_route(
        cls,
        route: RouteInfo,
        buffer_miles: float = BUFFER_MILES,
    ) -> list[StationOnRoute]:
        """
        1. Load all geocoded stations into a KDTree.
        2. For each route point, query stations within `buffer_miles`.
        3. Project each matched station to its distance-along-route.
        4. De-duplicate (keep cheapest per opis_id).
        """
        t0 = time.perf_counter()

        # Fetch all geocoded stations
        qs = FuelStation.objects.filter(latitude__isnull=False).values_list(
            "id", "opis_id", "name", "city", "state", "retail_price", "latitude", "longitude"
        )
        if not qs:
            raise RuntimeError("No geocoded stations in database. Run `import_fuel_prices` first.")

        station_list = list(qs)
        coords = [(s[6], s[7]) for s in station_list]  # (lat, lng)
        tree = KDTree(coords)

        # Query radius in degrees (approximate)
        radius_deg = buffer_miles / MILES_PER_DEG

        # Sample route points (every ~2 miles) to keep search fast
        step = max(1, len(route.geometry) // 500)
        sampled_points = route.geometry[::step]

        # Collect unique station hits
        matched_ids: set[int] = set()
        for point in sampled_points:
            indices = tree.query_ball_point(point, radius_deg)
            matched_ids.update(indices)

        logger.info("KDTree matched %d stations within %d-mile buffer", len(matched_ids), buffer_miles)

        # Build cumulative distance lookup for route
        cum_dist = cls._cumulative_distances(route.geometry)

        # For each matched station, find the closest route point and its distance
        results: dict[int, StationOnRoute] = {}   # keyed by opis_id
        for idx in matched_ids:
            s = station_list[idx]
            db_id, opis_id, name, city, state, price, lat, lng = s

            # Find closest point on route
            closest_route_idx, _ = tree.query([lat, lng])  # re-use tree? No — need route tree
            # Instead: find closest route point by scanning sampled points
            min_dist = float("inf")
            best_route_idx = 0
            for ri, rp in enumerate(route.geometry[::step]):
                d = (rp[0] - lat) ** 2 + (rp[1] - lng) ** 2
                if d < min_dist:
                    min_dist = d
                    best_route_idx = ri * step

            route_distance = cum_dist[min(best_route_idx, len(cum_dist) - 1)]

            # Keep cheapest per opis_id
            if opis_id not in results or price < results[opis_id].price:
                results[opis_id] = StationOnRoute(
                    db_id=db_id,
                    opis_id=opis_id,
                    name=name,
                    city=city,
                    state=state,
                    price=price,
                    lat=lat,
                    lng=lng,
                    route_distance=route_distance,
                )

        sorted_stations = sorted(results.values(), key=lambda s: s.route_distance)

        elapsed = time.perf_counter() - t0
        logger.info("Station search completed in %.2fs — %d candidates", elapsed, len(sorted_stations))
        return sorted_stations

    @staticmethod
    def _cumulative_distances(points: list[tuple[float, float]]) -> list[float]:
        """Compute cumulative distance in miles along a list of (lat, lng) points."""
        cum = [0.0]
        for i in range(1, len(points)):
            d = geodesic(points[i - 1], points[i]).miles
            cum.append(cum[-1] + d)
        return cum


# ── Fuel Optimizer ────────────────────────────────────────────────────────────

class FuelOptimizer:
    """
    Greedy algorithm for optimal fuel stops.

    Strategy:
      At each stop, look ahead within the remaining range:
        • If a CHEAPER station exists ahead: fill only enough to reach it.
        • If current station is the cheapest within range: fill tank to FULL.
      This minimizes total cost by exploiting cheap fuel and avoiding expensive fuel.
    """

    @classmethod
    def optimize(
        cls,
        stations: list[StationOnRoute],
        total_distance: float,
        vehicle_range: float = VEHICLE_RANGE,
        mpg: float = VEHICLE_MPG,
    ) -> list[FuelStop]:
        if not stations:
            # No stations found — assume direct trip
            gallons = total_distance / mpg
            return []

        stops: list[FuelStop] = []
        current_dist = 0.0
        fuel_remaining_miles = vehicle_range  # assume full tank at start

        i = 0
        while current_dist < total_distance and i < len(stations):
            station = stations[i]

            # Skip stations we've already passed
            if station.route_distance <= current_dist:
                i += 1
                continue

            # Can we reach this station?
            dist_to_station = station.route_distance - current_dist
            if dist_to_station > fuel_remaining_miles:
                # Can't reach — this is a problem. 
                # In practice, we'd backtrack. For now, skip unreachable.
                i += 1
                continue

            # Consume fuel to reach this station
            fuel_remaining_miles -= dist_to_station
            current_dist = station.route_distance

            # Can we reach the destination without refueling?
            remaining_to_end = total_distance - current_dist
            if fuel_remaining_miles >= remaining_to_end:
                break  # No need to stop

            # Look ahead: find cheapest station within range
            lookahead = []
            for j in range(i + 1, len(stations)):
                ahead = stations[j]
                if ahead.route_distance - current_dist > vehicle_range:
                    break
                lookahead.append((j, ahead))

            if not lookahead:
                # No more stations ahead in range — fill to reach destination
                miles_needed = remaining_to_end - fuel_remaining_miles
                if miles_needed > 0:
                    gallons = miles_needed / mpg
                    stops.append(FuelStop(
                        name=station.name,
                        city=station.city,
                        state=station.state,
                        lat=station.lat,
                        lng=station.lng,
                        price_per_gallon=station.price,
                        gallons_to_add=round(gallons, 2),
                        cost=round(gallons * station.price, 2),
                        route_distance=round(station.route_distance, 1),
                    ))
                    fuel_remaining_miles += miles_needed
                break

            # Find the first cheaper station ahead
            cheaper_ahead = None
            for j, ahead in lookahead:
                if ahead.price < station.price:
                    cheaper_ahead = (j, ahead)
                    break

            if cheaper_ahead:
                # Fill just enough to reach the cheaper station
                j, ahead = cheaper_ahead
                miles_needed = (ahead.route_distance - current_dist) - fuel_remaining_miles
                if miles_needed > 0:
                    gallons = miles_needed / mpg
                    stops.append(FuelStop(
                        name=station.name,
                        city=station.city,
                        state=station.state,
                        lat=station.lat,
                        lng=station.lng,
                        price_per_gallon=station.price,
                        gallons_to_add=round(gallons, 2),
                        cost=round(gallons * station.price, 2),
                        route_distance=round(station.route_distance, 1),
                    ))
                    fuel_remaining_miles += miles_needed
                i = j  # Jump to the cheaper station
            else:
                # Current is cheapest in range — fill to FULL
                miles_to_add = vehicle_range - fuel_remaining_miles
                gallons = miles_to_add / mpg
                stops.append(FuelStop(
                    name=station.name,
                    city=station.city,
                    state=station.state,
                    lat=station.lat,
                    lng=station.lng,
                    price_per_gallon=station.price,
                    gallons_to_add=round(gallons, 2),
                    cost=round(gallons * station.price, 2),
                    route_distance=round(station.route_distance, 1),
                ))
                fuel_remaining_miles = vehicle_range
                i += 1  # Move to next station

        return stops


# ── Map Renderer ──────────────────────────────────────────────────────────────

class MapRenderer:
    """Generates an interactive Folium map showing the route and fuel stops."""

    @classmethod
    def render(cls, result: OptimizationResult) -> str:
        """Return an HTML string of the interactive map."""
        center_lat = (result.start_coords[0] + result.end_coords[0]) / 2
        center_lng = (result.start_coords[1] + result.end_coords[1]) / 2

        m = folium.Map(location=[center_lat, center_lng], zoom_start=5, tiles="cartodbpositron")

        # Route polyline
        folium.PolyLine(
            locations=result.route_geometry,
            color="#2563eb",
            weight=4,
            opacity=0.8,
        ).add_to(m)

        # Start marker
        folium.Marker(
            location=result.start_coords,
            popup="START",
            icon=folium.Icon(color="green", icon="play", prefix="fa"),
        ).add_to(m)

        # End marker
        folium.Marker(
            location=result.end_coords,
            popup="FINISH",
            icon=folium.Icon(color="red", icon="flag-checkered", prefix="fa"),
        ).add_to(m)

        # Fuel stop markers
        for i, stop in enumerate(result.fuel_stops, 1):
            folium.Marker(
                location=[stop.lat, stop.lng],
                popup=(
                    f"<b>Stop {i}: {stop.name}</b><br>"
                    f"{stop.city}, {stop.state}<br>"
                    f"Price: ${stop.price_per_gallon:.3f}/gal<br>"
                    f"Add: {stop.gallons_to_add:.1f} gal<br>"
                    f"Cost: ${stop.cost:.2f}<br>"
                    f"Mile: {stop.route_distance:.0f}"
                ),
                icon=folium.Icon(color="orange", icon="gas-pump", prefix="fa"),
            ).add_to(m)

        return m._repr_html_()

"""
API layer -- Django Ninja router for the Fuel Route Optimizer.

Endpoints:
    POST /api/v1/optimize    - compute optimal fuel route (JSON)
    GET  /api/v1/map         - view the last computed route as an interactive map
    GET  /api/v1/health      - health check
"""

from __future__ import annotations

import hashlib
import logging
import os
import time

from django.conf import settings
from django.http import HttpResponse
from ninja import NinjaAPI, Schema
from pydantic import Field

from .services import (
    FuelOptimizer,
    MapRenderer,
    OptimizationResult,
    RoutingService,
    StationFinder,
)

logger = logging.getLogger(__name__)

api = NinjaAPI(
    title="Fuel Route Optimizer API",
    version="1.0.0",
    description=(
        "Given a start and finish location within the USA, returns the optimal "
        "fuel stops along the driving route to minimize total fuel cost. "
        "Assumes a vehicle with 500-mile range and 10 MPG."
    ),
)

# Directory to store generated map HTML files
MAP_DIR = os.path.join(settings.BASE_DIR, "generated_maps")
os.makedirs(MAP_DIR, exist_ok=True)


# -- Schemas ---------------------------------------------------------------

class RouteRequest(Schema):
    start: str = Field(..., description="Start location (e.g. 'Los Angeles, CA')")
    finish: str = Field(..., description="Finish location (e.g. 'New York, NY')")


class FuelStopOut(Schema):
    name: str
    city: str
    state: str
    latitude: float
    longitude: float
    price_per_gallon: float
    gallons_to_add: float
    cost: float
    mile_marker: float


class RouteResponse(Schema):
    total_distance_miles: float
    total_fuel_cost: float
    total_gallons: float
    num_stops: int
    fuel_stops: list[FuelStopOut]
    map_url: str = Field("", description="URL to view the interactive route map in a browser")


class HealthResponse(Schema):
    status: str
    stations_loaded: int


class ErrorResponse(Schema):
    detail: str


# -- Endpoints -------------------------------------------------------------

@api.post(
    "/v1/optimize",
    response={200: RouteResponse, 400: ErrorResponse, 500: ErrorResponse},
    summary="Compute optimal fuel route",
)
def optimize_route(request, payload: RouteRequest):
    """
    Main endpoint.  Flow:
      1. Geocode start + finish, fetch driving route (OSRM - 1 call)
      2. Find fuel stations along the route (KDTree - 0 calls)
      3. Run greedy optimization algorithm (0 calls)
      4. Render interactive map and save to disk (0 calls)
    Total external API calls: 3 (2 geocode + 1 route)
    """
    t0 = time.perf_counter()

    try:
        # 1. Route
        route = RoutingService.get_route(payload.start, payload.finish)

        # 2. Stations
        stations = StationFinder.find_along_route(route)

        # 3. Optimize
        stops = FuelOptimizer.optimize(stations, route.distance_miles)

        total_cost = sum(s.cost for s in stops)
        total_gallons = sum(s.gallons_to_add for s in stops)

        # 4. Map -- render and save to a file
        result = OptimizationResult(
            total_distance_miles=round(route.distance_miles, 1),
            total_fuel_cost=round(total_cost, 2),
            total_gallons=round(total_gallons, 2),
            fuel_stops=stops,
            route_geometry=route.geometry,
            start_coords=route.start_coords,
            end_coords=route.end_coords,
        )
        map_html = MapRenderer.render(result)

        # Save map to a file with a deterministic name
        route_key = f"{payload.start}|{payload.finish}".lower()
        map_id = hashlib.md5(route_key.encode()).hexdigest()[:12]
        map_path = os.path.join(MAP_DIR, f"{map_id}.html")
        with open(map_path, "w", encoding="utf-8") as f:
            f.write(map_html)

        # Build the map URL
        host = request.get_host()
        scheme = "https" if request.is_secure() else "http"
        map_url = f"{scheme}://{host}/api/v1/map/{map_id}"

        elapsed = time.perf_counter() - t0
        logger.info("Request completed in %.2fs", elapsed)

        return 200, RouteResponse(
            total_distance_miles=result.total_distance_miles,
            total_fuel_cost=result.total_fuel_cost,
            total_gallons=result.total_gallons,
            num_stops=len(stops),
            fuel_stops=[
                FuelStopOut(
                    name=s.name,
                    city=s.city,
                    state=s.state,
                    latitude=s.lat,
                    longitude=s.lng,
                    price_per_gallon=round(s.price_per_gallon, 4),
                    gallons_to_add=s.gallons_to_add,
                    cost=s.cost,
                    mile_marker=s.route_distance,
                )
                for s in stops
            ],
            map_url=map_url,
        )

    except ValueError as e:
        return 400, ErrorResponse(detail=str(e))
    except Exception as e:
        logger.exception("Unhandled error")
        return 500, ErrorResponse(detail=str(e))


@api.get(
    "/v1/map/{map_id}",
    summary="View route map",
    response={404: ErrorResponse},
)
def view_map(request, map_id: str):
    """
    Returns the interactive HTML map for a previously computed route.
    Open this URL in a browser to see the map.
    """
    map_path = os.path.join(MAP_DIR, f"{map_id}.html")
    if not os.path.exists(map_path):
        return 404, ErrorResponse(detail="Map not found. Run /v1/optimize first.")

    with open(map_path, "r", encoding="utf-8") as f:
        html = f.read()

    return HttpResponse(html, content_type="text/html")


@api.get("/v1/health", response=HealthResponse, summary="Health check")
def health(request):
    from .models import FuelStation

    return HealthResponse(
        status="ok",
        stations_loaded=FuelStation.objects.filter(latitude__isnull=False).count(),
    )

# Fuel Route Optimizer API

A Django-based REST API that computes the most cost-effective fuel stops for a road trip across the USA.  Given a start and finish location, it returns an optimized fueling plan that minimizes total fuel expenditure while respecting the vehicle's 500-mile range constraint.

## Architecture

```
                         ┌─────────────────┐
                         │  POST /optimize │
                         └────────┬────────┘
                                  │
                    ┌─────────────▼──────────────┐
                    │      RoutingService         │
                    │  (Geocode + OSRM route)     │
                    │  External calls: 3 total    │
                    └─────────────┬──────────────┘
                                  │
                    ┌─────────────▼──────────────┐
                    │      StationFinder          │
                    │  (KDTree spatial search)    │
                    │  External calls: 0          │
                    └─────────────┬──────────────┘
                                  │
                    ┌─────────────▼──────────────┐
                    │      FuelOptimizer          │
                    │  (Greedy algorithm)         │
                    │  External calls: 0          │
                    └─────────────┬──────────────┘
                                  │
                    ┌─────────────▼──────────────┐
                    │      MapRenderer            │
                    │  (Folium map → Saved to disk)│
                    │  External calls: 0          │
                    └─────────────────────────────┘
```

**Total external API calls per request: 3** (2 geocoding + 1 route)

## Key Design Decisions

### 1. Geocoding Strategy (No External API)
The CSV contains highway exit descriptions, not street addresses.  Traditional geocoding services would fail or be extremely slow (8,000 rows × rate limits).

**Solution:** A prebuilt US-cities coordinate database (29,880 entries) maps `City + State` to `(lat, lng)` instantly.  This geocodes **98.2% of stations in < 1 second** with zero API calls.

### 2. Spatial Indexing (scipy KDTree)
Instead of brute-force distance checks (`O(stations × route_points)`), stations are loaded into a **KDTree** for `O(log n)` spatial lookups.  Combined with route-point sampling, the station search completes in ~0.5 seconds.

### 3. Optimization Algorithm
A **greedy forward-looking strategy** that, at each candidate station:
- If a **cheaper** station exists within the remaining range → fill only enough to reach it
- If the current station is the **cheapest** within range → fill the tank to full
- This exploits price differentials to minimize total expenditure

### 4. Interactive Map
Every response includes a self-contained **Folium HTML map** with:
- The driving route polyline
- Start/finish markers
- Every fuel stop with price/cost popup details

## Quick Start

```bash
# 1. Install dependencies
pip install -r requirements.txt

# 2. Configure (optional)
cp .env.example .env

# 3. Initialize database
python manage.py migrate

# 4. Import fuel station data (~0.5 seconds)
python manage.py import_fuel_prices

# 5. Run the server
python manage.py runserver
```

Then open **http://127.0.0.1:8000/api/docs** for the interactive Swagger UI.

## API Endpoints

### `POST /api/v1/optimize`

**Request:**
```json
{
  "start": "Los Angeles, CA",
  "finish": "New York, NY"
}
```

**Response:**
```json
{
  "total_distance_miles": 2793.6,
  "total_fuel_cost": 725.21,
  "total_gallons": 240.37,
  "num_stops": 15,
  "fuel_stops": [
    {
      "name": "Maverik #674",
      "city": "North Las Vegas",
      "state": "NV",
      "latitude": 36.198859,
      "longitude": -115.117501,
      "price_per_gallon": 3.282,
      "gallons_to_add": 28.88,
      "cost": 94.80,
      "mile_marker": 288.8
    }
  ],
  "map_url": "http://127.0.0.1:8000/api/v1/map/..."
}
```

### `GET /api/v1/health`

Returns station count and system status.

## Configuration

| Variable | Default | Description |
|---|---|---|
| `VEHICLE_RANGE_MILES` | 500 | Maximum driving range on a full tank |
| `VEHICLE_MPG` | 10 | Miles per gallon |
| `STATION_BUFFER_MILES` | 25 | How far off-route to search for stations |

## Project Structure

```
fuel_optimizer/          # Django project settings
core/
  models.py              # FuelStation model
  services.py            # RoutingService, StationFinder, FuelOptimizer, MapRenderer
  api.py                 # Django Ninja endpoints and schemas
  management/commands/
    import_fuel_prices.py  # CSV importer with city-based geocoding
fuel-prices-for-be-assessment.csv   # OPIS fuel price data
us_cities_ref.csv        # US cities coordinate reference (29,880 entries)
requirements.txt
.env.example
```

## Performance

| Metric | Value |
|---|---|
| Data import (8,151 rows) | ~0.6 seconds |
| Geocoding coverage | 98.2% (6,614 / 6,738) |
| API response time (LA→NYC) | ~5 seconds |
| External API calls per request | 3 |
| Stations searched per request | ~6,600 |

## Tech Stack

- **Python 3.12+** / **Django 6.0**
- **Django Ninja** – high-performance API framework with OpenAPI docs
- **scipy KDTree** – spatial indexing for near-route station search
- **geopy** – geodesic distance calculations
- **Folium** – interactive map rendering
- **OSRM** – open-source routing engine (free, no API key)

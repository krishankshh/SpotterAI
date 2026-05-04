"""
Management command: import_fuel_prices

Reads the OPIS CSV, geocodes stations via a US-cities reference file,
and bulk-inserts them into the database.  Runs in < 5 seconds for 8 000 rows.
"""

import csv
import logging
import time
from collections import defaultdict

from django.conf import settings
from django.core.management.base import BaseCommand

from core.models import FuelStation

logger = logging.getLogger(__name__)


def _build_city_index(cities_csv_path: str) -> dict[str, tuple[float, float]]:
    """
    Build a lookup  { "city_name|state_code": (lat, lng) }
    from the US-cities reference CSV.
    """
    index: dict[str, tuple[float, float]] = {}
    with open(cities_csv_path, encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            key = f"{row['CITY'].strip().upper()}|{row['STATE_CODE'].strip().upper()}"
            index[key] = (float(row["LATITUDE"]), float(row["LONGITUDE"]))
    return index


class Command(BaseCommand):
    help = "Import fuel station data from the OPIS CSV and geocode via US-cities lookup."

    def add_arguments(self, parser):
        parser.add_argument(
            "--csv",
            type=str,
            default=settings.FUEL_DATA_CSV,
            help="Path to the OPIS fuel-prices CSV.",
        )
        parser.add_argument(
            "--cities",
            type=str,
            default=settings.CITIES_REF_CSV,
            help="Path to the US-cities reference CSV.",
        )

    def handle(self, *args, **options):
        t0 = time.perf_counter()

        # 1. Build city → (lat, lng) lookup
        city_index = _build_city_index(options["cities"])
        self.stdout.write(f"  Loaded {len(city_index):,} city coordinates.")

        # 2. Read CSV — keep cheapest price per opis_id
        best: dict[int, dict] = {}
        with open(options["csv"], encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for row in reader:
                opis_id = int(row["OPIS Truckstop ID"])
                price = float(row["Retail Price"])
                if opis_id not in best or price < best[opis_id]["price"]:
                    city_key = f"{row['City'].strip().upper()}|{row['State'].strip().upper()}"
                    coords = city_index.get(city_key)
                    best[opis_id] = {
                        "opis_id": opis_id,
                        "name": row["Truckstop Name"].strip(),
                        "address": row["Address"].strip(),
                        "city": row["City"].strip(),
                        "state": row["State"].strip(),
                        "rack_id": int(row["Rack ID"]) if row.get("Rack ID") else None,
                        "price": price,
                        "lat": coords[0] if coords else None,
                        "lng": coords[1] if coords else None,
                    }

        # 3. Bulk insert
        FuelStation.objects.all().delete()
        stations = []
        geocoded = 0
        for d in best.values():
            stations.append(
                FuelStation(
                    opis_id=d["opis_id"],
                    name=d["name"],
                    address=d["address"],
                    city=d["city"],
                    state=d["state"],
                    rack_id=d["rack_id"],
                    retail_price=d["price"],
                    latitude=d["lat"],
                    longitude=d["lng"],
                )
            )
            if d["lat"] is not None:
                geocoded += 1

        FuelStation.objects.bulk_create(stations, batch_size=500)

        elapsed = time.perf_counter() - t0
        total = len(stations)
        self.stdout.write(
            self.style.SUCCESS(
                f"  Imported {total:,} stations ({geocoded:,} geocoded, "
                f"{total - geocoded:,} missing coords) in {elapsed:.2f}s."
            )
        )

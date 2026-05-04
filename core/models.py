from django.db import models


class FuelStation(models.Model):
    """
    Represents a fuel station from the OPIS truckstop dataset.
    Coordinates are derived from City+State via a US cities reference table.
    """

    opis_id = models.IntegerField(db_index=True)
    name = models.CharField(max_length=255)
    address = models.CharField(max_length=255)
    city = models.CharField(max_length=100, db_index=True)
    state = models.CharField(max_length=10, db_index=True)
    rack_id = models.IntegerField(null=True, blank=True)
    retail_price = models.FloatField()
    latitude = models.FloatField(null=True, blank=True, db_index=True)
    longitude = models.FloatField(null=True, blank=True, db_index=True)

    class Meta:
        # Multiple rows can share the same opis_id (different rack IDs).
        # We keep the cheapest per opis_id during import, but the model
        # allows duplicates so we can inspect the raw data if needed.
        indexes = [
            models.Index(fields=["latitude", "longitude"], name="idx_lat_lng"),
        ]

    def __str__(self) -> str:
        return f"{self.name} – {self.city}, {self.state} (${self.retail_price:.3f}/gal)"

"""
Client for the National Weather Service (NWS) API — api.weather.gov.

No API key required. Mirrors the shape of massive_client.py: a thin wrapper
around a requests.Session with typed helper methods, so app.py's
/weather/sync route reads the same way /news/sync reads.

NWS coverage is US-only. Resolving a location always goes through
GET /points/{lat},{lon} first to get the forecast office + grid x/y, which
every other NWS endpoint needs.
"""

import os
from typing import Any

import requests

_BASE_URL = os.environ.get("NWS_API_BASE_URL", "https://api.weather.gov")
_DEFAULT_TIMEOUT = 30

# NWS asks for a descriptive User-Agent identifying the app + contact,
# instead of an API key. Requests without one are sometimes rate-limited
# more aggressively.
_USER_AGENT = os.environ.get(
    "NWS_USER_AGENT", "weather-intelligence-homework (contact: set NWS_USER_AGENT env var)"
)

# A handful of US city centroids for convenience, so /weather/sync can accept
# "Chicago, IL" style strings instead of requiring callers to pass lat/lon.
# Not exhaustive — for anything not listed here, pass {"lat": ..., "lon": ...}
# directly in the sync request instead of a city name.
_KNOWN_LOCATIONS: dict[str, tuple[float, float]] = {
    "chicago, il": (41.8781, -87.6298),
    "austin, tx": (30.2672, -97.7431),
    "new york, ny": (40.7128, -74.0060),
    "miami, fl": (25.7617, -80.1918),
    "seattle, wa": (47.6062, -122.3321),
    "denver, co": (39.7392, -104.9903),
    "los angeles, ca": (34.0522, -118.2437),
    "boston, ma": (42.3601, -71.0589),
}


class LocationNotFoundError(ValueError):
    """Raised when a location string isn't in the known-city table and no lat/lon was given."""


class NWSClient:
    """Thin wrapper around the NWS API (api.weather.gov)."""

    def __init__(self, base_url: str | None = None, timeout: int = _DEFAULT_TIMEOUT):
        self.base_url = (base_url or _BASE_URL).rstrip("/")
        self.timeout = timeout
        self._session = requests.Session()
        self._session.headers.update(
            {
                "User-Agent": _USER_AGENT,
                "Accept": "application/geo+json",
            }
        )

    def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        url = path if path.startswith("http") else f"{self.base_url}{path}"
        resp = self._session.get(url, params=params, timeout=self.timeout)
        resp.raise_for_status()
        return resp.json()

    # -- location resolution -------------------------------------------------
    def resolve_location(self, location: str | dict) -> dict:
        """
        Resolve a location (city/state string, or {"lat": .., "lon": ..} dict)
        into NWS grid metadata via GET /points/{lat},{lon}.

        Returns the relevant slice of the /points response: grid office id,
        grid x/y, and the forecast/forecastHourly URLs (NWS gives you the
        exact URLs to call next, rather than making you build them).
        """
        if isinstance(location, dict):
            lat, lon = location["lat"], location["lon"]
            label = location.get("label", f"{lat},{lon}")
        else:
            key = location.strip().lower()
            if key not in _KNOWN_LOCATIONS:
                raise LocationNotFoundError(
                    f"Unknown location {location!r}. Pass {{'lat':.., 'lon':..}} "
                    f"directly, or add it to _KNOWN_LOCATIONS in weather_client.py."
                )
            lat, lon = _KNOWN_LOCATIONS[key]
            label = location

        data = self.get(f"/points/{lat},{lon}")
        props = data["properties"]
        return {
            "label": label,
            "lat": lat,
            "lon": lon,
            "grid_id": props["gridId"],
            "grid_x": props["gridX"],
            "grid_y": props["gridY"],
            "forecast_url": props["forecast"],
            "forecast_hourly_url": props["forecastHourly"],
            "county_zone": props.get("county"),
        }

    # -- alerts ----------------------------------------------------------------
    def get_active_alerts(self, state: str) -> list[dict]:
        """
        GET /alerts/active?area={state} — active alerts for a two-letter
        state code (e.g. "IL", "TX"). Each item has a free-text
        `description` and `instruction` field.
        """
        data = self.get("/alerts/active", params={"area": state})
        return data.get("features", [])

    # -- forecasts ---------------------------------------------------------
    def get_forecast(self, grid: dict) -> list[dict]:
        """Multi-day forecast periods for a resolved grid point (from resolve_location)."""
        data = self.get(grid["forecast_url"])
        return data["properties"]["periods"]

    def get_forecast_hourly(self, grid: dict) -> list[dict]:
        """Hourly forecast periods for a resolved grid point."""
        data = self.get(grid["forecast_hourly_url"])
        return data["properties"]["periods"]


# ---------------------------------------------------------------------------
# Normalization — raw NWS JSON -> the document shape app.py writes to
# weather_documents (id, location, source_type, headline, narrative_text,
# issued_at/effective_at, payload, synced_at). synced_at is stamped by the
# caller (app.py), not here.
# ---------------------------------------------------------------------------
def normalize_alert(feature: dict, location_label: str) -> dict:
    props = feature.get("properties", {})
    description = (props.get("description") or "").strip()
    instruction = (props.get("instruction") or "").strip()
    narrative = description
    if instruction:
        narrative = f"{description}\n\nInstructions: {instruction}" if description else instruction

    return {
        "id": props.get("id") or feature.get("id"),
        "location": location_label,
        "source_type": "alert",
        "headline": props.get("event") or "Weather Alert",
        "narrative_text": narrative,
        "effective_at": props.get("effective") or props.get("onset"),
        "payload": feature,
    }


def normalize_forecast_period(period: dict, location_label: str, grid: dict) -> dict:
    # Forecast periods have no stable id from NWS — build one from grid +
    # period number + startTime so re-syncing the same period upserts
    # instead of duplicating.
    stable_id = f"forecast-{grid['grid_id']}-{grid['grid_x']}-{grid['grid_y']}-{period['number']}-{period['startTime']}"
    return {
        "id": stable_id,
        "location": location_label,
        "source_type": "forecast",
        "headline": period.get("name") or "Forecast",
        "narrative_text": (period.get("detailedForecast") or "").strip(),
        "effective_at": period.get("startTime"),
        "payload": period,
    }

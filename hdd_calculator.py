#!/usr/bin/env python3
"""
hdd_calculator.py — HDD/CDD (zonder wind) uit Open-Meteo data, met robuuste geocoding.

Features
- Geocoding:
  1) Cache (~/.hdd_geocode_cache.json)
  2) Open-Meteo geocoding (goed voor plaatsnamen)
  3) geopy fallback: Nominatim (OSM, met rate limit) -> ArcGIS (vaak goed voor adressen)
  4) Optioneel: --lat/--lon om geocoding helemaal over te slaan (meest robuust)
- Weather:
  - Open-Meteo Archive API: daily temperature_2m_mean
- Degree days:
  - HDD_day = max(hdd_base - Tmean, 0)
  - CDD_day = max(Tmean - cdd_base, 0)

Install
  pip install pandas requests geopy

Examples
  python3 hdd_calculator.py --place "Heesch, Netherlands" --country_code NL --start 2025-01-01 --end 2025-12-01
  python3 hdd_calculator.py --place "Hoefstraat 9, Heesch, Netherlands" --start 2025-01-01 --end 2025-12-01
  python3 hdd_calculator.py --place "My House" --lat 51.68 --lon 5.53 --start 2025-01-01 --end 2025-12-01
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Dict, Any, Tuple

import requests

try:
    import pandas as pd
except ImportError:
    raise SystemExit("Installeer eerst pandas: pip install pandas")

try:
    from geopy.geocoders import Nominatim, ArcGIS
    from geopy.extra.rate_limiter import RateLimiter
except ImportError:
    raise SystemExit("Installeer eerst geopy: pip install geopy")


# ----------------------------
# Data structures
# ----------------------------

@dataclass(frozen=True)
class Location:
    name: str
    latitude: float
    longitude: float
    country: Optional[str] = None
    timezone: Optional[str] = None


# ----------------------------
# Geocoding + cache
# ----------------------------

CACHE_PATH = Path.home() / ".hdd_geocode_cache.json"


def _cache_key(place: str, country_code: Optional[str]) -> str:
    cc = (country_code or "").upper()
    return f"{place.strip()}|{cc}"


def _load_cache() -> Dict[str, Any]:
    if CACHE_PATH.exists():
        try:
            return json.loads(CACHE_PATH.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def _save_cache(cache: Dict[str, Any]) -> None:
    CACHE_PATH.write_text(json.dumps(
        cache, indent=2, ensure_ascii=False), encoding="utf-8")


def _normalize_place(place: str) -> str:
    # Kleine normalisatie die in de praktijk vaak helpt
    return (place or "").replace("Nederland", "Netherlands").strip()


def _try_open_meteo_geocode(place: str, count: int = 1, country_code: Optional[str] = None) -> Optional[Location]:
    """
    Open-Meteo geocoding: meestal goed voor plaatsnamen, soms minder voor exacte straatadressen.
    """
    url = "https://geocoding-api.open-meteo.com/v1/search"
    params = {"name": place, "count": count,
              "language": "en", "format": "json"}
    if country_code:
        params["country_code"] = country_code

    r = requests.get(url, params=params, timeout=30)
    r.raise_for_status()
    data = r.json()
    results = data.get("results") or []
    if not results:
        return None

    best = results[0]
    return Location(
        name=f"{best.get('name')}, {best.get('admin1') or ''}".strip().strip(
            ","),
        latitude=float(best["latitude"]),
        longitude=float(best["longitude"]),
        country=best.get("country"),
        timezone=best.get("timezone"),
    )


def _try_geopy_geocode(place: str) -> Optional[Location]:
    """
    Fallback geocoding via geopy:
    - Nominatim (OSM) met rate limiting (kan 403 geven bij IP blocks)
    - ArcGIS fallback (vaak goed voor adressen; geen API key nodig)
    """
    # 1) Nominatim
    nom = Nominatim(
        user_agent="energy_calculations/0.1 (mailto:wptmdoorn@wptmdoorn.name)",
        timeout=20,
    )
    nom_geocode = RateLimiter(
        nom.geocode,
        min_delay_seconds=1.1,  # respecteer usage policy: ~1 req/s
        max_retries=2,
        error_wait_seconds=2.0,
        swallow_exceptions=False,
    )
    try:
        loc = nom_geocode(place, addressdetails=True)
        if loc:
            return Location(
                name=getattr(loc, "address", None) or place,
                latitude=float(loc.latitude),
                longitude=float(loc.longitude),
                country=None,
                timezone=None,
            )
    except Exception:
        pass

    # 2) ArcGIS
    arc = ArcGIS(timeout=20)
    arc_geocode = RateLimiter(
        arc.geocode,
        min_delay_seconds=0.2,
        max_retries=2,
        error_wait_seconds=1.0,
        swallow_exceptions=False,
    )
    try:
        loc = arc_geocode(place)
        if loc:
            return Location(
                name=getattr(loc, "address", None) or place,
                latitude=float(loc.latitude),
                longitude=float(loc.longitude),
                country=None,
                timezone=None,
            )
    except Exception:
        pass

    return None


def geocode_place(place: str, count: int = 1, country_code: Optional[str] = None) -> Location:
    """
    Robuuste geocoder met caching:
    1) Cache
    2) Open-Meteo geocode
    3) geopy fallback (Nominatim -> ArcGIS)
    """
    place_norm = _normalize_place(place)
    cache = _load_cache()
    key = _cache_key(place_norm, country_code)

    if key in cache:
        c = cache[key]
        return Location(
            name=c["name"],
            latitude=float(c["latitude"]),
            longitude=float(c["longitude"]),
            country=c.get("country"),
            timezone=c.get("timezone"),
        )

    loc = _try_open_meteo_geocode(
        place_norm, count=count, country_code=country_code)
    if loc is None:
        loc = _try_geopy_geocode(place_norm)

    if loc is None:
        raise ValueError(
            f"Geen geocode-resultaten voor: {place}.\n"
            f"Tips:\n"
            f"  - Probeer een plaatsnaam: --place 'Heesch, Netherlands'\n"
            f"  - Of geef coördinaten:  --lat <...> --lon <...>\n"
        )

    cache[key] = {
        "name": loc.name,
        "latitude": loc.latitude,
        "longitude": loc.longitude,
        "country": loc.country,
        "timezone": loc.timezone,
    }
    _save_cache(cache)
    return loc


# ----------------------------
# Weather data
# ----------------------------

def fetch_daily_mean_temp(lat: float, lon: float, start_date: str, end_date: str, timezone: str = "auto") -> pd.DataFrame:
    """
    Haal dagelijkse mean temperatuur (2m) op via Open-Meteo Archive API.
    Let op: bij daily-variabelen moet je timezone meegeven.
    """
    url = "https://archive-api.open-meteo.com/v1/archive"
    params = {
        "latitude": lat,
        "longitude": lon,
        "start_date": start_date,
        "end_date": end_date,
        "daily": "temperature_2m_mean",
        "timezone": timezone,
        "temperature_unit": "celsius",
    }

    r = requests.get(url, params=params, timeout=60)
    r.raise_for_status()
    data: Dict[str, Any] = r.json()

    daily = data.get("daily") or {}
    times = daily.get("time") or []
    tmean = daily.get("temperature_2m_mean") or []

    if not times or not tmean:
        raise ValueError(
            "Onverwachte API-response: geen daily time/temperature_2m_mean")

    df = pd.DataFrame({"date": pd.to_datetime(times), "tmean_c": tmean})
    df = df.set_index("date").sort_index()
    return df


# ----------------------------
# Degree days
# ----------------------------

def add_degree_days(df: pd.DataFrame, hdd_base: float = 18.0, cdd_base: float = 22.0) -> pd.DataFrame:
    """
    Voeg HDD en CDD toe op basis van daggemiddelde temperatuur.
      HDD_dag = max(hdd_base - tmean, 0)
      CDD_dag = max(tmean - cdd_base, 0)
    """
    out = df.copy()
    out["HDD"] = (hdd_base - out["tmean_c"]).clip(lower=0)
    out["CDD"] = (out["tmean_c"] - cdd_base).clip(lower=0)
    return out


def summarize(df: pd.DataFrame) -> Tuple[pd.DataFrame, Dict[str, float]]:
    """
    Maak maand- en totaalsamenvatting.
    """
    monthly = df.resample("MS")[["HDD", "CDD"]].sum()
    totals = {"HDD_total": float(
        df["HDD"].sum()), "CDD_total": float(df["CDD"].sum())}
    return monthly, totals


# ----------------------------
# CLI
# ----------------------------

def parse_date(s: str) -> str:
    dt.date.fromisoformat(s)  # validate ISO date
    return s


def main():
    ap = argparse.ArgumentParser(
        description="Bereken Heating/Cooling Degree Days (zonder wind) voor een locatie.")
    ap.add_argument("--place", required=True,
                    help='Plaatsnaam/adres, bv. "Heesch, Netherlands"')
    ap.add_argument("--start", required=True, type=parse_date,
                    help="Startdatum YYYY-MM-DD")
    ap.add_argument("--end", required=True, type=parse_date,
                    help="Einddatum YYYY-MM-DD")
    ap.add_argument("--country_code", default=None,
                    help='Optioneel land (ISO2), bv. "NL"')

    ap.add_argument("--lat", type=float, default=None,
                    help="Latitude (overslaat geocoding)")
    ap.add_argument("--lon", type=float, default=None,
                    help="Longitude (overslaat geocoding)")

    ap.add_argument("--hdd_base", type=float, default=18.0,
                    help="Basistemperatuur HDD in °C (default 18)")
    ap.add_argument("--cdd_base", type=float, default=22.0,
                    help="Basistemperatuur CDD in °C (default 22)")
    ap.add_argument("--timezone", default="auto",
                    help='Timezone voor daggrenzen (default "auto")')
    ap.add_argument("--csv_out", default=None,
                    help="Optioneel pad voor CSV export van dagdata")

    args = ap.parse_args()

    if (args.lat is None) ^ (args.lon is None):
        raise SystemExit("Geef óf beide --lat en --lon, óf geen van beide.")

    if args.lat is not None and args.lon is not None:
        loc = Location(name=args.place, latitude=args.lat, longitude=args.lon)
    else:
        loc = geocode_place(args.place, country_code=args.country_code)

    print(
        f"Locatie: {loc.name} ({loc.country}), lat={loc.latitude:.4f}, lon={loc.longitude:.4f}, tz={loc.timezone}")

    df = fetch_daily_mean_temp(
        loc.latitude, loc.longitude, args.start, args.end, timezone=args.timezone)
    df = add_degree_days(df, hdd_base=args.hdd_base, cdd_base=args.cdd_base)

    monthly, totals = summarize(df)

    print("\nTotaal:")
    print(f"  HDD (base {args.hdd_base}°C): {totals['HDD_total']:.1f} K·dagen")
    print(f"  CDD (base {args.cdd_base}°C): {totals['CDD_total']:.1f} K·dagen")

    print("\nPer maand (som):")
    print(monthly.to_string(float_format=lambda x: f"{x:.1f}"))

    if args.csv_out:
        df_out = df.copy()
        df_out.index = df_out.index.date
        df_out.to_csv(args.csv_out, index_label="date")
        print(f"\nDagdata geschreven naar: {args.csv_out}")


if __name__ == "__main__":
    main()

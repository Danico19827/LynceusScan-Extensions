# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Taritolay, Nicolás Daniel <lynceusscan@gmail.com>
"""Node: Open-Meteo weather & agronomic climate query.

Queries the Open-Meteo Forecast or Historical Archive API (https://open-meteo.com/)
for weather data at the WGS 84 centroid of an optional connected Vector, Raster,
or Point Cloud source (or manual latitude/longitude), and computes agronomic
metrics (cumulative precipitation, Growing Degree Days with configurable base
temperature, and reference evapotranspiration ET0 when available).
"""

from __future__ import annotations

import csv
from datetime import date
import json
import math
from pathlib import Path
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

from lynceus.nodes.ports import PortDef, PortType


# ---------------------------------------------------------------------------
# 1. Node metadata
# ---------------------------------------------------------------------------
NODE_ID = "openmeteo.query"
NODE_NAME = "Open-Meteo Query"
NODE_CATEGORY = "Geospatial/Weather"
NODE_AUTHOR = "Taritolay, Nicolás Daniel"
NODE_FOLDER = "openmeteo"
NODE_LICENSE = "GPL-3.0-or-later"
NODE_REPOSITORY = "https://github.com/Danico19827/LynceusScan-Extensions"
NODE_HOMEPAGE = "https://danico19827.github.io/LynceusScan-Web/extensions/"
NODE_EULA = "Provided as-is without warranty of any kind."

NODE_DESCRIPTION = (
    "<b>Open-Meteo Query</b> -- Hourly Weather, Archive &amp; Agronomic Table<br><br>"
    "Fetches free hourly forecast or historical archive weather data "
    "(temperature, precipitation, wind, and reference evapotranspiration ET0) "
    "from Open-Meteo as a CSV table enriched with cumulative rainfall, "
    "Growing Degree Days (GDD), and an agronomic summary.<br><br>"
    "<b>How it works:</b> Extracts the WGS 84 site centroid automatically from "
    "an optional connected Vector layer, Raster, or LAS/LAZ Point Cloud, or uses "
    "the manual latitude/longitude below. Setting <b>Start date</b> and "
    "<b>End date</b> queries the Open-Meteo Historical Archive automatically.<br><br>"
    "<b>Tips:</b> Wire any parcel polygon, raster, or point cloud for automatic "
    "site lookup, or leave unconnected and enter decimal degrees."
)

INPUTS = (
    PortDef(
        PortType.DATA,
        name="AOI / Source",
        required=False,
        accepts=(PortType.VECTOR, PortType.RASTER, PortType.POINT_CLOUD),
    ),
)

OUTPUTS = (
    PortType.TABLE,
)

DEFAULT_FORECAST_ENDPOINT = "https://api.open-meteo.com/v1/forecast"
DEFAULT_ARCHIVE_ENDPOINT = "https://archive-api.open-meteo.com/v1/archive"
ET0_VARIABLE = "et0_fao_evapotranspiration"

# ---------------------------------------------------------------------------
# 2. Processing specs
# ---------------------------------------------------------------------------
PROCESSING_SPECS = {
    "barrier_task": "barrier_open_meteo_query",
    "input_ports": ("data",),
    "output_ports": ("table",),
    "output_files": {"table": "weather_data.csv"},
    "output_globs": (
        "weather_data.csv",
        "weather_data.meta.json",
        "location_info.json",
        "agronomic_summary.json",
    ),
    "config_schema": {
        "api_endpoint": {
            "type": "str",
            "default": DEFAULT_FORECAST_ENDPOINT,
            "label": "Open-Meteo API endpoint URL",
            "description": "Web API endpoint used for forecasts or historical weather archives.",
            "impact": "Automatically switches to archive-api.open-meteo.com when Start/End dates are set on the default endpoint.",
            "group": "Connection",
            "advanced": True,
        },
        "start_date": {
            "type": "str",
            "default": "",
            "label": "Start date (YYYY-MM-DD, historical)",
            "description": "Optional ISO start date (e.g. '2025-01-01') to fetch historical archive data.",
            "impact": "Must be paired with End date; triggers the Open-Meteo historical archive endpoint automatically.",
            "group": "Date Range",
        },
        "end_date": {
            "type": "str",
            "default": "",
            "label": "End date (YYYY-MM-DD, historical)",
            "description": "Optional ISO end date (e.g. '2025-01-31') for historical archive queries.",
            "impact": "Must be on or after Start date.",
            "group": "Date Range",
        },
        "hourly_variables": {
            "type": "list",
            "default": [
                "precipitation",
                "temperature_2m",
                "windspeed_10m",
                "winddirection_10m",
                "weathercode",
            ],
            "label": "Hourly weather variables",
            "description": "Comma-separated or JSON list of Open-Meteo hourly variable names to download.",
            "impact": "Each requested variable becomes a column in the output weather CSV table.",
            "group": "Weather",
        },
        "include_et0": {
            "type": "bool",
            "default": True,
            "label": "Include reference evapotranspiration (ET0)",
            "description": "Request FAO-56 hourly reference evapotranspiration (et0_fao_evapotranspiration) and compute cumulative ET0 / water balance.",
            "impact": "Adds ET0 and cumulative ET0 columns plus water balance in the agronomic summary.",
            "group": "Agronomy",
        },
        "gdd_base_temp_c": {
            "type": "float",
            "default": 10.0,
            "minimum": -20.0,
            "maximum": 40.0,
            "label": "GDD base temperature (°C)",
            "description": "Base threshold temperature (°C) used to calculate daily Growing Degree Days: max(0, (Tmax + Tmin)/2 - Tbase).",
            "impact": "Common bases: 10°C (maize/soy/vineyard), 5°C (cereals/forestry), 0°C (winter wheat).",
            "group": "Agronomy",
        },
        "timezone": {
            "type": "str",
            "default": "auto",
            "label": "Output timezone",
            "description": "Timezone used for hourly timestamps ('auto' detects local timezone, or enter 'UTC' or a zone like 'America/Santiago').",
            "impact": "Aligns timestamps cleanly with field logs and survey schedules.",
            "group": "Weather",
        },
        "latitude": {
            "type": "float",
            "default": 0.0,
            "label": "Fallback latitude (decimal degrees)",
            "description": "Survey site latitude in decimal degrees (-90 to 90), used when no spatial input is connected.",
            "impact": "Ignored whenever a connected Vector, Raster, or Point Cloud provides valid site coordinates.",
            "group": "Location",
        },
        "longitude": {
            "type": "float",
            "default": 0.0,
            "label": "Fallback longitude (decimal degrees)",
            "description": "Survey site longitude in decimal degrees (-180 to 180), used when no spatial input is connected.",
            "impact": "Ignored whenever a connected Vector, Raster, or Point Cloud provides valid site coordinates.",
            "group": "Location",
        },
    },
}


# ---------------------------------------------------------------------------
# 2. Core helpers
# ---------------------------------------------------------------------------

def _validate_lat_lon(lat: float, lon: float) -> tuple[float, float]:
    """Validate that latitude and longitude are within valid ranges."""
    lat = float(lat)
    lon = float(lon)
    if not -90.0 <= lat <= 90.0:
        raise ValueError(f"Invalid latitude: {lat}")
    if not -180.0 <= lon <= 180.0:
        raise ValueError(f"Invalid longitude: {lon}")
    return lat, lon


def _validate_date_range(start_date: str, end_date: str) -> tuple[str, str]:
    """Validate optional ISO YYYY-MM-DD historical range."""
    s = str(start_date or "").strip()
    e = str(end_date or "").strip()
    if not s and not e:
        return "", ""
    if not s or not e:
        raise ValueError(
            "Open-Meteo Query: both start_date and end_date must be set for historical archive queries"
        )
    try:
        sd = date.fromisoformat(s)
        ed = date.fromisoformat(e)
    except ValueError as exc:
        raise ValueError(
            f"Open-Meteo Query: invalid ISO date (expected YYYY-MM-DD): {exc}"
        ) from exc
    if sd > ed:
        raise ValueError(
            f"Open-Meteo Query: start_date ({s}) cannot be after end_date ({e})"
        )
    return s, e


def _build_openmeteo_url(
    lat: float,
    lon: float,
    hourly_variables: list[str],
    timezone: str,
    endpoint: str = DEFAULT_FORECAST_ENDPOINT,
    *,
    start_date: str = "",
    end_date: str = "",
) -> str:
    """Build the Open-Meteo forecast or historical archive API URL."""
    lat, lon = _validate_lat_lon(lat, lon)
    s_date, e_date = _validate_date_range(start_date, end_date)
    effective_endpoint = endpoint or DEFAULT_FORECAST_ENDPOINT
    if s_date and e_date and effective_endpoint == DEFAULT_FORECAST_ENDPOINT:
        effective_endpoint = DEFAULT_ARCHIVE_ENDPOINT

    vars_str = ",".join(hourly_variables)
    params: dict[str, Any] = {
        "latitude": lat,
        "longitude": lon,
        "hourly": vars_str,
        "timezone": timezone,
    }
    if s_date and e_date:
        params["start_date"] = s_date
        params["end_date"] = e_date
    query = urllib.parse.urlencode(params, doseq=True)
    return f"{effective_endpoint}?{query}"


def _fetch_openmeteo(url: str) -> dict | None:
    """Fetch data from the Open-Meteo API."""
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "LynceusScan"})
        with urllib.request.urlopen(req, timeout=60) as resp:
            charset = resp.headers.get_content_charset() or "utf-8"
            return json.loads(resp.read().decode(charset))
    except (
        urllib.error.URLError,
        urllib.error.HTTPError,
        OSError,
        TimeoutError,
    ):
        return None


def _reproject_xy_to_wgs84(
    cx: float,
    cy: float,
    src_crs: Any,
    fallback_crs: str | None = None,
) -> tuple[float, float] | None:
    """Transform a point ``(cx, cy)`` from ``src_crs`` to ``(lat, lon)`` WGS 84."""
    if not (math.isfinite(cx) and math.isfinite(cy)):
        return None
    crs = src_crs if src_crs is not None else fallback_crs
    if crs is not None:
        try:
            from pyproj import Transformer

            transformer = Transformer.from_crs(crs, "EPSG:4326", always_xy=True)
            lon, lat = transformer.transform(cx, cy)
            if math.isfinite(lat) and math.isfinite(lon):
                return _validate_lat_lon(lat, lon)
        except Exception:
            return None
    if -180.0 <= cx <= 180.0 and -90.0 <= cy <= 90.0:
        return float(cy), float(cx)
    return None


def _resolve_las_lat_lon(
    path: str | Path,
    fallback_crs: str | None = None,
) -> tuple[float, float] | None:
    """Return ``(latitude, longitude)`` in WGS 84 for a LAS/LAZ header center."""
    try:
        import laspy

        with laspy.open(str(path)) as reader:
            header = reader.header
            cx = (float(header.mins[0]) + float(header.maxs[0])) / 2.0
            cy = (float(header.mins[1]) + float(header.maxs[1])) / 2.0
            src_crs = None
            try:
                src_crs = header.parse_crs()
            except Exception:
                src_crs = None
    except Exception:
        return None
    return _reproject_xy_to_wgs84(cx, cy, src_crs, fallback_crs=fallback_crs)


def _resolve_raster_lat_lon(
    path: str | Path,
    fallback_crs: str | None = None,
) -> tuple[float, float] | None:
    """Return ``(latitude, longitude)`` in WGS 84 for a GeoTIFF/VRT raster center."""
    try:
        import rasterio

        with rasterio.open(str(path)) as ds:
            bounds = ds.bounds
            cx = (float(bounds.left) + float(bounds.right)) / 2.0
            cy = (float(bounds.bottom) + float(bounds.top)) / 2.0
            src_crs = ds.crs
    except Exception:
        return None
    return _reproject_xy_to_wgs84(cx, cy, src_crs, fallback_crs=fallback_crs)


def _resolve_vector_lat_lon(
    path: str | Path,
    fallback_crs: str | None = None,
) -> tuple[float, float] | None:
    """Return ``(latitude, longitude)`` in WGS 84 for a Vector layer centroid."""
    try:
        import pyogrio

        layers = pyogrio.list_layers(str(path))
        geom_layers = [str(r[0]) for r in layers if r[1] not in (None, "", "None")]
        if not geom_layers:
            return None
        layer = geom_layers[0]
        info = pyogrio.read_info(str(path), layer=layer)
        bounds = info.get("total_bounds")
        src_crs = info.get("crs")
        if bounds is not None and len(bounds) == 4:
            cx = (float(bounds[0]) + float(bounds[2])) / 2.0
            cy = (float(bounds[1]) + float(bounds[3])) / 2.0
            coords = _reproject_xy_to_wgs84(cx, cy, src_crs, fallback_crs=fallback_crs)
            if coords is not None:
                return coords
        gdf = pyogrio.read_dataframe(str(path), layer=layer)
        if gdf.empty:
            return None
        union_geom = gdf.geometry.union_all()
        if union_geom is None or union_geom.is_empty:
            return None
        cent = union_geom.centroid
        return _reproject_xy_to_wgs84(
            float(cent.x), float(cent.y), gdf.crs, fallback_crs=fallback_crs
        )
    except Exception:
        return None


def _resolve_source_lat_lon(
    path: str | Path,
    fallback_crs: str | None = None,
) -> tuple[float, float] | None:
    """Resolve WGS 84 centroid from Vector, Raster, or Point Cloud file."""
    p = Path(path)
    suf = p.suffix.lower()
    if suf in (".las", ".laz"):
        return _resolve_las_lat_lon(p, fallback_crs=fallback_crs)
    if suf in (".tif", ".tiff", ".vrt"):
        return _resolve_raster_lat_lon(p, fallback_crs=fallback_crs)
    if suf in (".gpkg", ".geojson", ".json", ".shp", ".fgb"):
        return _resolve_vector_lat_lon(p, fallback_crs=fallback_crs)
    return _resolve_las_lat_lon(p, fallback_crs=fallback_crs)


def _parse_openmeteo(
    data: dict, variables: list[str]
) -> list[dict[str, Any]]:
    """Parse the ``hourly`` section of an Open-Meteo JSON response into rows."""
    if not data or "hourly" not in data:
        return []
    hourly = data["hourly"]
    times = hourly.get("time") or []
    if not times:
        return []
    col_arrays = [hourly.get(var) or [] for var in variables]
    rows: list[dict[str, Any]] = []
    for idx, ts in enumerate(times):
        rec: dict[str, Any] = {"time": str(ts)}
        for var, values in zip(variables, col_arrays, strict=False):
            raw = values[idx] if idx < len(values) else None
            if raw is None:
                rec[var] = None
            else:
                try:
                    val = float(raw)
                    rec[var] = val if math.isfinite(val) else None
                except (ValueError, TypeError):
                    rec[var] = None
        rows.append(rec)
    return rows


def _compute_agronomic_metrics(
    rows: list[dict[str, Any]],
    *,
    gdd_base_temp_c: float = 10.0,
) -> tuple[list[str], dict[str, Any]]:
    """Enrich hourly rows with cumulative rainfall, GDD, and ET0; return extra cols + summary."""
    # Group daily temperatures to compute standard agronomic daily GDD.
    day_temps: dict[str, list[float]] = {}
    all_temps: list[float] = []
    has_et0 = any(row.get(ET0_VARIABLE) is not None for row in rows)

    for row in rows:
        day_key = str(row.get("time", ""))[:10]
        temp = row.get("temperature_2m")
        if temp is not None and math.isfinite(float(temp)):
            ftemp = float(temp)
            day_temps.setdefault(day_key, []).append(ftemp)
            all_temps.append(ftemp)

    daily_gdd_map: dict[str, float] = {}
    for day_key, temps in day_temps.items():
        t_mean_mm = 0.5 * (max(temps) + min(temps))
        daily_gdd_map[day_key] = max(0.0, t_mean_mm - float(gdd_base_temp_c))

    extra_cols = ["cum_precipitation_mm", "daily_gdd", "cum_gdd"]
    if has_et0:
        extra_cols.append("cum_et0_mm")

    cum_precip = 0.0
    cum_et0 = 0.0
    cum_gdd = 0.0
    seen_days: set[str] = set()

    for row in rows:
        precip = row.get("precipitation")
        if precip is not None and math.isfinite(float(precip)):
            cum_precip += float(precip)
        row["cum_precipitation_mm"] = round(cum_precip, 4)

        day_key = str(row.get("time", ""))[:10]
        day_gdd = daily_gdd_map.get(day_key, 0.0)
        if day_key and day_key not in seen_days:
            seen_days.add(day_key)
            cum_gdd += day_gdd
        row["daily_gdd"] = round(day_gdd, 4)
        row["cum_gdd"] = round(cum_gdd, 4)

        if has_et0:
            et0_val = row.get(ET0_VARIABLE)
            if et0_val is not None and math.isfinite(float(et0_val)):
                cum_et0 += float(et0_val)
            row["cum_et0_mm"] = round(cum_et0, 4)

    summary: dict[str, Any] = {
        "hours_count": len(rows),
        "days_count": len(day_temps),
        "gdd_base_temp_c": float(gdd_base_temp_c),
        "total_precipitation_mm": round(cum_precip, 4),
        "total_gdd": round(sum(daily_gdd_map.values()), 4),
        "total_et0_mm": round(cum_et0, 4) if has_et0 else None,
        "water_balance_mm": round(cum_precip - cum_et0, 4) if has_et0 else None,
        "mean_temp_c": round(sum(all_temps) / len(all_temps), 4) if all_temps else None,
        "min_temp_c": round(min(all_temps), 4) if all_temps else None,
        "max_temp_c": round(max(all_temps), 4) if all_temps else None,
    }
    return extra_cols, summary


def _write_weather_csv(
    csv_path: Path,
    rows: list[dict[str, Any]],
    variables: list[str],
) -> None:
    """Write ``weather_data.csv`` with columns: time, then each variable."""
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    with csv_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh, lineterminator="\n")
        writer.writerow(["time", *variables])
        for row in rows:
            if isinstance(row, dict):
                vals = [
                    "" if row.get(var) is None else str(row[var])
                    for var in variables
                ]
                writer.writerow([str(row.get("time", "")), *vals])


def _write_location_json(
    path: Path,
    lat: float,
    lon: float,
    tz: str,
    *,
    start_date: str = "",
    end_date: str = "",
    agronomic_summary: dict[str, Any] | None = None,
) -> None:
    """Write ``location_info.json`` with the survey location and optional summary."""
    payload: dict[str, Any] = {"latitude": lat, "longitude": lon, "timezone": tz}
    if start_date and end_date:
        payload["start_date"] = start_date
        payload["end_date"] = end_date
    if agronomic_summary is not None:
        payload["agronomic_summary"] = agronomic_summary
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


# ---------------------------------------------------------------------------
# 3. Barrier task
# ---------------------------------------------------------------------------

def _stamp_weather_csv(ctx: dict, out_csv: Path, extra_meta: dict | None = None) -> None:
    """Provenance sidecar for the weather CSV (best-effort)."""
    from lynceus.processing import provenance

    try:
        prov_doc = provenance.build_provenance(ctx, out_csv.name)
        provenance.write_sidecar(str(out_csv), prov_doc, extra_meta)
    except Exception:
        pass


def barrier_open_meteo_query(ctx: dict) -> dict:
    """Query Open-Meteo (forecast or historical archive) and write enriched CSV + summary.

    The geographic location is resolved in this order:

     1. From the connected upstream Vector, Raster, or LAS/LAZ source centroid (WGS 84).
     2. From the ``latitude`` and ``longitude`` configuration values.
    """
    latitude: float | None = None
    longitude: float | None = None

    candidate_files: list[str] = []
    for key in (
        "vector_path",
        "raster_path",
        "imagery_path",
        "point_cloud_path",
        "data_path",
        "in0_path",
    ):
        val = ctx.get(key)
        if isinstance(val, str) and val and val not in candidate_files:
            candidate_files.append(val)
    for source in ctx.get("provenance", {}).get("sources", []) or []:
        src_file = source.get("file") if isinstance(source, dict) else None
        if isinstance(src_file, str) and src_file and src_file not in candidate_files:
            candidate_files.append(src_file)

    fallback_crs = ctx.get("crs")
    for cand in candidate_files:
        cand_path = Path(cand)
        if not cand_path.is_file():
            continue
        coords = _resolve_source_lat_lon(cand_path, fallback_crs=fallback_crs)
        if coords is not None:
            latitude, longitude = coords
            break

    if latitude is None:
        cfg_lat = ctx.get("latitude")
        cfg_lon = ctx.get("longitude")
        latitude = float(cfg_lat) if cfg_lat is not None else 0.0
        longitude = float(cfg_lon) if cfg_lon is not None else 0.0

    api_endpoint: str = ctx.get("api_endpoint", DEFAULT_FORECAST_ENDPOINT)
    raw_vars = ctx.get(
        "hourly_variables",
        [
            "precipitation",
            "temperature_2m",
            "windspeed_10m",
            "winddirection_10m",
            "weathercode",
        ],
    )
    if isinstance(raw_vars, str):
        hourly_vars = [v.strip() for v in raw_vars.split(",") if v.strip()]
    else:
        hourly_vars = [str(v).strip() for v in raw_vars if str(v).strip()]

    include_et0 = bool(ctx.get("include_et0", True))
    if include_et0 and ET0_VARIABLE not in hourly_vars:
        hourly_vars.append(ET0_VARIABLE)

    timezone: str = str(ctx.get("timezone", "auto") or "auto")
    start_date = str(ctx.get("start_date", "") or "").strip()
    end_date = str(ctx.get("end_date", "") or "").strip()
    gdd_base = float(ctx.get("gdd_base_temp_c", 10.0))

    url = _build_openmeteo_url(
        latitude,
        longitude,
        hourly_vars,
        timezone,
        api_endpoint,
        start_date=start_date,
        end_date=end_date,
    )

    data = _fetch_openmeteo(url)
    session_dir = Path(ctx["session_dir"])
    out_csv = session_dir / "weather_data.csv"
    out_loc = session_dir / "location_info.json"
    out_agro = session_dir / "agronomic_summary.json"

    lat_val = latitude if latitude is not None else 0.0
    lon_val = longitude if longitude is not None else 0.0

    if data is None:
        _, agro_summary = _compute_agronomic_metrics([], gdd_base_temp_c=gdd_base)
        _write_weather_csv(out_csv, [], hourly_vars)
        _write_location_json(
            out_loc,
            lat_val,
            lon_val,
            timezone,
            start_date=start_date,
            end_date=end_date,
            agronomic_summary=agro_summary,
        )
        out_agro.write_text(
            json.dumps(agro_summary, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        _stamp_weather_csv(ctx, out_csv, {"agronomic_summary": agro_summary})
        return {
            "file": str(out_csv),
            "file_2": str(out_loc),
            "file_3": str(out_agro),
            "kind": "Weather",
            "location": {"latitude": lat_val, "longitude": lon_val},
            "agronomic_summary": agro_summary,
            "node": NODE_ID,
        }

    rows = _parse_openmeteo(data, hourly_vars)
    extra_cols, agro_summary = _compute_agronomic_metrics(
        rows, gdd_base_temp_c=gdd_base
    )
    all_cols = list(hourly_vars) + [c for c in extra_cols if c not in hourly_vars]

    _write_weather_csv(out_csv, rows, all_cols)
    _write_location_json(
        out_loc,
        lat_val,
        lon_val,
        timezone,
        start_date=start_date,
        end_date=end_date,
        agronomic_summary=agro_summary,
    )
    out_agro.write_text(
        json.dumps(agro_summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    _stamp_weather_csv(ctx, out_csv, {"agronomic_summary": agro_summary})

    return {
        "file": str(out_csv),
        "file_2": str(out_loc),
        "file_3": str(out_agro),
        "kind": "Weather",
        "location": {"latitude": lat_val, "longitude": lon_val},
        "agronomic_summary": agro_summary,
        "count": len(rows),
        "node": NODE_ID,
    }

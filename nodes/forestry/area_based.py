# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Taritolay, Nicolás Daniel <lynceusscan@gmail.com>
"""Node - Area-Based Approach (ABA) forest metrics on a regular grid.

Tile task: reads the tile's classified LAZ, normalizes heights against a
wired DTM (bilinear) or the tile's ground points (IDW), and aggregates
vegetation/ground returns into GLOBAL grid cells (world-coordinate formula,
consistent across tiles). Writes a compact partial (.npz) per tile -
embarrassingly parallel.

Barrier task: merges partials, computes CHM raster metrics (vectorized) and
point-derived metrics from the merged histograms. Writes one GeoPackage of
grid cells plus a metadata JSON.

Metrics are grouped by source: ``*_chm`` comes from CHM pixels and ``*_pts``
from the point cloud. Canopy cover and effective LAI use first returns and the
all-first-return denominator (ground included), matching FUSION GridMetrics.
Old unsuffixed names remain available as deprecated aliases so saved projects
keep working.

Optional inputs (resolved from real canvas edges):
- DTM mosaic -> bilinear ground reference (otherwise IDW from ground points)
- Classify Ground upstream -> point metrics enabled
Without the point cloud only the CHM metric set runs.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np

from lynceus.nodes import _veg_metrics as vm
from lynceus.nodes._point_source import point_src
from lynceus.nodes.ports import PortDef, PortType

NODE_ID = "forestry.area_based"
NODE_NAME = "Area-Based Approach"
NODE_CATEGORY = "Geospatial/Forestry"
NODE_AUTHOR = "Taritolay, Nicolás Daniel"
NODE_FOLDER = "forestry"
NODE_LICENSE = "GPL-3.0-or-later"
NODE_REPOSITORY = "https://github.com/Danico19827/LynceusScan-Extensions"
NODE_HOMEPAGE = "https://danico19827.github.io/LynceusScan-Web/extensions/"
NODE_EULA = (
    "This is an EXPERIMENTAL forestry node developed with AI assistance. "
    "Its algorithms and precision are UNVERIFIED. Results must be evaluated "
    "by a qualified professional before any operational, commercial or "
    "safety-related use. This software is provided as-is, WITHOUT WARRANTY "
    "OF ANY KIND (GPL-3.0-or-later). By using this node you accept that YOU "
    "are solely responsible for any use, sharing or consequence of its "
    "products."
)
NODE_DISCLAIMER = (
    "Experimental AI-assisted node, precision unverified: validate with a "
    "qualified professional before operational use. Any use or sharing of "
    "these products is the sole responsibility of whoever uses or shares "
    "them."
)

NODE_DESCRIPTION = (
    "<b>Area-Based Approach</b> -- Forest Structure Metrics on a Grid<br><br>"
    "Calculates forest height, cover, and canopy structure metrics for every "
    "square grid cell across your study site by combining the Canopy Height "
    "Model (CHM) and, optionally, the classified LiDAR point cloud.<br><br>"
    "<b>How it works:</b> Summarizes CHM heights (<code>_chm</code> metrics) "
    "and vertical point-cloud profiles (<code>_pts</code> metrics) on a regular "
    "metric grid, outputting both a GeoPackage grid layer and a CSV table.<br><br>"
    "<b>Tips:</b> Requires a metric coordinate system (meters). Wire a DTM for "
    "accurate ground normalization on steep terrain; without a DTM, nearby "
    "classified ground points are used automatically."
)

# Input ports: CHM raster is required; DTM and point cloud are optional.
INPUTS = (
    PortDef(PortType.RASTER, "CHM"),
    PortDef(PortType.RASTER, "DTM", required=False),
    PortDef(PortType.POINT_CLOUD, required=False),
)
OUTPUTS = (PortType.VECTOR, PortType.TABLE)

# NODATA value for metrics whose input is disconnected, below a quality gate
# or unavailable.
ABA_NODATA = -9999.0

# Tile warnings are tile-agnostic strings so the controller deduplicates them
# into a single status-bar message (node warnings stay in English by design).
ABA_WARN_NO_CLASS_DIM = (
    "Tiles lack the classification dimension; point-based metrics need a "
    "classified point cloud (Classify Ground) and stay NODATA otherwise."
)
ABA_WARN_NO_POINTS = (
    "Tiles hold no vegetation or ground points (unclassified cloud?); "
    "point-based metrics stay NODATA."
)
ABA_WARN_OVERLAP = (
    "Overlap-flagged points were excluded from point metrics "
    "(exclude_overlap=True)."
)

# Default metric set: 22 canonical columns, source-suffixed.
DEFAULT_METRICS_LIST = [
    "h_mean_chm", "h_max_chm", "h_std_chm", "h_cv_chm", "h_kurtosis_chm",
    "cover_chm", "lai_chm", "rumple_chm", "quantile_skewness_chm",
    "p10_chm", "p25_chm", "p50_chm", "p75_chm", "p90_chm", "p95_chm",
    "p99_chm",
    "frac_0_2m_pts", "frac_2_10m_pts", "frac_above_10m_pts",
    "shannon_h_pts", "gap_fraction_pts", "fhd_pts",
]

CHM_SCALAR_METRICS = {
    "h_mean_chm", "h_max_chm", "h_std_chm", "h_cv_chm", "h_kurtosis_chm",
    "cover_chm", "lai_chm", "rumple_chm", "quantile_skewness_chm",
}
POINT_METRICS = {
    "cover_pts", "lai_pts", "gap_fraction_pts", "fhd_pts", "shannon_h_pts",
    "frac_0_2m_pts", "frac_2_10m_pts", "frac_above_10m_pts",
}
GROUND_METRICS = {"ground_density_pts", "reliability_score_pts"}

# Deprecated aliases: saved projects select these names; the output keeps the
# requested old column so existing tables/QML do not break. Metadata records
# the mapping.
_DEPRECATED_ALIASES = {
    "h_mean": "h_mean_chm",
    "h_max": "h_max_chm",
    "h_std": "h_std_chm",
    "h_cv": "h_cv_chm",
    "h_kurtosis": "h_kurtosis_chm",
    "canopy_cover": "cover_chm",
    "LAI": "lai_chm",
    "rumple": "rumple_chm",
    "L_skewness": "quantile_skewness_chm",
    "VCI": "gap_fraction_pts",
    "Shannon_H": "shannon_h_pts",
    "FHD": "fhd_pts",
    "density_0_2m": "frac_0_2m_pts",
    "density_2_10m": "frac_2_10m_pts",
    "density_above_10m": "frac_above_10m_pts",
    "ground_density": "ground_density_pts",
    "reliability_score": "reliability_score_pts",
    **{f"p{p}": f"p{p}_chm" for p in range(1, 100)},
}
CANONICAL_METRICS = (
    CHM_SCALAR_METRICS
    | POINT_METRICS
    | GROUND_METRICS
    | {f"p{p}_chm" for p in range(1, 100)}
    | {f"p{p}_pts" for p in range(1, 100)}
)
_CHM_PERCENTILE_RE = "p"
_POINT_PERCENTILE_SUFFIX = "_pts"

PROCESSING_SPECS = {
    "tile_task": "tile_aba",
    "barrier_task": "barrier_aba",
    "input_ports": ("raster", "raster", "point_cloud"),
    "output_ports": ("vector", "table"),
    "requires": {"classified": True},
    "output_globs": (
        "aba/partials/*.npz",
        "area_based_metrics.gpkg",
        "area_based_metrics.csv",
        "area_based_metrics.meta.json",
        "area_based_summary.csv",
        "area_based_metrics.fgb",
        "area_based_metrics.parquet",
        "aba/**/*.npz",
    ),
    "qml": {
        "area_based_metrics.gpkg": {
            "field": "h_mean_chm",
            "name": "Mean Height",
            "classes": [
                (0.0, 4.0, "#d7191c", "0 \u2013 4 m"),
                (4.0, 8.0, "#fdae61", "4 \u2013 8 m"),
                (8.0, 12.0, "#ffffbf", "8 \u2013 12 m"),
                (12.0, 16.0, "#a6d96a", "12 \u2013 16 m"),
                (16.0, 999.0, "#1a9641", "16+ m"),
            ],
        },
    },
    "config_schema": {
        "grid_size": {
            "type": "float",
            "default": 20.0,
            "minimum": 1.0,
            "maximum": 500.0,
            "label": "Grid cell size (m)",
            "description": "Side length of each square assessment cell in meters (e.g. 20 m gives 400 m2 cells).",
            "impact": "Smaller cells capture finer stand detail but contain fewer points per cell; larger cells stabilize plot-level statistics.",
            "group": "Grid",
        },
        "metrics_list": {
            "type": "list",
            "default": list(DEFAULT_METRICS_LIST),
            "label": "Metrics to calculate",
            "description": "List of metric column names to compute for every grid cell.",
            "impact": "Defaults to 22 CHM and point-cloud metrics (_chm from raster, _pts from point cloud). Point metrics stay empty when no point cloud is wired.",
            "group": "Metrics",
        },
        "canopy_threshold_m": {
            "type": "float",
            "default": 2.0,
            "minimum": 0.0,
            "maximum": 50.0,
            "label": "Canopy height cutoff (m)",
            "description": "Minimum height in meters for a return or pixel to count as tree canopy.",
            "impact": "Affects canopy cover, effective LAI, and gap fraction: lower values include low shrubs; higher values isolate tall tree crowns.",
            "group": "Vegetation",
        },
        "lai_k": {
            "type": "float",
            "default": 0.5,
            "minimum": 0.1,
            "maximum": 2.0,
            "label": "LAI extinction coefficient (k)",
            "description": "Beer-Lambert light extinction coefficient relating canopy cover to effective Leaf Area Index (LAIe).",
            "impact": "Typical forest values range between 0.4 and 0.7; lower values predict denser foliage for the same canopy cover.",
            "group": "Vegetation",
            "advanced": True,
        },
        "lai_max": {
            "type": "float",
            "default": vm.DEFAULT_LAI_MAX,
            "minimum": 1.0,
            "maximum": 50.0,
            "label": "Effective LAI saturation cap",
            "description": "Upper cap applied when canopy cover approaches 100% and Beer-Lambert LAI grows sharply.",
            "impact": "Raise only in extremely dense multi-layered rainforests; saturated cells are flagged in output metadata.",
            "group": "Vegetation",
            "advanced": True,
        },
        "max_height_m": {
            "type": "int",
            "default": vm.DEFAULT_MAX_HEIGHT_M,
            "minimum": 5,
            "maximum": 200,
            "label": "Max point-histogram height (m)",
            "description": "Top height bin (in 1 m steps) for point-cloud vertical profiles.",
            "impact": "Points taller than this limit are grouped into the top bin without discarding returns; raise for giant trees above 60 m.",
            "group": "Vegetation",
            "advanced": True,
        },
        "vegetation_classes": {
            "type": "str",
            "default": "",
            "label": "LAS vegetation classes (blank = auto)",
            "description": "Comma-separated LAS class numbers to count as vegetation (leave blank to use all non-ground/non-noise points).",
            "impact": "For example enter 3,4,5 to restrict to classified low/medium/high vegetation (ground class 2 is always excluded).",
            "group": "Vegetation",
        },
        "reliability_k": {
            "type": "float",
            "default": 2.0,
            "minimum": 0.1,
            "maximum": 10.0,
            "label": "Ground-density reliability slope (k)",
            "description": "Controls how quickly the optional ground-density reliability score rises as more ground returns fall inside a cell.",
            "impact": "Higher values demand more ground points before flagging a cell as highly reliable.",
            "group": "Vegetation",
            "advanced": True,
        },
        "exclude_overlap": {
            "type": "bool",
            "default": True,
            "label": "Exclude flight-line overlap points",
            "description": "Ignore points marked with the LAS overlap flag before computing point metrics.",
            "impact": "Keep enabled so overlapping flight swaths do not artificially double point density; disable only if your survey flagged valid swaths as overlap.",
            "group": "Quality",
        },
        "min_points_per_cell": {
            "type": "int",
            "default": 1,
            "minimum": 1,
            "maximum": 100000,
            "label": "Min points per cell (point metrics)",
            "description": "Minimum valid vegetation returns needed before point-cloud metrics are reported for a cell.",
            "impact": "Cells with fewer returns keep their raw counts while statistical point metrics remain empty (-9999.0).",
            "group": "Quality",
            "advanced": True,
        },
        "min_valid_pixel_frac": {
            "type": "float",
            "default": 0.5,
            "minimum": 0.0,
            "maximum": 1.0,
            "label": "Min valid CHM pixel ratio (0-1)",
            "description": "Minimum fraction of valid CHM pixels required inside a grid cell before CHM metrics are reported.",
            "impact": "Helps discard partial edge cells (raise toward 0.9 for strict interior cells or lower to 0.1 near borders).",
            "group": "Quality",
            "advanced": True,
        },
        "ground_radius_m": {
            "type": "float",
            "default": vm.DEFAULT_GROUND_RADIUS_M,
            "minimum": 1.0,
            "maximum": 500.0,
            "label": "Ground search radius without DTM (m)",
            "description": "Maximum distance in meters to search for nearby ground points when no DTM raster is wired.",
            "impact": "Ignored when a DTM is connected; widen in sparse-ground areas or connect a DTM for best terrain accuracy.",
            "group": "Quality",
            "advanced": True,
        },
        "include_geometry": {
            "type": "bool",
            "default": True,
            "label": "Include grid cell polygons in GeoPackage",
            "description": "Write square polygon geometry for every cell in the GeoPackage output.",
            "impact": "Keep on to inspect results on a 2D map or in QGIS; turn off for lightweight attribute-only tables.",
            "group": "Output",
        },
    },
}

# Per-cell height histogram: 1 m bins up to HIST_BINS - 1, last bin overflow.
HIST_BINS = vm.hist_bins(vm.DEFAULT_MAX_HEIGHT_M)


def _auto_vegetation_classes() -> set[int]:
    """Default vegetation set: every LAS class except ground and noise."""
    from lynceus.nodes._point_source import NOISE_HIGH_CLASS, NOISE_LOW_CLASS
    from lynceus.processing.raster import GROUND_CLASS

    return {
        c
        for c in range(256)
        if c not in (GROUND_CLASS, NOISE_LOW_CLASS, NOISE_HIGH_CLASS)
    }


def _parse_vegetation_classes(value) -> set[int]:
    """Vegetation class allowlist from the vegetation_classes config."""
    from lynceus.processing.raster import GROUND_CLASS

    if value is None or (isinstance(value, str) and not value.strip()):
        return _auto_vegetation_classes()
    if isinstance(value, int):
        tokens = [value]
    elif isinstance(value, str):
        tokens = [tok.strip() for tok in value.split(",")]
    elif isinstance(value, (list, tuple)):
        tokens = list(value)
    else:
        raise RuntimeError(
            f"Invalid vegetation_classes {value!r}: use comma-separated "
            "LAS class numbers (e.g. 3,4,5) or leave empty for automatic."
        )
    try:
        classes = {
            int(tok) for tok in tokens if str(tok).strip() != ""
        }
    except (TypeError, ValueError):
        raise RuntimeError(
            f"Invalid vegetation_classes {value!r}: use comma-separated "
            "LAS class numbers (e.g. 3,4,5) or leave empty for automatic."
        )
    classes.discard(GROUND_CLASS)
    return classes


# Cell-key packing into int64 (world coordinates -> index). Each axis
# supports +/- 33.5 million 1 m cells, enough for any projected CRS in
# metres; the span keeps row*span+col below 2**52 (no int64 overflow).
_KEY_OFFSET = 1 << 25
_KEY_SPAN = 1 << 26


def get_config_defaults() -> dict:
    return {
        k: v["default"] for k, v in PROCESSING_SPECS["config_schema"].items()
    }


# ---------------------------------------------------------------------------
# Global grid: pure world-coordinate formula (no global bounds).
# ---------------------------------------------------------------------------

def _cell_key(x: "np.ndarray", y: "np.ndarray", gs: float) -> "np.ndarray":
    """Stable int64 global cell key for coordinate arrays."""
    col = np.floor(np.asarray(x, dtype=np.float64) / gs).astype(np.int64) \
        + _KEY_OFFSET
    row = np.floor(np.asarray(y, dtype=np.float64) / gs).astype(np.int64) \
        + _KEY_OFFSET
    if (col.size and (col.min() < 0 or col.max() >= _KEY_SPAN)) or (
        row.size and (row.min() < 0 or row.max() >= _KEY_SPAN)
    ):
        raise ValueError(
            "Area-Based Approach: coordinates fall outside the supported "
            "projected cell-key range (+/-33.5 million cells); check the CRS "
            "and grid size."
        )
    return row * _KEY_SPAN + col


def _key_to_cell(key: int, gs: float) -> tuple[float, float, float, float]:
    """Bounding box (x_min, y_min, x_max, y_max) of a cell key."""
    col = key % _KEY_SPAN - _KEY_OFFSET
    row = key // _KEY_SPAN - _KEY_OFFSET
    return (
        col * gs,
        row * gs,
        (col + 1) * gs,
        (row + 1) * gs,
    )


# ---------------------------------------------------------------------------
# Tile task: parallel point binning into the global cell grid.
# ---------------------------------------------------------------------------

def _write_empty_partial(out_dir: Path, out_path: Path,
                         nbins: int = HIST_BINS) -> None:
    """Writes an empty partial: this tile contributes no point data."""
    out_dir.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(
        out_path,
        keys=np.zeros(0, dtype=np.int64),
        hist=np.zeros((0, nbins), dtype=np.uint32),
        first_hist=np.zeros((0, nbins), dtype=np.uint32),
        n_all=np.zeros(0, dtype=np.uint32),
        n_norm=np.zeros(0, dtype=np.uint32),
        n_first=np.zeros(0, dtype=np.uint32),
        ground=np.zeros(0, dtype=np.uint32),
    )


def tile_aba(tile: dict, ctx: dict) -> dict:
    """Read one LAZ tile and produce per-cell partial aggregates.

    The source is the LAZ classified by an upstream node if it exists;
    otherwise it falls to the raw LAZ and AUTO-DETECTS class 2 (already
    classified clouds). Heights are normalized against a wired DTM
    (bilinear) or against the tile's ground points (IDW). Tiles with no
    datum write an empty partial: point metrics are NODATA, never absolute
    heights.
    """
    import laspy

    from lynceus.processing.raster import GROUND_CLASS, core_mask
    from lynceus.processing.tiler import _laz_backend

    session = Path(ctx["session_dir"])
    out_dir = session / "aba" / "partials"
    out_path = out_dir / f"{tile['tile_id']}.npz"
    if out_path.exists():
        return {"tile_id": tile["tile_id"], "node": NODE_ID,
                "output": str(out_path)}

    gs = float(ctx.get("grid_size", 20.0))
    vm.require_projected_crs(ctx.get("crs"), "Area-Based Approach")
    max_h = int(ctx.get("max_height_m", vm.DEFAULT_MAX_HEIGHT_M))
    nbins = vm.hist_bins(max_h)
    radius_m = float(ctx.get("ground_radius_m", vm.DEFAULT_GROUND_RADIUS_M))
    exclude_overlap = bool(ctx.get("exclude_overlap", True))
    src = point_src(tile, ctx)
    veg_list = sorted(
        _parse_vegetation_classes(ctx.get("vegetation_classes", "")))
    tile_warnings: list[str] = []

    x_parts: list[np.ndarray] = []
    y_parts: list[np.ndarray] = []
    z_parts: list[np.ndarray] = []
    cls_parts: list[np.ndarray] = []
    rn_parts: list[np.ndarray] = []
    gx_parts: list[np.ndarray] = []
    gy_parts: list[np.ndarray] = []
    gz_parts: list[np.ndarray] = []
    overlap_excluded = 0

    with laspy.open(src, laz_backend=_laz_backend()) as reader:
        dims = set(reader.header.point_format.dimension_names)
        if "classification" not in dims:
            _write_empty_partial(out_dir, out_path, nbins)
            return {"tile_id": tile["tile_id"], "node": NODE_ID,
                    "skipped": True, "warnings": [ABA_WARN_NO_CLASS_DIM],
                    "output": str(out_path)}
        has_withheld = "withheld" in dims
        has_overlap = "overlap" in dims
        has_return = "return_number" in dims
        if not has_return:
            tile_warnings.append(
                "Source has no return_number dimension; every return is "
                "treated as a first return for point cover/LAI."
            )
        for chunk in reader.chunk_iterator(2_000_000):
            x = np.asarray(chunk.x, dtype=np.float64)
            y = np.asarray(chunk.y, dtype=np.float64)
            z = np.asarray(chunk.z, dtype=np.float64)
            cls = np.asarray(chunk.classification, dtype=np.uint8)
            keep = core_mask(x, y, tile)
            if has_withheld:
                keep &= ~np.asarray(chunk.withheld, dtype=bool)
            if has_overlap and exclude_overlap:
                overlap = np.asarray(chunk.overlap, dtype=bool)
                overlap_excluded += int((keep & overlap).sum())
                keep &= ~overlap
            keep &= (cls != 7) & (cls != 18)
            if not keep.any():
                continue
            rn = (
                np.asarray(chunk.return_number, dtype=np.uint8)[keep]
                if has_return else np.ones(int(keep.sum()), dtype=np.uint8)
            )
            xm, ym, zm = x[keep], y[keep], z[keep]
            cm = cls[keep]
            x_parts.append(xm)
            y_parts.append(ym)
            z_parts.append(zm)
            cls_parts.append(cm)
            rn_parts.append(rn)
            grd = cm == GROUND_CLASS
            if grd.any():
                gx_parts.append(xm[grd])
                gy_parts.append(ym[grd])
                gz_parts.append(zm[grd])

    if not x_parts:
        _write_empty_partial(out_dir, out_path, nbins)
        return {"tile_id": tile["tile_id"], "node": NODE_ID,
                "skipped": True, "warnings": [ABA_WARN_NO_POINTS],
                "output": str(out_path)}

    x = np.concatenate(x_parts)
    y = np.concatenate(y_parts)
    z = np.concatenate(z_parts)
    cls = np.concatenate(cls_parts)
    rn = np.concatenate(rn_parts)
    gx = np.concatenate(gx_parts) if gx_parts else np.zeros(0)
    gy = np.concatenate(gy_parts) if gy_parts else np.zeros(0)
    gz = np.concatenate(gz_parts) if gz_parts else np.zeros(0)

    finite_z = np.isfinite(z)
    if not finite_z.all():
        x, y, z = x[finite_z], y[finite_z], z[finite_z]
        cls, rn = cls[finite_z], rn[finite_z]
        finite_ground = np.isfinite(gz)
        gx, gy, gz = gx[finite_ground], gy[finite_ground], gz[finite_ground]
    if not x.size:
        _write_empty_partial(out_dir, out_path, nbins)
        return {"tile_id": tile["tile_id"], "node": NODE_ID,
                "skipped": True, "warnings": [ABA_WARN_NO_POINTS],
                "output": str(out_path)}

    dtm_ref = (
        ctx.get("dtm_mosaic_path")
        or ctx.get("in1_path")
        or ""
    )
    ref, dropped, datum_warning = vm.ground_reference(
        x, y, gx, gy, gz, dtm_ref,
        "Area-Based Approach", radius_m,
    )
    if datum_warning is not None:
        tile_warnings.append(datum_warning)
    if ref is None:
        _write_empty_partial(out_dir, out_path, nbins)
        if overlap_excluded:
            tile_warnings.append(ABA_WARN_OVERLAP)
        return {"tile_id": tile["tile_id"], "node": NODE_ID,
                "skipped": True, "warnings": tile_warnings,
                "output": str(out_path)}

    datum_ok = np.isfinite(ref) & np.isfinite(z)
    veg_lut = np.zeros(256, dtype=bool)
    for cls_code in veg_list:
        if 0 <= cls_code < 256:
            veg_lut[cls_code] = True
    veg = veg_lut[cls] & datum_ok
    hv = z - ref
    veg &= np.isfinite(hv)
    vh = hv[veg]
    vrn = rn[veg]

    all_keys = _cell_key(x, y, gs)
    all_uniq, all_inv = np.unique(all_keys, return_inverse=True)
    n_cells = len(all_uniq)
    n_all = np.bincount(all_inv, minlength=n_cells).astype(np.uint32)
    n_norm = np.bincount(
        all_inv[datum_ok], minlength=n_cells,
    ).astype(np.uint32)
    n_first = np.bincount(
        all_inv[(rn <= 1) & datum_ok], minlength=n_cells,
    ).astype(np.uint32)
    ground_counts = np.bincount(
        all_inv[(cls == GROUND_CLASS) & datum_ok], minlength=n_cells,
    ).astype(np.uint32)

    if vh.size:
        veg_inv = all_inv[veg]
        bins = vm.height_bins(vh, max_h)
        hist = np.bincount(
            veg_inv * nbins + bins, minlength=n_cells * nbins,
        ).reshape(n_cells, nbins).astype(np.uint32)
        first = vrn <= 1
        first_hist = np.bincount(
            veg_inv[first] * nbins + bins[first],
            minlength=n_cells * nbins,
        ).reshape(n_cells, nbins).astype(np.uint32)
    else:
        hist = np.zeros((n_cells, nbins), dtype=np.uint32)
        first_hist = np.zeros((n_cells, nbins), dtype=np.uint32)

    out_dir.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(
        out_path,
        keys=all_uniq.astype(np.int64),
        hist=hist,
        first_hist=first_hist,
        n_all=n_all,
        n_norm=n_norm,
        n_first=n_first,
        ground=ground_counts,
    )
    if overlap_excluded:
        tile_warnings.append(ABA_WARN_OVERLAP)
    if dropped:
        tile_warnings.append(
            f"{dropped} returns without a ground datum were excluded from "
            "point metrics."
        )
    result = {
        "tile_id": tile["tile_id"],
        "node": NODE_ID,
        "cells": int(len(all_uniq)),
        "output": str(out_path),
    }
    if tile_warnings:
        result["warnings"] = tile_warnings
    return result


# ---------------------------------------------------------------------------
# Metric catalog.
# ---------------------------------------------------------------------------

def _canonical_metric(name: str) -> str:
    """Resolve a legacy alias to its canonical source-suffixed name."""
    return _DEPRECATED_ALIASES.get(name, name)


def available_metrics() -> list[str]:
    names = set(CANONICAL_METRICS) | set(_DEPRECATED_ALIASES)
    return sorted(names)


def _validate_metric_list(metrics_list: list) -> None:
    known = set(available_metrics())
    unknown = [m for m in metrics_list if m not in known]
    if unknown:
        raise RuntimeError(
            f"Unknown ABA metric(s): {', '.join(map(str, unknown))}. "
            f"Available: {', '.join(available_metrics())}"
        )


def _calc_h_cv(vals) -> float:
    mean_val = float(np.mean(vals))
    return float(np.std(vals) / mean_val) if mean_val > 0 else 0.0


def _calc_h_kurtosis(vals) -> float:
    n = len(vals)
    if n < 4:
        return 0.0
    mean = float(np.mean(vals))
    std = float(np.std(vals))
    if std == 0:
        return 0.0
    return float(np.mean((vals - mean) ** 4) / std ** 4)


def _calc_canopy_cover(vals, threshold_m: float) -> float:
    return float(np.sum(vals >= threshold_m) / len(vals))


def _calc_lai(cover: float, k: float, lai_max: float) -> tuple[float, bool]:
    lai, saturated = vm.effective_lai(np.asarray([cover]), k, lai_max)
    return float(lai[0]), bool(saturated[0])


def _calc_rumple(gx_cell, gy_cell, pixel_size: float) -> float:
    if gx_cell.size <= 1:
        return 1.0
    area_surface = float(
        np.sum(np.sqrt(1.0 + gx_cell ** 2 + gy_cell ** 2)) * pixel_size ** 2
    )
    area_flat = gx_cell.size * pixel_size ** 2
    return float(area_surface / area_flat) if area_flat > 0 else 1.0


def _column_definitions(columns=None) -> dict:
    """Per-column source and definition for sidecars/provenance.

    ``columns`` limits the result to the columns actually emitted (the full
    percentile/alias catalog would bloat every sidecar otherwise).
    """
    chm = {
        "h_mean_chm": "Mean CHM height over valid pixels in the cell.",
        "h_max_chm": "Maximum CHM height over valid pixels in the cell.",
        "h_std_chm": "Standard deviation of CHM height over valid pixels.",
        "h_cv_chm": "Coefficient of variation (std / mean) of CHM height.",
        "h_kurtosis_chm": "Kurtosis of the CHM height distribution.",
        "cover_chm": "Fraction of valid CHM pixels at/above canopy_threshold_m (denominator: valid pixels).",
        "lai_chm": "Effective LAI (LAIe) from CHM cover: -ln(max(1 - cover, 1e-12)) / lai_k, capped at lai_max.",
        "rumple_chm": "Rumple index: surface area / flat area over the cell's CHM window.",
        "quantile_skewness_chm": "Bowley skewness (p90 - 2 p50 + p10) / (p90 - p10) of CHM heights.",
    }
    points = {
        "cover_pts": "Point canopy cover: first returns at/above floor(canopy_threshold_m) (the 1 m histogram bin) divided by all valid first returns (ground included); FUSION GridMetrics semantics.",
        "lai_pts": "Effective LAI (LAIe) from point cover: -ln(max(1 - cover, 1e-12)) / lai_k, capped at lai_max.",
        "gap_fraction_pts": "1 - point cover (first-return gap fraction).",
        "fhd_pts": "Foliage Height Diversity: Shannon entropy of 1 m vegetation-return bins (0 with a single occupied bin).",
        "shannon_h_pts": "Shannon entropy over the fixed strata [0,2), [2,10), [10,inf) m.",
        "frac_0_2m_pts": "Fraction of vegetation returns in [0,2) m.",
        "frac_2_10m_pts": "Fraction of vegetation returns in [2,10) m.",
        "frac_above_10m_pts": "Fraction of vegetation returns at/above 10 m.",
        "ground_density_pts": "Ground (class 2) returns per square metre.",
        "reliability_score_pts": "Sigmoid 1 - exp(-reliability_k * ground_density): ground sampling reliability.",
        **{f"p{p}_chm": f"CHM height percentile p{p}."
           for p in range(1, 100)},
        **{f"p{p}_pts": f"Point height percentile p{p} from the 1 m histogram."
           for p in range(1, 100)},
    }
    def _units(name: str) -> str:
        if name.startswith("lai"):
            return "m2 leaf / m2 ground"
        if name.startswith(("cover_", "gap_fraction", "frac_")) or (
            name.startswith("reliability")
        ):
            return "fraction 0-1"
        if name.startswith(("fhd_", "shannon_")):
            return "nats"
        if name in {
            "h_cv_chm", "h_kurtosis_chm", "quantile_skewness_chm",
            "rumple_chm",
        }:
            return "dimensionless"
        if name.startswith("h_") or (
            name.startswith("p")
            and name[1:].split("_", 1)[0].isdigit()
        ):
            return "m"
        if "density" in name:
            return "count/m2"
        return "dimensionless"

    definitions = {}
    for name, text in {**chm, **points}.items():
        source = "chm" if name.endswith("_chm") else "points"
        definitions[name] = {
            "source": source,
            "definition": text,
            "units": _units(name),
        }
    for old, new in _DEPRECATED_ALIASES.items():
        if new in definitions:
            definitions[old] = {
                "source": definitions[new]["source"],
                "definition": f"Deprecated alias of {new}.",
                "units": definitions[new]["units"],
            }
    definitions.update({
        "cell_col": {
            "source": "grid",
            "definition": "Global metric-grid column index.",
            "units": "index",
        },
        "cell_row": {
            "source": "grid",
            "definition": "Global metric-grid row index.",
            "units": "index",
        },
        "x_min": {"source": "grid", "definition": "Cell west edge.",
                  "units": "m"},
        "y_min": {"source": "grid", "definition": "Cell south edge.",
                  "units": "m"},
        "x_max": {"source": "grid", "definition": "Cell east edge.",
                  "units": "m"},
        "y_max": {"source": "grid", "definition": "Cell north edge.",
                  "units": "m"},
        "cell_area_m2": {"source": "grid", "definition": "Cell area.",
                         "units": "m2"},
        "n_valid_pixels": {
            "source": "chm",
            "definition": "Valid CHM pixels assigned to the cell.",
            "units": "count",
        },
        "n_cell_pixels": {
            "source": "chm",
            "definition": "CHM pixels whose centers fall in the cell (edge cells count only existing columns/rows).",
            "units": "count",
        },
        "valid_pixel_frac": {
            "source": "chm",
            "definition": "n_valid_pixels / n_cell_pixels; gate for CHM metrics.",
            "units": "fraction 0-1",
        },
        "has_pointcloud_data": {
            "source": "points",
            "definition": "Whether normalized samples reached min_points_per_cell (point metrics are reported).",
            "units": "flag",
        },
        "has_chm_data": {
            "source": "chm",
            "definition": "Whether valid_pixel_frac reached min_valid_pixel_frac.",
            "units": "flag",
        },
        "n_pointcloud_samples": {
            "source": "points",
            "definition": "Valid returns in the cell (all classes except noise; ground included), before datum filtering.",
            "units": "count",
        },
        "n_normalized_samples": {
            "source": "points",
            "definition": "Valid returns with a ground datum (DTM coverage or ground interpolation); gate for point metrics.",
            "units": "count",
        },
        "n_point_returns": {
            "source": "points",
            "definition": "Normalized first returns in the cell (denominator of point cover).",
            "units": "count",
        },
        "ground_count": {
            "source": "points",
            "definition": "Ground (class 2) returns with a ground datum in the cell.",
            "units": "count",
        },
        "lai_saturated_chm": {
            "source": "chm",
            "definition": "1 when raw CHM LAIe exceeded lai_max and was capped.",
            "units": "flag",
        },
        "lai_saturated_pts": {
            "source": "points",
            "definition": "1 when raw point LAIe exceeded lai_max and was capped.",
            "units": "flag",
        },
    })
    if columns is None:
        return definitions
    return {
        str(name): definitions[str(name)]
        for name in columns
        if str(name) in definitions
    }


# ---------------------------------------------------------------------------
# Barrier task: merge partials, compute raster metrics, and write GeoPackage.
# ---------------------------------------------------------------------------

def _merge_point_partials(partials_dir: Path, nbins: int) -> dict:
    """Merge per-tile ABA partials into one cell-keyed table."""
    keys_parts: list[np.ndarray] = []
    hist_parts: list[np.ndarray] = []
    first_parts: list[np.ndarray] = []
    n_all_parts: list[np.ndarray] = []
    n_norm_parts: list[np.ndarray] = []
    n_first_parts: list[np.ndarray] = []
    ground_parts: list[np.ndarray] = []
    for partial in sorted(partials_dir.glob("*.npz")) if partials_dir.exists() else []:
        with np.load(partial) as data:
            if len(data["keys"]):
                keys_parts.append(data["keys"])
                hist_parts.append(data["hist"])
                first_parts.append(data["first_hist"])
                n_all_parts.append(data["n_all"])
                n_norm_parts.append(
                    data["n_norm"] if "n_norm" in data.files else data["n_all"])
                n_first_parts.append(data["n_first"])
                ground_parts.append(data["ground"])

    point_uniq = np.zeros(0, dtype=np.int64)
    hist_merged = np.zeros((0, nbins), dtype=np.uint64)
    first_merged = np.zeros((0, nbins), dtype=np.uint64)
    n_all_merged = np.zeros(0, dtype=np.uint64)
    n_norm_merged = np.zeros(0, dtype=np.uint64)
    n_first_merged = np.zeros(0, dtype=np.uint64)
    ground_merged = np.zeros(0, dtype=np.uint64)
    if keys_parts:
        all_keys = np.concatenate(keys_parts)
        point_uniq, inverse = np.unique(all_keys, return_inverse=True)
        hist_cat = np.concatenate(hist_parts).astype(np.uint64)
        first_cat = np.concatenate(first_parts).astype(np.uint64)
        hist_merged = np.zeros((len(point_uniq), nbins), dtype=np.uint64)
        first_merged = np.zeros((len(point_uniq), nbins), dtype=np.uint64)
        np.add.at(hist_merged, inverse, hist_cat)
        np.add.at(first_merged, inverse, first_cat)
        n_all_merged = np.zeros(len(point_uniq), dtype=np.uint64)
        n_norm_merged = np.zeros(len(point_uniq), dtype=np.uint64)
        n_first_merged = np.zeros(len(point_uniq), dtype=np.uint64)
        ground_merged = np.zeros(len(point_uniq), dtype=np.uint64)
        np.add.at(n_all_merged, inverse, np.concatenate(n_all_parts))
        np.add.at(n_norm_merged, inverse, np.concatenate(n_norm_parts))
        np.add.at(n_first_merged, inverse, np.concatenate(n_first_parts))
        np.add.at(ground_merged, inverse, np.concatenate(ground_parts))

    return {
        "point_uniq": point_uniq,
        "hist_merged": hist_merged,
        "first_merged": first_merged,
        "n_all_merged": n_all_merged,
        "n_norm_merged": n_norm_merged,
        "n_first_merged": n_first_merged,
        "ground_merged": ground_merged,
        "point_data_available": bool(
            n_all_merged.size and int(n_all_merged.sum()) > 0),
    }


def _read_chm_grid(chm_path: Path) -> dict:
    """Read the CHM band and its georeferencing."""
    import rasterio

    with rasterio.open(str(chm_path)) as src:
        return {
            "chm": src.read(1),
            "transform": src.transform,
            "crs": src.crs,
            "nodata": src.nodata,
        }


def _valid_chm_pixels(chm, nodata) -> tuple:
    """Mask NODATA/negative pixels and return their row/column indices."""
    valid = np.isfinite(chm)
    if nodata is not None:
        valid &= chm != nodata
    valid &= chm >= 0.0
    rr, cc = np.nonzero(valid)
    return valid, rr, cc, chm[rr, cc].astype(np.float64)


def _chm_axes(transform, shape: tuple, gs: float) -> tuple:
    """Global metric-grid keys for every CHM column and row center."""
    col_keys = np.floor(
        (transform.c + (np.arange(shape[1]) + 0.5) * transform.a) / gs
    ).astype(np.int64) + _KEY_OFFSET
    row_keys = np.floor(
        (transform.f + (np.arange(shape[0]) + 0.5) * transform.e) / gs
    ).astype(np.int64) + _KEY_OFFSET
    return col_keys, row_keys


def _chm_cell_slices(pix_keys, chm_vals, point_uniq) -> dict:
    """Group CHM pixels by cell and union the cell universe with points."""
    sort_order = np.argsort(pix_keys, kind="stable")
    pix_keys = pix_keys[sort_order]
    chm_vals = chm_vals[sort_order]
    chm_uniq, chm_starts = np.unique(pix_keys, return_index=True)
    chm_ends = np.append(chm_starts[1:], len(pix_keys))

    cells = np.union1d(chm_uniq, point_uniq)
    chm_pos = np.searchsorted(cells, chm_uniq)
    chm_slice_by_cell: dict[int, tuple[int, int]] = {}
    # No pixels -> starts is empty while ends keeps its sentinel; pair the common prefix.
    for i, (s, e) in enumerate(zip(chm_starts, chm_ends, strict=False)):
        chm_slice_by_cell[int(chm_pos[i])] = (int(s), int(e))
    pt_pos = (
        np.searchsorted(cells, point_uniq)
        if point_uniq.size else np.zeros(0, dtype=np.int64)
    )
    return {
        "chm_vals": chm_vals,
        "cells": cells,
        "chm_slice_by_cell": chm_slice_by_cell,
        "pt_pos": pt_pos,
    }


def _pixel_denominators(col_keys, row_keys) -> tuple:
    """Expected CHM pixel centers per cell (edge cells count existing rows)."""
    col_unique, col_counts = np.unique(col_keys, return_counts=True)
    row_unique, row_counts = np.unique(row_keys, return_counts=True)
    # np.unique returns paired values/counts.
    col_map = {int(k): int(v) for k, v in zip(col_unique, col_counts, strict=True)}
    row_map = {int(k): int(v) for k, v in zip(row_unique, row_counts, strict=True)}
    return col_map, row_map


def _point_metrics_arrays(
    n_cells: int, nbins: int, pt_pos, hist_merged, first_merged,
    n_all_merged, n_norm_merged, n_first_merged, ground_merged,
    point_percentiles, canopy_bin: float, lai_k: float, lai_max: float,
    reliability_k: float, min_points: int, gs: float,
) -> dict:
    """Vectorized point metrics over the cell universe."""
    hist_all = np.zeros((n_cells, nbins), dtype=np.uint64)
    first_all = np.zeros((n_cells, nbins), dtype=np.uint64)
    n_all_all = np.zeros(n_cells, dtype=np.uint64)
    n_norm_all = np.zeros(n_cells, dtype=np.uint64)
    n_first_all = np.zeros(n_cells, dtype=np.uint64)
    ground_all = np.zeros(n_cells, dtype=np.uint64)
    if pt_pos.size:
        hist_all[pt_pos] = hist_merged
        first_all[pt_pos] = first_merged
        n_all_all[pt_pos] = n_all_merged
        n_norm_all[pt_pos] = n_norm_merged
        n_first_all[pt_pos] = n_first_merged
        ground_all[pt_pos] = ground_merged
    ground_total = int(ground_all.sum())

    point_eligible = n_norm_all >= max(1, int(min_points))
    cover_pts = np.full(n_cells, np.nan)
    has_first = n_first_all > 0
    cover_pts[has_first] = (
        first_all[has_first, canopy_bin:].sum(axis=1)
        / n_first_all[has_first]
    )
    lai_pts, sat_pts = vm.effective_lai(
        np.where(np.isnan(cover_pts), 0.0, cover_pts), lai_k, lai_max)
    lai_pts = np.where(np.isnan(cover_pts), np.nan, lai_pts)
    gap_pts = np.where(np.isnan(cover_pts), np.nan, 1.0 - cover_pts)
    fhd_pts = vm.fhd_from_hist(hist_all)
    shannon_pts = vm.shannon_strata(hist_all)
    totals_pts = hist_all.sum(axis=1).astype(np.float64)
    safe_totals = np.maximum(totals_pts, 1.0)
    frac_pts = {
        "frac_0_2m_pts": hist_all[:, 0:2].sum(axis=1) / safe_totals,
        "frac_2_10m_pts": hist_all[:, 2:10].sum(axis=1) / safe_totals,
        "frac_above_10m_pts": hist_all[:, 10:].sum(axis=1) / safe_totals,
    }
    pct_pts = vm.percentile_from_hist(hist_all, point_percentiles) \
        if point_percentiles else {}
    ground_density = ground_all / (gs * gs)
    reliability = 1.0 - np.exp(-reliability_k * ground_density)

    point_arrays = {
        "cover_pts": cover_pts,
        "lai_pts": lai_pts,
        "gap_fraction_pts": gap_pts,
        "fhd_pts": fhd_pts,
        "shannon_h_pts": shannon_pts,
        **frac_pts,
        **{f"p{p}_pts": pct_pts[p] for p in point_percentiles},
        "ground_density_pts": np.where(point_eligible, ground_density, np.nan),
        "reliability_score_pts": np.where(
            point_eligible, reliability, np.nan),
    }
    for key, values in point_arrays.items():
        point_arrays[key] = np.where(
            point_eligible & ~np.isnan(values), values, ABA_NODATA)

    return {
        "point_arrays": point_arrays,
        "point_eligible": point_eligible,
        "n_all_all": n_all_all,
        "n_norm_all": n_norm_all,
        "n_first_all": n_first_all,
        "ground_all": ground_all,
        "ground_total": ground_total,
        "sat_pts": sat_pts,
    }


def _chm_gradients(chm, valid, pixel_size: float, needs_rumple: bool,
                   precomputed_vals=None) -> tuple:
    """Rumple gradients, filled with the median where the CHM is invalid."""
    if not needs_rumple:
        return None, None
    if precomputed_vals is not None:
        med = float(np.median(precomputed_vals)) if precomputed_vals.size else 0.0
    else:
        med = float(np.nanmedian(np.where(valid, chm, np.nan))) \
            if valid.any() else 0.0
    filled = np.where(valid, chm, med).astype(np.float64)
    rumple_gy, rumple_gx = np.gradient(filled, pixel_size)
    return rumple_gx, rumple_gy


def _pixel_window(x_min, y_min, x_max, y_max, transform, shape) -> tuple:
    """CHM pixel index window covering one metric cell."""
    inv_a = 1.0 / transform.a
    inv_e = 1.0 / transform.e
    j0 = max(0, int(np.floor((x_min - transform.c) * inv_a)))
    j1 = min(shape[1], int(np.ceil((x_max - transform.c) * inv_a)))
    i1 = max(0, int(np.floor((y_min - transform.f) * inv_e)))
    i0 = min(shape[0], int(np.ceil((y_max - transform.f) * inv_e)))
    return max(i0, 0), max(i1, i0), max(j0, 0), max(j1, j0)


def _chm_cell_metrics(vals, chm_ok: bool, ctx: dict,
                      window: tuple | None = None) -> tuple:
    """CHM scalars, percentiles and LAI saturation for one cell."""
    if not chm_ok:
        return {}, {}, False
    chm_scalars: dict[str, float] = {}
    chm_pct: dict[int, float] = {}
    mean_val = float(np.mean(vals))
    std_val = float(np.std(vals))
    chm_scalars["h_mean_chm"] = mean_val
    chm_scalars["h_max_chm"] = float(np.max(vals))
    chm_scalars["h_std_chm"] = std_val
    chm_scalars["h_cv_chm"] = float(std_val / mean_val) if mean_val > 0 else 0.0
    chm_scalars["h_kurtosis_chm"] = (
        float(np.mean((vals - mean_val) ** 4) / std_val ** 4)
        if len(vals) >= 4 and std_val != 0 else 0.0
    )
    chm_cover = float(np.sum(vals >= ctx["canopy_threshold"]) / len(vals))
    chm_scalars["cover_chm"] = chm_cover
    chm_lai, chm_sat = _calc_lai(chm_cover, ctx["lai_k"], ctx["lai_max"])
    chm_scalars["lai_chm"] = chm_lai
    if ctx["needs_rumple"] and ctx["rumple_gx"] is not None:
        win = window if window is not None else ctx["window"]
        i0, i1, j0, j1 = _pixel_window(
            *win, ctx["transform"], ctx["shape"])
        chm_scalars["rumple_chm"] = _calc_rumple(
            ctx["rumple_gx"][i0:i1, j0:j1],
            ctx["rumple_gy"][i0:i1, j0:j1],
            ctx["pixel_size"],
        )
    p_all = ctx.get("_p_all")
    if p_all is None:
        p_all = sorted(set(ctx["chm_percentiles"]) | {10, 50, 90})
    computed = np.percentile(vals, p_all)
    # np.percentile returns one value per requested percentile.
    p_map = {p: float(v) for p, v in zip(p_all, computed, strict=True)}
    for p in ctx["chm_percentiles"]:
        chm_pct[p] = p_map[p]
    span = p_map[90] - p_map[10]
    chm_scalars["quantile_skewness_chm"] = (
        (p_map[90] - 2 * p_map[50] + p_map[10]) / span
        if span > 0 else 0.0
    )
    return chm_scalars, chm_pct, chm_sat


def _select_cell_values(requested_canonical, chm_arrays, point_arrays,
                        idx: int) -> dict:
    """Pick the requested metric values for one cell."""
    values: dict[str, float] = {}
    for canonical in requested_canonical:
        if canonical in chm_arrays:
            values[canonical] = chm_arrays[canonical]
        elif canonical in point_arrays:
            values[canonical] = float(point_arrays[canonical][idx])
        else:  # pragma: no cover - validation rejects unknown names
            values[canonical] = ABA_NODATA
    return values


def _cell_record(idx: int, ctx: dict) -> tuple:
    """One output record plus its geometry, from the precomputed arrays."""
    key = int(ctx["cells"][idx])
    x_min, y_min, x_max, y_max = _key_to_cell(key, ctx["gs"])
    col_i = key % _KEY_SPAN - _KEY_OFFSET
    row_i = key // _KEY_SPAN - _KEY_OFFSET
    rec: dict = {
        "cell_col": col_i,
        "cell_row": row_i,
        "x_min": round(x_min, 3),
        "y_min": round(y_min, 3),
        "x_max": round(x_max, 3),
        "y_max": round(y_max, 3),
        "cell_area_m2": ctx["gs"] * ctx["gs"],
    }
    sl = ctx["chm_slice_by_cell"].get(idx)
    vals = ctx["chm_vals"][sl[0]:sl[1]] if sl else np.zeros(0)
    expected = ctx["col_map"].get(col_i + _KEY_OFFSET, 0) * ctx["row_map"].get(
        row_i + _KEY_OFFSET, 0)
    valid_frac = float(len(vals) / expected) if expected > 0 else 0.0
    chm_ok = len(vals) > 0 and valid_frac >= ctx["min_valid_frac"]
    rec["n_valid_pixels"] = int(len(vals))
    rec["n_cell_pixels"] = int(expected)
    rec["valid_pixel_frac"] = valid_frac
    rec["n_pointcloud_samples"] = int(ctx["n_all_all"][idx])
    rec["n_normalized_samples"] = int(ctx["n_norm_all"][idx])
    rec["n_point_returns"] = int(ctx["n_first_all"][idx])
    rec["ground_count"] = int(ctx["ground_all"][idx])
    rec["has_pointcloud_data"] = bool(ctx["point_eligible"][idx])
    rec["has_chm_data"] = bool(chm_ok)

    win = (x_min, y_min, x_max, y_max)
    chm_scalars, chm_pct, chm_sat = _chm_cell_metrics(vals, chm_ok, ctx, window=win)
    chm_arrays = chm_scalars
    for p in ctx["chm_percentiles"]:
        chm_arrays[f"p{p}_chm"] = chm_pct.get(p, ABA_NODATA)
    values = _select_cell_values(
        ctx["requested_canonical"], chm_arrays, ctx["point_arrays"], idx)
    for canonical in ctx["requested_canonical"]:
        rec[canonical] = values[canonical]
    for alias in ctx["alias_columns"]:
        rec[alias] = values[_canonical_metric(alias)]
    # Explicit saturation companions when effective LAI is requested.
    if "lai_chm" in ctx["requested_canonical"]:
        rec["lai_saturated_chm"] = int(bool(chm_ok and chm_sat))
    if "lai_pts" in ctx["requested_canonical"]:
        rec["lai_saturated_pts"] = int(
            bool(ctx["point_eligible"][idx] and ctx["sat_pts"][idx]))
    return rec, (x_min, y_min, x_max, y_max)


def _sanitize_records(records: list[dict]) -> None:
    """Map every non-finite float to ABA_NODATA in place."""
    import math

    for rec in records:
        for col, val in rec.items():
            if isinstance(val, float) and not math.isfinite(val):
                rec[col] = ABA_NODATA


def _aba_percentile_sets(requested_canonical) -> tuple:
    """Requested CHM and point percentile numbers."""
    chm_percentiles = sorted({
        int(canonical[1:-4]) for canonical in requested_canonical
        if canonical.startswith(_CHM_PERCENTILE_RE)
        and canonical.endswith("_chm") and canonical[1:-4].isdigit()
    })
    point_percentiles = sorted({
        int(canonical[1:-4]) for canonical in requested_canonical
        if canonical.startswith(_CHM_PERCENTILE_RE)
        and canonical.endswith(_POINT_PERCENTILE_SUFFIX)
        and canonical[1:-4].isdigit()
    })
    return chm_percentiles, point_percentiles


def _aba_params(ctx: dict) -> dict:
    """Parse and validate the ABA configuration once per barrier."""
    gs = float(ctx.get("grid_size", 20.0))
    metrics_list = list(
        ctx.get("metrics_list") or get_config_defaults()["metrics_list"]
    )
    _validate_metric_list(metrics_list)
    requested = [(name, _canonical_metric(name)) for name in metrics_list]
    requested_canonical: list[str] = []
    for _name, canonical in requested:
        if canonical not in requested_canonical:
            requested_canonical.append(canonical)
    alias_columns = list(dict.fromkeys(
        name for name, canonical in requested if name != canonical))
    canopy_threshold = float(ctx.get("canopy_threshold_m", 2.0))
    lai_k = float(ctx.get("lai_k", 0.5))
    lai_max = float(ctx.get("lai_max", vm.DEFAULT_LAI_MAX))
    max_h = int(ctx.get("max_height_m", vm.DEFAULT_MAX_HEIGHT_M))
    nbins = vm.hist_bins(max_h)
    reliability_k = float(ctx.get("reliability_k", 2.0))
    min_points = int(ctx.get("min_points_per_cell", 1))
    min_valid_frac = float(ctx.get("min_valid_pixel_frac", 0.5))
    include_geometry = bool(ctx.get("include_geometry", True))
    exclude_overlap = bool(ctx.get("exclude_overlap", True))
    canopy_bin = vm.canopy_bin(canopy_threshold, max_h)

    chm_percentiles, point_percentiles = _aba_percentile_sets(
        requested_canonical)
    needs_rumple = "rumple_chm" in requested_canonical
    point_requested = [
        canonical for canonical in requested_canonical
        if canonical in POINT_METRICS
    ]
    ground_requested = [
        canonical for canonical in requested_canonical
        if canonical in GROUND_METRICS
    ]
    return {
        "gs": gs,
        "metrics_list": metrics_list,
        "requested": requested,
        "requested_canonical": requested_canonical,
        "alias_columns": alias_columns,
        "canopy_threshold": canopy_threshold,
        "lai_k": lai_k,
        "lai_max": lai_max,
        "max_h": max_h,
        "nbins": nbins,
        "reliability_k": reliability_k,
        "min_points": min_points,
        "min_valid_frac": min_valid_frac,
        "include_geometry": include_geometry,
        "exclude_overlap": exclude_overlap,
        "canopy_bin": canopy_bin,
        "chm_percentiles": chm_percentiles,
        "point_percentiles": point_percentiles,
        "needs_rumple": needs_rumple,
        "point_requested": point_requested,
        "ground_requested": ground_requested,
    }


def _aba_schema(records, requested_canonical, alias_columns,
                include_geometry: bool) -> dict:
    """Output column schema and file name for the current metric request."""
    companions = [
        name for name in ("lai_saturated_chm", "lai_saturated_pts")
        if records and name in records[0]
    ]
    emitted_metrics = list(requested_canonical)
    bookkeeping = [
        "cell_col", "cell_row",
        "x_min", "y_min", "x_max", "y_max",
        "cell_area_m2", "n_valid_pixels", "n_cell_pixels",
        "valid_pixel_frac", "has_pointcloud_data", "has_chm_data",
        "n_pointcloud_samples", "n_normalized_samples",
        "n_point_returns", "ground_count",
    ] + alias_columns
    column_defs = _column_definitions(
        emitted_metrics + companions + bookkeeping)
    output_name = (
        "area_based_metrics.gpkg" if include_geometry
        else "area_based_metrics.csv"
    )
    return {
        "companions": companions,
        "emitted_metrics": emitted_metrics,
        "bookkeeping": bookkeeping,
        "column_defs": column_defs,
        "output_name": output_name,
        "fieldnames": list(bookkeeping) + emitted_metrics + companions,
    }


def _write_aba_output(records, geometries, fieldnames, include_geometry: bool,
                      crs, session: Path, output_name: str, prov_doc) -> str:
    """Write the GeoPackage or CSV product and return its path."""
    import csv

    import geopandas as gpd

    from lynceus.processing import provenance

    if include_geometry:
        if records:
            from shapely import box as shp_vec_box

            garr = np.asarray(geometries, dtype=np.float64)
            geoms = shp_vec_box(garr[:, 0], garr[:, 1], garr[:, 2], garr[:, 3])
            gdf = gpd.GeoDataFrame(records, geometry=geoms, crs=crs)
        else:
            import pandas as pd

            int_cols = {
                "cell_col", "cell_row", "n_valid_pixels", "n_cell_pixels",
                "n_pointcloud_samples", "n_normalized_samples",
                "n_point_returns", "ground_count", "has_pointcloud_data",
                "has_chm_data", "lai_saturated_chm", "lai_saturated_pts",
            }
            data = {
                name: pd.Series(
                    dtype="int64" if name in int_cols else "float64")
                for name in fieldnames
            }
            gdf = gpd.GeoDataFrame(
                data, geometry=gpd.GeoSeries([], crs=crs), crs=crs)
        gpkg_path = session / "area_based_metrics.gpkg"
        gdf.to_file(gpkg_path, driver="GPKG")
        provenance.embed_gpkg_metadata(gpkg_path, prov_doc)
        return str(gpkg_path)

    csv_path = session / "area_based_metrics.csv"
    with open(csv_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(records)
    return str(csv_path)


def _write_aba_summary(session: Path, n_cells: int, metrics_list: list) -> str:
    """Write the two-line human summary."""
    import csv

    summary_path = session / "area_based_summary.csv"
    with open(summary_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["cell", "metrics"])
        writer.writerow([f"{n_cells} cells", ", ".join(metrics_list)])
    return str(summary_path)


def barrier_aba(ctx: dict) -> dict:
    """Merge tile partials and compute area-based metrics per cell."""
    import datetime

    from lynceus.processing import provenance

    session = Path(ctx["session_dir"])
    session.mkdir(parents=True, exist_ok=True)
    chm_path = Path(
        ctx.get("chm_mosaic_path")
        or ctx.get("in0_path")
        or str(session / "chm_mosaic.tif")
    )
    if not chm_path.exists():
        raise RuntimeError("Area-Based Approach requires a CHM mosaic upstream")

    params = _aba_params(ctx)
    gs = params["gs"]
    metrics_list = params["metrics_list"]
    requested_canonical = params["requested_canonical"]
    alias_columns = params["alias_columns"]
    canopy_threshold = params["canopy_threshold"]
    lai_k = params["lai_k"]
    lai_max = params["lai_max"]
    max_h = params["max_h"]
    nbins = params["nbins"]
    reliability_k = params["reliability_k"]
    min_points = params["min_points"]
    min_valid_frac = params["min_valid_frac"]
    include_geometry = params["include_geometry"]
    exclude_overlap = params["exclude_overlap"]
    canopy_bin = params["canopy_bin"]
    chm_percentiles = params["chm_percentiles"]
    point_percentiles = params["point_percentiles"]
    needs_rumple = params["needs_rumple"]
    point_requested = params["point_requested"]
    ground_requested = params["ground_requested"]

    # --- 1. Point partials (tile task) ---------------------------------
    partials = _merge_point_partials(session / "aba" / "partials", nbins)
    point_uniq = partials["point_uniq"]
    hist_merged = partials["hist_merged"]
    first_merged = partials["first_merged"]
    n_all_merged = partials["n_all_merged"]
    n_norm_merged = partials["n_norm_merged"]
    n_first_merged = partials["n_first_merged"]
    ground_merged = partials["ground_merged"]
    point_data_available = partials["point_data_available"]
    warnings: list[str] = []
    if (point_requested or ground_requested) and not point_data_available:
        warnings.append(
            "No classified point cloud found; point-based and ground "
            "metrics set to -9999.0 (NODATA). Running with CHM-only metrics."
        )
    elif point_requested and int(hist_merged.sum()) == 0:
        warnings.append(
            "Point data holds no vegetation points; density and diversity "
            "metrics set to -9999.0 (NODATA)."
        )

    # --- 2. CHM: valid pixels grouped per cell -------------------------
    chm_grid = _read_chm_grid(chm_path)
    chm = chm_grid["chm"]
    transform = chm_grid["transform"]
    crs = chm_grid["crs"]
    nodata = chm_grid["nodata"]
    vm.require_projected_crs(crs, "Area-Based Approach")
    point_crs = vm.require_projected_crs(ctx.get("crs"), "Area-Based Approach")
    if point_crs is not None and crs is not None and point_crs != crs:
        warnings.append(
            "Point-cloud CRS differs from the CHM CRS; point and CHM "
            "metrics may be spatially misaligned."
        )
    pixel_size = abs(transform.a)

    valid, rr, cc, chm_vals = _valid_chm_pixels(chm, nodata)
    col_keys, row_keys = _chm_axes(transform, chm.shape, gs)
    pix_keys = row_keys[rr] * _KEY_SPAN + col_keys[cc]
    del rr, cc
    cell_slices = _chm_cell_slices(pix_keys, chm_vals, point_uniq)
    del pix_keys
    chm_vals = cell_slices["chm_vals"]
    cells = cell_slices["cells"]
    n_cells = len(cells)
    chm_slice_by_cell = cell_slices["chm_slice_by_cell"]
    pt_pos = cell_slices["pt_pos"]
    col_map, row_map = _pixel_denominators(col_keys, row_keys)

    # --- 3. Point metrics (vectorized over the cell universe) ----------
    point_metrics = _point_metrics_arrays(
        n_cells, nbins, pt_pos, hist_merged, first_merged,
        n_all_merged, n_norm_merged, n_first_merged, ground_merged,
        point_percentiles, canopy_bin, lai_k, lai_max, reliability_k,
        min_points, gs,
    )
    point_arrays = point_metrics["point_arrays"]
    point_eligible = point_metrics["point_eligible"]
    n_all_all = point_metrics["n_all_all"]
    n_norm_all = point_metrics["n_norm_all"]
    n_first_all = point_metrics["n_first_all"]
    ground_all = point_metrics["ground_all"]
    ground_total = point_metrics["ground_total"]
    sat_pts = point_metrics["sat_pts"]

    # --- 4. CHM precomputations ----------------------------------------
    chm_shape = chm.shape
    rumple_gx, rumple_gy = _chm_gradients(
        chm, valid, pixel_size, needs_rumple, precomputed_vals=chm_vals)
    del chm, valid

    # --- 5. Per-cell records -------------------------------------------
    aligned, pixel_ratio = vm.chm_grid_alignment(
        gs, pixel_size, transform.c, transform.f)
    if not aligned:
        warnings.append(
            f"CHM pixel grid ({pixel_size:g} m) is not aligned with the "
            f"{gs:g} m metric grid (ratio {pixel_ratio:.3f}); cell metrics "
            "are approximate at pixel edges. Use a grid size that is a "
            "multiple of the CHM resolution and a matching origin."
        )

    cell_ctx = {
        "cells": cells,
        "chm_slice_by_cell": chm_slice_by_cell,
        "chm_vals": chm_vals,
        "col_map": col_map,
        "row_map": row_map,
        "gs": gs,
        "min_valid_frac": min_valid_frac,
        "n_all_all": n_all_all,
        "n_norm_all": n_norm_all,
        "n_first_all": n_first_all,
        "ground_all": ground_all,
        "point_eligible": point_eligible,
        "point_arrays": point_arrays,
        "sat_pts": sat_pts,
        "requested_canonical": requested_canonical,
        "alias_columns": alias_columns,
        "chm_percentiles": chm_percentiles,
        "_p_all": sorted(set(chm_percentiles) | {10, 50, 90}),
        "needs_rumple": needs_rumple,
        "rumple_gx": rumple_gx,
        "rumple_gy": rumple_gy,
        "pixel_size": pixel_size,
        "transform": transform,
        "shape": chm_shape,
        "canopy_threshold": canopy_threshold,
        "lai_k": lai_k,
        "lai_max": lai_max,
    }
    geometries: list[tuple[float, float, float, float]] = []
    records: list[dict] = []
    for idx in range(n_cells):
        rec, geometry = _cell_record(idx, cell_ctx)
        records.append(rec)
        geometries.append(geometry)
    _sanitize_records(records)

    # --- 6. GeoPackage or CSV + metadata -------------------------------
    schema = _aba_schema(
        records, requested_canonical, alias_columns, include_geometry)
    companions = schema["companions"]
    emitted_metrics = schema["emitted_metrics"]
    bookkeeping = schema["bookkeeping"]
    column_defs = schema["column_defs"]
    output_name = schema["output_name"]
    fieldnames = schema["fieldnames"]
    prov_doc = provenance.build_provenance(
        ctx, {"name": output_name, "column_definitions": column_defs})
    output_file = _write_aba_output(
        records, geometries, fieldnames, include_geometry, crs, session,
        output_name, prov_doc)

    metadata = {
        "version": "aba_lynceus_v2",
        "generated_at": datetime.datetime.now().isoformat(),
        "node_id": NODE_ID,
        "grid_size_m": gs,
        "n_cells": n_cells,
        "metrics_computed": emitted_metrics + companions,
        "default_metric": (
            emitted_metrics[0] if emitted_metrics else None),
        "bookkeeping_cols": bookkeeping,
        "nodata": ABA_NODATA,
        "point_data_available": point_data_available,
        "hist_max_m": max_h,
        "hist_bins": nbins,
        "min_points_per_cell": min_points,
        "min_valid_pixel_frac": min_valid_frac,
        "point_metric_gate": "n_normalized_samples>=min_points_per_cell",
        "cover_denominator_pts": (
            "all_valid_first_returns_including_ground"
        ),
        "cover_denominator_chm": "valid_chm_pixels",
        "exclude_withheld": True,
        "exclude_overlap": exclude_overlap,
        "lai_k": lai_k,
        "lai_max": lai_max,
        "canopy_threshold_m": canopy_threshold,
        "point_cover_threshold_bin_m": float(canopy_bin),
        "chm_cover_threshold_m": canopy_threshold,
        "ground_reference": vm.ground_reference_label(
            str(ctx.get("dtm_mosaic_path") or ctx.get("in1_path") or ""),
            ground_total,
        ),
        "grid_pixel_aligned": bool(aligned),
        "grid_pixel_ratio": float(pixel_ratio),
        "deprecated_aliases": dict(_DEPRECATED_ALIASES),
        "column_definitions": column_defs,
    }
    meta_path = provenance.write_sidecar(output_file, prov_doc, metadata)

    summary_path = _write_aba_summary(session, n_cells, metrics_list)

    return {
        "file": output_file,
        "kind": "ABA",
        "stats_csv": summary_path,
        "meta_json": str(meta_path),
        "node": NODE_ID,
        "warnings": warnings,
    }

# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Taritolay, Nicolás Daniel <lynceusscan@gmail.com>
"""Node - canopy gap detection from the CHM mosaic.

Barrier task: threshold-based gap detection with connected components,
polygon extraction and area filtering. Writes a GeoPackage of gaps plus a
summary CSV.
"""

from __future__ import annotations

from pathlib import Path

from lynceus.nodes.ports import PortDef, PortType

NODE_ID = "forestry.canopy_gaps"
NODE_NAME = "Canopy Gaps"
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
    "<b>Canopy Gaps</b> -- Detect Forest Openings from CHM<br><br>"
    "Identifies open areas within the forest canopy where vegetation height drops "
    "below a chosen threshold, producing gap polygons and summary statistics.<br><br>"
    "<b>How it works:</b> Finds connected pixels shorter than <b>Max canopy gap "
    "height</b>, removes openings outside your size or width limits, and writes "
    "both a GeoPackage map layer and a CSV table.<br><br>"
    "<b>Tips:</b> Use a low cutoff (1-2 m) in tall dense stands or 3-5 m in open "
    "woodlands. Enable <b>Smooth CHM</b> on very fine-resolution CHMs to prevent "
    "isolated single-pixel noise from breaking up real gaps."
)

INPUTS = (PortDef(PortType.RASTER, "CHM"),)
OUTPUTS = (PortType.VECTOR, PortType.TABLE)

PROCESSING_SPECS = {
    "barrier_task": "barrier_canopy_gaps",
    "input_ports": ("raster",),
    "output_ports": ("vector", "table"),
    "output_files": {
        "vector": "canopy_gaps.gpkg",
        "table": "canopy_gaps_stats.csv",
    },
    "output_globs": ("canopy_gaps.gpkg", "canopy_gaps.csv", "canopy_gaps_stats.csv"),
    "memory_factor": 24,
    "qml": {
        "canopy_gaps.gpkg": {
            "field": "area_m2",
            "name": "Gap Area",
            "classes": [
                (0.0, 20.0, "#4575b4", "0 \u2013 20 m\u00b2"),
                (20.0, 50.0, "#91bfdb", "20 \u2013 50 m\u00b2"),
                (50.0, 200.0, "#ffffbf", "50 \u2013 200 m\u00b2"),
                (200.0, 500.0, "#fc8d59", "200 \u2013 500 m\u00b2"),
                (500.0, 99999.0, "#d73027", "500+ m\u00b2"),
            ],
        },
    },
    "config_schema": {
        "height_threshold": {
            "type": "float",
            "default": 2.0,
            "minimum": 0.0,
            "maximum": 30.0,
            "label": "Max canopy gap height (m)",
            "description": "Maximum CHM height in meters considered part of an open forest gap.",
            "impact": "Lower values detect only clear ground openings; higher values capture larger partial gaps and low regeneration.",
            "group": "Detection",
        },
        "min_gap_area_m2": {
            "type": "float",
            "default": 10.0,
            "minimum": 0.0,
            "maximum": 10000.0,
            "label": "Minimum gap area (m2)",
            "description": "Smallest gap area in square meters kept in the output.",
            "impact": "Filters out tiny between-branch spaces and single-pixel artifacts so only meaningful openings remain.",
            "group": "Filtering",
        },
        "max_gap_area_m2": {
            "type": "float",
            "default": 10000.0,
            "minimum": 0.0,
            "maximum": 1000000.0,
            "label": "Maximum gap area (m2)",
            "description": "Largest gap area in square meters kept in the output.",
            "impact": "Excludes vast open clearings, fields, or edges outside the forest stand.",
            "group": "Filtering",
        },
        "simplify_tolerance": {
            "type": "float",
            "default": 0.5,
            "minimum": 0.0,
            "maximum": 10.0,
            "label": "Polygon smoothing tolerance (m)",
            "description": "Smooths jagged raster-edge corners up to this distance in meters (0 keeps exact pixel borders).",
            "impact": "Produces cleaner polygons and smaller GIS files with minimal change to gap area.",
            "group": "Output",
            "advanced": True,
        },
        "min_gap_width_m": {
            "type": "float",
            "default": 0.0,
            "minimum": 0.0,
            "maximum": 50.0,
            "label": "Minimum gap width (m, 0 = off)",
            "description": "Minimum bounding width in meters required to keep an elongated gap.",
            "impact": "Helps remove long narrow artifacts along forest roads or scan seams (0 disables width filtering).",
            "group": "Filtering",
            "advanced": True,
        },
        "smooth_chm": {
            "type": "bool",
            "default": False,
            "label": "Smooth CHM before gap detection",
            "description": "Gently blurs tiny height speckles in the CHM before identifying gaps.",
            "impact": "Recommended for high-resolution sub-meter CHMs to keep true gaps connected instead of fragmented.",
            "group": "Preprocessing",
        },
    },
}


def get_config_defaults() -> dict:
    return {
        k: v["default"] for k, v in PROCESSING_SPECS["config_schema"].items()
    }


def barrier_canopy_gaps(ctx: dict) -> dict:
    """Detect canopy gaps in the CHM and write a GeoPackage plus CSV summary."""
    import csv

    import numpy as np
    import rasterio
    from rasterio.features import shapes as rio_shapes
    from scipy.ndimage import label
    from shapely.geometry import shape

    from lynceus.processing import provenance

    prov_doc = provenance.build_provenance(ctx, "canopy_gaps.gpkg")
    session = Path(ctx["session_dir"])
    chm_path = Path(
        ctx.get("chm_mosaic_path")
        or ctx.get("in0_path")
        or ctx.get("raster_path")
        or str(session / "chm_mosaic.tif")
    )
    if not chm_path.exists():
        raise RuntimeError("Canopy Gaps requires a CHM mosaic upstream")

    height_threshold = float(ctx.get("height_threshold", 2.0))
    min_gap_area_m2 = float(ctx.get("min_gap_area_m2", 10.0))
    max_gap_area_m2 = float(ctx.get("max_gap_area_m2", 10000.0))
    simplify_tolerance = float(ctx.get("simplify_tolerance", 0.5))
    min_gap_width_m = float(ctx.get("min_gap_width_m", 0.0))
    smooth_chm = bool(ctx.get("smooth_chm", False))

    budget_raw = (
        ctx["_raster_grid_memory_budget_bytes"]
        if ctx.get("_raster_grid_memory_budget_bytes") is not None
        else ctx.get("memory_budget_bytes")
    )
    try:
        budget_bytes = int(budget_raw or 0)
    except (TypeError, ValueError):
        budget_bytes = 0

    geometries: list = []
    records: list[dict] = []

    def _emit_gap_poly(poly) -> None:
        area_m2 = poly.area
        if area_m2 < min_gap_area_m2 or area_m2 > max_gap_area_m2:
            return
        if min_gap_width_m > 0:
            minx, miny, maxx, maxy = poly.bounds
            if min(maxx - minx, maxy - miny) < min_gap_width_m:
                return
        if simplify_tolerance > 0:
            poly = poly.simplify(simplify_tolerance, preserve_topology=True)
        if poly.is_valid and not poly.is_empty:
            records.append(
                {
                    "gap_id": len(records) + 1,
                    "area_m2": round(area_m2, 1),
                    "perimeter_m": round(poly.length, 1),
                    "compactness": round(
                        (4 * np.pi * area_m2) / (poly.length ** 2 + 1e-6), 3
                    ),
                }
            )
            geometries.append(poly)

    with rasterio.open(str(chm_path)) as src:
        transform = src.transform
        crs = src.crs
        nodata = src.nodata
        rows, cols = int(src.height), int(src.width)
        pixel_area_m2 = abs(float(transform.a * transform.e))
        copies = 24
        full_need = rows * cols * 4 * copies

        if budget_bytes <= 0 or full_need <= budget_bytes:
            chm = src.read(1).astype(np.float32)
            if smooth_chm:
                from lynceus.processing.raster import smooth_nodata

                chm = smooth_nodata(
                    chm, sigma=0.5, nodata=nodata if nodata is not None else -9999.0
                )
            valid = np.isfinite(chm)
            if nodata is not None:
                valid &= chm != nodata
            gap_mask = valid & (chm <= height_threshold)
            labeled, n_labels = label(gap_mask)
            if n_labels > 0:
                counts = np.bincount(labeled.ravel(), minlength=n_labels + 1)
                area_est = counts * pixel_area_m2
                keep_lut = (area_est >= min_gap_area_m2 * 0.999) & (
                    area_est <= max_gap_area_m2 * 1.001
                )
                keep_lut[0] = False
                keep_mask = keep_lut[labeled]
                if keep_mask.any():
                    for geom_dict, label_val in rio_shapes(
                        labeled.astype(np.uint32), mask=keep_mask, transform=transform
                    ):
                        if label_val == 0:
                            continue
                        _emit_gap_poly(shape(geom_dict))
        else:
            import math
            from rasterio.windows import Window
            from shapely.ops import unary_union

            side = max(
                512,
                min(
                    2048,
                    (int(math.isqrt(max(1, budget_bytes // (4 * copies)))) // 256)
                    * 256,
                ),
            )
            halo = 4 if smooth_chm else 0
            border_polys: list = []
            for r0 in range(0, rows, side):
                r1 = min(rows, r0 + side)
                pr0 = max(0, r0 - halo)
                pr1 = min(rows, r1 + halo)
                for c0 in range(0, cols, side):
                    c1 = min(cols, c0 + side)
                    pc0 = max(0, c0 - halo)
                    pc1 = min(cols, c1 + halo)
                    p_win = Window(pc0, pr0, pc1 - pc0, pr1 - pr0)
                    sub = src.read(1, window=p_win).astype(np.float32)
                    if smooth_chm:
                        from lynceus.processing.raster import smooth_nodata

                        sub = smooth_nodata(
                            sub,
                            sigma=0.5,
                            nodata=nodata if nodata is not None else -9999.0,
                        )
                    core = sub[r0 - pr0 : r1 - pr0, c0 - pc0 : c1 - pc0]
                    valid = np.isfinite(core)
                    if nodata is not None:
                        valid &= core != nodata
                    gap_mask = valid & (core <= height_threshold)
                    labeled, n_labels = label(gap_mask)
                    if n_labels <= 0:
                        continue

                    touch_lut = np.zeros(n_labels + 1, dtype=bool)
                    if r0 > 0:
                        touch_lut[labeled[0, :]] = True
                    if r1 < rows:
                        touch_lut[labeled[-1, :]] = True
                    if c0 > 0:
                        touch_lut[labeled[:, 0]] = True
                    if c1 < cols:
                        touch_lut[labeled[:, -1]] = True
                    touch_lut[0] = False

                    counts = np.bincount(labeled.ravel(), minlength=n_labels + 1)
                    area_est = counts * pixel_area_m2
                    interior_lut = (
                        (~touch_lut)
                        & (area_est >= min_gap_area_m2 * 0.999)
                        & (area_est <= max_gap_area_m2 * 1.001)
                    )
                    interior_lut[0] = False
                    keep_lut = interior_lut | touch_lut
                    keep_mask = keep_lut[labeled]
                    if not keep_mask.any():
                        continue
                    core_tf = src.window_transform(Window(c0, r0, c1 - c0, r1 - r0))
                    for geom_dict, label_val in rio_shapes(
                        labeled.astype(np.uint32), mask=keep_mask, transform=core_tf
                    ):
                        lv = int(label_val)
                        if lv <= 0:
                            continue
                        poly = shape(geom_dict)
                        if touch_lut[lv]:
                            border_polys.append(poly)
                        else:
                            _emit_gap_poly(poly)

            if border_polys:
                merged = unary_union(border_polys)
                geoms = (
                    list(merged.geoms)
                    if hasattr(merged, "geoms")
                    else [merged]
                )
                for poly in geoms:
                    _emit_gap_poly(poly)

    session.mkdir(parents=True, exist_ok=True)
    gpkg_path = session / "canopy_gaps.gpkg"
    if geometries:
        import geopandas as gpd

        gdf = gpd.GeoDataFrame(records, geometry=geometries, crs=crs)
        gdf.to_file(gpkg_path, driver="GPKG")
        provenance.embed_gpkg_metadata(gpkg_path, prov_doc)
    else:
        gpkg_path = None

    total_gaps = len(records)
    if total_gaps:
        areas = [r["area_m2"] for r in records]
        total_area = sum(areas)
        mean_area = total_area / total_gaps
        max_area = max(areas)
        scene_area = rows * cols * pixel_area_m2
        density_pct = (total_area / scene_area * 100.0) if scene_area > 0 else 0.0
    else:
        total_area = mean_area = max_area = density_pct = 0.0

    stats_path = session / "canopy_gaps_stats.csv"
    with open(stats_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["metric", "value"])
        writer.writerow(["total_gaps", total_gaps])
        writer.writerow(["total_area_m2", f"{total_area:.1f}"])
        writer.writerow(["mean_area_m2", f"{mean_area:.1f}"])
        writer.writerow(["max_area_m2", f"{max_area:.1f}"])
        writer.writerow(["gap_density_pct", f"{density_pct:.1f}"])
    provenance.write_sidecar(
        stats_path,
        provenance.build_provenance(ctx, "canopy_gaps_stats.csv"),
        {"node_id": NODE_ID},
    )

    payload = {
        "kind": "GAPS",
        "stats_csv": str(stats_path),
        "node": NODE_ID,
    }
    if gpkg_path is not None:
        payload["file"] = str(gpkg_path)
        meta_path = provenance.write_sidecar(
            gpkg_path,
            prov_doc,
            {
                "node_id": NODE_ID,
                "metrics_computed": ["area_m2"],
                "default_metric": "area_m2",
                "bookkeeping_cols": ["gap_id"],
            },
        )
        payload["meta_json"] = str(meta_path)
    return payload

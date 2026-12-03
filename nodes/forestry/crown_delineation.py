# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Taritolay, Nicolás Daniel <lynceusscan@gmail.com>
"""Node - tree crown delineation from CHM + treetops.

Barrier task: marker-controlled watershed (treetops as seeds) on the
smoothed CHM with Silva-style exclusion. Writes a GeoPackage of crown
polygons plus a summary CSV.
"""

from __future__ import annotations

from pathlib import Path

from lynceus.nodes.ports import PortDef, PortType

NODE_ID = "forestry.crown_delineation"
NODE_NAME = "Tree Crowns"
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
    "<b>Tree Crowns</b> -- Delineate Individual Tree Canopies<br><br>"
    "Traces one crown polygon around each detected treetop over the Canopy "
    "Height Model (CHM) and calculates crown area and tree height statistics.<br><br>"
    "<b>How it works:</b> Connects your <i>Treetops</i> points as starting seeds "
    "and grows regions downward across the smoothed CHM until neighboring crowns "
    "meet, trimming low edge pixels according to the edge cutoff fraction.<br><br>"
    "<b>Tips:</b> Always wire the same CHM and use the same <b>Smoothing radius</b> "
    "as in <i>Treetops</i>. Raise <b>Crown edge cutoff</b> to keep compact upper "
    "crowns, or lower it to include outer branches."
)

INPUTS = (PortDef(PortType.RASTER, "CHM"), PortType.VECTOR)
OUTPUTS = (PortType.VECTOR, PortType.TABLE)

PROCESSING_SPECS = {
    "barrier_task": "barrier_crown_delineation",
    "input_ports": ("raster", "vector"),
    "output_ports": ("vector", "table"),
    "output_files": {
        "vector": "tree_crowns.gpkg",
        "table": "tree_crowns_stats.csv",
    },
    "output_globs": ("tree_crowns.gpkg", "tree_crowns_stats.csv"),
    "memory_factor": 32,
    "qml": {
        "tree_crowns.gpkg": {
            "field": "height_m",
            "name": "Tree Height",
            "classes": [
                (0.0, 5.0, "#ffffb2", "0 \u2013 5 m"),
                (5.0, 10.0, "#fecc5c", "5 \u2013 10 m"),
                (10.0, 20.0, "#fd8d3c", "10 \u2013 20 m"),
                (20.0, 35.0, "#f03b20", "20 \u2013 35 m"),
                (35.0, 999.0, "#bd0026", "35+ m"),
            ],
        },
    },
    "config_schema": {
        "min_height_m": {
            "type": "float",
            "default": 2.0,
            "minimum": 0.0,
            "maximum": 30.0,
            "label": "Minimum tree height (m)",
            "description": "Minimum CHM height in meters considered part of a tree crown.",
            "impact": "Raise to exclude low shrubs and undergrowth from crown polygons.",
            "group": "Detection",
        },
        "smooth_sigma": {
            "type": "float",
            "default": 1.0,
            "minimum": 0.0,
            "maximum": 3.0,
            "label": "CHM smoothing radius (pixels)",
            "description": "Gentle Gaussian blur radius in pixels applied before growing crowns (0 = no smoothing).",
            "impact": "Smooths canopy pits that fracture crowns; match the smoothing used in your Treetops node.",
            "group": "Preprocessing",
        },
        "exclusion": {
            "type": "float",
            "default": 0.3,
            "minimum": 0.0,
            "maximum": 0.9,
            "label": "Crown edge cutoff fraction (0-0.9)",
            "description": "Drops crown edge pixels shorter than this fraction of the tree's peak height (Silva method).",
            "impact": "Higher values tighten crowns around tree peaks; 0 keeps all canopy down to Minimum tree height.",
            "group": "Filtering",
        },
        "simplify_tolerance": {
            "type": "float",
            "default": 0.5,
            "minimum": 0.0,
            "maximum": 10.0,
            "label": "Polygon smoothing tolerance (m)",
            "description": "Smooths jagged pixel corners along crown boundaries up to this tolerance in meters (0 = pixel-exact).",
            "impact": "Makes vector crown layers cleaner and faster to render in QGIS.",
            "group": "Output",
            "advanced": True,
        },
    },
}


def get_config_defaults() -> dict:
    return {
        k: v["default"] for k, v in PROCESSING_SPECS["config_schema"].items()
    }


def barrier_crown_delineation(ctx: dict) -> dict:
    """Delineate one crown polygon per treetop (marker watershed)."""
    import csv

    import numpy as np
    import rasterio
    from rasterio.features import shapes as rio_shapes
    from scipy.ndimage import watershed_ift
    from shapely.geometry import shape

    from lynceus.processing import provenance

    prov_doc = provenance.build_provenance(ctx, "tree_crowns.gpkg")
    session = Path(ctx["session_dir"])
    chm_path = Path(
        ctx.get("chm_mosaic_path")
        or ctx.get("in0_path")
        or ctx.get("raster_path")
        or str(session / "chm_mosaic.tif")
    )
    # NOTE: Path("") normalizes to Path(".") which exists: test the raw
    # string first, and require a file (a directory is not a vector).
    tops_raw = ctx.get("vector_path", ctx.get("in1_path", "")) or ""
    tops_path = Path(tops_raw)
    if not chm_path.exists():
        raise RuntimeError("Tree Crowns requires a CHM mosaic upstream")
    if not tops_raw or not tops_path.is_file():
        raise RuntimeError(
            "Tree Crowns requires a wired Treetops vector for the seeds"
        )

    min_height = float(ctx.get("min_height_m", 2.0))
    smooth_sigma = float(ctx.get("smooth_sigma", 1.0))
    exclusion = float(ctx.get("exclusion", 0.3))
    simplify_tolerance = float(ctx.get("simplify_tolerance", 0.5))

    budget_raw = (
        ctx["_raster_grid_memory_budget_bytes"]
        if ctx.get("_raster_grid_memory_budget_bytes") is not None
        else ctx.get("memory_budget_bytes")
    )
    try:
        budget_bytes = int(budget_raw or 0)
    except (TypeError, ValueError):
        budget_bytes = 0

    import geopandas as gpd

    tops = gpd.read_file(str(tops_path))
    if "height_m" not in tops.columns:
        raise RuntimeError(
            "Tree Crowns needs a treetops vector with a height_m column"
        )

    def _delineate_window(
        chm_arr: np.ndarray,
        win_transform,
        nodata_val: float,
        seed_pts: list[tuple[int, int, float, bool]],
    ) -> list[tuple[float, object]]:
        w_valid = np.isfinite(chm_arr) & (chm_arr != nodata_val)
        if not w_valid.any():
            return []
        if smooth_sigma > 0:
            from lynceus.processing.raster import smooth_nodata

            w_work = smooth_nodata(
                np.where(w_valid, chm_arr, np.float32(nodata_val)),
                sigma=smooth_sigma,
                nodata=nodata_val,
            )
            w_work = np.where(w_valid, w_work, np.float32(0.0)).astype(
                np.float32, copy=False
            )
        else:
            w_work = np.where(w_valid, chm_arr, np.float32(0.0)).astype(
                np.float32, copy=False
            )

        markers = np.zeros(chm_arr.shape, dtype=np.int32)
        seed_heights: dict[int, float] = {}
        core_labels: set[int] = set()
        for pos, (r, c, h, in_core) in enumerate(seed_pts, start=1):
            if 0 <= r < chm_arr.shape[0] and 0 <= c < chm_arr.shape[1]:
                if markers[r, c] == 0:
                    markers[r, c] = pos
                    seed_heights[pos] = h
                    if in_core:
                        core_labels.add(pos)

        crown_mask = w_valid & (w_work >= min_height)
        if not crown_mask.any() or not core_labels:
            return []

        top = float(w_work[crown_mask].max())
        surface_u16 = np.full(chm_arr.shape, 65535, dtype=np.uint16)
        surface_u16[crown_mask] = np.clip(
            np.round((top - w_work[crown_mask]) * 100.0), 0, 65534
        ).astype(np.uint16)
        flooded = watershed_ift(surface_u16, markers)
        keep_mask = crown_mask & (flooded > 0)
        if exclusion > 0 and seed_heights:
            max_lbl = max(seed_heights)
            thresh_lut = np.zeros(max_lbl + 1, dtype=np.float64)
            for label_val, height in seed_heights.items():
                thresh_lut[label_val] = exclusion * height
            in_lut = keep_mask & (flooded <= max_lbl)
            keep_mask[in_lut] &= w_work[in_lut] >= thresh_lut[flooded[in_lut]]

        labels_i32 = flooded.astype(np.int32, copy=False)
        labels_i32[~keep_mask] = 0
        out: list[tuple[float, object]] = []
        for geom_dict, label_val in rio_shapes(
            labels_i32, mask=keep_mask, transform=win_transform
        ):
            lv = int(label_val)
            if lv not in core_labels:
                continue
            poly = shape(geom_dict)
            tree_h = seed_heights[lv]
            area_m2 = poly.area
            if simplify_tolerance > 0:
                poly = poly.simplify(simplify_tolerance, preserve_topology=True)
            if poly.is_valid and not poly.is_empty and area_m2 > 0:
                out.append((tree_h, poly))
        return out

    geometries: list = []
    records: list[dict] = []
    with rasterio.open(str(chm_path)) as src:
        transform = src.transform
        crs = src.crs
        nodata = src.nodata if src.nodata is not None else -9999.0
        rows, cols = int(src.height), int(src.width)
        if crs is not None and tops.crs is not None and tops.crs != crs:
            tops = tops.to_crs(crs)
        inv = ~transform
        all_pts: list[tuple[int, int, float]] = []
        for point in tops.itertuples():
            col_f, row_f = inv * (point.geometry.x, point.geometry.y)
            col, row = int(round(col_f)), int(round(row_f))
            if 0 <= row < rows and 0 <= col < cols:
                all_pts.append((row, col, float(point.height_m)))

        if not all_pts:
            raise RuntimeError("Tree Crowns found no workable crowns")

        copies = 32
        full_need = rows * cols * 4 * copies
        if budget_bytes <= 0 or full_need <= budget_bytes:
            chm = src.read(1).astype(np.float32)
            seed_pts = [(r, c, h, True) for r, c, h in all_pts]
            crowns = _delineate_window(chm, transform, nodata, seed_pts)
            if not crowns:
                raise RuntimeError("Tree Crowns found no workable crowns")
        else:
            import math
            from rasterio.windows import Window

            side = max(
                512,
                min(
                    2048,
                    (int(math.isqrt(max(1, budget_bytes // (4 * copies)))) // 256)
                    * 256,
                ),
            )
            halo = min(256, max(64, int(math.ceil(4.0 * smooth_sigma)) + 64))
            crowns = []
            for r0 in range(0, rows, side):
                r1 = min(rows, r0 + side)
                pr0 = max(0, r0 - halo)
                pr1 = min(rows, r1 + halo)
                for c0 in range(0, cols, side):
                    c1 = min(cols, c0 + side)
                    pc0 = max(0, c0 - halo)
                    pc1 = min(cols, c1 + halo)
                    win_seeds = [
                        (r - pr0, c - pc0, h, (r0 <= r < r1 and c0 <= c < c1))
                        for r, c, h in all_pts
                        if pr0 <= r < pr1 and pc0 <= c < pc1
                    ]
                    if not any(in_core for _, _, _, in_core in win_seeds):
                        continue
                    win = Window(pc0, pr0, pc1 - pc0, pr1 - pr0)
                    sub_chm = src.read(1, window=win).astype(np.float32)
                    sub_tf = src.window_transform(win)
                    crowns.extend(_delineate_window(sub_chm, sub_tf, nodata, win_seeds))

    for tree_h, poly in crowns:
        records.append(
            {
                "tree_id": len(records) + 1,
                "height_m": round(tree_h, 2),
                "crown_area_m2": round(poly.area, 1),
            }
        )
        geometries.append(poly)

    session.mkdir(parents=True, exist_ok=True)
    gpkg_path = session / "tree_crowns.gpkg"
    if geometries:
        gdf = gpd.GeoDataFrame(records, geometry=geometries, crs=crs)
        gdf.to_file(gpkg_path, driver="GPKG")
        provenance.embed_gpkg_metadata(gpkg_path, prov_doc)
    else:
        gpkg_path = None

    stats_path = session / "tree_crowns_stats.csv"
    areas = [r["crown_area_m2"] for r in records]
    heights = [r["height_m"] for r in records]
    with open(stats_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["metric", "value"])
        writer.writerow(["total_crowns", len(records)])
        writer.writerow(["mean_crown_area_m2",
                         f"{(sum(areas) / len(areas)):.1f}" if areas else "0.0"])
        writer.writerow(["mean_height_m",
                         f"{(sum(heights) / len(heights)):.2f}" if heights else "0.0"])
    provenance.write_sidecar(
        stats_path,
        provenance.build_provenance(ctx, "tree_crowns_stats.csv"),
        {"node_id": NODE_ID},
    )

    payload = {
        "kind": "CROWNS",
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
                "metrics_computed": ["height_m", "crown_area_m2"],
                "default_metric": "height_m",
                "bookkeeping_cols": ["tree_id"],
            },
        )
        payload["meta_json"] = str(meta_path)
    return payload

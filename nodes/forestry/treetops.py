# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Taritolay, Nicolás Daniel <lynceusscan@gmail.com>
"""Node - treetop detection from the CHM mosaic.

Barrier task: variable-window local maxima (Popescu & Wynne style) on a
smoothed CHM. Writes a GeoPackage of treetop points plus a summary CSV.
"""

from __future__ import annotations

from pathlib import Path

from lynceus.nodes.ports import PortDef, PortType

NODE_ID = "forestry.treetops"
NODE_NAME = "Treetops"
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
    "<b>Treetops</b> -- Detect Individual Trees from CHM<br><br>"
    "Finds individual treetops as local height peaks across the Canopy Height "
    "Model (CHM), automatically using wider search windows for taller trees "
    "and exporting point features plus a height summary table.<br><br>"
    "<b>How it works:</b> Gently smooths the CHM to suppress canopy pits, scans "
    "for highest peaks within a tree-height-scaled crown neighborhood, and "
    "ignores vegetation below <b>Minimum tree height</b>.<br><br>"
    "<b>Tips:</b> Feed it a pit-free CHM for cleaner counts without double "
    "detections. Raise <b>Crown width-to-height ratio</b> to merge split tops "
    "on wide broadleaves, or lower it for tightly packed plantations."
)

INPUTS = (PortDef(PortType.RASTER, "CHM"),)
OUTPUTS = (PortType.VECTOR, PortType.TABLE)

PROCESSING_SPECS = {
    "barrier_task": "barrier_treetops",
    "input_ports": ("raster",),
    "output_ports": ("vector", "table"),
    "output_files": {
        "vector": "treetops.gpkg",
        "table": "treetops_stats.csv",
    },
    "output_globs": ("treetops.gpkg", "treetops_stats.csv"),
    "memory_factor": 28,
    "qml": {
        "treetops.gpkg": {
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
            "description": "Minimum CHM height in meters required to count a peak as a tree.",
            "impact": "Raise to skip shrubs, stumps, and low understory regeneration.",
            "group": "Detection",
        },
        "crown_factor": {
            "type": "float",
            "default": 0.6,
            "minimum": 0.2,
            "maximum": 1.5,
            "label": "Crown width-to-height ratio",
            "description": "Expected crown width as a fraction of tree height used to size the peak search window.",
            "impact": "Larger values merge nearby peaks into fewer wide crowns; smaller values detect more closely spaced trees (0.6 suits typical stands).",
            "group": "Detection",
        },
        "smooth_sigma": {
            "type": "float",
            "default": 1.0,
            "minimum": 0.0,
            "maximum": 3.0,
            "label": "CHM smoothing radius (pixels)",
            "description": "Gentle Gaussian blur radius in pixels applied before searching for treetop peaks (0 = no smoothing).",
            "impact": "Prevents noisy foliage bumps from splitting one tree crown into multiple false tops; match this value in Tree Crowns.",
            "group": "Preprocessing",
        },
    },
}


def get_config_defaults() -> dict:
    return {
        k: v["default"] for k, v in PROCESSING_SPECS["config_schema"].items()
    }


def barrier_treetops(ctx: dict) -> dict:
    """Detect treetops as banded variable-window maxima of the CHM."""
    import csv

    import numpy as np
    import rasterio
    from scipy.ndimage import label, maximum_filter

    from lynceus.processing import provenance

    prov_doc = provenance.build_provenance(ctx, "treetops.gpkg")
    session = Path(ctx["session_dir"])
    # NOTE: Path("") normalizes to Path(".") which exists: test the raw
    # string first, and require a file.
    chm_raw = (
        ctx.get("chm_mosaic_path")
        or ctx.get("in0_path")
        or ctx.get("raster_path")
        or str(session / "chm_mosaic.tif")
    ) or ""
    chm_path = Path(chm_raw)
    if not chm_raw or not chm_path.is_file():
        raise RuntimeError("Treetops requires a CHM mosaic upstream")

    min_height = float(ctx.get("min_height_m", 2.0))
    crown_factor = float(ctx.get("crown_factor", 0.6))
    smooth_sigma = float(ctx.get("smooth_sigma", 1.0))

    budget_raw = (
        ctx["_raster_grid_memory_budget_bytes"]
        if ctx.get("_raster_grid_memory_budget_bytes") is not None
        else ctx.get("memory_budget_bytes")
    )
    try:
        budget_bytes = int(budget_raw or 0)
    except (TypeError, ValueError):
        budget_bytes = 0

    def _detect_window_treetops(
        chm_arr: np.ndarray,
        win_transform,
        nodata_val: float,
        res_m: float,
        row_offset: int = 0,
        col_offset: int = 0,
        core_bounds: tuple[int, int, int, int] | None = None,
    ) -> list[tuple[dict, object]]:
        win_valid = np.isfinite(chm_arr) & (chm_arr != nodata_val)
        if not win_valid.any():
            return []
        if smooth_sigma > 0:
            from lynceus.processing.raster import smooth_nodata

            win_work = smooth_nodata(
                np.where(win_valid, chm_arr, np.float32(nodata_val)),
                sigma=smooth_sigma,
                nodata=nodata_val,
            )
            win_work = np.where(win_valid, win_work, np.float32(0.0)).astype(
                np.float32, copy=False
            )
        else:
            win_work = np.where(win_valid, chm_arr, np.float32(0.0)).astype(
                np.float32, copy=False
            )

        w_rows, w_cols = chm_arr.shape
        maxima = np.zeros_like(win_valid, dtype=bool)
        top = float(win_work[win_valid].max(initial=0.0))
        band = 2.0
        pending_win: int | None = None
        pending_mask: np.ndarray | None = None

        def _flush_band(win_sz: int, band_mask: np.ndarray) -> None:
            pad = win_sz // 2
            r_idx, c_idx = np.nonzero(band_mask)
            r0 = max(0, int(r_idx.min()) - pad)
            r1 = min(w_rows, int(r_idx.max()) + 1 + pad)
            c0 = max(0, int(c_idx.min()) - pad)
            c1 = min(w_cols, int(c_idx.max()) + 1 + pad)
            sub_work = win_work[r0:r1, c0:c1]
            sub_local = maximum_filter(sub_work, size=win_sz) <= sub_work + 1e-6
            maxima[r0:r1, c0:c1] |= band_mask[r0:r1, c0:c1] & sub_local

        lo = min_height
        while lo <= top:
            hi = lo + band
            in_band = win_valid & (win_work >= lo) & (win_work < hi)
            if in_band.any():
                win = max(3, int(round(crown_factor * hi / res_m)) | 1)
                if win == pending_win and pending_mask is not None:
                    pending_mask |= in_band
                else:
                    if pending_mask is not None and pending_win is not None:
                        _flush_band(pending_win, pending_mask)
                    pending_win = win
                    pending_mask = in_band
            lo = hi
        if pending_mask is not None and pending_win is not None:
            _flush_band(pending_win, pending_mask)

        labeled, n_labels = label(maxima)
        if n_labels <= 0:
            return []
        from shapely.geometry import Point

        nz_r, nz_c = np.nonzero(labeled)
        lbls = labeled[nz_r, nz_c]
        counts = np.bincount(lbls, minlength=n_labels + 1)
        sum_r = np.bincount(lbls, weights=nz_r, minlength=n_labels + 1)
        sum_c = np.bincount(lbls, weights=nz_c, minlength=n_labels + 1)
        max_row = w_rows - 1
        max_col = w_cols - 1
        found: list[tuple[dict, object]] = []
        for label_val in range(1, n_labels + 1):
            cnt = int(counts[label_val])
            if cnt <= 0:
                continue
            cy = float(sum_r[label_val]) / cnt
            cx = float(sum_c[label_val]) / cnt
            row = min(max(int(round(cy)), 0), max_row)
            col = min(max(int(round(cx)), 0), max_col)
            g_row = row_offset + row
            g_col = col_offset + col
            if core_bounds is not None:
                cr0, cr1, cc0, cc1 = core_bounds
                if not (cr0 <= g_row < cr1 and cc0 <= g_col < cc1):
                    continue
            height = (
                float(chm_arr[row, col])
                if win_valid[row, col]
                else float(win_work[row, col])
            )
            east = float(win_transform.c + (col + 0.5) * win_transform.a)
            north = float(win_transform.f + (row + 0.5) * win_transform.e)
            rec = {
                "height_m": round(height, 2),
                "win_m": round(
                    max(3 * res_m, crown_factor * max(height, min_height)), 2
                ),
            }
            found.append((rec, Point(east, north)))
        return found

    points: list = []
    records: list[dict] = []
    with rasterio.open(str(chm_path)) as src:
        transform = src.transform
        crs = src.crs
        nodata = src.nodata if src.nodata is not None else -9999.0
        rows, cols = int(src.height), int(src.width)
        res = abs(float(transform.a))
        if res <= 0:
            raise RuntimeError("Treetops needs a CHM with positive resolution")

        copies = 28
        full_need = rows * cols * 4 * copies
        if budget_bytes <= 0 or full_need <= budget_bytes:
            chm = src.read(1).astype(np.float32)
            detected = _detect_window_treetops(chm, transform, nodata, res)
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
            halo = min(
                256,
                max(64, int(math.ceil(4.0 * smooth_sigma)) + 64),
            )
            detected = []
            for r0 in range(0, rows, side):
                r1 = min(rows, r0 + side)
                pr0 = max(0, r0 - halo)
                pr1 = min(rows, r1 + halo)
                for c0 in range(0, cols, side):
                    c1 = min(cols, c0 + side)
                    pc0 = max(0, c0 - halo)
                    pc1 = min(cols, c1 + halo)
                    win = Window(pc0, pr0, pc1 - pc0, pr1 - pr0)
                    sub_chm = src.read(1, window=win).astype(np.float32)
                    sub_tf = src.window_transform(win)
                    detected.extend(
                        _detect_window_treetops(
                            sub_chm,
                            sub_tf,
                            nodata,
                            res,
                            row_offset=pr0,
                            col_offset=pc0,
                            core_bounds=(r0, r1, c0, c1),
                        )
                    )

    for rec, pt in detected:
        records.append({"tree_id": len(records) + 1, **rec})
        points.append(pt)

    session.mkdir(parents=True, exist_ok=True)
    gpkg_path = session / "treetops.gpkg"
    if points:
        import geopandas as gpd

        gdf = gpd.GeoDataFrame(records, geometry=points, crs=crs)
        gdf.to_file(gpkg_path, driver="GPKG")
        provenance.embed_gpkg_metadata(gpkg_path, prov_doc)
    else:
        gpkg_path = None

    stats_path = session / "treetops_stats.csv"
    heights = [r["height_m"] for r in records]
    with open(stats_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["metric", "value"])
        writer.writerow(["total_trees", len(records)])
        writer.writerow(["mean_height_m",
                         f"{(sum(heights) / len(heights)):.2f}" if heights else "0.0"])
        writer.writerow(["max_height_m",
                         f"{max(heights):.2f}" if heights else "0.0"])
    provenance.write_sidecar(
        stats_path,
        provenance.build_provenance(ctx, "treetops_stats.csv"),
        {"node_id": NODE_ID},
    )

    payload = {
        "kind": "TREETOPS",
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
                "metrics_computed": ["height_m"],
                "default_metric": "height_m",
                "bookkeeping_cols": ["tree_id"],
            },
        )
        payload["meta_json"] = str(meta_path)
    return payload

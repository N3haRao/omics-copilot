"""Data behind the interactive plots: the same numbers the code bank's PNG figures are drawn from, sent to the browser
as columns (one list per field), so the page can draw them with hover, zoom and gene labels.

Nothing here computes a result: it reads the code bank's own output tables.
"""
from __future__ import annotations

import csv
import gzip
import math
import random
import re
from functools import lru_cache
from pathlib import Path

from . import results, singlecell

MAX_CELLS = 100_000  # more cells than this are subsampled (evenly, fixed seed) for the browser


def cutoffs(rule: str | None) -> dict:
    """padj and |log2FC| cutoffs from a significance rule such as 'padj < 0.05 and |shrunken log2FC| > 1'."""
    rule = rule or ""
    p = re.search(r"padj\s*<\s*([0-9.eE-]+)", rule)
    l = re.search(r"log2\s*FC\|?\s*>\s*([0-9.eE-]+)", rule, re.I)
    return {"padj_cutoff": float(p.group(1)) if p else 0.05, "log2fc_cutoff": float(l.group(1)) if l else 0.0}


def _num(v) -> float | None:
    if v in (None, "", "NA", "NaN"):
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def _sig(x: float | None, d: int = 4) -> float | None:
    return None if x is None else float(f"{x:.{d}g}")


def _columns(rows: list[dict], label_key: str, name_key: str | None = None) -> dict:
    out: dict[str, list] = {"gene_id": [], "label": [], "name": [], "log2fc": [], "padj": [], "pvalue": [],
                            "base_mean": [], "direction": []}
    for r in rows:
        lfc = _num(r.get("log2FoldChange"))
        if lfc is None:
            continue  # not tested (e.g. all counts zero): nothing to place
        out["gene_id"].append(r.get("gene_id") or r.get(label_key) or "")
        out["label"].append(r.get(label_key) or r.get("gene_id") or "")
        out["name"].append((r.get(name_key) or "") if name_key else "")
        out["log2fc"].append(_sig(lfc))
        out["padj"].append(_sig(_num(r.get("padj")), 3))
        out["pvalue"].append(_sig(_num(r.get("pvalue")), 3))
        out["base_mean"].append(_sig(_num(r.get("baseMean"))))
        d = r.get("direction")
        out["direction"].append(d if d in ("up", "down") else "")
    out["n"] = len(out["label"])
    return out


# ---- Bulk RNA-seq --------------------------------------------------------------------------------------------
def bulk_de(run_dir: Path) -> dict:
    p = run_dir / "04_differential_expression" / "de_results_all.csv"
    if not p.exists():
        raise KeyError("de_results_all.csv")
    _, rows = results._de_table(str(p), p.stat().st_mtime)
    rows = [{**r, "label": r.get("gene_symbol") or r.get("gene_id")} for r in rows]
    out = _columns(rows, "label", "gene_name")
    summ = results._json(run_dir, "04_differential_expression/de_summary.json") or {}
    out.update(cutoffs(summ.get("significance_rule")))
    for k in ("padj_cutoff", "log2fc_cutoff"):
        if isinstance(summ.get(k), (int, float)):
            out[k] = float(summ[k])
    return out


def bulk_pca(run_dir: Path) -> dict:
    p = run_dir / "03_exploratory" / "pca_coordinates.csv"
    if not p.exists():
        raise KeyError("pca_coordinates.csv")
    with open(p, newline="") as f:
        rows = list(csv.DictReader(f))
    cols = list(rows[0].keys()) if rows else []
    pcs = [c for c in cols if re.fullmatch(r"PC\d+", c)]
    meta = [c for c in cols if c not in pcs]
    var = {}
    vp = run_dir / "03_exploratory" / "pca_variance.csv"
    if vp.exists():
        with open(vp, newline="") as f:
            var = {r["PC"]: _num(r.get("percent_variance")) for r in csv.DictReader(f)}
    return {"samples": [r.get("sample_id", "") for r in rows],
            "pcs": {pc: [_sig(_num(r[pc]), 5) for r in rows] for pc in pcs},
            "metadata": {m: [r.get(m, "") for r in rows] for m in meta if m != "sample_id"},
            "percent_variance": {pc: var.get(pc) for pc in pcs}}


# ---- Single-cell ---------------------------------------------------------------------------------------------
def _sc_run(job_id: str) -> Path:
    rd = singlecell.run_dir(singlecell._job_dir(job_id))
    if rd is None:
        raise KeyError("no results")
    return rd


def _open(p: Path):
    return gzip.open(p, "rt", newline="") if p.suffix == ".gz" else open(p, newline="")


def _codes(values: list[str], order: list[str] | None = None) -> tuple[list[str], list[int]]:
    levels = list(order or [])
    for v in values:
        if v not in levels:
            levels.append(v)
    index = {v: i for i, v in enumerate(levels)}
    return levels, [index[v] for v in values]


@lru_cache(maxsize=4)
def _cells(path: str, mtime: float) -> tuple[list[dict], int]:
    """The UMAP's cells (subsampled above MAX_CELLS, fixed seed) and how many there are in all."""
    with _open(Path(path)) as f:
        cells = list(csv.DictReader(f))
    n_total = len(cells)
    if n_total > MAX_CELLS:
        cells = random.Random(1).sample(cells, MAX_CELLS)
    return cells, n_total


@lru_cache(maxsize=4)
def _umap(path: str, mtime: float, types_path: str, types_mtime: float) -> dict:
    cells, n_total = _cells(path, mtime)
    cluster_type = {}
    if types_path:
        with open(types_path, newline="") as f:
            cluster_type = {r["cluster"]: r["cell_type"] for r in csv.DictReader(f)}
    clusters = sorted({c["cluster"] for c in cells}, key=lambda s: (len(s), s))
    by_size: dict[str, int] = {}
    for c in cells:
        t = cluster_type.get(c["cluster"], "")
        by_size[t] = by_size.get(t, 0) + 1
    out = {"n_cells": len(cells), "n_total": n_total,
           "x": [_num(c["UMAP_1"]) for c in cells], "y": [_num(c["UMAP_2"]) for c in cells], "colour_by": {}}
    for key, vals, order in (
        ("cell_type", [cluster_type.get(c["cluster"], "") for c in cells], sorted(by_size, key=lambda k: -by_size[k])),
        ("cluster", [c["cluster"] for c in cells], clusters),
        ("group", [c["group"] for c in cells], None),
        ("sample", [c["sample"] for c in cells], None),
    ):
        if key == "cell_type" and not cluster_type:
            continue
        levels, codes = _codes(vals, order)
        out["colour_by"][key] = {"levels": levels, "codes": codes}
    return out


def sc_umap(job_id: str) -> dict:
    rd = _sc_run(job_id)
    p = rd / "SC05_clusters" / "cells.csv.gz"
    if not p.exists():
        raise KeyError("cells.csv.gz")
    t = rd / "SC07_cell_types" / "cell_types_per_cluster.csv"
    return _umap(str(p), p.stat().st_mtime, str(t) if t.exists() else "", t.stat().st_mtime if t.exists() else 0.0)


@lru_cache(maxsize=4)
def _sc_de_rows(path: str, mtime: float) -> dict[str, list[dict]]:
    by: dict[str, list[dict]] = {}
    with open(path, newline="") as f:
        for r in csv.DictReader(f):
            by.setdefault(r.get("cell_type", ""), []).append(r)
    return by


def sc_de(job_id: str, cell_type: str) -> dict:
    rd = _sc_run(job_id)
    p = rd / "SC09_pseudobulk_de" / "pseudobulk_de_all.csv"
    if not p.exists():
        raise KeyError("pseudobulk_de_all.csv")
    rows = _sc_de_rows(str(p), p.stat().st_mtime).get(cell_type)
    if rows is None:
        raise KeyError(cell_type)
    out = _columns(rows, "gene")
    summ = singlecell._json(rd / "SC09_pseudobulk_de" / "pseudobulk_summary.json") or {}
    out.update(cutoffs(summ.get("significance_rule")), cell_type=cell_type)
    return out


# ---- Single-cell expression (code bank v0.9.0: SC06_markers/expression/) ------------------------------------------
class Expression:
    """Every gene's normalised expression in every cell, read one gene at a time from the code bank's binary files."""

    def __init__(self, folder: Path) -> None:
        import numpy as np
        self.genes = (folder / "genes.txt").read_text().splitlines()
        self.cells = (folder / "cells.txt").read_text().splitlines()
        self.index = {g: i for i, g in enumerate(self.genes)}
        self.lower = {g.lower(): g for g in self.genes}
        self.indptr = np.fromfile(folder / "indptr.bin", dtype="<i4")
        self.indices = np.memmap(folder / "indices.bin", dtype="<i4", mode="r")
        self.data = np.memmap(folder / "data.bin", dtype="<f4", mode="r")
        self.cell_index = {c: i for i, c in enumerate(self.cells)}
        if len(self.indptr) != len(self.genes) + 1:
            raise ValueError("expression files do not match")

    def find(self, gene: str) -> str | None:
        return gene if gene in self.index else self.lower.get(gene.strip().lower())

    def values(self, gene: str):
        """Dense vector over self.cells (zeros where not expressed)."""
        import numpy as np
        g = self.index[gene]
        a, b = int(self.indptr[g]), int(self.indptr[g + 1])
        v = np.zeros(len(self.cells), dtype="float32")
        v[np.asarray(self.indices[a:b])] = np.asarray(self.data[a:b])
        return v


@lru_cache(maxsize=2)
def _expression(folder: str, mtime: float) -> Expression:
    return Expression(Path(folder))


def expression(rd: Path) -> Expression | None:
    f = rd / "SC06_markers" / "expression"
    if not (f / "indptr.bin").exists():
        return None
    return _expression(str(f), (f / "indptr.bin").stat().st_mtime)

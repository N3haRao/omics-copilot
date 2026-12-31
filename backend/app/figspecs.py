"""Interactive versions of the code bank's figures.

For each PNG the code bank draws, a builder here reads the table the figure was drawn from and returns a small chart
description (bar, heatmap, box, line, dot, scatter, or panels of these) that the page draws with hover, zoom, labels
and legends. Nothing is re-analysed: the numbers are the code bank's own. The few figures that need R objects (the
DESeq2 dispersion fit, the single-cell marker dot plot and per-cell QC plots) have no builder and stay as images.

Builders take the folder the figure's path is relative to (a run, a module run, a single-cell run or a comparison)
and the path itself, and return None when the data is not there.
"""
from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Callable

import numpy as np
import pandas as pd
import yaml

UP, DOWN, GREY = "#d55e00", "#0072b2", "#9aa5b4"
PALETTE = ["#0072b2", "#d55e00", "#009e73", "#cc79a7", "#e69f00", "#56b4e9", "#8c564b", "#7f7f7f",
           "#b8a000", "#17becf", "#9467bd", "#2ca02c"]  # the same as the page's (Scatter.tsx)


def colour(i: int) -> str:
    return PALETTE[i % len(PALETTE)]
MAX_POINTS = 60_000


# ---- helpers -------------------------------------------------------------------------------------------------
def clean(x):
    """JSON-safe: NaN/inf -> None, numpy -> Python."""
    if isinstance(x, dict):
        return {k: clean(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [clean(v) for v in x]
    if isinstance(x, (np.floating, float)):
        v = float(x)
        return v if math.isfinite(v) else None
    if isinstance(x, np.integer):
        return int(x)
    if isinstance(x, np.bool_):
        return bool(x)
    return x


def _r(v, d=4):
    """Round to d significant digits (smaller payload); None for missing."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return float(f"{f:.{d}g}") if math.isfinite(f) else None


def _csv(p: Path, **kw) -> pd.DataFrame | None:
    if not p.exists():
        return None
    try:
        return pd.read_csv(p, low_memory=False, **kw)
    except (ValueError, pd.errors.ParserError, UnicodeDecodeError):
        return None


def _json(p: Path) -> dict:
    try:
        return json.loads(p.read_text()) if p.exists() else {}
    except ValueError:
        return {}


def _yaml(p: Path) -> dict:
    try:
        return yaml.safe_load(p.read_text()) or {} if p.exists() else {}
    except yaml.YAMLError:
        return {}


def _mparams(run: Path) -> dict:
    """A module run's parameters: params.yaml, then the values its first step resolved (group names, samples)."""
    p = dict(_yaml(run / "params.yaml"))
    for f in sorted(run.glob("*01_*/resolved_params.yaml")):
        p.update({k: v for k, v in _yaml(f).items() if v not in (None, "", [])})
    return p


def _params(run: Path) -> dict:
    """The run's resolved parameters (bulk) or params.yaml (modules)."""
    return _yaml(run / "01_validate_inputs" / "resolved_params.yaml") or _yaml(run / "params.yaml")


def _num(s: pd.Series) -> pd.Series:
    return pd.to_numeric(s, errors="coerce")


def _truthy(s: pd.Series) -> pd.Series:
    return s.astype(str).str.upper().isin(["TRUE", "T", "1", "YES"])


def _first(df: pd.DataFrame, *names: str) -> str | None:
    return next((n for n in names if n in df.columns), None)


def _neglog10(p: pd.Series, floor: float | None = None) -> pd.Series:
    p = _num(p)
    pos = p[p > 0]
    f = floor if floor is not None else (float(pos.min()) / 2 if len(pos) else 1e-300)
    return -np.log10(p.clip(lower=f))


def _names(df: pd.DataFrame) -> pd.Series:
    sym = _first(df, "gene_symbol", "gene_name", "gene", "label")
    gid = _first(df, "gene_id", "transcript_id")
    a = df[sym].astype(str).where(df[sym].notna() & (df[sym].astype(str) != ""), None) if sym else None
    b = df[gid].astype(str) if gid else pd.Series([""] * len(df), index=df.index)
    return a.fillna(b) if a is not None else b


def _cap(df: pd.DataFrame, keep: pd.Series | None = None) -> pd.DataFrame:
    """At most MAX_POINTS rows: keep all highlighted rows, sample the rest (fixed seed)."""
    if len(df) <= MAX_POINTS:
        return df
    k = df[keep] if keep is not None else df.iloc[:0]
    rest = df.drop(k.index)
    return pd.concat([k, rest.sample(max(0, MAX_POINTS - len(k)), random_state=1)])


def scatter(df: pd.DataFrame, x: str, y: str, groups: list[tuple[str, str, str]], group_col: str, *,
            label: pd.Series | None = None, fields: list[tuple[str, str]] = (), labelled: int = 0,
            rank: pd.Series | None = None, label_all: bool = False, **extra) -> dict:
    """groups: (value in group_col, legend name, colour); rows in no group are dropped."""
    vals = [g[0] for g in groups]
    df = df[df[group_col].isin(vals) & _num(df[x]).notna() & _num(df[y]).notna()]
    df = _cap(df, df[group_col] != vals[-1])
    idx = {v: i for i, v in enumerate(vals)}
    out = {"type": "scatter", "x": [_r(v) for v in _num(df[x])], "y": [_r(v) for v in _num(df[y])],
           "group": [idx[v] for v in df[group_col]],
           "groups": [{"name": n, "color": c} for v, n, c in groups],                # the page adds the counts
           "fields": [{"name": n, "values": [(_r(v) if isinstance(v, (int, float, np.number)) else (None if pd.isna(v) else str(v)))
                                              for v in df[c]]} for n, c in fields if c in df.columns]}
    if label is not None:
        lab = label.loc[df.index].astype(str)
        out["label"] = lab.tolist()
        if labelled and rank is not None:
            r = rank.loc[df.index]
            sig = (df[group_col] == df[group_col]) if label_all else (df[group_col] != vals[-1])   # last group = background
            order = r[sig].sort_values().index[:labelled]
            pos = {ix: i for i, ix in enumerate(df.index)}
            out["labelled"] = [pos[i] for i in order]
    out.update(extra)
    return out


def panels(label: str, items: list[tuple[str, dict]], **extra) -> dict:
    items = [(n, s) for n, s in items if s]
    if not items:
        return None
    if len(items) == 1:
        return {**items[0][1], **extra}
    return {"type": "panels", "label": label, "panels": [{"name": n, "spec": s} for n, s in items], **extra}


def heatmap_order(m: np.ndarray, axis: int) -> list[int]:
    """Order rows (axis 0) or columns (axis 1) by hierarchical clustering (complete linkage, Euclidean), as pheatmap."""
    from scipy.cluster.hierarchy import leaves_list, linkage
    a = np.nan_to_num(m if axis == 0 else m.T)
    if a.shape[0] < 3:
        return list(range(a.shape[0]))
    return [int(i) for i in leaves_list(linkage(a, method="complete", metric="euclidean"))]


# ---- bulk RNA-seq: QC (step 02) ------------------------------------------------------------------------------
def _qc_metrics(run: Path):
    return _csv(run / "02_qc" / "qc_metrics.csv")


def library_sizes(run: Path, rel: str):
    m = _qc_metrics(run)
    if m is None:
        return None
    groups = m["group"].astype(str).tolist() if "group" in m else None
    return {"type": "bar", "categories": m["sample_id"].astype(str).tolist(),
            "series": [{"name": "Reads (millions)", "values": [_r(v) for v in m["library_size_millions"]]}],
            "categoryGroups": groups, "yLabel": "Reads assigned to genes (millions)",
            "tooltips": [[f"group: {g}", f"{int(n):,} reads"] + ([f"flag: {f}"] if isinstance(f, str) and f else [])
                         for g, n, f in zip(groups or [""] * len(m), m["library_size"], m.get("flags", pd.Series([""] * len(m))))]}


def detected_genes(run: Path, rel: str):
    m = _qc_metrics(run)
    if m is None:
        return None
    groups = m["group"].astype(str).tolist() if "group" in m else None
    return {"type": "bar", "categories": m["sample_id"].astype(str).tolist(),
            "series": [{"name": "Genes detected", "values": [int(v) for v in m["detected_genes"]]}],
            "categoryGroups": groups, "yLabel": "Genes with at least one read",
            "tooltips": [[f"group: {g}", f"{z}% of genes have no reads"] for g, z in zip(groups or [""] * len(m), m["pct_zero_genes"])]}


def _logcpm(run: Path):
    """log2(CPM + 1) of the genes passing the low-count filter, as step 02 computes it."""
    c = _csv(run / "01_validate_inputs" / "counts_validated.csv")
    if c is None:
        return None, None
    c = c.set_index(c.columns[0])
    c = c.apply(pd.to_numeric, errors="coerce").fillna(0)
    p = _params(run)
    keep = (c >= float(p.get("min_count", 10))).sum(axis=1) >= float(p.get("min_samples", 1))
    lib = c.sum(axis=0)
    lc = np.log2(c[keep] / lib * 1e6 + 1)
    m = _qc_metrics(run)
    grp = dict(zip(m["sample_id"].astype(str), m["group"].astype(str))) if m is not None and "group" in m else {}
    return lc, grp


def logcpm_boxplot(run: Path, rel: str):
    lc, grp = _logcpm(run)
    if lc is None:
        return None
    stats = []
    for s in lc.columns:
        v = lc[s].to_numpy()
        q1, med, q3 = np.percentile(v, [25, 50, 75])
        iqr = q3 - q1
        lo = v[v >= q1 - 1.5 * iqr].min(); hi = v[v <= q3 + 1.5 * iqr].max()
        stats.append({"min": _r(lo), "q1": _r(q1), "median": _r(med), "q3": _r(q3), "max": _r(hi), "n": int(len(v))})
    return {"type": "box", "categories": [str(s) for s in lc.columns], "stats": stats,
            "colorGroups": [grp.get(str(s), "") for s in lc.columns], "yLabel": "log2(CPM + 1)",
            "note": f"{len(lc):,} genes passing the low-count filter. Whiskers: 1.5 × the interquartile range."}


def logcpm_density(run: Path, rel: str):
    lc, grp = _logcpm(run)
    if lc is None:
        return None
    from scipy.ndimage import gaussian_filter1d
    lo, hi = float(lc.min().min()), float(lc.max().max())
    edges = np.linspace(lo, hi, 161)
    xs = (edges[:-1] + edges[1:]) / 2
    series = []
    for s in lc.columns:
        v = lc[s].to_numpy()
        # a smoothed histogram: the same curve as a kernel density, in milliseconds
        y = gaussian_filter1d(np.histogram(v, bins=edges, density=True)[0], sigma=1.5)
        series.append({"name": str(s), "group": grp.get(str(s)) or str(s), "x": [_r(a, 6) for a in xs], "y": [_r(b) for b in y]})
    return {"type": "line", "series": series, "xLabel": "log2(CPM + 1)", "yLabel": "Density",
            "note": "One line per sample, coloured by group; hover a line to see which sample it is."}


# ---- bulk: samples (step 03) ---------------------------------------------------------------------------------
def pca_plot(run: Path, rel: str):
    c = _csv(run / "03_exploratory" / "pca_coordinates.csv")
    if c is None or "PC1" not in c or "PC2" not in c:
        return None
    p = _params(run)
    m = re.search(r"pca_by_(.+)\.png$", rel)
    col = m.group(1) if m else p.get("condition")
    if col not in c.columns:
        col = next((k for k in c.columns if k not in ("sample_id",) and not re.fullmatch(r"PC\d+", k)), None)
    var = _csv(run / "03_exploratory" / "pca_variance.csv")
    pct = dict(zip(var["PC"], var["percent_variance"])) if var is not None else {}
    levels = list(dict.fromkeys(c[col].astype(str))) if col else ["all"]
    c = c.assign(_g=c[col].astype(str) if col else "all")
    meta = [k for k in c.columns if k not in ("_g",) and not re.fullmatch(r"PC\d+", k) and k != "sample_id"]
    s = scatter(c, "PC1", "PC2", [(lv, lv, colour(i)) for i, lv in enumerate(levels)], "_g",
                label=c["sample_id"].astype(str), fields=[(k, k) for k in meta], labelled=len(c) if len(c) <= 30 else 0,
                rank=pd.Series(range(len(c)), index=c.index), label_all=True,
                xLabel=f"PC1 ({pct.get('PC1', '?')}% of variance)", yLabel=f"PC2 ({pct.get('PC2', '?')}% of variance)", radius=6)
    s["groups"] = [{"name": g["name"], "color": g["color"]} for g in s["groups"]]
    # every group drawn alike (the last group is not "background" here)
    s["noBackground"] = True
    return s


def pca_scree(run: Path, rel: str):
    v = _csv(run / "03_exploratory" / "pca_variance.csv")
    if v is None:
        return None
    v = v.head(10)
    return {"type": "bar", "categories": v["PC"].astype(str).tolist(),
            "series": [{"name": "% of variance", "values": [_r(x) for x in v["percent_variance"]]}],
            "yLabel": "% of variance explained", "tooltips": [[f"cumulative: {c}%"] for c in v["cumulative_percent"]]}


def _vst(run: Path) -> pd.DataFrame | None:
    v = _csv(run / "03_exploratory" / "vst_counts.csv.gz")
    if v is None:
        return None
    return v.set_index(v.columns[0]).apply(pd.to_numeric, errors="coerce")


def _sample_meta(run: Path) -> pd.DataFrame | None:
    m = _csv(run / "01_validate_inputs" / "metadata_validated.csv")
    return m.set_index(m.columns[0]) if m is not None else None


def _annotations(run: Path, samples: list[str]) -> list[dict]:
    p = _params(run)
    meta = _sample_meta(run)
    if meta is None:
        return []
    covs = p.get("covariates") or []
    covs = [covs] if isinstance(covs, str) else covs
    num = p.get("numeric_covariates") or []
    out = []
    for col in [p.get("condition")] + list(covs):
        if col and col in meta.columns and col not in num:
            out.append({"name": col, "values": [str(meta[col].get(s, "")) for s in samples]})
    return out


def sample_distance_heatmap(run: Path, rel: str):
    v = _vst(run)
    if v is None:
        return None
    from scipy.cluster.hierarchy import leaves_list, linkage
    from scipy.spatial.distance import pdist, squareform
    cd = pdist(v.T.to_numpy(), metric="euclidean")
    d = squareform(cd)
    order = [int(i) for i in leaves_list(linkage(cd, method="complete"))] if len(d) >= 3 else list(range(len(d)))
    s = [str(v.columns[i]) for i in order]
    d = d[np.ix_(order, order)]
    return {"type": "heatmap", "rows": s, "cols": s, "values": [[_r(x) for x in r] for r in d], "scale": "sequential",
            "reverse": True, "zLabel": "Euclidean distance (VST)", "colAnnotations": _annotations(run, s),
            "note": "Smaller distance = more similar samples. Ordered by hierarchical clustering, as in the code bank's figure."}


# ---- bulk: differential expression (steps 04-05) -------------------------------------------------------------
def _de(run: Path) -> pd.DataFrame | None:
    return _csv(run / "04_differential_expression" / "de_results_all.csv", dtype={"gene_id": str, "gene_symbol": str})


def _de_rule(run: Path) -> tuple[float, float, str, str]:
    p = _params(run)
    s = _json(run / "04_differential_expression" / "de_summary.json")
    return (float(s.get("padj_cutoff", p.get("padj_cutoff", 0.05))), float(s.get("log2fc_cutoff", p.get("log2fc_cutoff", 0))),
            str(p.get("test_level", "test")), str(p.get("reference_level", "reference")))


def _de_groups(test: str):
    return [("up", f"higher in {test}", UP), ("down", f"lower in {test}", DOWN), ("", "not significant", GREY)]


def de_volcano(run: Path, rel: str):
    de = _de(run)
    if de is None:
        return None
    pc, lc, test, ref = _de_rule(run)
    de = de.assign(_d=de["direction"].where(de["direction"].isin(["up", "down"]), ""), _y=_neglog10(de["padj"]))
    return scatter(de[_num(de["padj"]).notna()], "log2FoldChange", "_y", _de_groups(test), "_d", label=_names(de),
                   fields=[("log2 fold change", "log2FoldChange"), ("adjusted p", "padj"), ("mean count", "baseMean"), ("description", "gene_name")],
                   labelled=10, rank=_num(de["padj"]), xLabel=f"log2 fold change ({test} vs {ref})", yLabel="−log10 adjusted p-value",
                   vLines=[-lc, lc] if lc > 0 else [], hLines=[-math.log10(pc)])


def de_ma(run: Path, rel: str):
    de = _de(run)
    if de is None:
        return None
    pc, lc, test, ref = _de_rule(run)
    bm = _num(de["baseMean"])
    de = de.assign(_d=de["direction"].where(de["direction"].isin(["up", "down"]), ""), _x=np.log10(bm.where(bm > 0)))
    return scatter(de, "_x", "log2FoldChange", _de_groups(test), "_d", label=_names(de),
                   fields=[("log2 fold change", "log2FoldChange"), ("adjusted p", "padj"), ("mean count", "baseMean")],
                   labelled=10, rank=_num(de["padj"]), xLabel="log10 mean normalised count", yLabel=f"log2 fold change ({test} vs {ref})",
                   hLines=[0] + ([-lc, lc] if lc > 0 else []))


def pvalue_histogram(run: Path, rel: str):
    de = _de(run)
    if de is None:
        return None
    p = _num(de["pvalue"]).dropna()
    counts, edges = np.histogram(p, bins=np.arange(0, 1.0001, 0.025))
    return {"type": "bar", "categories": [f"{a:.3f}–{b:.3f}" for a, b in zip(edges[:-1], edges[1:])],
            "series": [{"name": "Genes", "values": [int(c) for c in counts]}], "xLabel": "raw p-value", "yLabel": "Genes",
            "compact": True, "note": f"{len(p):,} genes with a p-value. A flat histogram with a peak near 0 is the healthy shape."}


def heatmap_top_degs(run: Path, rel: str):
    de, v = _de(run), _vst(run)
    if de is None or v is None:
        return None
    p = _params(run)
    n = int(p.get("n_heatmap_genes", 40) or 40)
    de = de[_num(de["padj"]).notna()]
    sig = de[_truthy(de["significant"])] if "significant" in de else de.iloc[:0]
    note = f"Top {min(n, len(sig))} significant genes by adjusted p"
    if len(sig) < 2:
        sig, note = de, f"Fewer than 2 significant genes, so the top {n} genes by adjusted p"
    sig = sig.sort_values("padj").head(n)
    sig = sig[sig["gene_id"].isin(v.index)]
    if len(sig) < 2:
        return None
    m = v.loc[sig["gene_id"]].to_numpy(dtype=float)
    sd = m.std(axis=1, ddof=1, keepdims=True)
    z = np.where(sd > 0, (m - m.mean(axis=1, keepdims=True)) / np.where(sd > 0, sd, 1), 0.0)
    rows = heatmap_order(z, 0)
    ann = _annotations(run, [str(c) for c in v.columns])
    cond = ann[0]["values"] if ann else [""] * v.shape[1]
    cols = sorted(range(v.shape[1]), key=lambda j: (cond[j], j))
    names = _names(sig).tolist()
    return {"type": "heatmap", "rows": [names[i] for i in rows], "cols": [str(v.columns[j]) for j in cols],
            "values": [[_r(z[i, j], 3) for j in cols] for i in rows], "scale": "diverging", "zLabel": "z-score of VST expression",
            "colAnnotations": [{"name": a["name"], "values": [a["values"][j] for j in cols]} for a in ann],
            "rowTooltips": [[f"log2FC {_r(sig['log2FoldChange'].iloc[i], 3)}", f"padj {_r(sig['padj'].iloc[i], 3)}"] for i in rows],
            "note": f"{note}; each row scaled to mean 0, SD 1 across samples. Rows ordered by clustering, columns by group."}


# ---- bulk: pathways (step 06) --------------------------------------------------------------------------------
def _pretty_path(x: str, width: int = 60) -> str:
    x = re.sub(r"^(HALLMARK|GOBP|GOMF|GOCC|REACTOME|KEGG|WP|KEGG_MEDICUS)_", "", str(x)).replace("_", " ").lower()
    x = x[:1].upper() + x[1:]
    return x if len(x) <= width else x[: width - 3] + "..."


def _enrich_cut(run: Path) -> float:
    p = _params(run)
    s = _json(run / "06_enrichment" / "enrichment_summary.json")
    return float(s.get("padj_cutoff") or p.get("enrichment_padj_cutoff") or 0.05)


def gsea_barplot(run: Path, rel: str):
    folder = run / Path(rel).parent
    g = _csv(folder / "gsea.csv")
    if g is None or not len(g):
        return None
    cut = _enrich_cut(run)
    _, _, test, ref = _de_rule(run)
    s = g[_num(g["padj"]) < cut]
    if not len(s):
        return None
    s = pd.concat([s[s["NES"] > 0].sort_values("padj").head(15), s[s["NES"] < 0].sort_values("padj").head(15)]).sort_values("NES", ascending=False)
    return {"type": "bar", "orientation": "h", "categories": [_pretty_path(x) for x in s["pathway"]],
            "series": [{"name": "NES", "values": [_r(x) for x in s["NES"]]}],
            "categoryColors": [UP if x > 0 else DOWN for x in s["NES"]],
            "legendItems": [{"name": f"higher in {test}", "color": UP}, {"name": f"higher in {ref}", "color": DOWN}],
            "xLabel": "Normalised enrichment score (NES)",
            "tooltips": [[str(pw), f"adjusted p {_r(pa, 3)}", f"{int(sz)} genes in the set", f"leading edge: {_short(le)}"]
                         for pw, pa, sz, le in zip(s["pathway"], s["padj"], s["set_size"], s.get("leading_edge_genes", [""] * len(s)))],
            "note": f"Gene sets with adjusted p < {cut}, up to 15 in each direction."}


def _short(genes, n=12) -> str:
    g = [x for x in re.split(r"[;,/ ]+", str(genes or "")) if x and x != "nan"]
    return ", ".join(g[:n]) + (f" … (+{len(g) - n})" if len(g) > n else "")


def ora_dotplot(run: Path, rel: str):
    folder = run / Path(rel).parent
    kind = re.sub(r"_dotplot\.png$", "", Path(rel).name)    # ora_up, ora_down, or the splicing module's ora_<set>
    r = _csv(folder / f"{kind}.csv")
    if r is None or not len(r):
        return None
    cut = _enrich_cut(run) if rel.startswith("06_") else float(_mparams(run).get("enrichment_padj_cutoff", 0.05) or 0.05)
    r = r[_num(r["padj"]) < cut].sort_values("padj").head(25)
    if not len(r):
        return None
    return {"type": "dot", "rows": [_pretty_path(x) for x in r["pathway"]], "x": [_r(x) for x in r["fold_enrichment"]],
            "size": [int(x) for x in r["n_overlap"]], "color": [_r(-math.log10(max(float(p), 1e-300))) for p in r["padj"]],
            "xLabel": "Fold enrichment", "sizeLabel": "genes in overlap", "colorLabel": "−log10 adjusted p",
            "tooltips": [[str(pw), f"adjusted p {_r(pa, 3)}", f"set size {int(sz)}", f"genes: {_short(g)}"]
                         for pw, pa, sz, g in zip(r["pathway"], r["padj"], r["set_size"], r.get("overlap_genes", [""] * len(r)))],
            "note": f"Gene sets with adjusted p < {cut} (up to 25)."}


# ---- splicing modules (rMATS S02, SUPPA2 SU03/SU04, MAJIQ MJ05) ---------------------------------------------
def _module_groups(run: Path) -> tuple[str, str]:
    p = _mparams(run)
    return (str(p.get("group_1_label") or p.get("test_level") or p.get("group_1") or "group 1"),
            str(p.get("group_2_label") or p.get("reference_level") or p.get("group_2") or "group 2"))


def _incl_groups(test: str, up="up", down="down", ns="not significant"):
    return [(up, f"more inclusion in {test}", UP), (down, f"less inclusion in {test}", DOWN), (ns, "not significant", GREY)]


def _by_type(df: pd.DataFrame, build: Callable[[pd.DataFrame], dict | None], col="event_type") -> list[tuple[str, dict]]:
    types = list(dict.fromkeys(df[col].astype(str))) if col in df else []
    items = [("All event types", build(df))]
    if len(types) > 1:
        items += [(t, build(df[df[col].astype(str) == t])) for t in types]
    return items


def _rmats(run: Path):
    ev = _csv(run / "S02_splicing_results" / "splicing_events_all.csv", dtype={"gene_id": str, "gene_symbol": str})
    if ev is None:
        return None, None
    summ = _json(run / "S02_splicing_results" / "splicing_summary.json")
    return ev, summ


def _rmats_labels(run: Path) -> tuple[str, str, float, float]:
    summ = _json(run / "S02_splicing_results" / "splicing_summary.json")
    p = _mparams(run)
    g1, _, g2 = str(summ.get("comparison") or "").partition(" vs ")
    g1 = str(p.get("group_1_name") or g1 or "group 1")
    g2 = str(p.get("group_2_name") or g2 or "group 2")
    return g1, g2, float(p.get("fdr_cutoff") or 0.05), float(p.get("delta_psi_cutoff") or p.get("dpsi_cutoff") or 0.1)


def _event_counts_bar(counts: dict[str, tuple[int, int]], test: str, note: str = "") -> dict:
    types = list(counts)
    return {"type": "bar", "categories": types,
            "series": [{"name": f"more inclusion in {test}", "color": UP, "values": [counts[t][0] for t in types]},
                       {"name": f"less inclusion in {test}", "color": DOWN, "values": [counts[t][1] for t in types]}],
            "yLabel": "Significant events", "note": note}


def rmats_event_counts(run: Path, rel: str):
    ev, summ = _rmats(run)
    if ev is None:
        return None
    g1, *_ = _rmats_labels(run)
    sig = ev[_truthy(ev["significant"])]
    types = list(dict.fromkeys(ev["event_type"].astype(str)))
    return _event_counts_bar({t: (int(((sig.event_type == t) & (sig.direction == "up")).sum()),
                                  int(((sig.event_type == t) & (sig.direction == "down")).sum())) for t in types}, g1,
                             str(summ.get("significance_rule") or summ.get("rule") or ""))


def _event_label(df: pd.DataFrame) -> pd.Series:
    gene = _names(df)
    return gene + " " + df["event_type"].astype(str) if "event_type" in df else gene


def rmats_volcano(run: Path, rel: str):
    ev, _ = _rmats(run)
    if ev is None:
        return None
    g1, g2, fc, dc = _rmats_labels(run)
    v = ev[_truthy(ev["passes_coverage"]) & _num(ev["fdr"]).notna() & _num(ev["delta_psi"]).notna()].copy()
    v["_y"] = _neglog10(v["fdr"])
    v["_d"] = v["direction"].astype(str)
    lab = _event_label(v)
    f = [("dPSI", "delta_psi"), ("FDR", "fdr"), (f"PSI {g1}", "psi_1"), (f"PSI {g2}", "psi_2"), ("event", "event_id"), ("where", "label")]
    build = lambda d: scatter(d, "delta_psi", "_y", _incl_groups(g1), "_d", label=lab, fields=f, labelled=10, rank=_num(v["fdr"]),  # noqa: E731
                              xLabel=f"dPSI ({g1} − {g2})", yLabel="−log10 FDR", vLines=[-dc, dc], hLines=[-math.log10(fc)]) if len(d) else None
    return panels("Event type", _by_type(v, build), note="Events with enough reads.")


def rmats_psi_scatter(run: Path, rel: str):
    ev, _ = _rmats(run)
    if ev is None:
        return None
    g1, g2, *_ = _rmats_labels(run)
    v = ev[_truthy(ev["passes_coverage"]) & _num(ev["psi_1"]).notna() & _num(ev["psi_2"]).notna()].copy()
    v["_d"] = v["direction"].astype(str)
    lab = _event_label(v)
    build = lambda d: scatter(d, "psi_2", "psi_1", _incl_groups(g1), "_d", label=lab,  # noqa: E731
                              fields=[("dPSI", "delta_psi"), ("FDR", "fdr"), ("where", "label")],
                              xLabel=f"PSI in {g2}", yLabel=f"PSI in {g1}", diagonal=True) if len(d) else None
    return panels("Event type", _by_type(v, build), note="Group means; the dashed line is no change.")


def rmats_dpsi_distribution(run: Path, rel: str):
    ev, _ = _rmats(run)
    if ev is None:
        return None
    g1, g2, _, dc = _rmats_labels(run)
    v = ev[_truthy(ev["passes_coverage"]) & _num(ev["delta_psi"]).notna()]
    types = list(dict.fromkeys(v["event_type"].astype(str)))
    stats, points = [], []
    for i, t in enumerate(types):
        x = _num(v.loc[v.event_type == t, "delta_psi"]).to_numpy()
        q1, med, q3 = np.percentile(x, [25, 50, 75])
        stats.append({"min": _r(x.min()), "q1": _r(q1), "median": _r(med), "q3": _r(q3), "max": _r(x.max()), "n": int(len(x))})
        s = v[(v.event_type == t) & _truthy(v["significant"])]
        points += [{"category": i, "y": _r(y), "label": f"{n} ({'more' if y > 0 else 'less'} inclusion)"} for y, n in zip(_num(s["delta_psi"]), _event_label(s))][:400]
    return {"type": "box", "categories": types, "stats": stats, "points": points, "refLines": [-dc, 0, dc],
            "yLabel": f"dPSI ({g1} − {g2})", "note": "Boxes: all events with enough reads (min to max); points: significant events."}


def splicing_vs_expression(run: Path, rel: str):
    d = _csv(run / "S02_splicing_results" / "splicing_vs_expression.csv", dtype={"gene_id": str, "gene_symbol": str})
    if d is None:
        return None
    g1, g2, *_ = _rmats_labels(run)
    cats = [("splicing and expression", "splicing and expression", "#CC79A7"), ("splicing only", "splicing only", "#009E73"),
            ("expression only", "expression only", "#E69F00"), ("neither", "neither", GREY)]
    return scatter(d, "de_log2FoldChange", "strongest_delta_psi", cats, "category", label=_names(d),
                   fields=[("log2 fold change", "de_log2FoldChange"), ("expression padj", "de_padj"), ("dPSI, strongest event", "strongest_delta_psi"),
                           ("events significant", "n_events_significant"), ("events tested", "n_events_tested")],
                   labelled=10, rank=-_num(d["strongest_delta_psi"]).abs(), xLabel=f"log2 fold change ({g1} / {g2})",
                   yLabel="dPSI of the strongest event", hLines=[0], vLines=[0])


def rmats_top_events_heatmap(run: Path, rel: str):
    ev, _ = _rmats(run)
    if ev is None:
        return None
    p = _mparams(run)
    s1, s2 = p.get("group_1_samples") or [], p.get("group_2_samples") or []
    g1, g2, *_ = _rmats_labels(run)
    sig = ev[_truthy(ev["significant"])].copy()
    if len(sig) < 2:
        return None
    sig["_a"] = -_num(sig["delta_psi"]).abs()
    top = sig.sort_values(["fdr", "_a"]).head(int(p.get("n_heatmap_events", 40) or 40))
    split = lambda x: [_r(v, 3) for v in (float(t) if t not in ("NA", "") else float("nan") for t in str(x).split(","))]  # noqa: E731
    m = [split(a) + split(b) for a, b in zip(top["psi_values_1"], top["psi_values_2"])]
    ncol = len(s1) + len(s2)
    if not m or any(len(r) != ncol for r in m):
        return None
    rows = [f"{t} {n}" for t, n in zip(top["event_type"], _names(top))]
    order = heatmap_order(np.array([[np.nan if v is None else v for v in r] for r in m], dtype=float), 0)
    return {"type": "heatmap", "rows": [rows[i] for i in order], "cols": [str(x) for x in s1 + s2], "values": [m[i] for i in order],
            "scale": "sequential", "zMin": 0, "zMax": 1, "zLabel": "PSI",
            "colAnnotations": [{"name": "group", "values": [g1] * len(s1) + [g2] * len(s2)}],
            "rowTooltips": [[f"dPSI {_r(top['delta_psi'].iloc[i], 3)}", f"FDR {_r(top['fdr'].iloc[i], 3)}", str(top['label'].iloc[i])] for i in order],
            "note": "Inclusion of the strongest significant events in each sample (grey: too few reads)."}


def _suppa(run: Path):
    ev = _csv(run / "SU03_suppa_diffsplice" / "suppa_events_all.csv")
    summ = _json(run / "SU03_suppa_diffsplice" / "suppa_summary.json")
    p = _mparams(run)
    test = str(summ.get("test_level") or p.get("test_level") or "test")
    ref = str(summ.get("reference_level") or p.get("reference_level") or "reference")
    return ev, summ, p, test, ref


def suppa_event_counts(run: Path, rel: str):
    ev, summ, p, test, ref = _suppa(run)
    if ev is None:
        return None
    sig = ev[_truthy(ev["significant"])]
    types = list(dict.fromkeys(ev["event_type"].astype(str)))
    return _event_counts_bar({t: (int(((sig.event_type == t) & (sig.direction == "more inclusion")).sum()),
                                  int(((sig.event_type == t) & (sig.direction == "less inclusion")).sum())) for t in types}, test,
                             str(summ.get("rule") or summ.get("significance_rule") or ""))


def _suppa_tested(ev: pd.DataFrame) -> pd.DataFrame:
    t = ev[_num(ev["dpsi"]).notna() & _num(ev["pvalue"]).notna()].copy()
    t["_d"] = t["direction"].astype(str).where(t["direction"].isin(["more inclusion", "less inclusion"]), "not significant")
    return t


def suppa_volcano(run: Path, rel: str):
    ev, summ, p, test, ref = _suppa(run)
    if ev is None:
        return None
    v = _suppa_tested(ev)
    v["_y"] = _neglog10(v["pvalue"])
    lab = _names(v) + " " + v["event_type"].astype(str)
    pc, dc = float(p.get("pvalue_cutoff", 0.05)), float(p.get("dpsi_cutoff", 0.1))
    psi = [c for c in ("psi_test", "psi_reference") if c in v]
    build = lambda d: scatter(d, "dpsi", "_y", _incl_groups(test, "more inclusion", "less inclusion"), "_d", label=lab,  # noqa: E731
                              fields=[("dPSI", "dpsi"), ("p", "pvalue")] + [(c.replace("psi_", "PSI "), c) for c in psi] + [("event", "event_id")],
                              labelled=10, rank=_num(v["pvalue"]), xLabel=f"dPSI ({test} − {ref})", yLabel="−log10 p",
                              vLines=[-dc, dc], hLines=[-math.log10(pc)]) if len(d) else None
    return panels("Event type", _by_type(v, build), note="p = 0 (SUPPA2's empirical p-values) drawn at half the smallest non-zero p.")


def suppa_psi_scatter(run: Path, rel: str):
    ev, summ, p, test, ref = _suppa(run)
    if ev is None or "psi_reference" not in ev:
        return None
    v = _suppa_tested(ev)
    lab = _names(v) + " " + v["event_type"].astype(str)
    build = lambda d: scatter(d, "psi_reference", "psi_test", _incl_groups(test, "more inclusion", "less inclusion"), "_d", label=lab,  # noqa: E731
                              fields=[("dPSI", "dpsi"), ("p", "pvalue"), ("event", "event_id")],
                              xLabel=f"mean PSI, {ref}", yLabel=f"mean PSI, {test}", diagonal=True) if len(d) else None
    return panels("Event type", _by_type(v, build))


def suppa_vs_rmats(run: Path, rel: str):
    m = _csv(run / "SU04_suppa_vs_rmats" / "suppa_vs_rmats_matched.csv")
    if m is None or not len(m):
        return None
    cats = [("both", "significant in both", "#2a78d6"), ("rMATS only", "rMATS only", "#eb6834"),
            ("SUPPA2 only", "SUPPA2 only", "#1baf7a"), ("neither", "neither", GREY)]
    lab = _names(m) + (" " + m["event_type"].astype(str) if "event_type" in m else "")
    fields = [(c, c) for c in ("rmats_dpsi", "suppa_dpsi", "rmats_fdr", "suppa_pvalue") if c in m]
    build = lambda d: scatter(d, "rmats_dpsi", "suppa_dpsi", cats, "category", label=lab, fields=fields,  # noqa: E731
                              xLabel="rMATS dPSI", yLabel="SUPPA2 dPSI", diagonal=True) if len(d) else None
    return panels("Event type", _by_type(m, build))


def majiq_volcano(run: Path, rel: str):
    r = _csv(run / "MJ05_majiq_results" / "majiq_lsvs_all.csv")
    if r is None:
        return None
    summ = _json(run / "MJ05_majiq_results" / "majiq_summary.json")
    p = _mparams(run)
    test = str(summ.get("test_level") or p.get("test_level") or "test")
    ref = str(summ.get("reference_level") or p.get("reference_level") or "reference")
    t, pr = float(p.get("dpsi_threshold", 0.2)), float(p.get("probability_threshold", 0.95))
    r = r.assign(_d=r["direction"].astype(str))
    groups = [("more inclusion", f"more inclusion in {test}", UP), ("less inclusion", f"less inclusion in {test}", DOWN), ("not changing", "not changing", GREY)]
    lab = _names(r)
    return scatter(r, "dpsi", "probability_changing", groups, "_d", label=lab,
                   fields=[("E[dPSI]", "dpsi"), ("P(change)", "probability_changing"), ("LSV", "lsv_id")],
                   labelled=10, rank=-_num(r["probability_changing"]) - _num(r["dpsi"]).abs() / 10,
                   xLabel=f"E[dPSI] ({test} − {ref})", yLabel=f"P(|dPSI| ≥ {t})", vLines=[-t, t], hLines=[pr])


def majiq_event_types(run: Path, rel: str):
    m = _csv(run / "MJ05_majiq_results" / "modulize_event_types.csv")
    if m is None:
        return None
    m = m[_num(m["n_events"]) > 0].sort_values("n_events", ascending=False)
    if not len(m):
        return None
    lab = "label" if "label" in m else m.columns[0]
    return {"type": "bar", "orientation": "h", "categories": m[lab].astype(str).tolist(),
            "series": [{"name": "modules", "values": [int(x) for x in m["n_events"]], "color": UP}], "xLabel": "modules"}


# ---- isoforms (I02 / I03) ------------------------------------------------------------------------------------
def _iso_levels(run: Path):
    p = _mparams(run)
    return str(p.get("test_level", "test")), str(p.get("reference_level", "reference")), p


def _iso_names(df: pd.DataFrame) -> pd.Series:
    g = df["gene_name"].astype(str).where(df.get("gene_name", pd.Series(dtype=str)).notna(), "") if "gene_name" in df else pd.Series([""] * len(df), index=df.index)
    t = df["transcript_id"].astype(str)
    return pd.Series([f"{a} ({b})" if a and a != "nan" else b for a, b in zip(g, t)], index=df.index)


def dei_volcano(run: Path, rel: str):
    t = _csv(run / "I02_differential_isoform_expression" / "dei_results_all.csv")
    if t is None:
        return None
    test, ref, p = _iso_levels(run)
    lc = float(p.get("log2fc_cutoff", 1) or 0)
    t = t.assign(_d=t["direction"].where(t["direction"].isin(["up", "down"]), ""), _y=_neglog10(t["pvalue"]))
    f = [("log2 fold change", "log2FoldChange"), ("adjusted p", "padj"), ("mean count", "baseMean")]
    f += [(c.replace("mean_tpm_", "mean TPM, "), c) for c in t.columns if c.startswith("mean_tpm")]
    return scatter(t[_num(t["pvalue"]).notna()], "log2FoldChange", "_y", _de_groups(test), "_d", label=_iso_names(t), fields=f,
                   labelled=10, rank=_num(t["padj"]), xLabel=f"log2 fold change ({test} / {ref}, shrunken)", yLabel="−log10 p-value",
                   vLines=[-lc, lc] if lc > 0 else [])


def dei_ma(run: Path, rel: str):
    t = _csv(run / "I02_differential_isoform_expression" / "dei_results_all.csv")
    if t is None:
        return None
    test, ref, _ = _iso_levels(run)
    bm = _num(t["baseMean"])
    t = t.assign(_d=t["direction"].where(t["direction"].isin(["up", "down"]), ""), _x=np.log10(bm.where(bm > 0)))
    return scatter(t, "_x", "log2FoldChange", _de_groups(test), "_d", label=_iso_names(t),
                   fields=[("log2 fold change", "log2FoldChange"), ("adjusted p", "padj"), ("mean count", "baseMean")],
                   labelled=10, rank=_num(t["padj"]), xLabel="log10 mean normalised count", yLabel="log2 fold change (shrunken)", hLines=[0])


def dui_volcano(run: Path, rel: str):
    r = _csv(run / "I03_differential_isoform_usage" / "dui_transcripts_all.csv")
    if r is None:
        return None
    test, ref, p = _iso_levels(run)
    md = float(p.get("min_delta_usage", 0.1) or 0)
    r = r[_num(r["transcript_padj"]).notna()].copy()
    r["_y"] = -np.log10(_num(r["transcript_padj"]).clip(lower=1e-300))
    r["_d"] = r["direction"].where(r["direction"].isin(["up", "down"]), "")
    groups = [("up", f"larger share in {test}", UP), ("down", f"smaller share in {test}", DOWN), ("", "not significant", GREY)]
    f = [("change in share", "delta_usage"), ("transcript padj", "transcript_padj"), ("gene padj", "gene_padj")]
    f += [(c, c) for c in r.columns if c.startswith("usage_")]
    return scatter(r, "delta_usage", "_y", groups, "_d", label=_iso_names(r), fields=f, labelled=10, rank=_num(r["transcript_padj"]),
                   xLabel=f"Change in transcript share of its gene ({test} − {ref})", yLabel="−log10 adjusted p (transcript)", vLines=[-md, md])


def dui_top_genes_usage(run: Path, rel: str):
    r = _csv(run / "I03_differential_isoform_usage" / "dui_transcripts_all.csv")
    g = _csv(run / "I03_differential_isoform_usage" / "dui_genes.csv")
    if r is None or g is None:
        return None
    test, ref, p = _iso_levels(run)
    ucols = [c for c in r.columns if c.startswith("usage_")]
    if len(ucols) < 2:
        return None
    order = [c for c in (f"usage_{ref}", f"usage_{test}") if c in ucols] or ucols[:2]
    top = g[_truthy(g["significant"])].head(int(p.get("n_usage_plots", 9) or 9)) if "significant" in g else g.head(9)
    items = []
    for _, gene in top.iterrows():
        d = r[r["gene_id"] == gene["gene_id"]]
        if not len(d):
            continue
        name = gene.get("gene_name") if isinstance(gene.get("gene_name"), str) and gene.get("gene_name") else gene["gene_id"]
        items.append((str(name), {
            "type": "bar", "categories": d["transcript_id"].astype(str).tolist(),
            "series": [{"name": c.replace("usage_", ""), "values": [_r(v, 3) for v in d[c]]} for c in order],
            "yLabel": "Share of the gene's expression",
            "tooltips": [[f"change {_r(dv, 3)}", f"transcript padj {_r(pv, 3)}", "significant" if s else "not significant"]
                         for dv, pv, s in zip(d["delta_usage"], d["transcript_padj"], _truthy(d["significant"]))]}))
    return panels("Gene", items, note="Group means of each transcript's share of its gene.")


# ---- study comparisons (C02-C04) -----------------------------------------------------------------------------
def _pair_names(folder: Path) -> tuple[str, str]:
    a, _, b = folder.name.partition("_vs_")
    return a or "study A", b or "study B"


def fc_scatter(cmp: Path, rel: str):
    folder = cmp / Path(rel).parent
    d = _csv(folder / "genes_compared.csv")
    if d is None:
        return None
    a, b = _pair_names(folder)
    cats = list(dict.fromkeys(d["category"].astype(str)))
    pref = ["both, same direction", "both same direction", "both, opposite", "opposite"]
    cats.sort(key=lambda c: (c.startswith("neither"), next((i for i, p in enumerate(pref) if c.startswith(p)), 9)))
    colours = {0: UP, 1: "#CC79A7", 2: "#E69F00", 3: DOWN}
    groups = [(c, c, GREY if c.startswith("neither") else colours.get(i, "#009E73")) for i, c in enumerate(cats)]
    x, y = _first(d, "log2FC_a", f"log2FC_{a}"), _first(d, "log2FC_b", f"log2FC_{b}")
    if not x or not y:
        return None
    fields = [(c, c) for c in d.columns if c.startswith(("log2FC", "padj"))]
    return scatter(d, x, y, groups, "category", label=_names(d), fields=fields, labelled=10,
                   rank=-(_num(d[x]).abs() + _num(d[y]).abs()), xLabel=f"log2 fold change, {a}", yLabel=f"log2 fold change, {b}", hLines=[0], vLines=[0])


def intersections(cmp: Path, rel: str):
    d = _csv(cmp / "C02_compare_genes" / "intersections.csv")
    if d is None or not len(d):
        return None
    items = []
    for dirn in dict.fromkeys(d["direction"].astype(str)):
        x = d[d["direction"].astype(str) == dirn].sort_values("n_genes", ascending=False).head(15)
        items.append((dirn, {"type": "bar", "orientation": "h", "categories": x["studies"].astype(str).tolist(),
                             "series": [{"name": "genes", "values": [int(v) for v in x["n_genes"]],
                                         "color": UP if dirn.lower().startswith("up") else DOWN if dirn.lower().startswith("down") else None}],
                             "xLabel": "significant genes", "tooltips": [[f"{int(n)} studies"] for n in x["n_studies"]]}))
    return panels("Direction", items, note="Genes significant in exactly this combination of studies.")


def overlap_matrix(cmp: Path, rel: str):
    folder = cmp / Path(rel).parent
    o = _csv(folder / "overlap_table.csv")
    if o is None:
        return None
    a, b = _pair_names(folder)
    o = o.set_index(o.columns[0])
    vals = o.apply(pd.to_numeric, errors="coerce")
    nice = lambda x: str(x).replace("_", " ")  # noqa: E731
    return {"type": "heatmap", "rows": [f"{a}: {nice(r)}" for r in vals.index], "cols": [f"{b}: {nice(c)}" for c in vals.columns],
            "values": [[None if pd.isna(v) else int(v) for v in r] for r in vals.to_numpy()], "scale": "sequential",
            "zLabel": "genes", "cellText": True}


def correlation_heatmap(cmp: Path, rel: str):
    c = _csv(cmp / "C02_compare_genes" / "correlation_matrix.csv")
    if c is None:
        return None
    c = c.set_index(c.columns[0])
    v = c.apply(pd.to_numeric, errors="coerce").to_numpy()
    return {"type": "heatmap", "rows": c.index.astype(str).tolist(), "cols": c.columns.astype(str).tolist(),
            "values": [[_r(x, 3) for x in r] for r in v], "scale": "diverging", "zMin": -1, "zMax": 1,
            "zLabel": "Spearman correlation of log2 fold changes", "cellText": True}


def rrho_map(cmp: Path, rel: str):
    folder = cmp / Path(rel).parent
    g = _csv(folder / "rrho_grid.csv")
    if g is None or not len(g):
        return None
    a, b = _pair_names(folder)
    # as the code bank's map: x left = most up in the first study, y bottom = most up in the second
    xs, ys = sorted(g["threshold_a"].unique()), sorted(g["threshold_b"].unique(), reverse=True)
    if len(xs) * len(ys) > 40_000:
        return None
    zcol = "neg_log10_padj" if "neg_log10_padj" in g else g.columns[-1]
    m = g.pivot_table(index="threshold_b", columns="threshold_a", values=zcol, aggfunc="first").reindex(index=ys, columns=xs)
    ov = g.pivot_table(index="threshold_b", columns="threshold_a", values="overlap", aggfunc="first").reindex(index=ys, columns=xs) if "overlap" in g else None
    text = [[f"{_r(v, 3)} (overlap {int(o)} genes)" if ov is not None and not pd.isna(o) else str(_r(v, 3))
             for v, o in zip(r, (ov.loc[y] if ov is not None else r))] for y, r in zip(ys, m.to_numpy())]
    return {"type": "heatmap", "rows": [f"{b} top {int(y)}" for y in ys], "cols": [f"{a} top {int(x)}" for x in xs],
            "values": [[_r(v, 3) for v in r] for r in m.to_numpy()], "valueText": text, "scale": "sequential",
            "zLabel": "−log10 adjusted p of the overlap", "compactAxes": True,
            "note": f"x: {a}'s ranking (most up on the left); y: {b}'s (most up at the bottom). Hover a cell for the overlap and its p-value."}


def nes_heatmap(cmp: Path, rel: str):
    folder = cmp / Path(rel).parent
    w = _csv(folder / "pathways_all_studies.csv")
    if w is None:
        return None
    labels = [c[4:] for c in w.columns if c.startswith("NES_")]
    p = _yaml(cmp / "params.yaml")
    n = int(p.get("n_heatmap_pathways", 30) or 30)
    tot = _num(w.get("n_significant_up", 0)) + _num(w.get("n_significant_down", 0))
    top = w[tot > 0].head(n)
    if not len(top):
        return None
    cut = float(p.get("pathway_padj_cutoff", p.get("padj_cutoff", 0.05)) or 0.05)
    vals = [[_r(top[f"NES_{l}"].iloc[i], 3) for l in labels] for i in range(len(top))]
    text = [[(f"{_r(top[f'NES_{l}'].iloc[i], 3)}{' *' if _num(pd.Series([top[f'padj_{l}'].iloc[i]])).iloc[0] < cut else ''}"
              f" (padj {_r(top[f'padj_{l}'].iloc[i], 2)})") for l in labels] for i in range(len(top))]
    return {"type": "heatmap", "rows": [_pretty_path(x, 50) for x in top["pathway"]], "cols": labels, "values": vals, "valueText": text,
            "scale": "diverging", "zLabel": "NES", "note": f"Pathways significant in at least one study; * adjusted p < {cut}."}


def nes_scatter(cmp: Path, rel: str):
    folder = cmp / Path(rel).parent
    d = _csv(folder / "pathways_compared.csv")
    if d is None:
        return None
    a, b = _pair_names(folder)
    nes = [c for c in d.columns if c.startswith("NES_")]
    if len(nes) < 2:
        return None
    cats = list(dict.fromkeys(d["category"].astype(str)))
    order = ["both, same direction", "both, opposite directions"]
    cats.sort(key=lambda c: (c == "neither", order.index(c) if c in order else 5))
    pal = [UP, "#CC79A7", "#E69F00", DOWN, "#009E73"]
    groups = [(c, c, GREY if c == "neither" else pal[i % len(pal)]) for i, c in enumerate(cats)]
    d = d.assign(_l=[_pretty_path(x, 45) for x in d["pathway"]])
    return scatter(d, nes[0], nes[1], groups, "category", label=d["_l"], fields=[(c, c) for c in d.columns if c.startswith(("NES_", "padj_"))],
                   labelled=8, rank=-np.minimum(_num(d[nes[0]]).abs(), _num(d[nes[1]]).abs()),
                   xLabel=f"NES, {a}", yLabel=f"NES, {b}", hLines=[0], vLines=[0])


# ---- single-cell (SC..) --------------------------------------------------------------------------------------
def sc_umap(rd: Path, rel: str):
    from . import plots
    p = rd / "SC05_clusters" / "cells.csv.gz"
    if not p.exists():
        return None
    t = rd / "SC07_cell_types" / "cell_types_per_cluster.csv"
    d = plots._umap(str(p), p.stat().st_mtime, str(t) if t.exists() else "", t.stat().st_mtime if t.exists() else 0.0)
    key = {"umap_cell_types.png": "cell_type", "umap_clusters.png": "cluster", "umap_condition.png": "group", "umap_samples.png": "sample"}.get(Path(rel).name)
    if key not in d["colour_by"]:
        return None
    return {"type": "umap", "data": d, "colourBy": key}


def sc_composition(rd: Path, rel: str):
    pr = _csv(rd / "SC08_composition" / "proportions.csv")
    if pr is None:
        return None
    types = [c for c in pr.columns if c not in ("sample_id", "group")]
    pr = pr.sort_values(["group", "sample_id"]) if "group" in pr else pr
    cnt = _csv(rd / "SC08_composition" / "cells_per_sample_and_type.csv")
    cn = cnt.set_index("sample_id") if cnt is not None else None
    return {"type": "bar", "categories": pr["sample_id"].astype(str).tolist(), "stacked": True,
            "series": [{"name": t, "values": [_r(100 * v, 3) for v in pr[t]]} for t in types],
            "yLabel": "% of the sample's cells", "categoryGroups": pr["group"].astype(str).tolist() if "group" in pr else None,
            "tooltips": [[f"group: {g}"] + ([f"{int(cn.loc[s, types].sum()):,} cells"] if cn is not None and s in cn.index else [])
                         for s, g in zip(pr["sample_id"], pr.get("group", [""] * len(pr)))]}


def sc_de_genes(rd: Path, rel: str):
    s = _json(rd / "SC09_pseudobulk_de" / "pseudobulk_summary.json")
    rs = _json(rd / "run_summary.json").get("pseudobulk_de") or {}
    cts = rs.get("cell_types") or {}
    if not cts:
        return None
    test = str(_yaml(rd / "params.yaml").get("test_level") or "test")
    names = sorted(cts, key=lambda k: -(cts[k].get("n_up", 0) + cts[k].get("n_down", 0)))
    return {"type": "bar", "orientation": "h", "stacked": True, "categories": names,
            "series": [{"name": f"up in {test}", "color": UP, "values": [cts[k].get("n_up", 0) for k in names]},
                       {"name": f"down in {test}", "color": DOWN, "values": [-cts[k].get("n_down", 0) for k in names]}],
            "xLabel": f"genes (down < 0 < up in {test})", "note": s.get("significance_rule") or rs.get("significance_rule")}


def sc_top_genes_heatmap(rd: Path, rel: str):
    d = _csv(rd / "SC09_pseudobulk_de" / "pseudobulk_de_all.csv")
    if d is None:
        return None
    types = list(dict.fromkeys(d["cell_type"].astype(str)))
    if len(types) < 2:
        return None
    sig = d[_truthy(d["significant"])]
    top = list(dict.fromkeys(g for t in types for g in sig[sig.cell_type == t].sort_values("padj")["gene"].head(5)))
    if len(top) < 2:
        return None
    m = d[d.gene.isin(top)].pivot_table(index="gene", columns="cell_type", values="log2FoldChange", aggfunc="first").reindex(index=top, columns=types)
    pa = d[d.gene.isin(top)].pivot_table(index="gene", columns="cell_type", values="padj", aggfunc="first").reindex(index=top, columns=types)
    z = m.to_numpy(dtype=float)
    rows = heatmap_order(np.nan_to_num(z), 0)
    cols = heatmap_order(np.nan_to_num(z), 1) if len(types) > 2 else list(range(len(types)))
    return {"type": "heatmap", "rows": [top[i] for i in rows], "cols": [types[j] for j in cols],
            "values": [[_r(z[i, j], 3) for j in cols] for i in rows], "scale": "diverging", "zLabel": "log2 fold change",
            "valueText": [[f"{_r(z[i, j], 3)} (padj {_r(pa.iloc[i, j], 2)})" if not math.isnan(z[i, j]) else "not tested" for j in cols] for i in rows],
            "note": "Top 5 genes of each cell type, across cell types (grey: not tested there)."}


# ---- single-cell, code bank v0.11.0 (SC11-SC15) -------------------------------------------------------------------
def _sc_sample_groups(rd: Path) -> dict:
    c = _csv(rd / "SC05_clusters" / "cells.csv.gz", usecols=["sample", "group"], dtype=str)
    return {} if c is None else dict(c.drop_duplicates("sample").itertuples(index=False, name=None))


def _test_ref(rd: Path) -> tuple[str, str]:
    p = _yaml(rd / "params.yaml")
    return str(p.get("test_level") or "test"), str(p.get("reference_level") or "reference")


def sc_velocity_pseudotime(rd: Path, rel: str):
    v = _csv(rd / "SC11_velocity" / "cells_velocity.csv.gz", dtype={"cell": str})
    u = _csv(rd / "SC05_clusters" / "cells.csv.gz", usecols=["cell", "UMAP_1", "UMAP_2"], dtype={"cell": str})
    if v is None or u is None:
        return None
    d = u.merge(v, on="cell")
    if d.empty:
        return None
    d["_all"] = "cells"
    d = _cap(d)
    out = scatter(d, "UMAP_1", "UMAP_2", [("cells", "cells", GREY)], "_all",
                  fields=[("cell type", "cell_type"), ("sample", "sample"), ("pseudotime", "velocity_pseudotime"),
                          ("confidence", "velocity_confidence")],
                  xLabel="UMAP 1", yLabel="UMAP 2", equalAspect=True, colorLabel="velocity pseudotime")
    pt = _num(d.loc[_num(d["UMAP_1"]).notna() & _num(d["UMAP_2"]).notna(), "velocity_pseudotime"])
    out["colorValues"] = [_r(x, 3) for x in pt]
    if pt.isna().any():
        gone = sorted(d.loc[pt[pt.isna()].index, "cell_type"].astype(str).unique())
        out["note"] = (f"Grey: no pseudotime for {pt.isna().sum():,} cells ({', '.join(gone[:4])}): they are not connected to the rest "
                       "of the velocity graph, so scVelo cannot place them on a common time axis.")
    return out


def _lr_label(d: pd.DataFrame) -> pd.Series:
    return d["source"].astype(str) + " -> " + d["target"].astype(str) + ": " + d["ligand_complex"].astype(str) + " - " + d["receptor_complex"].astype(str)


def sc_top_interactions(rd: Path, rel: str):
    g = _csv(rd / "SC12_communication" / "interactions_per_group.csv.gz")
    if g is None or g.empty:
        return None
    g["_l"] = _lr_label(g)
    groups = list(dict.fromkeys(g["group"].astype(str)))
    top = list(dict.fromkeys(g.sort_values("magnitude_rank").groupby("group").head(15)["_l"]))
    rank = g.pivot_table(index="_l", columns="group", values="magnitude_rank", aggfunc="min").reindex(index=top, columns=groups)
    lr = g.pivot_table(index="_l", columns="group", values="lr_means", aggfunc="max").reindex(index=top, columns=groups)
    z = -np.log10(rank.to_numpy(dtype=float).clip(1e-10, 1))
    return {"type": "heatmap", "rows": top, "cols": groups, "values": [[_r(x, 3) for x in row] for row in z], "scale": "sequential",
            "zLabel": "-log10 consensus rank (higher = stronger)",
            "valueText": [[(f"rank {_r(rank.iloc[i, j], 2)}, mean expression {_r(lr.iloc[i, j], 3)}" if not math.isnan(z[i, j]) else "not expressed")
                           for j in range(len(groups))] for i in range(len(top))],
            "note": "The 15 strongest interactions of each group (LIANA consensus). Predictions from expression."}


def sc_interaction_changes(rd: Path, rel: str):
    d = _csv(rd / "SC12_communication" / "interactions_differential.csv")
    if d is None or d.empty or "p" not in d:
        return None
    test, ref = _test_ref(rd)
    d = d.dropna(subset=["p"]).sort_values("p").head(20)
    if d.empty:
        return None
    lab = _lr_label(d).tolist()
    fc = _num(d["log2fc"])
    sig = _truthy(d["significant"]) if "significant" in d else pd.Series(False, index=d.index)
    return {"type": "bar", "orientation": "h", "stacked": True, "categories": lab,
            "series": [{"name": f"stronger in {test}", "color": UP, "values": [_r(x, 3) if x > 0 else 0 for x in fc]},
                       {"name": f"weaker in {test}", "color": DOWN, "values": [_r(x, 3) if x < 0 else 0 for x in fc]}],
            "xLabel": f"log2 fold change of strength, {test} vs {ref}",
            "tooltips": [[f"p {_r(p, 2)}, FDR {_r(q, 2)}" + (" (significant)" if s else "")] for p, q, s in zip(d["p"], d["fdr"], sig)],
            "note": "The 20 interactions with the smallest p; strength per sample, samples as replicates (moderated t-test)."}


def sc_splicing_counts(rd: Path, rel: str):
    s = _json(rd / "SC13_splicing" / "splicing_summary.json")
    cts = s.get("cell_types") or {}
    if not cts:
        return None
    names = list(cts)
    return {"type": "bar", "orientation": "h", "categories": names,
            "series": [{"name": "genes tested", "color": GREY, "values": [cts[k].get("genes_tested", 0) for k in names]},
                       {"name": "with a splicing change", "color": UP, "values": [cts[k].get("n_significant", 0) for k in names]}],
            "xLabel": "genes", "note": s.get("limits")}


def sc_apa_shift(rd: Path, rel: str):
    d = _csv(rd / "SC14_polya_sites" / "apa_genes_all.csv")
    if d is None or d.empty:
        return None
    test, _ = _test_ref(rd)
    d["_y"] = _neglog10(d["p"])
    d["_g"] = np.where(_truthy(d["significant"]), np.where(_num(d["proximal_shift"]) > 0, "short", "long"), "ns")
    groups = [("short", f"shorter 3' ends in {test}", UP), ("long", f"longer 3' ends in {test}", DOWN), ("ns", "no change", GREY)]
    items = [(ct, scatter(g, "proximal_shift", "_y", groups, "_g", label=g["gene"], labelled=10, rank=_num(g["p"]),
                          fields=[("FDR", "FDR"), ("proximal share, reference", "proximal_share_ref"), ("proximal share, test", "proximal_share_test")],
                          xLabel="change in proximal site share (> 0: shorter 3' ends)", yLabel="-log10 p", vLines=[0]))
             for ct, g in d.groupby("cell_type", sort=False)]
    return panels("cell type", items)


def sc_deconvolution(rd: Path, rel: str):
    d = _csv(rd / "SC15_integration" / "deconvolution_proportions.csv")
    if d is None or d.empty:
        return None
    types = list(dict.fromkeys(d["cell_type"].astype(str)))
    w = d.pivot_table(index="sample", columns="cell_type", values="cell_share", aggfunc="first").reindex(columns=types)
    fit = _csv(rd / "SC15_integration" / "deconvolution_fit.csv")
    r = dict(zip(fit["sample"], fit["r"])) if fit is not None else {}
    return {"type": "bar", "categories": w.index.astype(str).tolist(), "stacked": True,
            "series": [{"name": t, "color": colour(i), "values": [_r(100 * v, 3) for v in w[t]]} for i, t in enumerate(types)],
            "yLabel": "% of the bulk sample's cells (estimated)",
            "tooltips": [[f"fit r = {_r(r.get(s), 3)}"] for s in w.index]}


def sc_mofa_variance(rd: Path, rel: str):
    v = _csv(rd / "SC15_integration" / "mofa_variance_explained.csv")
    if v is None or v.empty:
        return None
    layers = [c for c in v.columns if c != "factor"]
    m = v[layers].to_numpy(dtype=float)
    return {"type": "heatmap", "rows": v["factor"].astype(str).tolist(), "cols": layers, "values": [[_r(x, 3) for x in row] for row in m],
            "scale": "sequential", "zLabel": "% variance explained",
            "valueText": [[f"{_r(x, 3)}%" for x in row] for row in m]}


def sc_mofa_factors(rd: Path, rel: str):
    z = _csv(rd / "SC15_integration" / "mofa_factors.csv", dtype={"sample": str})
    if z is None or z.shape[1] < 3:
        return None
    test, ref = _test_ref(rd)
    grp = _sc_sample_groups(rd)
    z["_g"] = z["sample"].map(grp).fillna("")
    f1, f2 = z.columns[1], z.columns[2]
    groups = [(ref, ref, DOWN), (test, test, UP)] + [(g, g, colour(i + 2)) for i, g in enumerate(sorted(set(z["_g"]) - {ref, test}))]
    return scatter(z, f1, f2, groups, "_g", label=z["sample"], labelled=len(z), rank=pd.Series(range(len(z)), index=z.index), label_all=True,
                   xLabel=f1, yLabel=f2)


def sc_doublets(rd: Path, rel: str):
    d = _csv(rd / "SC03_doublets" / "doublets_per_sample.csv")
    if d is None:
        return None
    return {"type": "bar", "categories": d["sample_id"].astype(str).tolist(),
            "series": [{"name": "doublets called", "values": [_r(100 * v, 3) for v in d["doublet_rate"]]},
                       {"name": "expected from the number of cells", "color": GREY, "values": [_r(100 * v, 3) for v in d["expected_rate"]]}],
            "yLabel": "% of cells", "tooltips": [[f"{int(c):,} cells, {int(n):,} doublets"] for c, n in zip(d["cells"], d["doublets"])]}


def sc_pca_elbow(rd: Path, rel: str):
    s = _json(rd / "SC04_normalise_integrate" / "normalise_summary.json")
    v = s.get("variance_explained_pct")
    if not v:
        return None
    v = v if isinstance(v, list) else [v]
    return {"type": "bar", "categories": [f"PC{i + 1}" for i in range(len(v))], "series": [{"name": "% of variance", "values": [_r(x) for x in v]}],
            "yLabel": "% of variance", "compact": True, "note": f"The {len(v)} components used for clustering and the UMAP."}


# ---- code bank v0.9.0 tables: the figures that were images before ------------------------------------------------
def dispersion_plot(run: Path, rel: str):
    d = _csv(run / "04_differential_expression" / "dispersions.csv", dtype={"gene_id": str})
    if d is None or not len(d):
        return None
    de = _de(run)
    sym = dict(zip(de["gene_id"].astype(str), _names(de))) if de is not None else {}
    d = d[_num(d["baseMean"]) > 0]
    x = np.log10(_num(d["baseMean"]))
    out = _truthy(d["outlier"]) if "outlier" in d else pd.Series(False, index=d.index)
    parts = []
    for col, grp in (("dispersion_gene", "gene-wise estimate"), ("dispersion_fit", "fitted trend"), ("dispersion_final", "final (shrunken)")):
        v = _num(d[col])
        parts.append(pd.DataFrame({"x": x, "y": np.log10(v.where(v > 0)), "g": grp, "gene_id": d["gene_id"].astype(str),
                                   "mean": d["baseMean"], "disp": v}))
    parts[2].loc[out.values, "g"] = "outlier (gene-wise kept)"
    fit = parts[1].sort_values("x")                     # a smooth curve: 600 points draw it
    parts[1] = fit.iloc[np.linspace(0, len(fit) - 1, min(600, len(fit))).astype(int)]
    long = pd.concat(parts, ignore_index=True)
    long["name"] = long["gene_id"].map(sym).fillna(long["gene_id"])
    groups = [("final (shrunken)", "final (shrunken)", DOWN), ("outlier (gene-wise kept)", "outlier (gene-wise kept)", "#e69f00"),
              ("fitted trend", "fitted trend", UP), ("gene-wise estimate", "gene-wise estimate", GREY)]
    return scatter(long, "x", "y", groups, "g", label=long["name"], fields=[("mean count", "mean"), ("dispersion", "disp")],
                   xLabel="log10 mean of normalised counts", yLabel="log10 dispersion", radius=1.6,
                   note="DESeq2 shrinks each gene's dispersion (grey) towards the fitted trend (orange); the final values (blue) are "
                        "used in the test. Genes far above the trend keep their own estimate (outliers).")


def _cluster_names(rd: Path) -> dict:
    t = _csv(rd / "SC07_cell_types" / "cell_types_per_cluster.csv", dtype={"cluster": str})
    return dict(zip(t["cluster"].astype(str), t["cell_type"].astype(str))) if t is not None else {}


def sc_markers_dotplot(rd: Path, rel: str):
    d = _csv(rd / "SC06_markers" / "markers_dotplot.csv", dtype={"cluster": str, "gene": str})
    if d is None or not len(d):
        return None
    names = _cluster_names(rd)
    genes = list(dict.fromkeys(d["gene"]))
    clusters = sorted(dict.fromkeys(d["cluster"]), key=lambda c: (len(c), c))
    piv = lambda col: d.pivot_table(index="cluster", columns="gene", values=col, aggfunc="first").reindex(index=clusters, columns=genes)  # noqa: E731
    pct, sc, avg = piv("pct_exp"), piv("avg_exp_scaled"), piv("avg_exp")
    return {"type": "dotgrid", "rows": [f"{c} · {names.get(c, '')}".rstrip(" ·") for c in clusters], "cols": genes,
            "size": [[_r(v, 3) for v in r] for r in pct.to_numpy()], "color": [[_r(v, 3) for v in r] for r in sc.to_numpy()],
            "text": [[f"average expression {_r(a, 3)}" for a in r] for r in avg.to_numpy()],
            "sizeLabel": "% of cells expressing", "colorLabel": "average expression (scaled across clusters)",
            "xLabel": "marker genes (top 3 per cluster)", "yLabel": "cluster · cell type"}


def _cells_qc(rd: Path):
    return _csv(rd / "SC02_cell_qc" / "cells_qc.csv.gz", dtype={"sample": str})


def _box_stats(v: np.ndarray) -> dict:
    q1, med, q3 = np.percentile(v, [25, 50, 75])
    iqr = q3 - q1
    inside = v[(v >= q1 - 1.5 * iqr) & (v <= q3 + 1.5 * iqr)]
    return {"min": _r(inside.min()), "q1": _r(q1), "median": _r(med), "q3": _r(q3), "max": _r(inside.max()), "n": int(len(v))}


def sc_qc_violins(rd: Path, rel: str):
    c = _cells_qc(rd)
    if c is None or not len(c):
        return None
    th = _csv(rd / "SC02_cell_qc" / "qc_thresholds.csv", dtype={"sample_id": str})
    thr = th.set_index("sample_id").to_dict("index") if th is not None and "sample_id" in th else {}
    samples = sorted(c["sample"].unique())
    rng = np.random.default_rng(1)
    items = []
    for col, title, key in (("n_counts", "log10 UMIs per cell", ("min_counts", None)), ("n_genes", "genes per cell", ("min_genes", "max_genes")),
                            ("percent_mt", "% mitochondrial UMIs", (None, "max_mito_pct"))):
        stats, points, notes = [], [], []
        for i, smp in enumerate(samples):
            sub = c[c["sample"] == smp]
            v = _num(sub[col]).dropna().to_numpy()
            if col == "n_counts":
                v = np.log10(np.clip(v, 1, None))
            stats.append(_box_stats(v) if len(v) else None)
            gone = sub[~_truthy(sub["kept"])]
            if len(gone) > 150:
                gone = gone.iloc[rng.choice(len(gone), 150, replace=False)]
            gy = np.log10(np.clip(_num(gone[col]), 1, None)) if col == "n_counts" else _num(gone[col])
            points += [{"category": i, "y": _r(y), "label": f"removed: {why}"} for y, why in zip(gy, gone["removed_for"].fillna(""))]
            t = thr.get(smp, {})
            lim = [f"{lbl} {t[k]:g}" for lbl, k in (("min", key[0]), ("max", key[1])) if k and isinstance(t.get(k), (int, float)) and np.isfinite(t.get(k))]
            notes.append(f"limits: {', '.join(lim)}" if lim else "")
        items.append((title, {"type": "box", "categories": samples, "stats": stats, "points": points, "notes": notes, "yLabel": title}))
    return panels("Measure", items, note="Boxes: every cell before QC; points: cells removed (up to 150 per sample). Limits per sample in the tooltip.")


def sc_qc_scatter(rd: Path, rel: str):
    c = _cells_qc(rd)
    if c is None or not len(c):
        return None
    if len(c) > MAX_POINTS:
        c = c.sample(MAX_POINTS, random_state=1)
    kept = _truthy(c["kept"])
    return {"type": "scatter", "x": [_r(v) for v in np.log10(_num(c["n_counts"]).clip(lower=1))],
            "y": [_r(v) for v in np.log10(_num(c["n_genes"]).clip(lower=1))],
            "group": [0 if k else 1 for k in kept], "groups": [{"name": "kept"}, {"name": "removed"}],
            "colorValues": [_r(v, 3) for v in _num(c["percent_mt"])], "colorLabel": "% mitochondrial",
            "fields": [{"name": "sample", "values": c["sample"].astype(str).tolist()},
                       {"name": "UMIs", "values": [int(v) for v in c["n_counts"]]}, {"name": "genes", "values": [int(v) for v in c["n_genes"]]},
                       {"name": "% mito", "values": [_r(v, 3) for v in c["percent_mt"]]},
                       {"name": "removed for", "values": c["removed_for"].fillna("").astype(str).tolist()}],
            "xLabel": "log10 UMIs per cell", "yLabel": "log10 genes per cell", "radius": 1.6, "noBackground": True,
            "note": "Each dot is a cell before QC, coloured by % mitochondrial UMIs. Hide 'kept' or 'removed' in the legend."}


def sc_pca_elbow2(rd: Path, rel: str):
    v = _csv(rd / "SC04_normalise_integrate" / "pca_variance.csv")
    if v is None or not len(v):
        return sc_pca_elbow(rd, rel)
    used = _truthy(v["used"]) if "used" in v else pd.Series(True, index=v.index)
    return {"type": "bar", "categories": v["PC"].astype(str).tolist(), "series": [{"name": "% of variance", "values": [_r(x) for x in v["percent_variance"]]}],
            "categoryColors": ["#0072b2" if u else GREY for u in used], "compact": True, "yLabel": "% of variance",
            "legendItems": [{"name": "used for clusters and UMAP", "color": "#0072b2"}, {"name": "not used", "color": GREY}]}


# ---- registry ------------------------------------------------------------------------------------------------
BUILDERS: list[tuple[str, Callable]] = [
    (r"^02_qc/library_sizes\.png$", library_sizes),
    (r"^02_qc/detected_genes\.png$", detected_genes),
    (r"^02_qc/logcpm_boxplot\.png$", logcpm_boxplot),
    (r"^02_qc/logcpm_density\.png$", logcpm_density),
    (r"^03_exploratory/pca_(plot|by_.+)\.png$", pca_plot),
    (r"^03_exploratory/pca_scree\.png$", pca_scree),
    (r"^03_exploratory/sample_distance_heatmap\.png$", sample_distance_heatmap),
    (r"^05_de_plots/volcano_plot\.png$", de_volcano),
    (r"^05_de_plots/ma_plot\.png$", de_ma),
    (r"^05_de_plots/pvalue_histogram\.png$", pvalue_histogram),
    (r"^05_de_plots/heatmap_top_degs\.png$", heatmap_top_degs),
    (r"^06_enrichment/[^/]+/gsea_barplot\.png$", gsea_barplot),
    (r"^06_enrichment/[^/]+/ora_(up|down)_dotplot\.png$", ora_dotplot),
    (r"^S03_splicing_enrichment/[^/]+/ora_.+_dotplot\.png$", ora_dotplot),
    (r"^S02_splicing_results/event_counts\.png$", rmats_event_counts),
    (r"^S02_splicing_results/dpsi_volcano\.png$", rmats_volcano),
    (r"^S02_splicing_results/psi_scatter\.png$", rmats_psi_scatter),
    (r"^S02_splicing_results/dpsi_distribution\.png$", rmats_dpsi_distribution),
    (r"^S02_splicing_results/splicing_vs_expression\.png$", splicing_vs_expression),
    (r"^S02_splicing_results/top_events_heatmap\.png$", rmats_top_events_heatmap),
    (r"^SU03_suppa_diffsplice/event_counts\.png$", suppa_event_counts),
    (r"^SU03_suppa_diffsplice/dpsi_volcano\.png$", suppa_volcano),
    (r"^SU03_suppa_diffsplice/psi_scatter\.png$", suppa_psi_scatter),
    (r"^SU04_suppa_vs_rmats/suppa_vs_rmats_dpsi\.png$", suppa_vs_rmats),
    (r"^MJ05_majiq_results/lsv_volcano\.png$", majiq_volcano),
    (r"^MJ05_majiq_results/event_types\.png$", majiq_event_types),
    (r"^I02_differential_isoform_expression/dei_volcano\.png$", dei_volcano),
    (r"^I02_differential_isoform_expression/dei_ma_plot\.png$", dei_ma),
    (r"^I03_differential_isoform_usage/dui_volcano\.png$", dui_volcano),
    (r"^I03_differential_isoform_usage/dui_top_genes_usage\.png$", dui_top_genes_usage),
    (r"^C02_compare_genes/[^/]+/fc_scatter\.png$", fc_scatter),
    (r"^C02_compare_genes/[^/]+/overlap_matrix\.png$", overlap_matrix),
    (r"^C02_compare_genes/correlation_heatmap\.png$", correlation_heatmap),
    (r"^C02_compare_genes/intersections\.png$", intersections),
    (r"^C03_rrho/[^/]+/rrho_map\.png$", rrho_map),
    (r"^C04_compare_pathways/[^/]+/nes_heatmap\.png$", nes_heatmap),
    (r"^C04_compare_pathways/[^/]+/[^/]+/nes_scatter\.png$", nes_scatter),
    (r"^SC0[57]_[a-z_]+/umap_[a-z_]+\.png$", sc_umap),
    (r"^SC08_composition/composition\.png$", sc_composition),
    (r"^SC09_pseudobulk_de/de_genes_per_cell_type\.png$", sc_de_genes),
    (r"^SC09_pseudobulk_de/top_genes_heatmap\.png$", sc_top_genes_heatmap),
    (r"^SC03_doublets/doublet_rates\.png$", sc_doublets),
    (r"^SC11_velocity/velocity_pseudotime\.png$", sc_velocity_pseudotime),
    (r"^SC12_communication/top_interactions\.png$", sc_top_interactions),
    (r"^SC12_communication/interaction_changes\.png$", sc_interaction_changes),
    (r"^SC13_splicing/junctions_per_cell_type\.png$", sc_splicing_counts),
    (r"^SC14_polya_sites/apa_proximal_shift\.png$", sc_apa_shift),
    (r"^SC15_integration/deconvolution\.png$", sc_deconvolution),
    (r"^SC15_integration/mofa_variance\.png$", sc_mofa_variance),
    (r"^SC15_integration/mofa_factors\.png$", sc_mofa_factors),
    (r"^SC04_normalise_integrate/pca_elbow\.png$", sc_pca_elbow2),
    (r"^04_differential_expression/dispersion_plot\.png$", dispersion_plot),
    (r"^SC06_markers/markers_dotplot\.png$", sc_markers_dotplot),
    (r"^SC02_cell_qc/qc_violins\.png$", sc_qc_violins),
    (r"^SC02_cell_qc/qc_scatter\.png$", sc_qc_scatter),
]


def builder_for(rel: str) -> Callable | None:
    rel = rel.replace("\\", "/").lstrip("/")
    return next((b for pat, b in BUILDERS if re.search(pat, rel)), None)


def spec(base: Path, rel: str) -> dict:
    """{"spec": chart} or {"spec": None, "reason": ...}; never raises for missing or odd data."""
    if ".." in Path(rel).parts:
        return {"spec": None, "reason": "bad path"}
    b = builder_for(rel)
    if b is None:
        return {"spec": None, "reason": "This figure has no interactive version (it is drawn from R objects)."}
    try:
        s = b(base, rel)
    except Exception as e:  # noqa: BLE001  -- an odd table must not break the page: the image is still there
        return {"spec": None, "reason": f"Could not read the data behind this figure ({type(e).__name__})."}
    return {"spec": clean(s)} if s else {"spec": None, "reason": "The data behind this figure is not in the results."}


# ---- New figures (not drawn by the code bank): built on request, some for a gene or gene set the user picks --------
def _norm_counts(run: Path):
    p = run / "04_differential_expression" / "normalized_counts.csv"
    return _cached_csv(str(p), p.stat().st_mtime) if p.exists() else None


from functools import lru_cache  # noqa: E402


@lru_cache(maxsize=4)
def _cached_csv(path: str, mtime: float):
    return pd.read_csv(path, low_memory=False, dtype={"gene_id": str, "gene_symbol": str})


def _find_gene(df: pd.DataFrame, gene: str) -> pd.DataFrame:
    g = gene.strip().lower()
    hit = df[df["gene_id"].astype(str).str.lower() == g]
    if not len(hit) and "gene_symbol" in df:
        hit = df[df["gene_symbol"].astype(str).str.lower() == g]
    return hit


def _sample_groups(run: Path) -> tuple[dict, list[str]]:
    p = _params(run)
    meta = _sample_meta(run)
    cond = p.get("condition")
    if meta is None or cond not in meta.columns:
        return {}, []
    grp = {str(k): str(v) for k, v in meta[cond].items()}
    order = [str(p.get("reference_level")), str(p.get("test_level"))]
    order = [o for o in order if o in grp.values()] + sorted(set(grp.values()) - set(order))
    return grp, order


def viz_gene_counts(run: Path, gene: str = ""):
    nc = _norm_counts(run)
    if nc is None or not gene.strip():
        return None
    hit = _find_gene(nc, gene)
    if not len(hit):
        return {"type": "message", "text": f"{gene} is not among the tested genes (it may have too few reads, or another name)."}
    row = hit.iloc[0]
    grp, order = _sample_groups(run)
    samples = [c for c in nc.columns if c not in ("gene_id", "gene_symbol")]
    vals = {s: float(row[s]) for s in samples}
    stats, points = [], []
    for i, g in enumerate(order):
        v = np.array([vals[s] for s in samples if grp.get(s) == g])
        stats.append(_box_stats(v) if len(v) else None)
        points += [{"category": i, "y": _r(vals[s]), "label": s} for s in samples if grp.get(s) == g]
    de = _de(run)
    note = ""
    if de is not None:
        r = de[de["gene_id"].astype(str) == str(row["gene_id"])]
        if len(r):
            r = r.iloc[0]
            note = f"log2 fold change {_r(r['log2FoldChange'], 3)}, adjusted p {_r(r['padj'], 3)} ({r.get('direction') or 'not significant'})."
    name = row.get("gene_symbol") if isinstance(row.get("gene_symbol"), str) and row.get("gene_symbol") else row["gene_id"]
    return {"type": "box", "categories": order, "stats": stats, "points": points, "colorGroups": order,
            "yLabel": f"{name}: normalised counts", "title": str(name),
            "note": f"{name} ({row['gene_id']}). Each point is a sample (DESeq2 size-factor normalised counts). {note}"}


def viz_sample_correlation(run: Path, **_):
    c = _csv(run / "03_exploratory" / "sample_correlation.csv", dtype={"sample_id": str})
    if c is None:
        return None
    c = c.set_index(c.columns[0])
    m = c.apply(pd.to_numeric, errors="coerce").to_numpy()
    from scipy.cluster.hierarchy import leaves_list, linkage
    from scipy.spatial.distance import squareform
    order = [int(i) for i in leaves_list(linkage(squareform(np.clip(1 - m, 0, None), checks=False), "average"))] if len(m) >= 3 else list(range(len(m)))
    s = [str(c.index[i]) for i in order]
    m = m[np.ix_(order, order)]
    return {"type": "heatmap", "rows": s, "cols": s, "values": [[_r(x, 4) for x in r] for r in m], "scale": "sequential",
            "zLabel": "Pearson correlation (VST, all genes)", "colAnnotations": _annotations(run, s),
            "note": "Higher = more similar. Samples of the same group should correlate best with each other."}


def viz_pca_loadings(run: Path, **_):
    ld = _csv(run / "03_exploratory" / "pca_loadings.csv", dtype={"gene_id": str})
    if ld is None:
        return None
    de = _de(run)
    sym = dict(zip(de["gene_id"].astype(str), _names(de))) if de is not None else {}
    var = _csv(run / "03_exploratory" / "pca_variance.csv")
    pct = dict(zip(var["PC"], var["percent_variance"])) if var is not None else {}
    items = []
    for pc in dict.fromkeys(ld["PC"]):
        d = ld[ld["PC"] == pc].sort_values("loading", ascending=False)
        items.append((f"{pc} ({pct.get(pc, '?')}% of variance)", {
            "type": "bar", "orientation": "h", "categories": [sym.get(g, g) for g in d["gene_id"]],
            "series": [{"name": "loading", "values": [_r(v) for v in d["loading"]]}],
            "categoryColors": [UP if v > 0 else DOWN for v in d["loading"]], "xLabel": f"loading on {pc}",
            "tooltips": [[g] for g in d["gene_id"]]}))
    return panels("Component", items, note="The 30 genes that weigh most on each component; the sign says which side of the PCA the gene pulls samples to.")


def _ranks(run: Path):
    return _csv(run / "06_enrichment" / "gsea_ranks.csv", dtype={"gene": str})


def viz_gsea_running(run: Path, folder: str = "", pathway: str = ""):
    rk = _ranks(run)
    sets = _json(run / "06_enrichment" / folder / "gene_sets_significant.json") if folder and "/" not in folder and ".." not in folder else {}
    if rk is None or not pathway:
        return None
    members = sets.get(pathway)
    if members is None:
        return {"type": "message", "text": "The gene list for this pathway is not saved (code bank v0.9.0 saves it for significant gene sets)."}
    members = set([members] if isinstance(members, str) else members)
    genes = rk["gene"].astype(str).to_numpy()
    stat = _num(rk["stat"]).to_numpy()
    hit = np.isin(genes, list(members))
    n, nh = len(genes), int(hit.sum())
    if nh == 0 or nh == n:
        return None
    w = np.abs(stat) * hit
    run_es = np.cumsum(np.where(hit, w / w.sum(), -1.0 / (n - nh)))
    keep = np.unique(np.concatenate([np.linspace(0, n - 1, 1500).astype(int), np.where(hit)[0], [int(np.argmax(np.abs(run_es)))]]))
    g = _csv(run / "06_enrichment" / folder / "gsea.csv")
    info = g[g["pathway"] == pathway].iloc[0] if g is not None and (g["pathway"] == pathway).any() else None
    _, _, test, ref = _de_rule(run)
    return {"type": "line", "series": [{"name": "running enrichment score", "x": [int(i + 1) for i in keep], "y": [_r(v) for v in run_es[keep]]}],
            "rug": [int(i + 1) for i in np.where(hit)[0]], "rugLabels": [str(x) for x in genes[hit]], "refLines": [0],
            "xLabel": f"genes ranked by DESeq2's statistic (left: higher in {test}; right: higher in {ref})", "yLabel": "running enrichment score",
            "title": _pretty_path(pathway, 80),
            "note": (f"{_pretty_path(pathway, 80)}: NES {_r(info['NES'], 3)}, adjusted p {_r(info['padj'], 3)}, {nh} of its genes in the ranked list. "
                     if info is not None else f"{nh} genes of the set in the ranked list. ")
                    + "Ticks: where the set's genes fall in the ranking. A peak on the left means the set is higher in " + test + "."}


def viz_pathway_genes(run: Path, folder: str = "", kind: str = "gsea"):
    if not folder or "/" in folder or ".." in folder or kind not in ("gsea", "ora_up", "ora_down"):
        return None
    t = _csv(run / "06_enrichment" / folder / f"{kind}.csv")
    de = _de(run)
    if t is None or de is None or not len(t):
        return None
    cut = _enrich_cut(run)
    t = t[_num(t["padj"]) < cut].sort_values("padj").head(15)
    if not len(t):
        return {"type": "message", "text": "No significant pathways for this choice."}
    col = "leading_edge_genes" if kind == "gsea" else "overlap_genes"
    members = {pw: [x for x in re.split(r"[;,/ ]+", str(gs or "")) if x and x != "nan"] for pw, gs in zip(t["pathway"], t[col])}
    lfc = dict(zip(_names(de), _num(de["log2FoldChange"])))
    freq: dict[str, int] = {}
    for gs in members.values():
        for g in gs:
            freq[g] = freq.get(g, 0) + 1
    genes = sorted(freq, key=lambda g: (-freq[g], -abs(lfc.get(g, 0) or 0)))[:40]
    genes.sort(key=lambda g: -(lfc.get(g, 0) or 0))
    vals = [[(_r(lfc.get(g), 3) if g in set(members[pw]) else None) for g in genes] for pw in t["pathway"]]
    return {"type": "heatmap", "rows": [_pretty_path(p, 45) for p in t["pathway"]], "cols": genes, "values": vals, "scale": "diverging",
            "zLabel": "log2 fold change (genes in the pathway)", "compactCells": True,
            "note": "Which genes drive each pathway: coloured where the gene is in the pathway's "
                    + ("leading edge" if kind == "gsea" else "overlap") + " (the 40 genes shared most often). Grey: not in that pathway."}


def viz_custom_heatmap(run: Path, genes: str = ""):
    names = [g for g in re.split(r"[\s,;]+", genes) if g][:80]
    de, v = _de(run), _vst(run)
    if not names or de is None or v is None:
        return None
    idx, missing = [], []
    for n in names:
        h = _find_gene(de, n)
        h = h[h["gene_id"].isin(v.index)]
        (idx.append(h.index[0]) if len(h) else missing.append(n))
    if len(idx) < 1:
        return {"type": "message", "text": "None of these genes were tested: " + ", ".join(missing)}
    sel = de.loc[idx]
    m = v.loc[sel["gene_id"]].to_numpy(dtype=float)
    sd = m.std(axis=1, ddof=1, keepdims=True)
    z = np.where(sd > 0, (m - m.mean(axis=1, keepdims=True)) / np.where(sd > 0, sd, 1), 0.0)
    rows = heatmap_order(z, 0) if len(z) > 2 else list(range(len(z)))
    ann = _annotations(run, [str(c) for c in v.columns])
    cond = ann[0]["values"] if ann else [""] * v.shape[1]
    cols = sorted(range(v.shape[1]), key=lambda j: (cond[j], j))
    nm = _names(sel).tolist()
    return {"type": "heatmap", "rows": [nm[i] for i in rows], "cols": [str(v.columns[j]) for j in cols],
            "values": [[_r(z[i, j], 3) for j in cols] for i in rows], "scale": "diverging", "zLabel": "z-score of VST expression",
            "colAnnotations": [{"name": a["name"], "values": [a["values"][j] for j in cols]} for a in ann],
            "rowTooltips": [[f"log2FC {_r(sel['log2FoldChange'].iloc[i], 3)}", f"padj {_r(sel['padj'].iloc[i], 3)}"] for i in rows],
            "note": ("Not found: " + ", ".join(missing) + ". " if missing else "") + "Each row scaled to mean 0, SD 1 across samples."}


# single-cell
def _sc_cells(rd: Path):
    from . import plots
    p = rd / "SC05_clusters" / "cells.csv.gz"
    if not p.exists():
        return None, None
    cells, _ = plots._cells(str(p), p.stat().st_mtime)
    names = _cluster_names(rd)
    return cells, names


def viz_gene_umap(rd: Path, gene: str = ""):
    from . import plots
    ex = plots.expression(rd)
    cells, names = _sc_cells(rd)
    if ex is None:
        return {"type": "message", "text": "This analysis has no saved expression (code bank v0.9.0 saves it; rerun to look up genes)."}
    if cells is None or not gene.strip():
        return None
    g = ex.find(gene)
    if g is None:
        return {"type": "message", "text": f"{gene} is not in this dataset (check the spelling: human genes are usually upper case)."}
    vals = ex.values(g)
    idx = np.array([ex.cell_index.get(c["cell"], -1) for c in cells])
    v = np.where(idx >= 0, vals[np.clip(idx, 0, None)], np.nan)
    ct = [names.get(c["cluster"], "") for c in cells]
    pct = 100 * float(np.mean(v[~np.isnan(v)] > 0))
    return {"type": "scatter", "x": [_r(float(c["UMAP_1"])) for c in cells], "y": [_r(float(c["UMAP_2"])) for c in cells],
            "group": [0] * len(cells), "groups": [{"name": f"{g} ({pct:.0f}% of cells express it)", "color": "#0072b2"}],
            "colorValues": [None if np.isnan(x) else _r(float(x), 3) for x in v], "colorLabel": f"{g} expression",
            "fields": [{"name": "cell type", "values": ct}, {"name": "cluster", "values": [c["cluster"] for c in cells]},
                       {"name": "sample", "values": [c["sample"] for c in cells]}, {"name": g, "values": [None if np.isnan(x) else _r(float(x), 3) for x in v]}],
            "equalAspect": True, "radius": 1.5, "noBackground": True, "xLabel": "UMAP 1", "yLabel": "UMAP 2", "title": g}


def viz_gene_violin(rd: Path, gene: str = ""):
    from . import plots
    ex = plots.expression(rd)
    cells, names = _sc_cells(rd)
    if ex is None or cells is None or not gene.strip():
        return None
    g = ex.find(gene)
    if g is None:
        return {"type": "message", "text": f"{gene} is not in this dataset."}
    vals = ex.values(g)
    by: dict[str, list] = {}
    grp_by: dict[str, list] = {}
    for c in cells:
        i = ex.cell_index.get(c["cell"])
        if i is None:
            continue
        t = names.get(c["cluster"], c["cluster"])
        by.setdefault(t, []).append(vals[i])
        grp_by.setdefault(f"{t} · {c['group']}", []).append(vals[i])
    groups = sorted({k.split(" · ")[-1] for k in grp_by})
    cats = [f"{t} · {gr}" for t in sorted(by, key=lambda t: -np.mean(by[t])) for gr in groups if f"{t} · {gr}" in grp_by]
    stats, notes = [], []
    for k in cats:
        v = np.array(grp_by[k])
        stats.append(_box_stats(v))
        notes.append(f"{100 * float(np.mean(v > 0)):.0f}% of {len(v):,} cells express it; mean {np.mean(v):.2f}")
    return {"type": "box", "categories": cats, "stats": stats, "notes": notes, "colorGroups": [k.split(" · ")[-1] for k in cats],
            "yLabel": f"{g} expression (log-normalised)", "title": g,
            "note": "Per cell type and group, over every cell (zeros included). The pseudobulk test per cell type is on the Genes per cell type tab."}


def viz_proportions_box(rd: Path, **_):
    pr = _csv(rd / "SC08_composition" / "proportions.csv")
    if pr is None or "group" not in pr:
        return None
    types = [c for c in pr.columns if c not in ("sample_id", "group")]
    groups = list(dict.fromkeys(pr["group"].astype(str)))
    cats, stats, points, cg = [], [], [], []
    for t in sorted(types, key=lambda t: -pr[t].mean()):
        for g in groups:
            sub = pr[pr["group"].astype(str) == g]
            v = 100 * _num(sub[t]).to_numpy()
            cats.append(f"{t} · {g}"); cg.append(g); stats.append(_box_stats(v))
            points += [{"category": len(cats) - 1, "y": _r(x), "label": s} for x, s in zip(v, sub["sample_id"])]
    return {"type": "box", "categories": cats, "stats": stats, "points": points, "colorGroups": cg, "yLabel": "% of the sample's cells",
            "note": "Each point is a sample. The composition test (propeller) is in the table above."}


def viz_pseudobulk_pca(rd: Path, **_):
    d = _csv(rd / "SC09_pseudobulk_de" / "pseudobulk_pca.csv", dtype={"sample_id": str})
    if d is None or not len(d):
        return None
    items = []
    for ct in dict.fromkeys(d["cell_type"]):
        x = d[d["cell_type"] == ct]
        levels = list(dict.fromkeys(x["group"].astype(str)))
        x = x.assign(_g=x["group"].astype(str))
        sp = scatter(x, "PC1", "PC2", [(lv, lv, colour(i)) for i, lv in enumerate(levels)], "_g", label=x["sample_id"].astype(str),
                     labelled=len(x), rank=pd.Series(range(len(x)), index=x.index), label_all=True, radius=6, noBackground=True,
                     xLabel=f"PC1 ({x['pct_PC1'].iloc[0]}% of variance)", yLabel=f"PC2 ({x['pct_PC2'].iloc[0]}% of variance)")
        items.append((ct, sp))
    return panels("Cell type", items, note="Samples on a PCA of each cell type's pseudobulk profiles (VST, top 500 genes): do the groups separate?")


def viz_volcano_grid(rd: Path, **_):
    d = _csv(rd / "SC09_pseudobulk_de" / "pseudobulk_de_all.csv", dtype={"gene": str})
    if d is None or not len(d):
        return None
    test = str(_mparams(rd).get("test_level") or "test")
    pb = _json(rd / "SC09_pseudobulk_de" / "pseudobulk_summary.json")
    rule = cutoffs_of(pb.get("significance_rule"))
    items = []
    for ct in dict.fromkeys(d["cell_type"]):
        x = d[(d["cell_type"] == ct) & _num(d["padj"]).notna()].copy()
        x["_d"] = x["direction"].where(x["direction"].isin(["up", "down"]), "")
        ns = x[x["_d"] == ""]
        if len(ns) > 2500:
            x = pd.concat([x[x["_d"] != ""], ns.sample(2500, random_state=1)])
        x["_y"] = _neglog10(x["padj"])
        items.append((ct, scatter(x, "log2FoldChange", "_y", _de_groups(test), "_d", label=x["gene"].astype(str),
                                  fields=[("log2FC", "log2FoldChange"), ("padj", "padj")], labelled=5, rank=_num(x["padj"]),
                                  xLabel="log2 fold change", yLabel="−log10 padj", vLines=[-rule[1], rule[1]] if rule[1] > 0 else [],
                                  hLines=[-math.log10(rule[0])], radius=1.8, height=260)))
    return {"type": "grid", "items": [{"name": n, "spec": s} for n, s in items],
            "note": f"One volcano per cell type, same rule ({pb.get('significance_rule', '')}). Not significant genes subsampled to 2,500 per panel."}


def cutoffs_of(rule):
    from .plots import cutoffs
    c = cutoffs(rule)
    return c["padj_cutoff"], c["log2fc_cutoff"]


VIZ = {
    "bulk": {"gene_counts": viz_gene_counts, "sample_correlation": viz_sample_correlation, "pca_loadings": viz_pca_loadings,
             "gsea_running": viz_gsea_running, "pathway_genes": viz_pathway_genes, "custom_heatmap": viz_custom_heatmap},
    "sc": {"gene_umap": viz_gene_umap, "gene_violin": viz_gene_violin, "proportions_box": viz_proportions_box,
           "pseudobulk_pca": viz_pseudobulk_pca, "volcano_grid": viz_volcano_grid},
}


def viz(kind: str, base: Path, name: str, params: dict) -> dict:
    fn = VIZ.get(kind, {}).get(name)
    if fn is None:
        return {"spec": None, "reason": "Unknown figure."}
    params = {k: str(v)[:2000] for k, v in params.items() if k in fn.__code__.co_varnames}
    try:
        s = fn(base, **params)
    except Exception as e:  # noqa: BLE001
        return {"spec": None, "reason": f"Could not draw this figure ({type(e).__name__})."}
    return {"spec": clean(s)} if s else {"spec": None, "reason": "The data for this figure is not in the results (older code bank?)."}

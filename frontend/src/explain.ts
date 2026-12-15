import type { ChartSpec } from "./components/Chart";

// A compact, plain-text summary of what a chart shows, for the "Explain" button: PoleStarAI explains the figure from
// this summary (axes, groups, the labelled or most extreme points with their numbers), so its answer can only use
// numbers that are on the screen.

const n = (v: number | null | undefined) =>
  v === null || v === undefined || !Number.isFinite(v) ? "NA" : Math.abs(v) !== 0 && (Math.abs(v) < 1e-3 || Math.abs(v) >= 1e5) ? v.toExponential(2) : String(Number(v.toPrecision(3)));

export function summarizeChart(spec: ChartSpec, depth = 0): string {
  const head = [spec.title && `Title: ${spec.title}`, spec.xLabel && `x axis: ${spec.xLabel}`, spec.yLabel && `y axis: ${spec.yLabel}`,
    spec.note && `Note: ${spec.note}`].filter(Boolean) as string[];
  const out: string[] = [...head];
  switch (spec.type) {
    case "scatter": {
      const N = spec.x.length;
      const counts = spec.groups.map((g, i) => `${g.name}: ${spec.group.filter((x) => x === i).length}`);
      out.push(`Scatter plot of ${N} points. Groups: ${counts.join("; ")}.`);
      const xs = spec.x.filter((v): v is number => v !== null), ys = spec.y.filter((v): v is number => v !== null);
      if (xs.length) out.push(`x from ${n(Math.min(...xs))} to ${n(Math.max(...xs))}; y from ${n(Math.min(...ys))} to ${n(Math.max(...ys))}.`);
      if (spec.hLines?.length) out.push(`Horizontal line(s) at y = ${spec.hLines.map(n).join(", ")}.`);
      if (spec.vLines?.length) out.push(`Vertical line(s) at x = ${spec.vLines.map(n).join(", ")}.`);
      let idx = spec.labelled?.length ? spec.labelled : [];
      if (!idx.length && spec.label) {
        idx = spec.x.map((_, i) => i).filter((i) => spec.y[i] !== null)
          .sort((a, b) => Math.abs(spec.y[b] ?? 0) + Math.abs(spec.x[b] ?? 0) - Math.abs(spec.y[a] ?? 0) - Math.abs(spec.x[a] ?? 0)).slice(0, 12);
      }
      if (idx.length && spec.label) {
        out.push("Points of note (label: x, y, group):");
        for (const i of idx.slice(0, 15)) out.push(`- ${spec.label[i]}: ${n(spec.x[i])}, ${n(spec.y[i])}, ${spec.groups[spec.group[i]]?.name ?? ""}`);
      }
      if (spec.colorLabel) out.push(`Points are coloured by ${spec.colorLabel}.`);
      break;
    }
    case "bar": {
      out.push(`Bar chart (${spec.orientation === "h" ? "horizontal" : "vertical"}), ${spec.categories.length} categories, series: ${spec.series.map((s) => s.name).join(", ")}.`);
      spec.categories.slice(0, 25).forEach((c, i) => out.push(`- ${c}: ${spec.series.map((s) => `${spec.series.length > 1 ? s.name + " " : ""}${n(s.values[i])}`).join("; ")}`));
      if (spec.categories.length > 25) out.push(`(and ${spec.categories.length - 25} more categories)`);
      break;
    }
    case "heatmap": {
      out.push(`Heatmap of ${spec.rows.length} rows x ${spec.cols.length} columns; colour = ${spec.zLabel} (${spec.scale}).`);
      out.push(`Rows: ${spec.rows.slice(0, 30).join(", ")}${spec.rows.length > 30 ? ", ..." : ""}. Columns: ${spec.cols.slice(0, 20).join(", ")}${spec.cols.length > 20 ? ", ..." : ""}.`);
      const cells: [number, string, string][] = [];
      spec.values.forEach((row, i) => row.forEach((v, j) => { if (v !== null && Number.isFinite(v)) cells.push([v, spec.rows[i], spec.cols[j]]); }));
      cells.sort((a, b) => Math.abs(b[0]) - Math.abs(a[0]));
      if (cells.length) out.push("Strongest cells: " + cells.slice(0, 10).map(([v, r, c]) => `${r} / ${c}: ${n(v)}`).join("; ") + ".");
      break;
    }
    case "box":
      out.push(`Box plots of ${spec.categories.length} categories (median [first-third quartile]):`);
      spec.categories.slice(0, 25).forEach((c, i) => { const s = spec.stats[i]; out.push(`- ${c}: ${s ? `${n(s.median)} [${n(s.q1)}-${n(s.q3)}]${s.n ? `, n=${s.n}` : ""}` : "no data"}`); });
      break;
    case "line":
      out.push(`Line chart with ${spec.series.length} series:`);
      spec.series.slice(0, 12).forEach((s) => {
        const ys = s.y.filter(Number.isFinite);
        out.push(`- ${s.name}: ${s.x.length} points, y from ${n(Math.min(...ys))} to ${n(Math.max(...ys))}`);
      });
      break;
    case "dotgrid":
    case "dot": {
      const rows = spec.rows;
      out.push(`Dot plot; dot size = ${spec.sizeLabel}, colour = ${spec.colorLabel}. Rows: ${rows.slice(0, 30).join(", ")}${rows.length > 30 ? ", ..." : ""}.`);
      if (spec.type === "dotgrid") out.push(`Columns: ${spec.cols.slice(0, 20).join(", ")}.`);
      break;
    }
    case "panels":
    case "grid": {
      const items = spec.type === "panels" ? spec.panels : spec.items;
      out.push(`${items.length} panels: ${items.map((p) => p.name).join(", ")}.`);
      if (depth < 1) items.slice(0, 4).forEach((p) => out.push(`Panel "${p.name}":\n${summarizeChart(p.spec, depth + 1)}`));
      break;
    }
    case "umap":
      out.push(`UMAP of cells coloured by ${spec.colourBy}.`);
      break;
    case "message":
      out.push(spec.text);
      break;
  }
  return out.join("\n").slice(0, 4000);
}

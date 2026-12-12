import { useEffect, useState } from "react";
import { api, fileUrl, type Results } from "../api";
import { Notice } from "./common";
import { fmtNum, fmtP } from "../format";
import { useSort } from "./SortTable";
import { FigureCard, VizCard } from "./FigureCard";

type Kind = "gsea" | "ora_up" | "ora_down";

export default function PathwaysTab({ jobId, r }: { jobId: string; r: Results }) {
  const en = r.enrichment;
  const p = r.resolved_params;
  const collections = Object.entries(en?.collections ?? {});
  const [collection, setCollection] = useState(collections[0]?.[0] ?? "");
  const [kind, setKind] = useState<Kind>("gsea");
  const [rows, setRows] = useState<Record<string, string>[]>([]);
  const [figure, setFigure] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [pick, setPick] = useState("");
  const folder = en?.collections?.[collection]?.folder;

  useEffect(() => {
    if (!folder) return;
    setError(null);
    api.enrichment(jobId, folder, kind)
      .then((d) => { setRows(d.rows); setFigure(d.figure); })
      .catch((e) => { setRows([]); setFigure(null); setError((e as Error).message); });
  }, [jobId, folder, kind]);

  if (!en || en.status !== "done") {
    return <Notice kind="warning">Pathway analysis was not run: {en?.reason ?? "no enrichment results in this run."}</Notice>;
  }
  const cutoff = 0.05;
  const significant = rows.filter((x) => Number(x.padj) < cutoff);
  const gseaSig = kind === "gsea" ? significant.map((x) => x.pathway) : [];
  const chosen = gseaSig.includes(pick) ? pick : gseaSig[0] ?? "";

  return (
    <section className="card">
      <h2>Pathway enrichment</h2>
      <p className="muted small">
        <strong>GSEA</strong> uses all tested genes ranked from most higher to most lower in {p.test_level}; a positive NES means
        the pathway's genes tend to be higher in {p.test_level}. <strong>Over-representation</strong> asks whether a pathway has
        more significant genes than expected by chance, separately for genes higher and lower in {p.test_level}.
      </p>
      <div className="row" style={{ marginBottom: 12 }}>
        <select value={collection} onChange={(e) => setCollection(e.target.value)} style={{ maxWidth: 260 }} aria-label="Gene-set collection">
          {collections.map(([k, c]) => <option key={k} value={k}>{k} ({c.source})</option>)}
        </select>
        <select value={kind} onChange={(e) => setKind(e.target.value as Kind)} style={{ maxWidth: 300 }} aria-label="Analysis">
          <option value="gsea">GSEA (all genes)</option>
          <option value="ora_up">Over-representation: genes higher in {p.test_level}</option>
          <option value="ora_down">Over-representation: genes lower in {p.test_level}</option>
        </select>
        <span className="muted small">{significant.length} pathways with adjusted p &lt; {cutoff}</span>
      </div>
      {error && <Notice kind="warning">No results for this choice (for example, too few significant genes).</Notice>}
      {figure && (
        <FigureCard key={figure} f={{ key: figure, title: kind === "gsea" ? "GSEA: normalised enrichment scores" : "Over-representation",
          png: fileUrl(jobId, figure), download: fileUrl(jobId, figure, true) }} />
      )}
      {folder && significant.length > 0 && (
        <div className="figure-cards" style={{ marginTop: 12 }}>
          {kind === "gsea" && chosen && (
            <VizCard name="gsea_running" url={`/api/runs/${jobId}/viz/gsea_running`} params={{ folder, pathway: chosen }}
              title="GSEA running score"
              controls={<select value={chosen} onChange={(e) => setPick(e.target.value)} aria-label="Pathway" style={{ maxWidth: 260 }}>
                {gseaSig.map((x) => <option key={x} value={x}>{x.replace(/_/g, " ")}</option>)}</select>} />
          )}
          <VizCard name="pathway_genes" url={`/api/runs/${jobId}/viz/pathway_genes`} params={{ folder, kind }}
            title="Pathways and their genes" caption="log2 fold change of the genes behind each significant pathway (the 15 strongest)." />
        </div>
      )}
      {rows.length > 0 && <PathwayTable rows={rows} kind={kind} />}
    </section>
  );
}

type PathRow = Record<string, string>;
function PathwayTable({ rows, kind }: { rows: PathRow[]; kind: string }) {
  const t = useSort(rows, undefined, { key: "padj", dir: "asc" });
  return (
        <div className="table-wrap" style={{ maxHeight: 520, marginTop: 12 }}>
          <table>
            <thead>
              <tr>
                {t.th("pathway", "Pathway")}
                {kind === "gsea" ? t.th("NES", "NES", { num: true }) : t.th("n_overlap", "Genes in overlap", { num: true })}
                {kind !== "gsea" && t.th("fold_enrichment", "Fold enrichment", { num: true })}
                {t.th("set_size", "Set size", { num: true })}
                {t.th("padj", "adj. p-value", { num: true, firstDir: "asc" })}
                <th>{kind === "gsea" ? "Leading-edge genes" : "Genes"}</th>
              </tr>
            </thead>
            <tbody>
              {t.sorted.slice(0, 100).map((x) => {
                const genes = (kind === "gsea" ? x.leading_edge_genes : x.overlap_genes) ?? "";
                return (
                  <tr key={x.pathway}>
                    <td title={x.pathway}>{x.pathway.replace(/_/g, " ")}</td>
                    {kind === "gsea"
                      ? <td className={`num ${Number(x.NES) > 0 ? "up" : "down"}`}>{fmtNum(Number(x.NES))}</td>
                      : <td className="num">{x.n_overlap}</td>}
                    {kind !== "gsea" && <td className="num">{fmtNum(Number(x.fold_enrichment), 1)}</td>}
                    <td className="num">{x.set_size}</td>
                    <td className="num">{fmtP(Number(x.padj))}</td>
                    <td className="muted small" style={{ maxWidth: 320, overflow: "hidden", textOverflow: "ellipsis" }} title={genes}>{genes}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
  );
}

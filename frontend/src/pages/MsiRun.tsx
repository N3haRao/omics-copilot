import { useEffect, useMemo, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { api, msiFileUrl, type MsiFigure, type MsiImages, type MsiIonIndex, type MsiMode, type MsiOverview, type MsiPeak, type ScMessage } from "../api";
import { useCopilot, useOpenCopilot, type DockMessage } from "../components/Copilot";
import { ExplainButton, VizCard } from "../components/FigureCard";
import { useExplainFigure } from "../components/Copilot";
import MsiImageGrid from "../components/MsiImages";
import AiAnalyses from "../components/AiAnalyses";
import { useSort } from "../components/SortTable";
import { Badge, Markdown, Notice, Tabs } from "../components/common";
import { fmtTime } from "../format";

// One spatial lipidomics analysis: progress while it runs, then the results in plain-language tabs, with the results
// chat on the right. Every chart is interactive (hover for names and numbers); the publication figures (PNG + PDF),
// tables and Excel workbook are under "Figures & downloads".

type Tab = "overview" | "results" | "ions" | "regions" | "classes" | "files" | "ai";
const GROUP_COLORS = ["#0072B2", "#D55E00", "#009E73", "#CC79A7"];
const fmt = (v: number | null | undefined, d = 3) => (v === null || v === undefined || !Number.isFinite(v) ? "–"
  : Math.abs(v) < 1e-3 && v !== 0 ? v.toExponential(1) : Number(v.toPrecision(d)).toLocaleString());
const modeLabel = (m: string) => m.replace("metabolite_", "metabolites, ").replace(/^(negative|positive)$/, "lipids, $1") + " mode";

export default function MsiRun() {
  const { jobId = "" } = useParams();
  const [ov, setOv] = useState<MsiOverview | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [tab, setTab] = useState<Tab>("overview");
  const [mode, setMode] = useState<string>("");
  const [ionPick, setIonPick] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    let t: number | undefined;
    const load = () => api.msi.job(jobId).then((o) => {
      if (!live) return;
      setOv(o);
      if (!["success", "failed", "cancelled", "interrupted"].includes(o.job.status)) t = window.setTimeout(load, 4000);
    }).catch((e) => setErr((e as Error).message));
    load();
    return () => { live = false; window.clearTimeout(t); };
  }, [jobId]);
  useEffect(() => { if (ov?.modes?.length && !mode) setMode(ov.modes[0].mode); }, [ov, mode]);

  if (err) return <Notice kind="fail">{err}</Notice>;
  if (!ov) return <p><span className="spinner" /> Loading…</p>;
  const job = ov.job;
  const m = ov.modes?.find((x) => x.mode === mode);
  const groupColors: Record<string, string> = Object.fromEntries([job.control, job.case].filter(Boolean).map((g, i) => [g!, GROUP_COLORS[i]]));

  return (
    <>
      <p className="small"><Link to="/msi">← Spatial lipidomics</Link></p>
      <div className="row" style={{ flexWrap: "wrap" }}>
        <h1 style={{ margin: 0 }}>{job.title}</h1><Badge status={job.status} />
        <span className="spacer" />
        {ov.done && <a className="button secondary" href={`/api/msi/jobs/${jobId}/download`}>Download everything (.zip)</a>}
      </div>
      <p className="muted small">{job.rows.length} sections · {job.case} vs {job.control}{job.species ? ` · ${job.species} ${job.tissue}` : ""}
        {" "}· started {fmtTime(job.created)}{job.finished ? ` · finished ${fmtTime(job.finished)}` : ""}</p>
      <MsiCopilot ov={ov} />
      {!ov.done && <Progress ov={ov} onCancel={async () => { await api.msi.cancel(jobId); setOv(await api.msi.job(jobId)); }} />}
      {ov.done && (
        <>
          <div className="row" style={{ gap: 10, flexWrap: "wrap", margin: "6px 0 10px" }}>
            {(ov.modes ?? []).length > 1 && (
              <label className="field" style={{ minWidth: 220 }}><span>Ion mode</span>
                <select value={mode} onChange={(e) => setMode(e.target.value)}>{ov.modes!.map((x) => <option key={x.mode} value={x.mode}>{modeLabel(x.mode)}</option>)}</select></label>)}
          </div>
          <Tabs<Tab> active={tab} onChange={setTab} tabs={[
            { id: "overview", label: "Overview" }, { id: "results", label: "What changed" }, { id: "ions", label: "Ion images" },
            { id: "regions", label: "Regions" }, { id: "classes", label: "Lipid classes" }, { id: "files", label: "Figures & downloads" },
            ...((job.extra_analyses ?? []).length ? [{ id: "ai" as Tab, label: "Extra analyses by AI" }] : [])]} />
          {job.design_review && tab === "overview" && (
            <p className="small"><strong>Design review:</strong> {job.design_review.applied.length ? job.design_review.applied.join("; ") : "no changes"}.</p>)}
          {tab === "overview" && <Overview ov={ov} m={m} groupColors={groupColors} onTab={setTab} />}
          {tab === "results" && m && <Results jobId={jobId} m={m} onIon={(id) => { setIonPick(id); setTab("ions"); }} control={job.control!} kase={job.case!} />}
          {tab === "ions" && m && <Ions jobId={jobId} mode={m.mode} pick={ionPick} groupColors={groupColors} />}
          {tab === "regions" && m && <Regions jobId={jobId} m={m} groupColors={groupColors} />}
          {tab === "classes" && m && <Classes jobId={jobId} m={m} />}
          {tab === "files" && <Files jobId={jobId} ov={ov} />}
          {tab === "ai" && <AiAnalyses jobId={jobId} />}
        </>
      )}
    </>
  );
}

function Progress({ ov, onCancel }: { ov: MsiOverview; onCancel: () => void }) {
  const running = ["queued", "running"].includes(ov.job.status);
  const icon = (s: string) => s === "done" ? "✓" : s === "running" ? <span className="spinner" /> : s === "failed" ? "✗" : "·";
  const done = ov.progress.filter((p) => p.status === "done").length;
  return (
    <section className="card">
      {ov.job.error && <Notice kind="fail">{ov.job.error}</Notice>}
      {running && (
        <div className="row"><strong>{Math.round((done / ov.progress.length) * 100)}%</strong>
          <span className="muted small">The page updates by itself. Large datasets take tens of minutes; mouse brain sections add about a minute each for the atlas.</span>
          <span className="spacer" /><button className="secondary" onClick={onCancel}>Cancel</button></div>)}
      <ul className="progress-list">
        {ov.progress.map((s) => (
          <li key={s.name}><span style={{ width: 20 }}>{icon(s.status)}</span>
            <div><strong>{s.text}</strong>{s.seconds ? <span className="muted small"> · {Math.round(s.seconds)} s</span> : null}</div></li>))}
      </ul>
    </section>
  );
}

function Overview({ ov, m, groupColors, onTab }: { ov: MsiOverview; m?: MsiMode; groupColors: Record<string, string>; onTab: (t: Tab) => void }) {
  const openChat = useOpenCopilot();
  const sig = Number(((m?.summary?.differential ?? {}) as Record<string, unknown>).significant_peaks_whole ?? 0);
  return (
    <>
      <section className="card">
        <h2>In short</h2>
        <ul>{(ov.headline ?? []).map((h) => <li key={h}>{h}</li>)}</ul>
        <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
          <button type="button" onClick={() => onTab("results")}>See what changed{sig ? ` (${sig} lipids)` : ""}</button>
          <button type="button" className="secondary" onClick={() => onTab("ions")}>Look at the ion images</button>
          <button type="button" className="secondary" onClick={() => openChat("Summarise the main findings in plain words.")}>Ask PoleStarAI to summarise</button>
        </div>
        {(ov.warnings ?? []).length > 0 && (
          <details className="small" style={{ marginTop: 10 }}><summary className="muted">Notes from the input checks ({ov.warnings!.length})</summary>
            <ul>{ov.warnings!.map((w) => <li key={w}>{w}</li>)}</ul></details>)}
      </section>
      {m?.section_figures?.length ? (
        <section className="card">
          <h2>Check the sections</h2>
          <p className="muted small" style={{ marginTop: 0 }}>Each section is labelled with the sample and group from your setup. Please check them against your slide
            layout: if two are swapped, fix the setup and run again (or ask PoleStarAI how).</p>
          <div className="figure-row">
            {m.section_figures.map((f) => <a key={f} href={msiFileUrl(ov.job.id, f)} target="_blank" rel="noreferrer">
              <img src={msiFileUrl(ov.job.id, f)} alt="Sections found in one slide, labelled" style={{ maxWidth: 420, width: "100%" }} /></a>)}
          </div>
        </section>
      ) : null}
      {m?.sections && (
        <section className="card">
          <h2>Sections</h2>
          <SectionsTable rows={m.sections} groupColors={groupColors} />
        </section>
      )}
    </>
  );
}

function SectionsTable({ rows, groupColors }: { rows: Record<string, unknown>[]; groupColors: Record<string, string> }) {
  const s = useSort(rows, (r, k) => r[k], { key: "group", dir: "asc" });
  return (
    <div className="table-wrap"><table>
      <thead><tr>{s.th("sample_id", "Section")}{s.th("group", "Group")}{s.th("file", "File")}{s.th("n_pixels", "Pixels", { num: true })}{s.th("area_mm2", "Area (mm²)", { num: true })}{s.th("median_tic", "Median signal", { num: true })}</tr></thead>
      <tbody>{s.sorted.map((r) => (
        <tr key={String(r.sample_id)}><td>{String(r.sample_id)}</td><td style={{ color: groupColors[String(r.group)] }}>{String(r.group)}</td>
          <td className="small">{String(r.file).split("/").pop()}</td><td className="num">{fmt(Number(r.n_pixels), 6)}</td>
          <td className="num">{fmt(Number(r.area_mm2))}</td><td className="num">{fmt(Number(r.median_tic))}</td></tr>))}</tbody>
    </table></div>
  );
}

function RegionPicker({ m, region, setRegion }: { m: MsiMode; region: string; setRegion: (r: string) => void }) {
  const kinds: Record<string, string> = { whole: "Whole section", territory: "Tissue territories (found in the data)", atlas: "Allen brain atlas regions" };
  return (
    <label className="field" style={{ minWidth: 240 }}><span>Where to compare</span>
      <select value={region} onChange={(e) => setRegion(e.target.value)}>
        {Object.entries(kinds).map(([k, label]) => {
          const rs = m.regions.filter((r) => r.kind === k);
          return rs.length ? <optgroup key={k} label={label}>{rs.map((r) => <option key={r.name} value={r.name}>{r.label}</option>)}</optgroup> : null;
        })}
      </select></label>
  );
}

function Results({ jobId, m, onIon, control, kase }: { jobId: string; m: MsiMode; onIon: (peakId: string) => void; control: string; kase: string }) {
  const [region, setRegion] = useState("whole");
  const [q, setQ] = useState("");
  const [onlySig, setOnlySig] = useState(false);
  const [rows, setRows] = useState<MsiPeak[] | null>(null);
  const [total, setTotal] = useState(0);
  useEffect(() => {
    let live = true;
    const t = window.setTimeout(() => api.msi.peaks(jobId, m.mode, region, q, onlySig).then((r) => { if (live) { setRows(r.rows); setTotal(r.total); } }), 200);
    return () => { live = false; window.clearTimeout(t); };
  }, [jobId, m.mode, region, q, onlySig]);
  const s = useSort(rows ?? [], (r, k) => (r as unknown as Record<string, unknown>)[k], { key: "q", dir: "asc" });
  const flagged = (rows ?? []).filter((r) => r.normalisation_check === "differs").length;
  return (
    <>
      <div className="row" style={{ gap: 12, flexWrap: "wrap" }}>
        <RegionPicker m={m} region={region} setRegion={setRegion} />
      </div>
      <VizCard url={`/api/msi/jobs/${jobId}/chart/volcano`} params={{ mode: m.mode, region }} name={`volcano_${region}`}
        title={`Which lipids change, ${region === "whole" ? "whole section" : region.replace("_", " ")}`}
        caption={`Each point is a lipid (peak). Right: higher in ${kase}; left: lower; up: stronger evidence. Coloured points change significantly (q < 0.05), `
          + `with each section counted once. "Check normalisation": significant, but less so after a different normalisation; look at these before reporting them. Hover for names, drag to zoom.`} />
      <section className="card">
        <div className="row" style={{ gap: 10, flexWrap: "wrap" }}>
          <h2 style={{ margin: 0 }}>All lipids</h2>
          <span className="muted small">{total} peaks{flagged ? ` · ${flagged} flagged (normalisation)` : ""}</span>
          <span className="spacer" />
          <input type="search" placeholder="Search a lipid, e.g. PC 34:1 or SHexCer" value={q} onChange={(e) => setQ(e.target.value)} style={{ minWidth: 240 }} />
          <label className="small"><input type="checkbox" checked={onlySig} onChange={(e) => setOnlySig(e.target.checked)} /> only significant</label>
        </div>
        {!rows ? <p><span className="spinner" /> Loading…</p> : (
          <div className="table-wrap" style={{ maxHeight: 520, overflowY: "auto" }}><table>
            <thead><tr>{s.th("label", "Lipid")}{s.th("mz", "m/z", { num: true })}{s.th("log2fc", `log2 fold change (${kase}/${control})`, { num: true })}
              {s.th("q", "q (FDR)", { num: true })}{s.th("normalisation_check", "Check")}<th /></tr></thead>
            <tbody>{s.sorted.map((r) => (
              <tr key={r.peak_id} className={r.significant ? "sig" : ""}>
                <td title={r.lipid_class ?? ""}>{r.label}</td><td className="num">{r.mz?.toFixed(4)}</td>
                <td className="num" style={{ color: r.significant ? (Number(r.log2fc) > 0 ? "var(--up, #D55E00)" : "var(--down, #0072B2)") : undefined }}>
                  {fmt(r.log2fc)} <span className="muted small">[{fmt(r.ci_low, 2)}, {fmt(r.ci_high, 2)}]</span></td>
                <td className="num">{fmt(r.q, 2)}</td>
                <td className="small">{r.normalisation_check === "differs" ? <span title={`Under median normalisation: ${fmt(r.log2fc_median)}`} className="badge warning">check</span> : r.significant ? "✓" : ""}</td>
                <td><button type="button" className="link small" onClick={() => onIon(r.peak_id)}>image</button></td>
              </tr>))}</tbody>
          </table></div>)}
        <p className="muted small">Names marked * are ambiguous (several lipids have this mass). "check": significant, but the change shrinks or reverses
          when the pixels are normalised differently, which happens when another abundant lipid changes in that region.</p>
      </section>
    </>
  );
}

// per-section mean intensity of an image (codes 0..254 scaled to max; 255 = no pixel), for the Explain summary
function sectionMeans(img: MsiImages, max: number | null): { name: string; group?: string; mean: number }[] {
  return img.sections.map((s) => {
    const b = atob(s.data);
    let sum = 0, k = 0;
    for (let i = 0; i < b.length; i++) { const v = b.charCodeAt(i); if (v !== 255) { sum += v; k++; } }
    return { name: s.name, group: s.group, mean: k ? (sum / k / 254) * (max ?? 254) : 0 };
  });
}

function Ions({ jobId, mode, pick, groupColors }: { jobId: string; mode: string; pick: string | null; groupColors: Record<string, string> }) {
  const explain = useExplainFigure();
  const [idx, setIdx] = useState<MsiIonIndex | null>(null);
  const [i, setI] = useState<number | null>(null);
  const [img, setImg] = useState<(MsiImages & { label: string; max: number | null }) | null>(null);
  const [q, setQ] = useState("");
  useEffect(() => { api.msi.ions(jobId, mode).then((x) => { setIdx(x); setI(null); }).catch(() => setIdx({ peaks: [], sections: [], groups: [], pixel_size_um: null })); }, [jobId, mode]);
  useEffect(() => {
    if (!idx || i !== null || !idx.peaks.length) return;
    const p = pick ? idx.peaks.find((x) => x.peak_id === pick) : undefined;
    setI(p ? p.i : idx.peaks[0].i);
  }, [idx, pick, i]);
  useEffect(() => { if (i !== null) { setImg(null); api.msi.ion(jobId, mode, i).then(setImg).catch(() => undefined); } }, [jobId, mode, i]);
  if (!idx) return <p><span className="spinner" /> Loading…</p>;
  if (!idx.peaks.length) return <Notice kind="info">No ion images were exported for this mode.</Notice>;
  const list = idx.peaks.filter((p) => !q || p.label.toLowerCase().includes(q.toLowerCase()) || String(p.mz).startsWith(q));
  return (
    <div className="ion-layout">
      <div>
        <input type="search" placeholder="Find a lipid" value={q} onChange={(e) => setQ(e.target.value)} style={{ width: "100%", marginBottom: 8 }} />
        <div className="peak-list">
          {list.map((p) => (
            <button key={p.i} type="button" className={p.i === i ? "on" : ""} onClick={() => setI(p.i)}>
              <span style={{ flex: 1 }}>{p.label}</span>
              <span className="small" style={{ color: p.q !== null && p.q < 0.05 ? (Number(p.log2fc) > 0 ? "#D55E00" : "#0072B2") : "var(--muted)" }}>
                {p.log2fc !== null ? `${p.log2fc > 0 ? "+" : ""}${fmt(p.log2fc, 2)}` : ""}</span>
            </button>))}
        </div>
        <p className="muted small">The {idx.peaks.length} lipids with the strongest evidence of a change; log2 fold change on the right (coloured when significant).</p>
      </div>
      <section className="card" style={{ margin: 0 }}>
        {!img ? <p><span className="spinner" /> Drawing…</p> : (
          <>
            <div className="row"><h2 style={{ margin: 0 }}>{img.label}</h2><span className="spacer" />
              <ExplainButton onClick={() => {
                const p = idx.peaks.find((x) => x.i === i);
                const means = sectionMeans(img, img.max);
                const byGroup: Record<string, number[]> = {};
                means.forEach((m) => { (byGroup[m.group ?? ""] ??= []).push(m.mean); });
                explain({ title: `Ion images of ${img.label}`,
                  caption: "Ion images: the amount of one lipid in every pixel of every section, on one colour scale (bright = more), after normalisation.",
                  summary: [`Lipid: ${img.label} (m/z ${p?.mz}). Comparison over the whole section: log2 fold change ${fmt(p?.log2fc)}, q (FDR) ${fmt(p?.q, 2)}.`,
                    `Colour scale: 0 to ${fmt(img.max)} a.u.`,
                    "Mean intensity per section: " + means.map((m) => `${m.name} (${m.group}): ${fmt(m.mean)}`).join("; ") + ".",
                    "Group means: " + Object.entries(byGroup).map(([g, v]) => `${g}: ${fmt(v.reduce((a, b) => a + b, 0) / v.length)}`).join("; ") + ".",
                    "Where it is brightest cannot be read from these numbers; describe the pattern only in general terms (the user sees the images)."].join("\n") });
              }} /></div>
            <MsiImageGrid images={img} kind="intensity" max={img.max} groupColors={groupColors} cellPx={230} />
            <p className="muted small">One colour scale for all sections, so they can be compared by eye (bright = more). Hover a pixel for its value.
              Sections are ordered by group. Intensities are after normalisation (a.u.).</p>
          </>)}
      </section>
    </div>
  );
}

function Regions({ jobId, m, groupColors }: { jobId: string; m: MsiMode; groupColors: Record<string, string> }) {
  const explain = useExplainFigure();
  const hasAtlas = m.regions.some((r) => r.kind === "atlas");
  const [kind, setKind] = useState<"territory" | "atlas">(hasAtlas ? "atlas" : "territory");
  const [map, setMap] = useState<(MsiImages & { categories: string[] }) | null>(null);
  useEffect(() => { setMap(null); api.msi.map(jobId, m.mode, kind).then(setMap).catch(() => setMap({ sections: [], categories: [] })); }, [jobId, m.mode, kind]);
  const reg = m.registration ?? [];
  return (
    <>
      <section className="card">
        <div className="row" style={{ gap: 8 }}>
          <h2 style={{ margin: 0 }}>{kind === "atlas" ? "Allen brain atlas regions" : "Tissue territories"}</h2>
          <span className="spacer" />
          {map && map.categories.length > 0 && <ExplainButton onClick={() => explain({
            title: kind === "atlas" ? "Allen brain atlas regions on each section" : "Tissue territories on each section",
            caption: kind === "atlas" ? "Each section was matched to the Allen mouse brain atlas; its pixels belong to the atlas regions. Groups are compared within each region."
              : "Territories: parts of the tissue with a similar lipid make-up, found in the control sections and marked in every section.",
            summary: [`Regions shown: ${map.categories.join(", ")}. Sections: ${map.sections.map((s) => `${s.name} (${s.group})`).join(", ")}.`,
              kind === "atlas" ? "Atlas match per section (plane and position, Dice overlap 0-1): " + (m.registration ?? []).map((r) => `${r.sample_id}: ${regWhere(r)}, Dice ${fmt(Number(r.dice), 2)}${r.ok === true ? "" : " (not used)"}`).join("; ")
                : "Territories (pixels; lipids that mark it; balanced between groups): " + (m.territories ?? []).map((t) => `${t.territory}: ${t.n_pixels}; ${t.top_peaks}; ${t.balanced}`).join(" | ")].join("\n") })} />}
          {hasAtlas && <div className="segmented">
            <button type="button" className={kind === "atlas" ? "on" : ""} onClick={() => setKind("atlas")}>Atlas regions</button>
            <button type="button" className={kind === "territory" ? "on" : ""} onClick={() => setKind("territory")}>Territories</button></div>}
        </div>
        <p className="muted small">{kind === "atlas"
          ? "Each section was matched to the Allen mouse brain atlas; its pixels then belong to the atlas regions. Groups are compared within each region."
          : "Territories are parts of the tissue with a similar lipid make-up, found in the control sections and then marked in every section. Groups are compared within each."}</p>
        {!map ? <p><span className="spinner" /> Drawing…</p> : <MsiImageGrid images={map} kind="category" categories={map.categories} groupColors={groupColors} cellPx={200} />}
      </section>
      {kind === "territory" && m.territories && (
        <section className="card"><h2>What makes each territory</h2>
          <div className="table-wrap"><table>
            <thead><tr><th>Territory</th><th className="num">Pixels</th><th>Lipids that mark it</th><th>Balanced between groups</th></tr></thead>
            <tbody>{m.territories.map((t) => <tr key={String(t.territory)}><td>{String(t.territory)}</td><td className="num">{fmt(Number(t.n_pixels), 6)}</td>
              <td className="small">{String(t.top_peaks ?? "")}</td><td>{t.balanced === false || String(t.balanced) === "False" ? <span className="badge warning">no: read with care</span> : "yes"}</td></tr>)}</tbody>
          </table></div></section>)}
      {kind === "atlas" && reg.length > 0 && (
        <section className="card"><h2>How well each section matched the atlas</h2>
          <div className="table-wrap"><table>
            <thead><tr><th>Section</th><th>Where in the brain</th><th className="num">Overlap (Dice)</th><th>Used</th></tr></thead>
            <tbody>{reg.map((r) => <tr key={String(r.sample_id)}><td>{String(r.sample_id)}</td><td>{regWhere(r)}</td>
              <td className="num">{fmt(Number(r.dice), 2)}</td><td>{r.ok === true || String(r.ok) === "True" ? "✓" : <span className="badge warning">no (poor match)</span>}</td></tr>)}</tbody>
          </table></div>
          <details style={{ marginTop: 10 }}><summary className="muted small">Show the atlas outlines on each section</summary>
            <div className="figure-row" style={{ marginTop: 8 }}>
              {(m.registration_figures ?? []).map((f) => <img key={f} src={msiFileUrl(jobId, f)} alt="Atlas outlines on a section" style={{ maxWidth: 360, width: "100%" }} />)}
            </div></details>
        </section>)}
    </>
  );
}

function Classes({ jobId, m }: { jobId: string; m: MsiMode }) {
  const nRegions = m.regions.length;
  return (
    <>
      <VizCard url={`/api/msi/jobs/${jobId}/chart/classes`} params={{ mode: m.mode }} name="lipid_classes" title="Lipid classes"
        caption="All named lipids of a class added up per section, then compared like single lipids. Bars: log2 fold change per region; hover for the 95% interval and q." />
      {nRegions > 1 && <VizCard url={`/api/msi/jobs/${jobId}/chart/region_heatmap`} params={{ mode: m.mode }} name="region_heatmap"
        title="The top lipids in every region" caption="Red: higher in the compared group, blue: lower. * q < 0.05 in that region." />}
      <VizCard url={`/api/msi/jobs/${jobId}/chart/sections_pca`} params={{ mode: m.mode }} name="sections_pca" title="How the sections relate (PCA)"
        caption="Each point is a section's overall lipid profile. Sections of one group should sit together; sections that group by slide instead point to slide effects." />
    </>
  );
}

function Files({ jobId, ov }: { jobId: string; ov: MsiOverview }) {
  return (
    <>
      {(ov.modes ?? []).map((m) => (
        <section className="card" key={m.mode}>
          <h2>{modeLabel(m.mode)}: publication figures</h2>
          <p className="muted small" style={{ marginTop: 0 }}>Ready for a paper: PNG (300 dpi) and PDF (vector, editable text), sized for journal columns,
            each with its legend; the numbers behind every figure are in the zip (source_data).</p>
          <FigureGrid jobId={jobId} figures={m.figures.filter((f) => !/volcano_(?!whole)/.test(f.file))} />
          {m.figures.some((f) => /volcano_(?!whole)/.test(f.file)) && (
            <details style={{ marginTop: 12 }}><summary className="muted">Volcano plots of every region ({m.figures.filter((f) => /volcano_(?!whole)/.test(f.file)).length})</summary>
              <FigureGrid jobId={jobId} figures={m.figures.filter((f) => /volcano_(?!whole)/.test(f.file))} /></details>)}
          <div className="row" style={{ gap: 8, flexWrap: "wrap", marginTop: 10 }}>
            {m.excel && <a className="button secondary" href={msiFileUrl(jobId, m.excel, true)}>Supplementary tables (Excel)</a>}
            {Object.entries(m.tables).map(([k, rel]) => <a key={k} className="button secondary" href={msiFileUrl(jobId, rel, true)}>{k.replace(/_/g, " ")} (.csv)</a>)}
          </div>
        </section>))}
      {ov.methods_md && <section className="card"><h2>Methods</h2><p className="muted small">Ready to adapt for a paper's methods section.</p><Markdown text={ov.methods_md} /></section>}
    </>
  );
}

function MsiCopilot({ ov }: { ov: MsiOverview }) {
  const [t, setT] = useState<ScMessage[]>([]);
  const [busy, setBusy] = useState(false);
  const id = ov.job.id;
  useEffect(() => { api.msi.chat(id).then((x) => setT(x.transcript)).catch(() => undefined); }, [id]);
  const examples = useMemo(() => ov.done ? ["Summarise the main findings in plain words.",
    ov.job.species === "mouse" && ov.job.tissue === "brain" ? "What changes in white matter?" : "Which lipids are higher in " + (ov.job.case ?? "the compared group") + "?",
    "Which lipid classes change, and how confident are we?"] : ["What is happening now?", "How long will it take?", "What will I get at the end?"], [ov.done, ov.job]);
  useCopilot({
    key: `msi:${id}`, title: `About this analysis: ${ov.job.title}`, examples,
    messages: t.map((m): DockMessage => ({ role: m.role === "guardrail" ? "guardrail" : m.role, text: m.text, files: m.files, model: m.model })),
    busy, busyText: "Reading the results…",
    send: async (text, model) => {
      setT((cur) => [...cur, { role: "user", text }]); setBusy(true);
      try { setT((await api.msi.ask(id, text, model)).transcript); }
      catch (e) { setT((cur) => [...cur, { role: "guardrail", text: (e as Error).message }]); }
      finally { setBusy(false); }
    },
    reset: async () => setT((await api.msi.resetChat(id)).transcript),
  });
  return null;
}

function FigureGrid({ jobId, figures }: { jobId: string; figures: MsiFigure[] }) {
  const explain = useExplainFigure();
  return (
    <div className="figure-grid">
      {figures.map((f) => (
        <figure key={f.file} className="figure-card">
          <a href={msiFileUrl(jobId, f.file)} target="_blank" rel="noreferrer"><img src={msiFileUrl(jobId, f.file)} alt={f.legend.slice(0, 120)} loading="lazy" /></a>
          <figcaption className="small">{f.legend}</figcaption>
          <div><ExplainButton onClick={() => explain({ title: f.file.split("/").pop()!.replace(/\.png$/, "").replace(/_/g, " "),
            caption: f.legend, summary: `A publication figure; its legend: ${f.legend}` })} /></div>
          <div className="row small" style={{ gap: 10 }}><a href={msiFileUrl(jobId, f.file, true)}>PNG</a><a href={msiFileUrl(jobId, f.pdf, true)}>PDF</a></div>
        </figure>))}
    </div>
  );
}

/** "coronal, bregma -1.80 mm" / "sagittal, 1.20 mm lateral" (older runs: coronal only). */
function regWhere(r: Record<string, unknown>): string {
  if (r.position) return String(r.position) + (r.mirrored === true || String(r.mirrored) === "True" ? " (mirrored)" : "");
  const b = Number(r.ap_bregma_mm);
  return Number.isFinite(b) ? `coronal, bregma ${b > 0 ? "+" : ""}${b.toFixed(2)} mm` : "";
}

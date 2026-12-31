import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { api, type ChatModelId, type DesignReview as Review, type MsiFile, type MsiJob, type MsiRow, type MsiSetup, type MsiSpec, type MsiStatus, type ScMessage } from "../api";
import { useCopilot, useOpenCopilot, type DockMessage } from "../components/Copilot";
import { Badge, Notice } from "../components/common";
import ServerPicker, { pickLabel } from "../components/ServerPicker";
import DesignReview from "../components/DesignReview";
import { fmtTime } from "../format";

// Spatial lipidomics start page. Chat-first: choose the folder with the imzML files (or the example), then tell
// PoleStarAI about the experiment in the chat on the right; it fills in the sample table, which is checked as it changes.
// The analysis is the msi code bank (tissue and sections, peaks, lipid names, regions, group comparison).

const EXAMPLES = [
  "Each slide has two coronal mouse brain sections: wild type on top and CLN3 knockout below. DAN matrix.",
  "Slides 1-4 each hold a control and a treated kidney section; the first section on each slide is the control.",
  "Six slides, one section each: slides 1-3 are WT, 4-6 are KO. Mouse brain, DHB matrix.",
];
const MODE_LABEL = (m: string) => m === "unknown" ? "not recorded: choose" : m.replace("metabolite_", "metabolite, ").replace(/^(negative|positive)$/, "lipids, $1") + " ion mode";

type Folder = { folder?: string; server?: string; label: string; files: MsiFile[] };

export default function Msi() {
  const navigate = useNavigate();
  const openChat = useOpenCopilot();
  const [status, setStatus] = useState<MsiStatus | null>(null);
  const [jobs, setJobs] = useState<MsiJob[]>([]);
  const [folder, setFolder] = useState<Folder | null>(null);
  const [setup, setSetup] = useState<MsiSetup>({ rows: [] });
  const [messages, setMessages] = useState<ScMessage[]>([]);
  const [picking, setPicking] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [check, setCheck] = useState<{ ok: boolean; lines: { status: string; text: string }[] } | null>(null);
  const timer = useRef<number | undefined>(undefined);
  const [review, setReview] = useState<Review | null>(null);

  useEffect(() => {
    api.msi.status().then(setStatus).catch((e) => setErr((e as Error).message));
    api.msi.jobs().then(setJobs).catch(() => undefined);
  }, []);

  const spec = (): MsiSpec => ({ ...setup, folder: folder?.folder, server: folder?.server, folder_label: folder?.label,
    files: folder?.files ?? [], transcript: messages,
    description: setup.description || messages.filter((m) => m.role === "user").map((m) => m.text).join("\n\n") });

  // the setup is checked again whenever it changes
  useEffect(() => {
    if (!folder) { setCheck(null); return; }
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => { api.msi.check(spec()).then(setCheck).catch(() => undefined); }, 350);
    return () => window.clearTimeout(timer.current);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [folder, setup]);

  async function chooseFolder(token: string) {
    setBusy("inspect"); setErr(null);
    try {
      const f = await api.msi.inspect(token);
      setFolder({ server: token, label: pickLabel(token), files: f.files });
      let rows: MsiRow[] = [];
      if (f.sheet) {
        const slideOf = (path: string) => f.files.find((x) => path.endsWith(x.name))?.slide ?? "";
        rows = f.sheet.rows.map((r) => ({ sample_id: r.sample_id, group: r.group ?? "", section: Number(r.section || 1),
          slide: slideOf(Object.entries(r).find(([k, v]) => k.startsWith("imzml_") && v)?.[1] ?? ""),
          ...(r.pair ? { pair: r.pair } : {}), ...(r.sex ? { sex: r.sex } : {}), ...(r.animal ? { animal: r.animal } : {}) }))
          .filter((r) => r.slide);
      }
      setSetup({ rows });
      const intro = `I found ${f.files.length} imzML file${f.files.length === 1 ? "" : "s"} on ${f.slides.length} slide${f.slides.length === 1 ? "" : "s"} `
        + `(${f.modes.filter((m) => m !== "unknown").map(MODE_LABEL).join("; ") || "ion mode not recorded"}).`
        + (f.modes.includes("unknown") ? ` ${f.files.filter((x) => x.mode === "unknown").length} file(s) do not record their ion mode: `
          + "tell me which they are (for example 'the MALDI-2 files are positive mode'), or choose it in the file list." : "")
        + (f.sheet ? ` There is a sample sheet (${f.sheet.file}): I copied it into the table below; tell me if anything should change.`
          : " Tell me about your experiment: how many sections are on each slide, which sample and group each one is (counted top to bottom), the species and tissue, and the matrix.")
        + (f.missing_ibd.length ? ` Note: ${f.missing_ibd.length} file(s) have no .ibd file next to them.` : "");
      setMessages([{ role: "assistant", text: intro }]);
      openChat();
    } catch (e) { setErr((e as Error).message); } finally { setBusy(null); }
  }

  async function tryExample() {
    setBusy("example"); setErr(null);
    try {
      const ex = await api.msi.example();
      setFolder({ folder: ex.folder, label: ex.folder_label, files: ex.files });
      const { folder: _f, folder_label: _l, files: _x, ...rest } = ex;
      setSetup(rest);
      setMessages([{ role: "assistant", text: `${ex.description} I filled in the setup below (${ex.rows.length} sections, ${ex.control} vs ${ex.case}`
        + `${ex.species ? `, ${ex.species} ${ex.tissue}` : ""}). Press **Start the analysis**, or ask me anything about it first.` }]);
      openChat();
    } catch (e) { setErr((e as Error).message); } finally { setBusy(null); }
  }

  async function send(text: string, model: ChatModelId) {
    if (!folder) return;
    const msgs: ScMessage[] = [...messages, { role: "user", text }];
    setMessages(msgs); setBusy("assist"); setErr(null);
    try {
      const r = await api.msi.assist(spec(), msgs, model);
      setSetup((cur) => ({ ...cur, ...r.setup }));
      if (r.files) { const files = r.files; setFolder((f) => f && ({ ...f, files })); }
      const what = r.changes.length ? `\n\n_Filled in: ${r.changes.map((c) => CHANGE_LABEL[c] ?? c).join(", ")}._` : "";
      setMessages([...msgs, { role: "assistant", text: r.answer + what }]);
    } catch (e) {
      setMessages([...msgs, { role: "guardrail", text: (e as Error).message }]);
    } finally { setBusy(null); }
  }

  async function runReview() {
    setBusy("review"); setErr(null);
    try { setReview(await api.msi.designReview(spec(), messages, "ollama")); }
    catch (e) { setErr((e as Error).message); } finally { setBusy(null); }
  }

  async function start() {
    setBusy("start"); setErr(null);
    try { const j = await api.msi.start(spec()); navigate(`/msi/${j.id}`); } catch (e) { setErr((e as Error).message); setBusy(null); }
  }

  useCopilot({
    key: "msi-setup", title: folder ? "Setting up your spatial lipidomics analysis" : "Spatial lipidomics",
    examples: folder ? EXAMPLES : ["What files do I need?", "What will the analysis tell me?", "Try the example for me"],
    messages: messages.map((m): DockMessage => ({ role: m.role === "guardrail" ? "error" : m.role, text: m.text })),
    busy: busy === "assist", busyText: "Filling in the setup…",
    send: (text, model) => {
      if (!folder) {
        if (/example/i.test(text)) { tryExample(); return; }
        setMessages((cur) => [...cur, { role: "user", text }, { role: "assistant", text:
          "First choose the folder on the server that holds your .imzML and .ibd files (button on the left), or try the example. "
          + "Then describe your experiment here and I will fill in the setup. You need one imzML + ibd pair per slide and ion mode; "
          + "several sections can share a slide." }]);
        return;
      }
      send(text, model);
    },
    reset: () => setMessages([]),
    footnote: "PoleStarAI fills in the sample table, the groups, species, tissue and matrix; you can change any of it on the page. The analysis itself is the lab's tested code bank.",
  });

  const groups = useMemo(() => Array.from(new Set(setup.rows.map((r) => r.group).filter(Boolean))).sort(), [setup.rows]);
  const slides = useMemo(() => Array.from(new Set((folder?.files ?? []).map((f) => f.slide))).sort(), [folder]);
  const fileModes = useMemo(() => Array.from(new Set((folder?.files ?? []).map((f) => f.mode))).sort(), [folder]);
  // One matrix for every ion mode, or one per mode when they differ (e.g. norharmane negative, DHB positive).
  const setMatrix = (mode: string, value: string) => setSetup((s) => {
    if (!mode) return { ...s, matrix: value, matrix_by_mode: {} };
    const by: Record<string, string> = {};
    for (const m of fileModes) by[m] = m === mode ? value : (s.matrix_by_mode?.[m] || s.matrix || "unknown");
    const vals = Array.from(new Set(Object.values(by)));
    return vals.length === 1 ? { ...s, matrix: vals[0], matrix_by_mode: {} } : { ...s, matrix_by_mode: by };
  });
  const setBregma = (k: 0 | 1, v: string) => setSetup((s) => {
    const b: (number | undefined)[] = [s.bregma?.[0], s.bregma?.[1]];
    b[k] = v === "" || !Number.isFinite(Number(v)) ? undefined : Number(v);
    return { ...s, bregma: b.every((x) => x === undefined) ? null : (b as number[]),
      ...(b.some((x) => x !== undefined) ? { plane: "coronal" } : {}) };
  });
  const setRow = (i: number, patch: Partial<MsiRow>) => setSetup((s) => ({ ...s, rows: s.rows.map((r, j) => (j === i ? { ...r, ...patch } : r)) }));
  const setFile = (i: number, patch: Partial<MsiFile>) => setFolder((f) => f && ({ ...f, files: f.files.map((x, j) => (j === i ? { ...x, ...patch } : x)) }));

  return (
    <>
      <h1>Spatial lipidomics</h1>
      <p className="muted" style={{ maxWidth: 820 }}>
        See where lipids are in your tissue sections, and which ones change between your groups. From your imaging mass spectrometry
        files (MALDI, imzML), the lab's code bank finds each section, names the lipids, finds tissue regions (for mouse brain: the
        Allen brain atlas regions such as white matter, cortex and hippocampus) and compares the groups in each region, with each
        section as one sample.
      </p>
      {status && !status.available && <Notice kind="warning">{status.why}</Notice>}
      {err && <Notice kind="fail">{err}</Notice>}

      <section className="card">
        <h2>1. Your images</h2>
        <p className="muted small" style={{ marginTop: 0 }}>One <code>.imzML</code> + <code>.ibd</code> pair per slide and ion mode, in one folder on the server
          (imaging files are too large to upload through the browser). A slide can hold several sections.</p>
        <div className="hero-actions">
          <button type="button" onClick={() => setPicking(true)} disabled={busy !== null || !status?.available}>Choose the folder on the server</button>
          <button type="button" className="secondary" onClick={tryExample} disabled={busy !== null || !status?.available || !status?.example.ready}
            title={status?.example.ready ? undefined : status?.example.why ?? undefined}>
            {busy === "example" ? <><span className="spinner" /> Preparing the example…</>
              : status?.example.ready ? `Try the example${status.example.title ? ` (${status.example.title})` : ""}` : "No example data on this server"}</button>
          {busy === "inspect" && <span className="muted small"><span className="spinner" /> Reading the files…</span>}
        </div>
        {picking && <ServerPicker mode="folder" accept={[]} onClose={() => setPicking(false)} onPick={(t) => { setPicking(false); if (t[0]) chooseFolder(t[0]); }} />}
        {folder && (
          <div style={{ marginTop: 12 }}>
            <p className="small" style={{ margin: "0 0 6px" }}><strong>{folder.label}</strong> <span className="muted">· {folder.files.length} files</span></p>
            <div className="table-wrap">
              <table className="setup-grid">
                <thead><tr><th>File</th><th>Ion mode</th><th>Slide</th><th className="num">Pixels</th><th className="num">Size</th></tr></thead>
                <tbody>{folder.files.map((f, i) => (
                  <tr key={f.rel}>
                    <td>{f.rel}{!f.ibd && <span className="badge fail" style={{ marginLeft: 6 }}>no .ibd</span>}</td>
                    <td><select value={f.mode} className={f.mode === "unknown" ? "needs-choice" : undefined} onChange={(e) => setFile(i, { mode: e.target.value })} aria-label={`Ion mode of ${f.name}`}>
                      {[...(f.mode === "unknown" ? ["unknown"] : []), "negative", "positive", "metabolite_negative", "metabolite_positive"].map((m) => <option key={m} value={m}>{MODE_LABEL(m)}</option>)}</select></td>
                    <td><input type="text" value={f.slide} onChange={(e) => setFile(i, { slide: e.target.value })} aria-label={`Slide of ${f.name}`} /></td>
                    <td className="num">{f.n_spectra?.toLocaleString() ?? ""}</td>
                    <td className="num">{f.size_gb >= 1 ? `${f.size_gb.toFixed(1)} GB` : `${Math.round(f.size_gb * 1000)} MB`}</td>
                  </tr>))}</tbody>
              </table>
            </div>
          </div>
        )}
      </section>

      <section className="card chat-hint">
        <h2 style={{ marginTop: 0 }}>2. Tell PoleStarAI about your experiment</h2>
        {folder ? (
          <>
            <p style={{ marginTop: 0 }}>In the chat on the right, in your own words: which section is which sample and group, the species and tissue,
              and the matrix. PoleStarAI fills in step 3; you can also change anything there yourself.</p>
            <div className="copilot-examples">
              {EXAMPLES.slice(0, 2).map((x) => <button key={x} type="button" className="example" onClick={() => openChat(x)}>{x}</button>)}
            </div>
          </>
        ) : <p className="muted" style={{ margin: 0 }}>Choose your folder first (step 1), or try the example. You can ask questions in the chat at any time.</p>}
      </section>

      {folder && (
        <section className="card">
          <h2>3. Check and start</h2>
          <div className="table-wrap">
            <table className="setup-grid">
              <thead><tr><th>Sample</th><th>Group</th><th>Slide</th><th>Section <span className="muted small">(top to bottom)</span></th>
                <th title="Optional: sections compared as a pair (one of each group), e.g. across slides">Pair <span className="muted small">(optional)</span></th>
                <th title="Optional: the tests are also run within each sex">Sex <span className="muted small">(optional)</span></th><th /></tr></thead>
              <tbody>
                {setup.rows.map((r, i) => (
                  <tr key={i}>
                    <td><input type="text" value={r.sample_id} onChange={(e) => setRow(i, { sample_id: e.target.value })} aria-label="Sample name" /></td>
                    <td><input type="text" value={r.group} list="msi-groups" onChange={(e) => setRow(i, { group: e.target.value })} aria-label="Group" /></td>
                    <td><select value={r.slide} onChange={(e) => setRow(i, { slide: e.target.value })} aria-label="Slide">
                      {slides.map((s) => <option key={s}>{s}</option>)}</select></td>
                    <td><input type="number" min={1} max={20} value={r.section} onChange={(e) => setRow(i, { section: Number(e.target.value) || 1 })} aria-label="Section" style={{ width: 70 }} /></td>
                    <td><input type="text" value={r.pair ?? ""} onChange={(e) => setRow(i, { pair: e.target.value })} aria-label="Pair" style={{ width: 110 }} /></td>
                    <td><input type="text" value={r.sex ?? ""} list="msi-sex" onChange={(e) => setRow(i, { sex: e.target.value })} aria-label="Sex" style={{ width: 60 }} /></td>
                    <td><button type="button" className="link" onClick={() => setSetup((s) => ({ ...s, rows: s.rows.filter((_, j) => j !== i) }))}>remove</button></td>
                  </tr>))}
                {setup.rows.length === 0 && <tr><td colSpan={7} className="muted small">Empty: describe your sections in the chat, or add them here.</td></tr>}
              </tbody>
            </table>
            <datalist id="msi-sex"><option value="F" /><option value="M" /></datalist>
            <datalist id="msi-groups">{groups.map((g) => <option key={g} value={g} />)}</datalist>
          </div>
          <button type="button" className="link small" onClick={() => setSetup((s) => ({ ...s, rows: [...s.rows, { sample_id: "", group: "", slide: slides[0] ?? "", section: 1 }] }))}>+ add a section</button>
          <div className="row" style={{ flexWrap: "wrap", gap: 12, marginTop: 12 }}>
            <label className="field"><span>Control group</span>
              <select value={setup.control ?? ""} onChange={(e) => setSetup({ ...setup, control: e.target.value })}><option value="">Choose…</option>{groups.map((g) => <option key={g}>{g}</option>)}</select></label>
            <label className="field"><span>Compared group</span>
              <select value={setup.case ?? ""} onChange={(e) => setSetup({ ...setup, case: e.target.value })}><option value="">Choose…</option>{groups.filter((g) => g !== setup.control).map((g) => <option key={g}>{g}</option>)}</select></label>
            <label className="field"><span>Species</span>
              <input type="text" value={setup.species ?? ""} placeholder="e.g. mouse" onChange={(e) => setSetup({ ...setup, species: e.target.value })} /></label>
            <label className="field"><span>Tissue</span>
              <input type="text" value={setup.tissue ?? ""} placeholder="e.g. brain" onChange={(e) => setSetup({ ...setup, tissue: e.target.value })} /></label>
            {(fileModes.length > 1 ? fileModes : [""]).map((mode) => (
              <label className="field" key={mode || "all"}><span>Matrix{mode ? ` (${mode.replace(/_/g, " ")})` : ""}</span>
                <select value={(mode && setup.matrix_by_mode?.[mode]) || setup.matrix || "unknown"} onChange={(e) => setMatrix(mode, e.target.value)}>
                  <option value="unknown">Not sure</option>{(status?.matrices ?? []).map((m) => <option key={m}>{m}</option>)}<option value="none">None</option></select></label>))}
            {(setup.species ?? "").toLowerCase().includes("mouse") && (setup.tissue ?? "").toLowerCase().includes("brain") && (
              <label className="field" title="How the brain was sectioned; the atlas step works it out if you are not sure.">
                <span>Sections cut</span>
                <select value={setup.plane ?? "auto"} onChange={(e) => setSetup({ ...setup, plane: e.target.value })}>
                  <option value="auto">Not sure (find out)</option><option value="coronal">Coronal</option><option value="sagittal">Sagittal</option></select></label>)}
            {(setup.species ?? "").toLowerCase().includes("mouse") && (setup.tissue ?? "").toLowerCase().includes("brain") && setup.plane !== "sagittal" && (
              <label className="field" title="If you know where the coronal sections were cut: the atlas is searched only there (mm from bregma; minus = behind).">
                <span>Bregma level, if known (mm)</span>
                <span className="row" style={{ gap: 4 }}>
                  <input type="number" step={0.1} style={{ width: 72 }} aria-label="Bregma from" placeholder="e.g. -1.3" value={setup.bregma?.[0] ?? ""}
                    onChange={(e) => setBregma(0, e.target.value)} />
                  <span className="muted">to</span>
                  <input type="number" step={0.1} style={{ width: 72 }} aria-label="Bregma to" placeholder="-2.5" value={setup.bregma?.[1] ?? ""}
                    onChange={(e) => setBregma(1, e.target.value)} /></span></label>)}
            {(setup.species ?? "").toLowerCase().includes("mouse") && (setup.tissue ?? "").toLowerCase().includes("brain") && (
              <label className="field" title="The lipid image the atlas is fitted to. Neutral: a white-matter lipid that differs least between sections (for conditions that change sulfatides).">
                <span>Registration guide</span>
                <select value={setup.guide ?? "auto"} onChange={(e) => setSetup({ ...setup, guide: e.target.value })}>
                  <option value="auto">Standard (sulfatide)</option><option value="neutral">Neutral lipid</option></select></label>)}
            <label className="field" title="A mix of labelled lipids sprayed over the sections. Its peaks are set aside, so they are not reported as lipid changes.">
              <span>Internal standards sprayed</span>
              <select value={setup.internal_standards ?? "none"} onChange={(e) => setSetup({ ...setup, internal_standards: e.target.value })}>
                <option value="none">None</option>{(status?.internal_standards ?? []).map((x) => <option key={x.id} value={x.id}>{x.label}</option>)}</select></label>
            <label className="field"><span>Name (optional)</span>
              <input type="text" value={setup.title ?? ""} placeholder={setup.case && setup.control ? `${setup.case} vs ${setup.control}` : ""} onChange={(e) => setSetup({ ...setup, title: e.target.value })} /></label>
          </div>
          {check && (
            <ul className="check-list" style={{ marginTop: 12 }}>
              {check.lines.map((l, i) => <li key={i}><Badge status={l.status === "warn" ? "warning" : l.status} label={l.status === "pass" ? "ok" : l.status === "warn" ? "note" : "fix"} /><span>{l.text}</span></li>)}
            </ul>
          )}
          {setup.design_review && !review && (
            <p className="small" style={{ marginTop: 12 }}><strong>Design review used:</strong>{" "}
              {setup.design_review.applied.length ? setup.design_review.applied.join("; ") : "no changes"}.{" "}
              <button type="button" className="link" onClick={runReview}>review again</button></p>)}
          {review && <DesignReview review={review} setup={setup} onClose={() => setReview(null)}
            onApply={(next) => { setSetup((cur) => ({ ...cur, ...next })); setReview(null); }} />}
          <div className="row" style={{ marginTop: 12, gap: 10 }}>
            {!setup.design_review && (
              <button type="button" className="secondary" onClick={runReview} disabled={busy !== null || setup.rows.length === 0}>
                {busy === "review" ? <><span className="spinner" /> Reviewing the design…</> : "Review the design"}</button>)}
            <button onClick={start} disabled={busy !== null || !check?.ok}>
              {busy === "start" ? <><span className="spinner" /> Starting…</> : "Start the analysis"}</button>
            {!check?.ok && <span className="muted small">Fix the points marked "fix" (or ask PoleStarAI to), then start.</span>}
          </div>
        </section>
      )}

      {jobs.length > 0 && (
        <section className="card">
          <h2>Your spatial lipidomics analyses</h2>
          <ul className="check-list">
            {jobs.map((j) => (
              <li key={j.id}><Badge status={j.status} /><Link to={`/msi/${j.id}`}>{j.title}</Link>
                <span className="muted small">{j.rows?.length} sections · {fmtTime(j.created)}</span></li>))}
          </ul>
        </section>
      )}
    </>
  );
}

const CHANGE_LABEL: Record<string, string> = {
  rows: "the sample table", control: "the control group", case: "the compared group", species: "the species", tissue: "the tissue",
  file_modes: "the ion mode of the files", plane: "how the sections were cut", matrix: "the matrix", matrix_by_mode: "the matrix per ion mode", internal_standards: "the internal standards", pixel_size_um: "the pixel size", title: "the name", bregma: "the bregma level",
};

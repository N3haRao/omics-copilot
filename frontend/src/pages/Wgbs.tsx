import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { api, type ChatModelId, type ScMessage, type WgbsFile, type WgbsJob, type WgbsRow, type WgbsSetup, type WgbsSpec, type WgbsStatus } from "../api";
import { useCopilot, useOpenCopilot, type DockMessage } from "../components/Copilot";
import { Badge, Notice } from "../components/common";
import ServerPicker, { pickLabel } from "../components/ServerPicker";
import { fmtTime } from "../format";

// DNA methylation (WGBS) start page. Chat-first: choose the folder with the reads or the methylation call files (or
// the example), then tell PoleStarAI which samples are in which group (and the genome); it fills in the table below,
// which is checked as it changes. The analysis is the lab's WGBS code bank (Bismark, DSS).

const EXAMPLES = [
  "The NeuN+ samples (pos) are neurons and the NeuN- samples (neg) are glia. Compare neurons with glia.",
  "wt_1 to wt_3 are wild type and ko_1 to ko_3 are Mecp2 knockout; compare knockout with wild type. The genome is mouse mm10.",
  "Just chromosome 19 for a quick first look, please.",
];
const KIND_LABEL: Record<string, string> = { gtf_file: "Gene annotation (GTF)", sample_sheet: "Sample sheet" };
const FORMAT_LABEL: Record<string, string> = { bismark_cx: "Bismark cytosine report", bismark_cov: "Bismark .cov (CpG only)", allc: "allc" };
const CHANGE_LABEL: Record<string, string> = { groups: "the groups", control: "the reference group", case: "the compared group", genome: "the genome",
  options: "the options", title: "the name" };

type Folder = { folder?: string; server?: string; label: string; files: WgbsFile[]; pick: Record<string, string>; input_kind: string };

export default function Wgbs() {
  const navigate = useNavigate();
  const openChat = useOpenCopilot();
  const [status, setStatus] = useState<WgbsStatus | null>(null);
  const [jobs, setJobs] = useState<WgbsJob[]>([]);
  const [folder, setFolder] = useState<Folder | null>(null);
  const [setup, setSetup] = useState<WgbsSetup>({ rows: [] });
  const [messages, setMessages] = useState<ScMessage[]>([]);
  const [picking, setPicking] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [check, setCheck] = useState<{ ok: boolean; lines: { status: string; text: string }[] } | null>(null);
  const [chromText, setChromText] = useState("");
  const timer = useRef<number | undefined>(undefined);

  useEffect(() => {
    api.wgbs.status().then(setStatus).catch((e) => setErr((e as Error).message));
    api.wgbs.jobs().then(setJobs).catch(() => undefined);
  }, []);
  useEffect(() => { setChromText((setup.options?.chromosomes ?? []).join(", ")); }, [setup.options?.chromosomes]);

  const spec = (): WgbsSpec => ({ ...setup, folder: folder?.folder, server: folder?.server, folder_label: folder?.label,
    files: folder?.files ?? [], pick: folder?.pick ?? {}, input_kind: folder?.input_kind, transcript: messages,
    description: setup.description || messages.filter((m) => m.role === "user").map((m) => m.text).join("\n\n") });

  useEffect(() => {
    if (!folder) { setCheck(null); return; }
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => { api.wgbs.check(spec()).then(setCheck).catch(() => undefined); }, 350);
    return () => window.clearTimeout(timer.current);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [folder, setup]);

  const groupsOf = (rows: WgbsRow[]) => [...new Set(rows.map((r) => r.group).filter(Boolean))];

  async function chooseFolder(token: string) {
    setBusy("inspect"); setErr(null);
    try {
      const f = await api.wgbs.inspect(token);
      setFolder({ server: token, label: pickLabel(token), files: f.files, pick: f.pick, input_kind: f.input_kind });
      const groups = groupsOf(f.rows);
      setSetup({ rows: f.rows, ...(groups.length === 2 ? { control: groups[0], case: groups[1] } : {}) });
      const what = f.input_kind === "fastq"
        ? `${f.rows.length} samples as reads (${f.rows.every((r) => r.fastq_2) ? "paired-end" : "single-end"} FASTQ)`
        : `${f.rows.length} methylation call files (${[...new Set(f.rows.map((r) => FORMAT_LABEL[r.format ?? ""] ?? r.format))].join(", ")})`;
      const extra = Object.keys(f.pick).map((k) => KIND_LABEL[k]?.toLowerCase()).filter(Boolean);
      setMessages([{ role: "assistant", text: `I found ${what}${extra.length ? `, and ${extra.join(", ")}` : ""}. `
        + (groups.length ? `The sample sheet gives the groups: ${groups.join(", ")}. Tell me which is the reference, or anything to change.`
          : "Which samples belong to which group, and which group is the reference (e.g. wild type, control, glia)?")
        + (f.input_kind === "fastq" && !f.pick.genome_fasta ? " Which genome should the reads be aligned to?" : "") }]);
      openChat();
    } catch (e) { setErr((e as Error).message); } finally { setBusy(null); }
  }

  async function tryExample() {
    setBusy("example"); setErr(null);
    try {
      const ex = await api.wgbs.example();
      setFolder({ folder: ex.folder, label: ex.folder_label, files: ex.files, pick: ex.pick, input_kind: ex.input_kind });
      setSetup({ rows: ex.rows, control: ex.control, case: ex.case, title: ex.title, description: ex.description, options: ex.options });
      setMessages([{ role: "assistant", text: `${ex.description} I filled in the setup below. Press **Start the analysis** (about 10 minutes), or ask me anything first.` }]);
      openChat();
    } catch (e) { setErr((e as Error).message); } finally { setBusy(null); }
  }

  async function send(text: string, model: ChatModelId) {
    if (!folder) return;
    const msgs: ScMessage[] = [...messages, { role: "user", text }];
    setMessages(msgs); setBusy("assist"); setErr(null);
    try {
      const r = await api.wgbs.assist(spec(), msgs, model);
      setSetup((cur) => ({ ...cur, ...r.setup }));
      const what = r.changes.length ? `\n\n_Filled in: ${[...new Set(r.changes.map((c) => CHANGE_LABEL[c] ?? c))].join(", ")}._` : "";
      setMessages([...msgs, { role: "assistant", text: r.answer + what }]);
    } catch (e) {
      setMessages([...msgs, { role: "guardrail", text: (e as Error).message }]);
    } finally { setBusy(null); }
  }

  async function start() {
    setBusy("start"); setErr(null);
    try { const j = await api.wgbs.start(spec()); navigate(`/wgbs/${j.id}`); } catch (e) { setErr((e as Error).message); setBusy(null); }
  }

  useCopilot({
    key: "wgbs-setup", title: folder ? "Setting up your methylation analysis" : "DNA methylation (WGBS)",
    examples: folder ? EXAMPLES : ["What files do I need?", "What are mCG and mCA?", "Try the example for me"],
    messages: messages.map((m): DockMessage => ({ role: m.role === "guardrail" ? "error" : m.role, text: m.text })),
    busy: busy === "assist", busyText: "Filling in the setup…",
    send: (text, model) => {
      if (!folder) {
        if (/example/i.test(text)) { tryExample(); return; }
        setMessages((cur) => [...cur, { role: "user", text }, { role: "assistant", text:
          "First choose the folder on the server with your files (button on the left), or try the example. Either the reads "
          + "(FASTQ files, one or two per sample) with the genome to align them to, or methylation calls you already have, one file per "
          + "sample: Bismark cytosine reports or .cov files, or allc files as on GEO. A GTF of the same genome adds the line plots across "
          + "genes and the genes near each region. mCG is methylation of C followed by G (most DNA methylation); mCA is methylation "
          + "of C followed by A, high in neurons and low in most other cells." }]);
        return;
      }
      send(text, model);
    },
    reset: () => setMessages([]),
    footnote: "PoleStarAI fills in the groups, the reference group, the genome and a few options; you can change any of it on the page. The analysis itself is the lab's tested code bank.",
  });

  const genomes = status?.genomes ?? [];
  const groups = useMemo(() => groupsOf(setup.rows), [setup.rows]);
  const setRow = (i: number, patch: Partial<WgbsRow>) => setSetup((s) => ({ ...s, rows: s.rows.map((r, j) => (j === i ? { ...r, ...patch } : r)) }));
  const setOpt = (patch: Partial<NonNullable<WgbsSetup["options"]>>) => setSetup((s) => ({ ...s, options: { ...(s.options ?? {}), ...patch } }));
  const setPick = (k: string, v: string) => setFolder((f) => f && ({ ...f, pick: { ...f.pick, [k]: v } }));
  const kinds = useMemo(() => {
    const out: Record<string, WgbsFile[]> = {};
    for (const f of folder?.files ?? []) if (KIND_LABEL[f.kind]) (out[f.kind] = out[f.kind] ?? []).push(f);
    return out;
  }, [folder]);
  const fastq = folder?.input_kind === "fastq";
  const fastas = (folder?.files ?? []).filter((f) => f.kind === "genome_fasta");

  return (
    <>
      <h1>DNA methylation (WGBS)</h1>
      <p className="muted" style={{ maxWidth: 820 }}>
        Whole-genome bisulfite sequencing, from the reads or from methylation calls you already have. You get the methylation level of
        every sample in each sequence context (mCG, and the non-CpG contexts mCA, mCT, mCC that matter in neurons), line plots across genes,
        how the samples relate, and the regions whose methylation differs between two groups, with the genes near them.
      </p>
      {status && !status.available && <Notice kind="warning">{status.why}</Notice>}
      {err && <Notice kind="fail">{err}</Notice>}

      <section className="card">
        <h2>1. Your data</h2>
        <p className="muted small" style={{ marginTop: 0 }}>A folder on the server with either the reads (FASTQ, one or two files per sample) or one methylation
          call file per sample (Bismark cytosine reports or .cov, allc files from GEO); optionally the genome (FASTA), a GTF and a sample sheet.</p>
        <div className="hero-actions">
          <button type="button" onClick={() => setPicking(true)} disabled={busy !== null || !status?.available}>Choose the folder on the server</button>
          <button type="button" className="secondary" onClick={tryExample} disabled={busy !== null || !status?.available}
            title={status && !status.example.ready ? "Downloads the data from GEO the first time (about 520 MB, a few minutes)" : undefined}>
            {busy === "example" ? <><span className="spinner" /> {status?.example.ready ? "Preparing the example…" : "Downloading the example data (a few minutes)…"}</>
              : "Try the example (real data: neurons vs glia, Lister 2013)"}</button>
          {busy === "inspect" && <span className="muted small"><span className="spinner" /> Reading the files…</span>}
        </div>
        {picking && <ServerPicker mode="folder" accept={[]} help="Open the folder that holds the FASTQ files or the methylation call files (they can be in subfolders), then press Use this folder." onClose={() => setPicking(false)} onPick={(t) => { setPicking(false); if (t[0]) chooseFolder(t[0]); }} />}
        {folder && (
          <div style={{ marginTop: 12 }}>
            <p className="small" style={{ margin: "0 0 6px" }}><strong>{folder.label}</strong> <span className="muted">· {fastq ? "reads (FASTQ)" : "methylation calls"} · {folder.files.length} files</span></p>
            <div className="table-wrap">
              <table className="setup-grid">
                <thead><tr><th>Used for</th><th>File</th></tr></thead>
                <tbody>
                  <tr><td>Genome</td><td>
                    <select value={setup.genome ? `shared:${setup.genome}` : folder.pick.genome_fasta ? `folder:${folder.pick.genome_fasta}` : ""} aria-label="Genome"
                      onChange={(e) => {
                        const v = e.target.value;
                        if (v.startsWith("shared:")) setSetup({ ...setup, genome: v.slice(7) });
                        else { setSetup({ ...setup, genome: "" }); setPick("genome_fasta", v.startsWith("folder:") ? v.slice(7) : ""); }
                      }}>
                      <option value="">{fastq ? "(choose a genome)" : "(none: the call files carry the context)"}</option>
                      {fastas.map((f) => <option key={f.rel} value={`folder:${f.rel}`}>{f.rel} (in the folder, {f.size_mb} MB)</option>)}
                      {genomes.map((g) => <option key={g.name} value={`shared:${g.name}`}>{g.name} (shared on the server{g.gtf ? ", with genes" : ""})</option>)}</select></td></tr>
                  {Object.keys(KIND_LABEL).filter((k) => kinds[k]).map((k) => (
                    <tr key={k}><td>{KIND_LABEL[k]}</td>
                      <td><select value={folder.pick[k] ?? ""} onChange={(e) => setPick(k, e.target.value)} aria-label={KIND_LABEL[k]}>
                        <option value="">(not used)</option>{kinds[k].map((f) => <option key={f.rel} value={f.rel}>{f.rel} ({f.size_mb} MB)</option>)}</select></td></tr>))}
                </tbody>
              </table>
            </div>
          </div>
        )}
      </section>

      <section className="card chat-hint">
        <h2 style={{ marginTop: 0 }}>2. Tell PoleStarAI about the samples</h2>
        {folder ? (
          <>
            <p style={{ marginTop: 0 }}>In the chat on the right, in your own words: which samples are in which group, which group is the reference, and the
              genome if the reads need one. PoleStarAI fills in step 3; you can also change anything there yourself.</p>
            <div className="copilot-examples">
              {EXAMPLES.slice(0, 2).map((x) => <button key={x} type="button" className="example" onClick={() => openChat(x)}>{x}</button>)}
            </div>
          </>
        ) : <p className="muted" style={{ margin: 0 }}>Choose your folder first (step 1), or try the example. You can ask questions in the chat at any time.</p>}
      </section>

      {folder && (
        <section className="card">
          <h2>3. Check and start</h2>
          <div className="table-wrap" style={{ maxHeight: 420, overflowY: "auto" }}>
            <table className="setup-grid">
              <thead><tr><th>Sample</th><th>Group</th><th>{fastq ? "Reads" : "Call file"}</th></tr></thead>
              <tbody>{setup.rows.map((r, i) => (
                <tr key={i}>
                  <td><input type="text" value={r.sample_id} onChange={(e) => setRow(i, { sample_id: e.target.value })} aria-label={`Name of sample ${i + 1}`} /></td>
                  <td><input type="text" value={r.group} placeholder="e.g. WT" list="wgbs-groups" onChange={(e) => setRow(i, { group: e.target.value })} aria-label={`Group of ${r.sample_id}`} /></td>
                  <td className="small muted">{fastq ? [r.fastq_1, r.fastq_2].filter(Boolean).map((x) => x!.split("/").pop()).join(" + ") : r.calls?.split("/").pop()}</td>
                </tr>))}
              </tbody>
            </table>
            <datalist id="wgbs-groups">{groups.map((g) => <option key={g} value={g} />)}</datalist>
          </div>
          <div className="row" style={{ flexWrap: "wrap", gap: 12, marginTop: 12 }}>
            <label className="field"><span>Reference group</span>
              <select value={setup.control ?? ""} onChange={(e) => setSetup({ ...setup, control: e.target.value })}>
                <option value="">(choose)</option>{groups.map((g) => <option key={g} value={g}>{g}</option>)}</select></label>
            <label className="field"><span>Compared group</span>
              <select value={setup.case ?? ""} onChange={(e) => setSetup({ ...setup, case: e.target.value })}>
                <option value="">(choose)</option>{groups.map((g) => <option key={g} value={g}>{g}</option>)}</select></label>
            <label className="field"><span>Only these chromosomes (optional)</span>
              <input type="text" value={chromText} placeholder="all" onChange={(e) => setChromText(e.target.value)}
                onBlur={() => setOpt({ chromosomes: chromText.split(/[\s,;]+/).map((c) => c.trim()).filter(Boolean) })} /></label>
            <label className="field"><span>Name (optional)</span>
              <input type="text" value={setup.title ?? ""} onChange={(e) => setSetup({ ...setup, title: e.target.value })} /></label>
          </div>
          {fastq && (
            <details className="small" style={{ marginTop: 8 }}><summary className="muted">Library options</summary>
              <label className="row" style={{ gap: 6 }}><input type="checkbox" checked={!!setup.options?.non_directional} onChange={(e) => setOpt({ non_directional: e.target.checked })} />
                Non-directional library (PBAT, some single-cell protocols)</label>
              <label className="row" style={{ gap: 6 }}><input type="checkbox" checked={setup.options?.deduplicate === false} onChange={(e) => setOpt({ deduplicate: !e.target.checked })} />
                Keep duplicate reads (RRBS or amplicon data)</label>
            </details>)}
          {check && (
            <ul className="check-list" style={{ marginTop: 12 }}>
              {check.lines.map((l, i) => <li key={i}><Badge status={l.status === "warn" ? "warning" : l.status} label={l.status === "pass" ? "ok" : l.status === "warn" ? "note" : "fix"} /><span>{l.text}</span></li>)}
            </ul>
          )}
          <div className="row" style={{ marginTop: 12, gap: 10 }}>
            <button onClick={start} disabled={busy !== null || !check?.ok}>
              {busy === "start" ? <><span className="spinner" /> Starting…</> : "Start the analysis"}</button>
            {!check?.ok && <span className="muted small">Fix the points marked "fix" (or ask PoleStarAI to), then start.</span>}
          </div>
        </section>
      )}

      {jobs.length > 0 && (
        <section className="card">
          <h2>Your methylation analyses</h2>
          <ul className="check-list">
            {jobs.map((j) => (
              <li key={j.id}><Badge status={j.status} /><Link to={`/wgbs/${j.id}`}>{j.title}</Link>
                <span className="muted small">{j.n_samples} samples ({Object.entries(j.groups ?? {}).map(([g, n]) => `${n} ${g}`).join(", ")}) · {j.input_kind === "fastq" ? "from reads" : "from calls"} · {fmtTime(j.created)}</span></li>))}
          </ul>
        </section>
      )}
    </>
  );
}

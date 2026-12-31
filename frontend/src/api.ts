// Typed client for the FastAPI backend (backend/app/main.py).

export type Status = "pass" | "warning" | "fail";

export interface Check {
  id: string;
  status: Status;
  message: string;
  group: "files" | "design";
}

export interface Column {
  name: string;
  levels: Record<string, number>;
  n_levels: number;
  numeric: boolean;
  unique_per_sample: boolean;
  n_missing: number;
}

export interface Proposal {
  sample_id_column: string;
  condition: string | null;
  reference_level: string | null;
  test_level: string | null;
  covariates: string[];
  reasons: string[];
  warnings: string[];
  reference_guessed: boolean;
}

export interface Upload {
  id: string;
  created: string;
  source: "upload" | "example" | "geo" | "fastq";
  example: string | null;
  counts_original_name: string;
  metadata_original_name: string;
  metadata_preview: { columns: string[]; rows: string[][]; n_rows: number };
  counts_preview: { columns: string[]; n_columns: number; first_rows: string[][] };
  columns: Column[];
  proposal: Proposal;
  example_settings: Record<string, unknown> | null;
}

export interface Settings {
  condition: string;
  reference_level: string;
  test_level: string;
  covariates: string[];
  organism: string;
  run_name: string;
  advanced: Record<string, unknown>;
}

export interface CheckResult {
  status: Status;
  n_fail: number;
  n_warning: number;
  checks: Check[];
  settings: Settings;
}

export interface Step {
  id: number;
  name: string;
  description: string;
  critical: boolean;
  status: "pending" | "running" | "success" | "failed" | "skipped" | "cancelled";
  seconds: number | null;
}

export type JobStatus = "queued" | "running" | "success" | "success_with_errors" | "failed" | "cancelled" | "interrupted";

export interface Job {
  id: string;
  upload_id: string;
  status: JobStatus;
  created: string;
  started: string | null;
  finished: string | null;
  settings: Settings;
  dataset: string | null;
  error: string | null;
  steps?: Step[];
  codebank?: { version: string; commit: string | null; tag: string | null; uncommitted_changes: boolean };
}

export interface Example {
  name: string;
  title: string;
  available: boolean;
  make_command: string;
  config: Record<string, unknown>;
}

export interface Figure {
  path: string;
  title: string;
  caption: string;
}

export interface TopGene {
  gene_id: string;
  gene_symbol: string | null;
  log2FoldChange: number;
  padj: number;
}

export interface EnrichmentCollection {
  source: string;
  folder: string;
  n_gene_sets: number;
  n_gene_sets_tested: number;
  ora_up: string | { n_significant: number };
  ora_down: string | { n_significant: number };
  gsea: { n_significant: number };
}

export interface Results {
  run_id: string;
  summary: {
    status: string;
    comparison: string;
    design_formula: string;
    warnings: string[];
    n_samples: number;
    group_sizes: Record<string, number>;
    n_genes_tested: number;
    significance_rule: string;
    n_significant: number;
    n_up: number;
    n_down: number;
    top_up: TopGene[];
    top_down: TopGene[];
    pca_percent_variance: Record<string, number>;
  };
  resolved_params: Record<string, unknown> & {
    condition: string;
    reference_level: string;
    test_level: string;
    covariates: string[];
    organism: string;
  };
  qc: { summary: Record<string, unknown> | null; metrics: Record<string, string>[] };
  exploratory: {
    summary: {
      percent_variance: Record<string, number>;
      pc_association: { variable: string; r2_PC1: number; r2_PC2: number }[];
      flagged_samples: { sample_id: string; flag: string; message: string }[];
    } | null;
    outliers: Record<string, string>[];
  };
  de: { padj_cutoff: number; log2fc_cutoff: number; lfc_shrinkage_used: string; sign_convention: string } | null;
  enrichment: {
    status: string;
    reason?: string;
    collections?: Record<string, EnrichmentCollection>;
  } | null;
  provenance: {
    packages: Record<string, string>;
    r_version: string;
    code_bank: { version: string; commit: string | null; tag: string | null };
    rerun_command: string;
  } | null;
  figures: Record<"qc" | "samples" | "de" | "heatmap", Figure[]>;
  methods_md: string | null;
  report_available: boolean;
}

export interface DeRow {
  gene_id: string;
  gene_symbol: string;
  gene_name: string;
  baseMean: number | null;
  log2FoldChange: number | null;
  padj: number | null;
  pvalue: number | null;
  significant: boolean;
  direction: string;
  note: string;
  [key: string]: unknown;
}

export interface DeTable {
  columns: string[];
  total: number;
  page: number;
  page_size: number;
  rows: DeRow[];
}

// ---- Executor agent ----
export interface AgentSetup {
  source: "model" | "rules";
  model: string | null;
  condition: string | null;
  reference_level: string | null;
  test_level: string | null;
  covariates: string[];
  explanation: string;
  reasons: string[];
  questions: string[];
  warnings: string[];
  fallback_reason?: string;
  differs_from_rules?: boolean;
}

export interface AgentExplain {
  source: "model" | "rules";
  model: string | null;
  items: { id: string; explanation: string; how_to_fix: string }[];
  fallback_reason?: string;
}

export interface AgentWarnings {
  source: "model" | "rules";
  model: string | null;
  headline: string | null;
  items: {
    index: number;
    title: string | null;
    explanation: string;
    what_to_do: string | null;
    severity: "info" | "caution" | "serious";
    original: string;
  }[];
  fallback_reason?: string;
}

export interface ReportStatus {
  available: boolean;
  source?: "model" | "rules";
  model?: string | null;
  section_sources?: Record<string, "model" | "rules">;
  n_removed?: number;
  fallback_reason?: string | null;
  written?: string;
  summary?: string;
  key_findings?: string[];
  pdf_ready?: boolean;
}

export interface SetupOrigin {
  source: "model" | "rules" | "example" | "chat" | "setup_chat"; // chat = a rerun proposed in the Claude chat
  model: string | null;
  changed_by_user: boolean;
  setup_chat?: string; // id of the setup conversation that proposed it
}

// ---- Setup chat (open-weight model) ----
export interface SetupChatItem {
  role: "user" | "assistant";
  text: string;
  at?: string;
  setup?: Settings;
  changes?: string[];
  questions?: string[];
  source?: "model" | "rules";
  model?: string | null;
  problems?: string[];
  guardrail?: { name: string; matched: string; instead: string; message: string }[];
  fallback_reason?: string;
}

export interface SetupChatState {
  id: string;
  transcript: SetupChatItem[];
  setup: Settings;
  source: "model" | "rules";
  model: string | null;
}

// ---- Chat (interpreter agent) ----
export interface ChatItem {
  id?: string; // tool call id while it runs
  role: "user" | "assistant" | "tool" | "error" | "guardrail";
  text?: string;
  name?: string;
  title?: string;
  language?: "python" | "r" | null;
  code?: string | null;
  output?: string;
  ok?: boolean;
  error?: boolean;
  files?: string[];
  blocked?: boolean; // stopped by the guardrails (not a code-bank method), never ran
  rerun?: { settings: Settings; changes: Record<string, unknown>; reason: string; upload_id: string; guardrail?: string };
  pending?: boolean;
}

export type ChatEvent =
  | { type: "text"; text: string }
  | { type: "thinking" }
  | { type: "tool_start"; id: string; name: string; title: string; code?: string | null; language?: string | null }
  | ({ type: "tool_end"; id: string } & ChatItem)
  | { type: "error"; text: string }
  | { type: "guardrail"; text: string }
  | { type: "done" };

// ---- Optional analyses on a run (whatever the code bank's manifest offers) ----
export type ExtraModule = string;

export interface ExtraFormField {
  name: string; type: "number" | "integer" | "enum" | "bool" | "text" | "run_group"; label?: string; help?: string;
  default?: unknown; min?: number; max?: number; options?: { value: string; label: string }[];
}
export interface ExtraForm {
  module: string; title: string; description: string;
  inputs: { name: string; label?: string; accept?: string[]; multiple?: boolean; required?: boolean; help?: string;
    pick?: "file" | "files" | "folder" }[];
  form: ExtraFormField[];
}
export interface IgvConfig {
  species: string;
  reference: { species: string; label: string; ready: boolean; missing: string[]; status: string; error: string | null };
  groups: { name: string; role: "test" | "reference"; samples: string[]; junctions: boolean;
    tracks: { sample: string; bam: string; bai: string; junctions: boolean }[] }[];
  bam_source: string | null; missing_bams: string[];
}
export interface ServerEntry { name: string; path: string; dir: boolean; size: number | null; note?: string | null }
export interface ServerListing {
  roots: { key: string; label: string; path: string }[]; root: string | null; root_label?: string; path: string;
  parent?: string | null; entries: ServerEntry[]; truncated: boolean;
}
export interface ExtraColumn {
  label: string; value?: string; fallback?: string; template?: string;
  format?: "num0" | "num2" | "p" | "flag"; style?: "small" | "sign";
}

export interface ExtraAnalysis {
  id: string;
  module: ExtraModule;
  title: string;
  status: "queued" | "running" | "success" | "success_with_errors" | "failed" | "interrupted";
  created: string;
  finished: string | null;
  error: string | null;
  note: string | null;
  settings: Record<string, unknown>;
  inputs: { input: string; files: string[]; used: Record<string, string> }[];
  steps: { name: string; description: string; status: string }[];
  run_id?: string;
  headline?: string[];
  tiles?: { label: string; value: number | string | null; style?: "up" | "down" | null }[];
  figures?: Figure[];
  top_tables?: { title: string; columns: ExtraColumn[]; empty: string; rows: Record<string, string>[] }[];
  methods_md?: string | null;
  summary?: Record<string, any>; // eslint-disable-line @typescript-eslint/no-explicit-any
  tables?: string[];
  validation?: { checks: Check[] } | null;
}

// ---- Cross-study comparison ----
export interface CompareRun { id: string; label: string; dataset: string | null; comparison: string; created: string }
export interface StudySpec {
  kind: "run" | "table"; label: string; flip?: boolean; job_id?: string; file?: number;
  organism?: string; comparison?: string; dataset?: string | null; file_name?: string;
}
export interface ComparisonItem { id: string; title: string; status: string; created: string; finished: string | null; studies: StudySpec[] }
export interface Corr { r: number | null; p: number | null; n: number }
export interface Fisher { p: number | null; odds_ratio: number | null }
export interface RrhoBest { quadrant: string; overlap: number; expected: number; padj: number; neg_log10_padj: number; top_genes: string[]; meaning: string; genes_file?: string }
export interface PathwayPair {
  collection: string; n_pathways: number; spearman_NES: number | null; n_significant_a: number; n_significant_b: number;
  n_significant_both: number; n_same_direction: number; n_opposite_direction: number; figure: string | null;
  top_shared: { pathway: string; NES_a: number; NES_b: number }[];
}
export interface ComparePair {
  study_a: string; study_b: string; n_shared_genes: number; n_significant_a: number; n_significant_b: number;
  n_significant_both: number; n_same_direction: number; n_opposite_direction: number;
  up_up: number; down_down: number; up_down: number; down_up: number; expected_up_up: number; expected_down_down: number;
  fisher_up_up: Fisher; fisher_down_down: Fisher; jaccard: number | null; direction_agreement: number | null;
  pearson_log2FC: Corr; spearman_log2FC: Corr; spearman_log2FC_significant_either: Corr;
  top_shared_up: { gene: string; log2FC_a: number; log2FC_b: number }[];
  top_shared_down: { gene: string; log2FC_a: number; log2FC_b: number }[];
  top_opposite: { gene: string; log2FC_a: number; log2FC_b: number }[];
  rrho: { status?: string; reason?: string; pattern?: string; best?: Record<string, RrhoBest>; n_genes?: number };
  pathways: PathwayPair[];
  figures: { scatter: string | null; overlap: string | null; rrho: string | null };
  tables: string[];
}
export interface StudyResult {
  label: string; source: string; comparison: string; organism: string; gene_id_type: string; flipped: boolean;
  n_genes: number; n_matched: number; n_significant: number; n_up: number; n_down: number;
}
export interface Comparison extends ComparisonItem {
  error: string | null; settings: { padj_cutoff: number; log2fc_cutoff: number; compare_pathways: boolean };
  steps: { name: string; description: string; status: string }[];
  run_id?: string; study_results?: StudyResult[]; match_method?: string; rank_by?: string; significance_rule?: string;
  n_genes_in_all_studies?: number; pairs?: ComparePair[]; figures?: { path: string; title: string; caption: string }[];
  pathway_collections?: { collection: string; n_pathways: number; n_significant_in_two_or_more: number;
    n_consistent_in_two_or_more: number; heatmap: string | null; table: string | null }[];
  pathways_status?: { status: string; reason?: string; gsea_source?: Record<string, string>; padj_cutoff?: number } | null;
  recurrent_genes?: Record<string, string>[]; warnings?: string[]; methods_md?: string | null; tables?: string[];
  validation?: { checks: Check[] } | null;
}

// ---- Import from GEO ----
export interface GeoInfo {
  accession: string;
  title: string;
  summary: string;
  overall_design: string;
  organisms: string[];
  library_strategies: string[];
  n_samples: number;
  url: string;
  samples: { geo_accession: string; title: string; characteristics: Record<string, string> }[];
  counts_options: { id: string; label: string; source: "ncbi" | "supplementary"; file: string; likely: boolean }[];
  recommended: string | null;
  warnings: string[];
}

export interface KeyStatus {
  configured: boolean;
  source: "environment" | "keychain" | "file" | null;
  masked: string | null;
  model: string;
  can_change: boolean;
  storage: string | null;
}

export class ApiError extends Error {}

// ---- Start from FASTQ (files already on the server) ----
export interface FromFastq { job_id: string; folder: string; modules: Record<string, { available: boolean; why?: string }> }
export interface FastqReference {
  species: string; label: string; files_ready: boolean; star_index: boolean; salmon_index: boolean; dir: string;
  download: { status?: string; file?: string | null; error?: string };
}
export interface FastqFolderItem { name: string; n_files: number; gb: number; modified: string }
export interface FastqHome {
  incoming: string; folders: FastqFolderItem[]; references: FastqReference[]; steps: { id: string; label: string }[];
  required_steps: string[]; max_threads: number; jobs: FastqJob[];
}
export interface FastqSample { sample: string; r1: string | null; r2: string | null; gb: number }
export interface FastqFolder {
  folder: string; path: string; samples: FastqSample[]; layout: string; problems: string[]; gb: number;
  suggestion: { groups: Record<string, string>; control: string | null; origin: string };
}
export interface FastqAssist {
  groups: Record<string, string>; control: string | null; batch: Record<string, string>; species: string | null; note: string; origin: string;
}
export interface FastqSpec {
  folder: string; groups: Record<string, string>; batch: Record<string, string>; control: string | null; species: string | null;
  steps: string[]; threads: number; description: string; setup_origin?: string | null;
}
export interface FastqCheck {
  ok: boolean; lines: { status: "pass" | "note" | "fail"; text: string }[]; steps: string[]; threads: number;
  estimate_hours: number; need_gb: number; free_gb: number;
}
export interface FastqStep { id: string; label: string; status: string; seconds: number | null; facts: string[] }
export interface FastqJob {
  id: string; status: string; created: string; started: string | null; finished: string | null; error: string | null;
  folder: string; species: string; control: string; groups: Record<string, string>; steps: string[]; threads: number;
  layout: string; n_samples: number; gb: number; description: string; upload_id: string | null;
  progress?: number; step_list?: FastqStep[]; current?: string | null; files?: { label: string; path: string }[];
  comparisons?: string[]; log_tail?: string[];
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, init);
  if (!res.ok) {
    let detail = `${res.status} ${res.statusText}`;
    try {
      const body = await res.json();
      if (typeof body.detail === "string") detail = body.detail;
      else if (Array.isArray(body.detail)) detail = body.detail.map((d: { msg: string }) => d.msg).join("; ");
    } catch {
      /* not JSON */
    }
    throw new ApiError(detail);
  }
  return res.json() as Promise<T>;
}

const json = (body: unknown): RequestInit => ({
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});

// Data behind the interactive plots (one list per field)
export type DePoints = {
  n: number; gene_id: string[]; label: string[]; name: string[]; log2fc: number[]; padj: (number | null)[];
  pvalue: (number | null)[]; base_mean: (number | null)[]; direction: string[]; padj_cutoff: number; log2fc_cutoff: number;
  cell_type?: string;
};
export type PcaPoints = {
  samples: string[]; pcs: Record<string, (number | null)[]>; metadata: Record<string, string[]>;
  percent_variance: Record<string, number | null>;
};
export type UmapPoints = {
  n_cells: number; n_total: number; x: number[]; y: number[];
  colour_by: Record<string, { levels: string[]; codes: number[] }>;
};

export const api = {
  examples: () => request<Example[]>("/api/examples"),
  useExample: (name: string) => request<Upload>(`/api/examples/${name}`, { method: "POST" }),
  upload: (counts: File, metadata: File) => {
    const form = new FormData();
    form.append("counts", counts);
    form.append("metadata", metadata);
    return request<Upload>("/api/uploads", { method: "POST", body: form });
  },
  getUpload: (id: string, condition?: string) =>
    request<Upload>(`/api/uploads/${id}` + (condition ? `?condition=${encodeURIComponent(condition)}` : "")),
  check: (id: string, s: Settings) => request<CheckResult>(`/api/uploads/${id}/check`, json(s)),
  startRun: (uploadId: string, s: Settings, origin?: SetupOrigin) =>
    request<Job>("/api/runs", json({ upload_id: uploadId, ...s, setup_origin: origin ?? null })),
  setupChat: (id: string) => request<SetupChatState>(`/api/uploads/${id}/setup-chat`),
  sendSetupChat: (id: string, text: string, current?: Settings, model?: ChatModelId) =>
    request<SetupChatState>(`/api/uploads/${id}/setup-chat`, json({ text, current: current ?? null, model: model ?? null })),
  resetSetupChat: (id: string) => request<SetupChatState>(`/api/uploads/${id}/setup-chat`, { method: "DELETE" }),
  agentStatus: () => request<{ available: boolean; model: string; detail: string }>("/api/agent/status"),
  agentSetup: (id: string, condition?: string) =>
    request<AgentSetup>(`/api/uploads/${id}/agent/setup` + (condition ? `?condition=${encodeURIComponent(condition)}` : ""),
      { method: "POST" }),
  agentExplainCheck: (id: string) => request<AgentExplain>(`/api/uploads/${id}/agent/explain-check`, { method: "POST" }),
  settings: () => request<{ anthropic: KeyStatus }>("/api/settings"),
  saveKey: (key: string) => request<{ anthropic: KeyStatus; message: string }>("/api/settings/anthropic-key", {
    method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ key }),
  }),
  deleteKey: () => request<{ anthropic: KeyStatus }>("/api/settings/anthropic-key", { method: "DELETE" }),
  chatStatus: () => request<{ configured: boolean; model: string; detail: string }>("/api/chat/status"),
  chats: (jobId: string) => request<{ id: string; created: string; title: string | null }[]>(`/api/runs/${jobId}/chats`),
  newChat: (jobId: string) => request<{ id: string; transcript: ChatItem[] }>(`/api/runs/${jobId}/chats`, { method: "POST" }),
  chat: (jobId: string, id: string) => request<{ id: string; transcript: ChatItem[] }>(`/api/runs/${jobId}/chats/${id}`),
  // Streams Claude's answer: calls onEvent for every server-sent event until the answer is complete
  sendChat: async (jobId: string, id: string, text: string, onEvent: (e: ChatEvent) => void) => {
    const res = await fetch(`/api/runs/${jobId}/chats/${id}/messages`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text }),
    });
    if (!res.ok || !res.body) throw new ApiError(`${res.status} ${res.statusText}`);
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buf = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true });
      let i;
      while ((i = buf.indexOf("\n\n")) >= 0) {
        const chunk = buf.slice(0, i);
        buf = buf.slice(i + 2);
        const line = chunk.split("\n").find((l) => l.startsWith("data: "));
        if (line) onEvent(JSON.parse(line.slice(6)) as ChatEvent);
      }
    }
  },
  reportStatus: (jobId: string) => request<ReportStatus>(`/api/runs/${jobId}/report`),
  buildReport: (jobId: string, refresh = false) =>
    request<ReportStatus>(`/api/runs/${jobId}/report` + (refresh ? "?refresh=true" : ""), { method: "POST" }),
  agentRunWarnings: (jobId: string) => request<AgentWarnings>(`/api/runs/${jobId}/agent/warnings`, { method: "POST" }),
  runs: () => request<Job[]>("/api/runs"),
  run: (id: string) => request<Job>(`/api/runs/${id}`),
  cancel: (id: string) => request<Job>(`/api/runs/${id}/cancel`, { method: "POST" }),
  results: (id: string) => request<Results>(`/api/runs/${id}/results`),
  plotDe: (id: string) => request<DePoints>(`/api/runs/${id}/plot/de`),
  plotPca: (id: string) => request<PcaPoints>(`/api/runs/${id}/plot/pca`),
  de: (id: string, q: Record<string, string | number>) =>
    request<DeTable>(`/api/runs/${id}/de?` + new URLSearchParams(Object.entries(q).map(([k, v]) => [k, String(v)]))),
  enrichment: (id: string, folder: string, kind: string) =>
    request<{ rows: Record<string, string>[]; figure: string | null }>(`/api/runs/${id}/enrichment/${folder}/${kind}`),
  geoInspect: (accession: string) => request<GeoInfo>("/api/geo/inspect", json({ accession })),
  geoImport: (accession: string, countsOption: string) =>
    request<Upload & { description: string }>("/api/geo/import", json({ accession, counts_option: countsOption })),
  extras: (jobId: string) =>
    request<{ available: Record<string, string>; forms: Record<string, ExtraForm>; analyses: Record<string, ExtraAnalysis | null>;
      from_fastq: FromFastq | null }>(`/api/runs/${jobId}/extras`),
  startExtraFromFastq: (jobId: string, module: ExtraModule, settings: Record<string, string> = {}) =>
    request<ExtraAnalysis>(`/api/runs/${jobId}/extras/${module}/from-fastq`, json({ settings })),
  fastqHome: () => request<FastqHome>("/api/fastq/folders"),
  fastqFolder: (name: string) => request<FastqFolder>(`/api/fastq/folders/${encodeURIComponent(name)}`),
  fastqAssist: (folder: string, description: string) => request<FastqAssist>("/api/fastq/assist", json({ folder, description })),
  fastqReference: (species: string) => request<FastqReference>(`/api/fastq/references/${species}`, { method: "POST" }),
  fastqCheck: (spec: FastqSpec) => request<FastqCheck>("/api/fastq/check", json(spec)),
  fastqStart: (spec: FastqSpec) => request<FastqJob>("/api/fastq/jobs", json(spec)),
  fastqJob: (id: string) => request<FastqJob>(`/api/fastq/jobs/${id}`),
  fastqCancel: (id: string) => request<FastqJob>(`/api/fastq/jobs/${id}/cancel`, { method: "POST" }),
  fastqToDataset: (id: string) => request<Upload>(`/api/fastq/jobs/${id}/dataset`, { method: "POST" }),
  extra: (jobId: string, module: ExtraModule) => request<ExtraAnalysis>(`/api/runs/${jobId}/extras/${module}`),
  igv: (jobId: string) => request<IgvConfig>(`/api/runs/${jobId}/igv`),
  igvChooseBams: (jobId: string, picks: string[]) =>
    request<{ matched: string[]; not_found: string[] }>(`/api/runs/${jobId}/igv/bams`, json({ picks })),
  serverFiles: (root?: string, path = "", accept: string[] = []) => {
    const q = new URLSearchParams();
    if (root) { q.set("root", root); q.set("path", path); if (accept.length) q.set("accept", accept.join(",")); }
    return request<ServerListing>(`/api/server-files?${q}`);
  },
  startExtra: (jobId: string, module: ExtraModule, files: Record<string, File[]>, fields: Record<string, string>,
    picks: Record<string, string[]> = {}) => {
    const form = new FormData();
    Object.entries(files).forEach(([name, fs]) => fs.forEach((f) => form.append(name, f)));
    Object.entries(picks).forEach(([name, ts]) => ts.forEach((t) => form.append(`server:${name}`, t)));
    Object.entries(fields).forEach(([k, v]) => form.append(k, v));
    return request<ExtraAnalysis>(`/api/runs/${jobId}/extras/${module}`, { method: "POST", body: form });
  },
  comparisons: () => request<{ available: boolean; comparisons: ComparisonItem[]; runs: CompareRun[] }>("/api/comparisons"),
  comparison: (id: string) => request<Comparison>(`/api/comparisons/${id}`),
  startComparison: (spec: { title?: string; studies: StudySpec[]; padj_cutoff: number; log2fc_cutoff: number; compare_pathways: boolean },
    files: File[]) => {
    const form = new FormData();
    form.append("spec", JSON.stringify(spec));
    files.forEach((f) => form.append("files", f));
    return request<Comparison>("/api/comparisons", { method: "POST", body: form });
  },
  options: () =>
    request<{ parameters: Record<string, { type: string; values?: string[]; default: unknown; description?: string }> }>("/api/options"),
  dataTypes: () => request<DataType[]>("/api/data-types"),
  sc: {
    status: () => request<ScStatus>("/api/sc/status"),
    upload: (file: File) => {
      const form = new FormData();
      form.append("file", file);
      return request<{ upload_id: string; path: string; kind: "tenx" | "rds" }>("/api/sc/uploads", { method: "POST", body: form });
    },
    inspect: (input: ScInput) => request<ScInputInfo>("/api/sc/inspect", json(input)),
    assist: (samples: ScSample[], messages: ScMessage[], current: Partial<ScSpec>, model?: ChatModelId) =>
      request<ScProposal>("/api/sc/assist", json({ samples, messages, current, model: model ?? null })),
    check: (spec: ScSpec) => request<{ ok: boolean; lines: { status: "pass" | "note" | "fail"; text: string }[] }>("/api/sc/check", json(spec)),
    start: (spec: ScSpec) => request<ScJob>("/api/sc/jobs", json(spec)),
    jobs: () => request<ScJob[]>("/api/sc/jobs"),
    job: (id: string) => request<ScOverview>(`/api/sc/jobs/${id}`),
    cancel: (id: string) => request<ScJob>(`/api/sc/jobs/${id}/cancel`, { method: "POST" }),
    plotUmap: (id: string) => request<UmapPoints>(`/api/sc/jobs/${id}/plot/umap`),
    plotDe: (id: string, cellType: string) =>
      request<DePoints>(`/api/sc/jobs/${id}/plot/de?` + new URLSearchParams({ cell_type: cellType })),
    de: (id: string, cellType: string, q = "", significant = false) =>
      request<{ cell_type: string; total: number; rows: ScDeRow[] }>(
        `/api/sc/jobs/${id}/de?` + new URLSearchParams({ cell_type: cellType, q, significant: String(significant) })),
    chat: (id: string) => request<{ transcript: ScMessage[] }>(`/api/sc/jobs/${id}/chat`),
    ask: (id: string, question: string, model?: ChatModelId) =>
      request<{ transcript: ScMessage[] }>(`/api/sc/jobs/${id}/chat`, json({ question, model: model ?? null })),
    resetChat: (id: string) => request<{ transcript: ScMessage[] }>(`/api/sc/jobs/${id}/chat`, { method: "DELETE" }),
  },
  msi: {
    status: () => request<MsiStatus>("/api/msi/status"),
    inspect: (server: string) => request<MsiFolder>("/api/msi/inspect", json({ server })),
    example: () => request<MsiSetup & { folder: string; folder_label: string; files: MsiFile[] }>("/api/msi/example", { method: "POST" }),
    assist: (spec: MsiSpec, messages: { role: string; text: string }[], model: ChatModelId) =>
      request<{ answer: string; setup: MsiSetup; changes: string[]; files?: MsiFile[] }>("/api/msi/assist", json({ spec, messages, model })),
    check: (spec: MsiSpec) => request<{ ok: boolean; lines: { status: string; text: string }[] }>("/api/msi/check", json(spec)),
    start: (spec: MsiSpec) => request<MsiJob>("/api/msi/jobs", json(spec)),
    jobs: () => request<MsiJob[]>("/api/msi/jobs"),
    job: (id: string) => request<MsiOverview>(`/api/msi/jobs/${id}`),
    cancel: (id: string) => request<MsiJob>(`/api/msi/jobs/${id}/cancel`, { method: "POST" }),
    peaks: (id: string, mode: string, region: string, q: string, onlySig: boolean) =>
      request<{ rows: MsiPeak[]; total: number }>(`/api/msi/jobs/${id}/peaks?` + new URLSearchParams({ mode, region, q, only_significant: String(onlySig) })),
    ions: (id: string, mode: string) => request<MsiIonIndex>(`/api/msi/jobs/${id}/ions?mode=${encodeURIComponent(mode)}`),
    ion: (id: string, mode: string, i: number) => request<MsiImages & { label: string; max: number | null; pixel_size_um: number | null }>(`/api/msi/jobs/${id}/ions/${i}?mode=${encodeURIComponent(mode)}`),
    map: (id: string, mode: string, kind: "territory" | "atlas") => request<MsiImages & { categories: string[] }>(`/api/msi/jobs/${id}/map/${kind}?mode=${encodeURIComponent(mode)}`),
    chat: (id: string) => request<{ transcript: ScMessage[] }>(`/api/msi/jobs/${id}/chat`),
    ask: (id: string, question: string, model: ChatModelId) => request<{ transcript: ScMessage[] }>(`/api/msi/jobs/${id}/chat`, json({ question, model })),
    resetChat: (id: string) => request<{ transcript: ScMessage[] }>(`/api/msi/jobs/${id}/chat`, { method: "DELETE" }),
    designReview: (spec: MsiSpec, messages: { role: string; text: string }[], model: ChatModelId) =>
      request<DesignReview>("/api/msi/design-review", json({ spec, messages, model })),
    ai: (id: string) => request<{ analyses: AiAnalysis[]; model_choice: string }>(`/api/msi/jobs/${id}/ai`),
    aiRun: (id: string, aid: string) => request<{ analyses: AiAnalysis[]; model_choice: string }>(`/api/msi/jobs/${id}/ai/${aid}/run`, { method: "POST" }),
    aiFileUrl: (id: string, aid: string, rel: string, download = false) =>
      `/api/msi/jobs/${id}/ai/${aid}/files/${rel.split("/").map(encodeURIComponent).join("/")}${download ? "?download=true" : ""}`,
  },
  rare: {
    status: () => request<RareStatus>("/api/rare/status"),
    inspect: (server: string) => request<RareFolder>("/api/rare/inspect", json({ server })),
    example: () => request<RareFolder & RareSetup & { description: string; min_cohort: number }>("/api/rare/example", { method: "POST" }),
    assist: (spec: RareSpec, messages: { role: string; text: string }[], model: ChatModelId) =>
      request<{ answer: string; setup: RareSetup; changes: string[] }>("/api/rare/assist", json({ spec, messages, model })),
    check: (spec: RareSpec) => request<{ ok: boolean; lines: { status: string; text: string }[] }>("/api/rare/check", json(spec)),
    start: (spec: RareSpec) => request<RareJob>("/api/rare/jobs", json(spec)),
    jobs: () => request<RareJob[]>("/api/rare/jobs"),
    job: (id: string) => request<RareOverview>(`/api/rare/jobs/${id}`),
    cancel: (id: string) => request<RareJob>(`/api/rare/jobs/${id}/cancel`, { method: "POST" }),
    candidates: (id: string, proband: string) => request<{ rows: RareCandidate[] }>(`/api/rare/jobs/${id}/candidates?proband=${encodeURIComponent(proband)}`),
    qc: (id: string) => request<{ rows: Record<string, string | number | boolean | null>[] }>(`/api/rare/jobs/${id}/qc`),
    chat: (id: string) => request<{ transcript: ScMessage[] }>(`/api/rare/jobs/${id}/chat`),
    ask: (id: string, question: string, model: ChatModelId) => request<{ transcript: ScMessage[] }>(`/api/rare/jobs/${id}/chat`, json({ question, model })),
    resetChat: (id: string) => request<{ transcript: ScMessage[] }>(`/api/rare/jobs/${id}/chat`, { method: "DELETE" }),
  },
  wgbs: {
    status: () => request<WgbsStatus>("/api/wgbs/status"),
    inspect: (server: string) => request<WgbsFolder>("/api/wgbs/inspect", json({ server })),
    example: () => request<WgbsFolder & WgbsSetup & { description: string }>("/api/wgbs/example", { method: "POST" }),
    assist: (spec: WgbsSpec, messages: ScMessage[], model: ChatModelId) =>
      request<{ answer: string; setup: WgbsSetup; changes: string[] }>("/api/wgbs/assist", json({ spec, messages, model })),
    check: (spec: WgbsSpec) => request<{ ok: boolean; lines: { status: string; text: string }[] }>("/api/wgbs/check", json(spec)),
    start: (spec: WgbsSpec) => request<WgbsJob>("/api/wgbs/jobs", json(spec)),
    jobs: () => request<WgbsJob[]>("/api/wgbs/jobs"),
    job: (id: string) => request<WgbsOverview>(`/api/wgbs/jobs/${id}`),
    cancel: (id: string) => request<WgbsJob>(`/api/wgbs/jobs/${id}/cancel`, { method: "POST" }),
    qc: (id: string) => request<{ rows: Record<string, string | number | boolean | null>[] }>(`/api/wgbs/jobs/${id}/qc`),
    dmrs: (id: string) => request<{ rows: Record<string, string | number | null>[]; total: number }>(`/api/wgbs/jobs/${id}/dmrs`),
    genes: (id: string, q = "") => request<{ rows: Record<string, string | number | boolean | null>[]; total: number; tested: boolean }>(`/api/wgbs/jobs/${id}/genes?q=${encodeURIComponent(q)}`),
    chat: (id: string) => request<{ transcript: ScMessage[] }>(`/api/wgbs/jobs/${id}/chat`),
    ask: (id: string, question: string, model: ChatModelId) => request<{ transcript: ScMessage[] }>(`/api/wgbs/jobs/${id}/chat`, json({ question, model })),
    resetChat: (id: string) => request<{ transcript: ScMessage[] }>(`/api/wgbs/jobs/${id}/chat`, { method: "DELETE" }),
  },
  copilot: {
    status: () => request<CopilotStatus>("/api/copilot/status"),
    guide: (message: string, page: string, history: { role: string; text: string }[], model: ChatModelId) =>
      request<{ text: string; actions: CopilotAction[]; model: string | null }>("/api/copilot/guide", json({ message, page, history, model })),
    run: (id: string) => request<{ transcript: ScMessage[] }>(`/api/runs/${id}/copilot`),
    ask: (id: string, question: string, model: ChatModelId) =>
      request<{ transcript: ScMessage[] }>(`/api/runs/${id}/copilot`, json({ question, model })),
    reset: (id: string) => request<{ transcript: ScMessage[] }>(`/api/runs/${id}/copilot`, { method: "DELETE" }),
    compare: (message: string, page: string, history: { role: string; text: string }[], model: ChatModelId) =>
      request<{ text: string; actions: CopilotAction[]; model: string | null }>("/api/copilot/compare", json({ message, page, history, model })),
    compareStart: (runs: string[]) => request<{ id: string }>("/api/copilot/compare/start", json({ runs })),
    explain: (body: { title: string; caption: string; summary: string; page: string; model: ChatModelId }) =>
      request<{ text: string; model: string | null }>("/api/copilot/explain", json(body)),
  },
};

// The chat panel
export type ChatModelId = "ollama" | "claude";
export type CopilotStatus = Record<ChatModelId, { available: boolean; model: string; detail: string }>;
export type CopilotAction = { label: string; action: string };

export interface DataType {
  id: string; title: string; status: "ready" | "not_installed" | "coming"; path: string | null; description: string; why?: string | null; runs?: number;
}
export interface ScStatus {
  available: boolean; why: string | null; references: Record<string, string>;
  settings: Record<string, (string | number)[]>; steps: { name: string; description: string }[];
  python?: boolean; star?: boolean; v011?: boolean;
  genomes?: { species: string; label: string; ready: boolean; downloading: boolean }[];
}
export interface ScInput { server?: string; upload_id?: string; sample_column?: string }
export interface ScSample { sample: string; format?: string; cells?: number | null; values?: Record<string, string>; lanes?: number; size_gb?: number }
export interface ScInputInfo {
  kind: "tenx" | "rds" | "fastq"; path: string; samples: ScSample[]; skipped: string[]; columns: Record<string, string[]>;
  object?: string; n_cells?: number; n_genes?: number; sample_columns?: string[]; sample_column?: string;
}
export interface ScMessage { role: "user" | "assistant" | "guardrail"; text: string; files?: string[]; model?: string; at?: string }
export interface ScSpec extends ScInput {
  title?: string; description?: string; groups: Record<string, string>; donors?: Record<string, string>;
  reference_level: string; test_level: string; annotation_reference: string; organism?: string | null;
  settings?: Record<string, string | number>; setup_origin?: string; transcript?: ScMessage[];
  assay?: "cells" | "nuclei"; bulk_server?: string; bulk_samples_server?: string; bulk_condition?: string; extra_layers_server?: string[];
}
export interface ScProposal {
  reply: string; groups: Record<string, string>; donors: Record<string, string>; reference_level: string | null; test_level: string | null;
  annotation_reference: string; settings: Record<string, string | number>; organism?: string | null; origin: string; notes: string[];
}
export interface ScJob {
  id: string; title: string; status: JobStatus; created: string; finished: string | null; samples: string[];
  config: Record<string, unknown>; error?: string | null;
}
export interface ScStep { name: string; description: string; status: "waiting" | "running" | "success" | "failed" | "stopped"; seconds: number | null }
export interface ScDeRow { gene: string; gene_id: string; baseMean: string; log2FoldChange: string; padj: string; pvalue: string; significant: string; direction: string }
export interface ScMoreItem { ran: boolean; why?: string; method?: string; note?: string; limits?: string; top?: string[];
  flags?: string[]; per_cell_type?: Record<string, string>; [k: string]: unknown }
export interface ScOverview extends ScJob {
  more?: { velocity?: ScMoreItem; communication?: ScMoreItem; splicing?: ScMoreItem; polya_sites?: ScMoreItem;
           integration?: { bulk_deconvolution: ScMoreItem; mofa: ScMoreItem } };
  started: string | null; description: string; groups: Record<string, string>; donors: Record<string, string>;
  input: { kind: string; path: string; server?: string | null; upload_id?: string | null; sample_column?: string | null };
  steps: ScStep[]; progress: number; log_tail: string[]; run_id?: string; headline?: string[];
  summary?: Record<string, any>; validation?: { checks: { id: string; status: string; message: string }[] } | null;
  qc?: { rule: string; cells_before: number; cells_after: number; flags: { sample_id: string; flag: string; message: string }[] } | null;
  qc_per_sample?: Record<string, string>[]; doublets?: Record<string, any> | null; clusters?: Record<string, any> | null;
  cell_types?: Record<string, any> | null; cell_types_per_cluster?: Record<string, string>[]; markers?: { top_markers: Record<string, string[]> } | null;
  composition?: Record<string, any> | null; composition_test?: Record<string, string>[];
  pseudobulk?: { tested?: boolean; reason?: string; significance_rule?: string; sign_convention?: string; design_formula?: string;
    cell_types?: Record<string, { n_cells: number; samples: Record<string, number>; n_genes_tested: number; n_significant: number; n_up: number; n_down: number;
      top_up: string[]; top_down: string[]; covariates_used: string[] }>; not_tested?: Record<string, string> };
  methods_md?: string | null; figures?: Figure[]; tables?: { path: string; label: string }[];
}

export const scFileUrl = (id: string, path: string, download = false) =>
  `/api/sc/jobs/${id}/files/${path}` + (download ? "?download=true" : "");

export const chatFileUrl = (jobId: string, convId: string, path: string, download = false) =>
  `/api/runs/${jobId}/chats/${convId}/files/${path}` + (download ? "?download=true" : "");

export const fileUrl = (jobId: string, path: string, download = false) =>
  `/api/runs/${jobId}/files/${path}` + (download ? "?download=true" : "");

export const codeZipUrl = (jobId: string, includeData = false) =>
  `/api/runs/${jobId}/code` + (includeData ? "?include_data=true" : "");

export const extraFileUrl = (jobId: string, module: ExtraModule, path: string, download = false) =>
  `/api/runs/${jobId}/extras/${module}/files/${path}` + (download ? "?download=true" : "");

export const compareFileUrl = (id: string, path: string, download = false) =>
  `/api/comparisons/${id}/files/${path}` + (download ? "?download=true" : "");

// ---- Spatial lipidomics (MALDI-MSI) ----------------------------------------------------------------------------
export interface MsiStatus { available: boolean; why: string | null; version: string | null; references: Record<string, boolean>;
  example: { ready: boolean; brain: boolean; title: string | null; why: string | null }; matrices: string[];
  internal_standards?: { id: string; label: string }[]; steps: { name: string; text: string }[] }
export interface MsiFile { rel: string; name: string; ibd: boolean; size_gb: number; polarity: string | null; n_spectra: number | null;
  pixel_size_um: number | null; mode: string; slide: string }
export interface MsiFolder { folder: string; folder_label: string; files: MsiFile[]; slides: string[]; modes: string[];
  sheet: { file: string; rows: Record<string, string>[] } | null; missing_ibd: string[] }
export interface MsiRow { sample_id: string; group: string; slide: string; section: number; pair?: string; sex?: string; animal?: string }
export interface MsiSetup { rows: MsiRow[]; control?: string; case?: string; species?: string; tissue?: string; matrix?: string;
  matrix_by_mode?: Record<string, string>; internal_standards?: string; plane?: string;
  pixel_size_um?: number | null; title?: string; description?: string; bregma?: number[] | null; guide?: string;
  design_review?: { summary: string; applied: string[] } | null; extra_analyses?: ExtraAnalysis[]; ai_model?: "local" | "claude" }
export interface ExtraAnalysis { id: string; title: string; why: string; plan: string; approved: boolean }
export interface DesignRecommendation { id: string; kind: "setting" | "input" | "info"; title: string; why: string;
  changes: Partial<MsiSetup>; default: boolean }
export interface DesignReview { summary: string; facts: string[]; recommendations: DesignRecommendation[];
  extra_analyses: ExtraAnalysis[]; model: string | null; note?: string }
export interface AiStep { n: number; action: string; thought: string; description?: string; code?: string; result?: string;
  ok?: boolean; new_files?: string[]; seconds?: number }
export interface AiAnalysis { id: string; title: string; why?: string; plan?: string; status: string; model?: string;
  model_choice?: string; summary?: string; findings?: string[]; caveats?: string[]; files?: string[]; steps?: AiStep[];
  error?: string; started?: string; finished?: string }
export interface MsiSpec extends MsiSetup { folder?: string; server?: string; folder_label?: string; files: MsiFile[]; transcript?: ScMessage[] }
export interface MsiJob { id: string; title: string; status: string; created: string; finished: string | null; error?: string | null;
  modes: string[]; rows: MsiRow[]; species?: string; tissue?: string; control?: string; case?: string; folder_label?: string;
  description?: string; codebank_version?: string; matrix?: string;
  matrix_by_mode?: Record<string, string>; internal_standards?: string; bregma?: number[] | null; guide?: string;
  design_review?: { summary: string; applied: string[] } | null; extra_analyses?: ExtraAnalysis[]; ai_model?: string }
export interface MsiFigure { file: string; pdf: string; kind: string; legend: string }
export interface MsiMode { mode: string; sections?: Record<string, string | number | boolean | null>[]; section_figures?: string[];
  mass_accuracy?: Record<string, unknown>; regions: { name: string; kind: string; label: string; sections: number }[];
  registration?: Record<string, string | number | boolean | null>[]; registration_figures?: string[];
  territories?: Record<string, string | number | boolean | null>[]; figures: MsiFigure[]; tables: Record<string, string>; excel?: string;
  summary?: Record<string, Record<string, unknown>> }
export interface MsiOverview { job: MsiJob; done: boolean; status: MsiStatus; progress: { name: string; text: string; status: string; seconds: number | null }[];
  design?: Record<string, unknown>; warnings?: string[]; modes?: MsiMode[]; headline?: string[]; methods_md?: string }
export interface MsiPeak { peak_id: string; mz: number; label: string; lipid_class: string | null; log2fc: number | null; ci_low: number | null;
  ci_high: number | null; p: number | null; q: number | null; significant: boolean; normalisation_check: string | null; log2fc_median: number | null;
  mean_control: number | null; mean_case: number | null; ppm_error: number | null }
export interface MsiIonIndex { peaks: { i: number; peak_id: string; label: string; mz: number; log2fc: number | null; q: number | null; max: number | null }[];
  sections: string[]; groups: string[]; pixel_size_um: number | null }
export interface MsiImages { sections: { name: string; group?: string; width: number; height: number; data: string }[] }
export const msiFileUrl = (id: string, rel: string, download = false) => `/api/msi/jobs/${id}/files/${rel}` + (download ? "?download=true" : "");


// ---- Rare disease (RNA) ------------------------------------------------------------------------------------------
export interface RareStatus { available: boolean; why: string | null; example: { ready: boolean }; roles: string[]; steps: { name: string; text: string }[] }
export interface RareFile { rel: string; name: string; size_mb: number; kind: string; samples?: string[]; sample?: string }
export interface RareRow { sample_id: string; role: string; family_id?: string; sex?: string; allele_counts?: string; vcf?: string; bam?: string }
export interface RareFolder { folder: string; folder_label: string; files: RareFile[]; pick: Record<string, string>; rows: RareRow[] }
export interface RareSetup { rows: RareRow[]; candidate_genes?: string[]; title?: string; description?: string; min_cohort?: number }
export interface RareSpec extends RareSetup { folder?: string; server?: string; folder_label?: string; files: RareFile[]; pick: Record<string, string>; transcript?: ScMessage[] }
export interface RareJob { id: string; title: string; status: string; created: string; finished: string | null; error?: string | null;
  probands: string[]; n_samples: number; description?: string; candidate_genes?: string[]; folder_label?: string }
export interface RareCandidate { rank: number; gene: string; expression: string | null; splicing: string | null; mae: string | null; n_rna_signals: number;
  candidate_panel: boolean; rare_variants: number | null; variant_list: string | null; same_outlier_in_family: string | null; same_outlier_in_cohort: number | null;
  mae_common_in_cohort?: boolean; min_p?: number | null }
export interface RareOverview { job: RareJob; progress: { name: string; text: string; status: string; seconds: number | null }[]; status: RareStatus; done: boolean;
  run_summary?: { status: string; warnings?: string[] }; validation?: { checks: { id: string; status: string; message: string }[] };
  headline?: string[]; qc?: Record<string, string[] | Record<string, unknown>>; summaries?: Record<string, Record<string, unknown>>;
  figures?: { file: string; legend: string }[]; report?: string; methods?: string }
export const rareFileUrl = (id: string, rel: string, download = false) => `/api/rare/jobs/${id}/files/${rel}` + (download ? "?download=true" : "");


// ---- DNA methylation (WGBS) ------------------------------------------------------------------------------------------
export interface WgbsGenome { name: string; fasta: string; gtf: string | null }
export interface WgbsStatus { available: boolean; why: string | null; version: string | null; aligner: boolean; genomes: WgbsGenome[];
  example: { ready: boolean }; steps: { name: string; text: string }[] }
export interface WgbsFile { rel: string; name: string; size_mb: number; kind: string; format?: string }
export interface WgbsRow { sample_id: string; group: string; fastq_1?: string; fastq_2?: string; calls?: string; format?: string }
export interface WgbsFolder { folder: string; folder_label: string; files: WgbsFile[]; pick: Record<string, string>; rows: WgbsRow[]; input_kind: "fastq" | "calls" }
export interface WgbsOptions { chromosomes?: string[]; non_directional?: boolean; deduplicate?: boolean; min_gene_length?: number }
export interface WgbsSetup { rows: WgbsRow[]; control?: string; case?: string; genome?: string; options?: WgbsOptions; title?: string; description?: string }
export interface WgbsSpec extends WgbsSetup { folder?: string; server?: string; folder_label?: string; files: WgbsFile[]; pick: Record<string, string>;
  input_kind?: string; transcript?: ScMessage[] }
export interface WgbsJob { id: string; title: string; status: string; created: string; finished: string | null; error?: string | null; n_samples: number;
  groups: Record<string, number>; control?: string | null; case?: string | null; input_kind: string; genome?: string | null; description?: string }
export interface WgbsOverview { job: WgbsJob; progress: { name: string; text: string; status: string; seconds: number | null }[]; status: WgbsStatus; done: boolean;
  run_summary?: { status: string; warnings?: string[] }; headline?: string[]; summaries?: Record<string, Record<string, unknown>>;
  figures?: { file: string; legend: string }[]; report?: string; methods?: string; alignment?: Record<string, string | number | boolean | null>[] }
export const wgbsFileUrl = (id: string, rel: string, download = false) => `/api/wgbs/jobs/${id}/files/${rel}` + (download ? "?download=true" : "");

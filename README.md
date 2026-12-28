# Omics Copilot

**No-code multi-omics analysis for wet-lab biologists, driven by chat.** Choose the kind of data you have, describe your
experiment in plain words to PoleStarAI (the chat on every page), and it sets up, runs and explains a standard analysis using a library of tested code (a
*code bank*), with a chat for questions, interactive figures, reports and slides. Every result traces back to the exact
code, version and settings that produced it.

| Kind of data | Status | What you get |
|---|---|---|
| **Bulk RNA-seq** | Available | Counts or FASTQ → QC, PCA, DESeq2, pathways, report; splicing (rMATS, SUPPA2, MAJIQ) and isoforms (DEI/DUI) with IGV and sashimi plots; GEO import; cross-study comparison |
| **Single-cell RNA-seq** | Available | 10x / Seurat / SCE → QC, doublets, Harmony integration, clusters, SingleR cell types, composition, pseudobulk DESeq2 per cell type |
| **Rare disease (RNA)** | Available | One patient's RNA against a reference cohort → expression outliers (OUTRIDER), splicing outliers (FRASER 2), one-copy expression, ranked candidate genes with nearby rare variants, QC and identity ([rnaseq-codebank](https://github.com/N3haRao/rnaseq-codebank) `rare/` module) |
| **Spatial lipidomics (MALDI-MSI)** | Available | imzML tissue images → sections, peaks, lipid names, tissue territories and (mouse brain) Allen atlas regions, group comparison with sections as replicates, ion images, publication figures ([msi-codebank](https://github.com/N3haRao/msi-codebank)) |
| **DNA methylation (WGBS)** | Available | Bisulfite reads (Bismark) or existing methylation calls → mCG / mCA / mCT / mCC per sample, line plots across genes, sample PCA, differentially methylated regions (DSS) with genes, gene-body mCA per gene, conversion and coverage QC ([wgbs-codebank](https://github.com/N3haRao/wgbs-codebank)) |
| **CUT&RUN / CUT&Tag** | Planned | Peaks, differential binding, annotation (its own code bank) |
| **ATAC-seq** | Planned | Accessibility peaks, differential accessibility, motifs (its own code bank) |
| More (ChIP-seq, proteomics, ...) | Ideas | Added the same way: a code bank plus a workspace on the site |

The start page asks what kind of data you have and opens that data type's workspace, with its own setup chat.
Trial use with public data only.

## How it works

- **Code banks do the analysis.** Each family of data has a versioned library of tested R scripts with a manifest that
  describes every step, parameter, output, allowed method and figure. RNA-seq (bulk and single-cell) uses
  [rnaseq-codebank](https://github.com/N3haRao/rnaseq-codebank), a repository of its own like every code bank; new
  data types get their own code bank (for example a CUT&RUN code bank), so each can be tested and released on its own.
- **The site never writes analysis code.** It fills in the code bank's documented parameters, checks them against the
  manifest, runs the code bank, and reads its result files. New modules, settings, figures and tables in a code bank
  appear on the site without site code (see "Splicing and isoform analyses").
- **Assistants help, code decides.** An open-weight model (Qwen3 through Ollama, on the same computer) proposes the
  setup from your description and explains checks and warnings; Claude answers questions about results, makes custom
  plots and slides, and proposes reruns. Their answers are constrained to the data and the code bank's parameters and
  methods, and findings such as outliers or cell types are the code bank's, not the model's (see "Guardrails").
- **Traceable.** Every run keeps the code bank's run folder (inputs, parameters, logs, provenance), and downloads a
  code .zip with the code bank at the exact commit, every setting and a script that reruns it, ready for a paper's
  supplementary material.
- **Interactive results.** Figures are drawn in the browser from the code bank's own tables (hover, zoom, labels,
  sortable tables), with the code bank's publication PNGs one click away.

See [PLAN.md](PLAN.md) for the plan and history (Phases 1-5: website, setup assistant, report, chat, chat-first setup
with guardrails; then single-cell RNA-seq and the multi-omics start page).

## Setting up on a laptop (macOS or Linux)

You need R 4.3 or newer, Python 3.11 or newer, Node.js 20 or newer and git.

```bash
git clone https://github.com/N3haRao/omics-copilot.git
git clone https://github.com/N3haRao/rnaseq-codebank.git    # next to the site: the site finds ../rnaseq-codebank

# 1. R packages for the code bank (once, takes a while) and the example datasets
cd rnaseq-codebank
Rscript scripts/00_setup_environment.R
Rscript scripts/make_example_data.R          # airway, pasilla, gse60450 (downloaded from GEO)
cd ../omics-copilot

# 2. Start the site (builds the frontend and Python environment the first time)
./start.sh
```

Then open <http://localhost:8000>. Step-by-step Mac commands with troubleshooting: [docs/mac_setup_commands.sh](docs/mac_setup_commands.sh).

If `Rscript` is not on your PATH (e.g. R installed from the CRAN .pkg on macOS is usually fine, but a custom install may not be), start with `RSCRIPT=/path/to/Rscript ./start.sh`.

### The assistant (optional, recommended)

The assistant runs locally with [Ollama](https://ollama.com); nothing is sent to the internet.

```bash
brew install ollama          # or download the app from ollama.com
ollama serve                 # skip if the Ollama app is already running
ollama pull qwen3:8b         # about 5 GB, once
```

Restart `./start.sh`. Suggestions marked **Assistant · qwen3:8b** come from the model, and suggestions marked **Built-in rules** come from the rules (when Ollama is not running, the model is missing, or its answer failed the checks). The site works the same without it.

Settings: `EXECUTOR_LLM` (`ollama` or `none`), `OLLAMA_MODEL` (default `qwen3:8b`), `OLLAMA_URL` (default `http://localhost:11434`), `OLLAMA_TIMEOUT` seconds (default 180).

### How the assistant is kept safe and traceable

- It only answers questions with a fixed JSON shape. The shape is built from your data, so it can only name columns and groups that exist. It never runs code or commands.
- Code checks every proposal (columns exist, groups are different, covariates are not confounded with the comparison, the design can be estimated). A failed proposal is retried once with the problems listed, then replaced by the rule-based one.
- Explanations that contain numbers not present in the data it was given are not shown.
- The user confirms the setup before anything runs; each run records whether the setup came from the assistant or the rules and whether the user changed it (`setup_origin` in `job.json`).
- Every assistant call (prompt, answer, checks, outcome) is saved under `data/uploads/<id>/agent/log/` or `data/jobs/<id>/agent/log/`.
- The prompts are plain text in `backend/app/agents/prompts/` and can be edited without changing code.

## Kinds of data on the site

The start page (`/`) asks what kind of data you have and opens its workspace: **Bulk RNA-seq** (`/bulk`), **Single-cell RNA-seq** (`/sc`), **Spatial lipidomics** (`/msi`), **Rare disease** (`/rare`), **DNA methylation** (`/wgbs`), and cards for what comes next (CUT&RUN / CUT&Tag, ATAC-seq), each of which will have its own code bank. `GET /api/data-types` lists them with their status: a kind whose software is not installed on the server says so and how to install it. Earlier links (`/runs/<id>`, `/datasets/<id>`, `/fastq`, `/compare`) still work; "My analyses" lists bulk and single-cell analyses and comparisons.

## Bulk RNA-seq (`/bulk`)

A wet-lab biologist uploads a raw counts table and a sample table (or imports a GEO series, or starts from FASTQ files
on the server) and gets a standard analysis: input checks, QC, PCA, DESeq2 differential expression, volcano/MA plots,
heatmap, pathway enrichment, and a report with a methods paragraph.

### Using it

1. **Upload** a counts table and a sample table, or pick an example dataset. Templates are linked on the start page.
2. **Check & set up.** The files are checked straight away and problems are explained in plain language (sample names that do not match, TPM instead of raw counts, ...). The comparison is pre-filled with a suggestion (which column holds the groups, which group is the control, what to account for), with the reasons shown. Change anything with the dropdowns.
3. **Run.** The analysis runs in the background with per-step progress. It takes about a minute for a typical dataset.
4. **Results.** Tabs for the summary and warnings, quality control, sample PCA and clustering, the searchable gene table with volcano and MA plots, the heatmap, pathways, and methods with every setting and software version. Download the HTML report (print to PDF from the browser), the gene tables, the methods text, or everything as a zip.

Each analysis is kept under `data/jobs/` with the code bank's complete run folder (inputs, parameters, logs, provenance). Uploads are under `data/uploads/`. Both are ignored by git.

### The report

When a run finishes, the site writes a report automatically: open it, or download it as PDF or HTML from the run page. It contains a plain-language summary, key findings, things to check, sample structure and QC, differential expression (volcano, MA, heatmap, top-20 tables), pathways, suggested next steps, methods, settings and software versions.

- Only the narrative text comes from the model. Figures, tables, numbers, methods and settings are read from the analysis files.
- Every sentence the model writes is checked. It is removed if it contains a number not in the results, names a gene or pathway the model was not shown, or looks like a gene symbol that is not in the data. A section that loses most of its sentences is replaced by a template written from the same facts. Every section in the report says whether the assistant or the template wrote it, and the end of the report says how many sentences were removed.
- Style examples are in `backend/app/agents/report_examples/` (two illustrative examples). Add your lab's own examples there: same keys, one JSON file each.
- PDF export uses headless Chromium (installed by `start.sh` on first start). Without it, open the HTML report and use Print → Save as PDF.

### The chat

On a run's page, open **Ask (chat)**. Examples: "Is Krt5 lower in luminal cells?", "Make a volcano plot with only these 10 genes labelled", "Which pathways come up in the downregulated genes?", "What settings did you use?", "Make 5 slides for lab meeting", "Rerun with a stricter cutoff".

Setup: create an API key at https://console.anthropic.com (ideally one used only for this site, with a monthly spending limit), open **Settings** in the site's top bar, paste the key and click **Check and save**. No restart needed.

The key is checked with Anthropic (a free model lookup), then stored in the operating system's keychain (macOS Keychain), or where there is none, in `data/secrets/` with permissions only the owner can read. The site never sends it back to the browser (only `sk-ant-…AbCd`), only requests from this computer and from the site's own pages may change it, and the assistant's code runs without it in its environment and without keychain access. A key in `.env` / `ANTHROPIC_API_KEY` still works and takes precedence (useful on a server). On the BCM server, the key will be an institutional setting managed by an administrator rather than something each user enters.

How it works:
- **Model:** Claude Opus 5.5 (`CHAT_MODEL` in `.env` to change), streamed, with prompt caching and the API's automatic fallback if a request is declined.
- **Grounded answers:** it answers from the run's files through tools (`find_genes`, `get_pathways`, `read_file`, `list_files`, `view_image`). The system prompt tells it to look numbers up before stating them, to mark anything it computes itself as a custom analysis, and to keep literature knowledge separate from the data.
- **Its own code** (`run_python`, `run_r`) runs in a per-conversation workspace: a copy of the run folder (the original is never touched), an `outputs/` folder shown in the chat (images inline, other files as downloads), and every script kept in `cells/`. The code runs with no API keys or tokens in its environment, a time limit (`CHAT_CODE_TIMEOUT`, default 300 s) and file-size limits. This is a boundary for a single-user laptop; on the BCM server it should run inside a container without network access.
- **Reruns:** `propose_rerun` shows a card with the changed settings, checked against the code bank's manifest. The user starts the new run with one click, and the current run stays.
- **Privacy:** questions, results and tool outputs are sent to the Anthropic API. Use public data during the trial.
- Each conversation is saved under `data/jobs/<run>/chat/<conversation>/`: the full API messages, the transcript the user sees, and the workspace.

### Guardrails, setup chat, code .zip and PowerPoint

- **Chat-first setup (open-weight).** The start page asks the user to describe the experiment in plain words and attach the counts and sample tables. On the next page the setup assistant (Qwen3 through Ollama, on this computer) replies with a complete setup card: comparison, control group, covariates, settings, and plot options. The user asks for changes in the chat ("also account for sex", "colour the PCA by batch", "label Krt5 on the volcano plot") or edits the card, then clicks **Approve and run**. Nothing runs before that. The model answers in a JSON schema built from the data and the code bank's manifest, so it can only name existing columns, groups and samples, and only set the code bank's parameters. Each setup is checked (confounded covariates, estimable design, valid values) and retried once if it fails. Reply text with numbers that are not in the data is replaced. Without Ollama, the built-in rules propose the setup. Code: `backend/app/agents/setup_chat.py`, prompt `agents/prompts/setup_chat.md`. Conversation: `data/uploads/<id>/setup_chat/main.json`.
- **Guardrails for both chats** (`backend/app/guardrails.py`). The methods come from the code bank's manifest (`methods.allowed` / `methods.not_allowed`, code bank v0.2.0; older code banks use a built-in copy). Requests for another method (edgeR, limma/voom, per-gene t-tests, ComBat, clusterProfiler/Enrichr/GSVA, ...) get a fixed answer. Code the Claude chat writes is scanned before it runs: other methods, or installing packages, are blocked and logged in `blocked_code.jsonl`. Claude may still write its own code for plots, tables, slides and analyses that use the code bank's methods (e.g. another contrast from `dds.rds`). Reruns accept only code bank parameters.
- **Findings about samples are the code bank's** (`backend/app/agents/claims.py`). Whether a sample is an outlier, mislabelled, swapped or of poor quality is decided only by the code bank's checks (`02_qc/qc_summary.json` flags, `03_exploratory/outlier_flags.csv`). A model may explain those flags but not add its own: the report writer and the warnings explainer drop such sentences; the analysis chat shows a guardrail note under the answer, saying what the code bank actually flagged; a rerun the chat proposes that leaves out an unflagged sample is labelled; and the setup chat cannot leave a sample out unless the user names it. The run page shows each sample flag with the code bank step it came from. Tests: `backend/tests/test_claims.py`.
- **Code .zip for every run** ("All code used (.zip)" on the run page, `GET /api/runs/<id>/code`). It contains the code bank at the exact commit the run used (`git archive`), `analysis/run_config.yaml` with every parameter, `run_analysis.sh`, R and package versions, input checksums (the input files themselves only with "Code + input files"), how the setup was chosen (with the setup conversation), and every script the chat assistant ran, with `reproduce.sh`. It is ready to attach as supplementary material.
- **PowerPoint report** ("Download PowerPoint", `GET /api/runs/<id>/report/pptx`). An 11-slide 16:9 deck with the same checked narrative, figures and tables as the HTML/PDF report.
- **Plot options** (code bank v0.2.0): `plot_palette`, `group_colours`, `up_colour` / `down_colour`, `volcano_label_genes`, `pca_colour_by`, `pca_shape_by`, `pca_label_samples`. They change only how the figures look.

### Splicing and isoform analyses ("Splicing & isoforms" tab)

Every code-bank module whose manifest entry says `site: {attach_to: run}` is offered on a finished run (code bank v0.6.0+: splicing and isoforms). The manifest's `site` block describes the uploads, the settings the user can change, what is taken from the run, and the results (tiles, headline sentences, figures, top tables, downloads, methods, files for the chat). The site draws the card, the form, the results, the report section, the PowerPoint slide, the chat context and the code .zip from it (`backend/app/extras.py`, `frontend/src/components/ExtrasTab.tsx`), so **a new module, setting, figure or table needs no site code**. The building blocks and every field are in `codebank/docs/ADDING_A_MODULE.md`.

- **Alternative splicing:** upload the rMATS output tables (or a .zip of rMATS's output folder) and say which group was rMATS sample 1. The `splicing/` module finds the significant events (FDR, ΔPSI, read coverage), makes the figures, tests pathways, and sorts genes into splicing only / expression only / both by comparing with this run's gene-level results.
- **Transcript isoforms:** upload a .zip of Salmon output folders (`<sample>/quant.sf`, named like the run's samples), plus the GTF unless the transcript names include the gene (GENCODE). The `isoforms/` module runs **DEI** (DESeq2 per transcript, with this run's settings) and **DUI** (DEXSeq + stageR; isoform switches).

**IGV for splicing results:** in the rMATS, SUPPA2 and MAJIQ tables, click an event to open it in IGV (igv.js 3.8, bundled with the site; `frontend/src/pages/Igv.tsx`, `backend/app/igv.py`). The page shows the event highlighted, the transcripts, one junction track per group (STAR's `SJ.out.tab` of each sample, summed; arc number and thickness = uniquely mapped reads) and every sample's reads, test group first; the list beside it jumps between events. Above IGV, a **sashimi plot** of the event (each sample or group means; coverage, junction arcs labelled with their uniquely mapped reads, transcripts; coverage from `samtools depth`, junctions from `SJ.out.tab`) downloads as SVG, PNG or PDF. It is drawn with [pyGenomeTracks](https://github.com/deeptools/pyGenomeTracks) when that is installed (`ops/install_pygenometracks.sh`, once per server, into `$COPILOT_HOME/envs/pygenometracks`; or set `PYGENOMETRACKS_PYTHON`): each junction track is overlaid on its coverage track, so the arcs run from exon to exon (`backend/app/sashimi_pgt.py` adds the read counts). Without it the site draws the plot itself; **Plot the IGV view** redraws it for the region on screen, and **Save the IGV view** exports IGV itself as SVG (`GET /api/runs/<id>/igv/sashimi.{svg,png,pdf}?locus=`). Everything comes from the server, nothing from igv.org:
- genome: the reference FASTA in `REFS_DIR/<species>` with a `.fai` index, and the GTF's transcripts indexed per chromosome, both built once into `data/igv/<species>/` (in their own process, about a minute for GENCODE; the page says so meanwhile);
- reads: the analysis's own BAMs (MAJIQ), else the Start-from-FASTQ job's `star/bams/`, else BAMs chosen with **Choose BAMs on the server** (named `<sample>.bam`, with `.bai`; saved in `data/jobs/<run>/igv.json`). BAMs are streamed in pieces (HTTP range requests), by keys registered for the run, never by a path from the browser.

**Files already on the server:** every input also has **Choose on the server**, a file browser limited to fixed folders: `data/incoming` (`FASTQ_INCOMING_DIR`), the Start-from-FASTQ jobs (`data/fastq`), the references (`REFS_DIR`), and any folders listed in `SERVER_FILE_ROOTS` (`"Lab projects=/mnt/lab/projects;Everest=/data/everest"`). Choose one file, several files, or a folder: for the rMATS tables or BAMs, a folder stands for the matching files in it (up to two levels down, e.g. `rmats/<comparison>`); for Salmon output, the folder holding one folder per sample. Chosen files are linked into the analysis, not copied. Choices are checked again on the server: nothing outside those folders (symlinks included) or hidden can be read (`backend/app/server_files.py`, `GET /api/server-files`).

Analyses run in the background, one at a time; files are under `data/jobs/<run>/extras/`. API: `GET /api/runs/<id>/extras` (forms and latest results), `POST /api/runs/<id>/extras/<module>` (multipart: one file field per manifest input, plus the settings; a field `server:<input>` = `<root>:<path>` per server choice).

**Keeping the site and the code bank in step:** `extras.check_manifest()` lists everything in a code bank's manifest that the site cannot show (an unknown upload handler, form type or page; a setting that is not a module parameter; a tile reading a missing source...). `backend/tests/test_module_contract.py` runs it on the installed code bank, and also adds a made-up module to a temporary code bank to prove it is offered, run and shown without site code. Tests: `test_extras.py` (the real R modules; skipped when R lacks DESeq2, DEXSeq, stageR, tximport or fgsea).

### Start from FASTQ files (on the server)

**From FASTQ** (`/fastq`) runs the code bank's FASTQ pipeline (`codebank/later/`) on raw reads that are already on the server, then hands the counts to the normal setup and analysis:

1. Copy one folder per experiment into `$OMICS_DATA_DIR/incoming/` (`FASTQ_INCOMING_DIR`), for example with rsync. Globus will later deliver to the same folder.
2. The page pairs the R1 and R2 files into samples, and suggests the groups from the sample names. The setup assistant can do this instead, from a description; it only sets groups, control and batch.
3. Choose the species. The GENCODE reference is downloaded once to `$OMICS_DATA_DIR/refs` (`REFS_DIR`), and the STAR and Salmon indexes are built on the first run.
4. Choose the steps: fastp QC and trimming, read length, STAR, Salmon, tximport gene counts, and rMATS.
5. The page checks the files, design, reference and disk space before starting. It then runs `later/scripts/run_upstream.R` in the background, one job at a time, using `FASTQ_THREADS` threads.
6. **Set up the analysis** turns the counts into a dataset (setup chat, checks, DESeq2, report).
7. When that analysis finishes, every splicing analysis (rMATS tables for that comparison, SUPPA2, MAJIQ with the reference GFF3) and the isoform analysis (Salmon, DEI/DUI) start on their own, one after another, in its **Splicing & isoforms** tab. An analysis whose tool or file is missing (e.g. MAJIQ not installed) says why on its card. Nothing is uploaded; **Run again** changes the settings only.

Code: `backend/app/fastq.py`, `frontend/src/pages/Fastq.tsx`. Tests: `backend/tests/test_fastq.py`, with a stand-in for the pipeline; the pipeline itself is tested in the code bank.

### Import from GEO by GSE ID

The start page can import a public dataset straight from GEO: type a GSE accession (e.g. `GSE60450`), click **Look up**, check the samples, pick the counts and click **Import and set up** (`backend/app/geo.py`, `POST /api/geo/inspect` and `/api/geo/import`).

- **Counts:** NCBI's uniformly processed raw counts (the same files GEOquery's `getRNASeqData` reads, for human GRCh38.p13 and mouse GRCm39) are offered first and recommended: every sample went through one pipeline, which makes studies easier to compare. When NCBI has none, the authors' supplementary count tables are offered instead (normalised tables, DE results and `_RAW.tar` are left out). Their column names are matched to the GEO samples by GSM, title or description, and the import stops with an explanation if a column cannot be matched unambiguously.
- **Sample table:** built from the series matrix. Each `characteristics` entry ("cell type: basal") becomes a column; columns that are the same for every sample are dropped; the GSM and title are kept. The study's title, summary and overall design are passed to the setup chat as the first message, so the assistant reads GEO's free text and proposes the groups for you to approve.
- Downloads are cached under `data/geo/<GSE>/`. The server needs to reach `ftp.ncbi.nlm.nih.gov` and `www.ncbi.nlm.nih.gov`.
- Tests: `backend/tests/test_geo.py` (GEO's formats from a mock server; no network needed).

To compare an imported study with your own, run both and ask in the chat (below).

### Comparing studies (from the chat)

Comparing studies is done by asking PoleStarAI, on any page: "compare my airway study with the GEO one", "do my two
latest studies agree?", or "compare this study with ..." on a run page ("Compare with another study" opens the chat
with that sentence). The chat picks the finished analyses you mean (`/api/copilot/compare`, either model) and offers a
button that starts the comparison (`/api/copilot/compare/start`); it opens when ready, and every comparison is listed
under **My analyses**. There is no menu tab; the comparison page (`/compare`) is still there for comparing with a
published table, and the chat links to it when you ask for that. A comparison asks whether two to eight studies agree. Studies are finished analyses on this site (your own or GEO imports) and, optionally, published DE tables (DESeq2, edgeR or limma column names). It runs the code bank's `compare/` module (v0.5.0 or newer; `backend/app/comparisons.py`, `/api/comparisons`).

- Studies are compared by their **results**, never by merging raw counts: each keeps its own normalisation and design.
- One significance rule for every study (padj and |log2FC| set on the page); "Flip direction" reverses a study that compared the groups the other way round (the module warns when fold changes are negatively correlated).
- Genes are matched by ID, Entrez ID or symbol; human with mouse through one-to-one orthologs (babelgene).
- Results:
  - fold-change correlation;
  - overlap of significant genes by direction (up/up, down/down, opposite), with Fisher's exact tests and the overlap expected by chance;
  - stratified RRHO maps (threshold-free);
  - pathway comparison from each run's GSEA (NES heatmap, shared pathways);
  - genes significant in several studies.
- Downloads: a self-contained HTML report (and PDF), all results (.zip), and the code (.zip: code bank at its commit, each study's results as compared, and `run_comparison.sh` to rerun it).
- Comparisons are kept under `data/comparisons/`. Tests: `backend/tests/test_comparisons.py` (needs the compare module and R with fgsea and babelgene).

## Single-cell RNA-seq (`/sc`)

Runs the code bank's `scrna` module (code bank v0.8.0+) with its own R: `codebank/scrna/install/install_scrna.sh` once per server puts R with Seurat, scDblFinder, harmony, SingleR, speckle and DESeq2 in `$COPILOT_HOME/envs/scrna` (or set `SCRNA_RSCRIPT`). Cell-type references are downloaded from Bioconductor's ExperimentHub on first use and cached in `$COPILOT_HOME/cache/experimenthub`.

1. **Your data:** a folder on the server with one 10x output per sample (Cell Ranger's `filtered_feature_bc_matrix/`, also inside `outs/`, gzipped or not, or one `.h5` per sample), chosen with the server picker and used where it is; or a Seurat / SingleCellExperiment `.rds` (then choose the cell-metadata column that names the samples); or an uploaded `.zip` of sample folders or `.rds`. The page lists the samples and their cell counts.
2. **Describe your experiment:** the setup assistant (the open-weight model) reads the description and the sample names and fills in each sample's group, the donor for paired designs (the same donor in both groups), the control and the cell-type reference that fits the tissue (Monaco for human blood, ImmGen for mouse immune cells, ...). It cannot leave samples out, choose methods or decide what the cells are. Without the model, rules read groups and donors from names like `donor101_ctrl`.
3. **Setup and check:** edit anything in the table; "Check the setup" says what will run (paired design, at least 2 samples per group for the comparisons, a donor that appears in both groups, ...).
4. **Results** (`/sc/<id>`): live progress per step, then tabs for the overview, cell types (with each cluster's markers, to check the labels), composition (propeller), genes per cell type (pseudobulk DESeq2: pick a cell type, search, significant only), quality (QC per sample, flags, doublets), methods & files (every table, everything as .zip, the Seurat object as .rds) and a chat about the results.
5. **Guardrails:** the chat answers from the run's own files. A sentence that gives a cluster another cell type than the code bank's SingleR label, or makes a finding about a sample that the QC flags do not, is labelled as the assistant's own observation, with what the code bank found.

Jobs live in `data/scrna/<id>/` (`job.json`, `samples.csv`, `config.yaml`, `console.log`, `runs/<code-bank run folder>/`); uploads in `data/scrna/uploads/`. Code: `backend/app/singlecell.py`, `frontend/src/pages/SingleCell.tsx`, `ScRun.tsx`, `OmicsHome.tsx`; tests: `backend/tests/test_singlecell.py` (`SCRNA_RSCRIPT=...` adds an end-to-end run of the real module).

## Rare disease (`/rare`)

Runs the `rare/` module of the RNA-seq code bank (`codebank/`, v0.10.0 or later) with its own R: run
`codebank/rare/install/install_rare.sh` once per server, which makes `$COPILOT_HOME/envs/rare` (or set `RARE_RSCRIPT`)
with OUTRIDER and FRASER. The site writes a sample sheet and a config, runs `rare/scripts/run_rare.R` and reads the run folder.

1. **Your data:** a folder on the server with a gene counts table (genes x samples) for the patient(s) and a reference
   cohort of the same tissue and protocol (ideally 50 or more samples), and optionally a GTF, FRASER/DROP junction and
   splice-site counts (or BAM files), per-sample allele counts (GATK ASEReadCounter), VCFs and a sample sheet. The page
   recognises each file from its contents and lists what each is used for (editable). **Try the example**: real patients,
   nothing planted: splice counts of 12 people from Kremer et al. 2017 (the FRASER package's subset), two of them
   diagnosed in the study with a TIMMDC1 or an MCOLN1 splice defect (made once with the code bank's
   `rare/scripts/make_example_data.R`, v0.10.1+). The analysis finds MCOLN1 for one; TIMMDC1 ranks first for the other
   but is not significant with a 10-person cohort.
2. **Tell PoleStarAI about the patient** in the chat: who is the patient, relatives in the data, suspected genes. The
   setup assistant (`/api/rare/assist`) sets roles, families and the gene panel; it uses only sample IDs that exist and
   only genes the user names.
3. **Check and start:** roles, families and sex are editable (the cohort is folded away); checks cover the patient,
   families, cohort size per analysis, GTF, allele counts and VCFs.
4. **Results** (`/rare/<id>`): progress per step, then tabs: Overview (in short, one row per patient), Candidate genes
   (per patient: the ranked table with expression, splicing, one-copy expression, rare variants nearby and whether
   others share the signal; interactive expression, splicing and allele plots with Explain buttons), Sample quality
   (flags, PCA, sex check, every sample), Report & methods, Downloads. The chat answers from the results (and about
   progress while it runs) and always treats a candidate as a lead to confirm, not a diagnosis.

## DNA methylation (`/wgbs`)

Runs the [WGBS code bank](https://github.com/N3haRao/wgbs-codebank), a separate repository: clone it to
`$COPILOT_HOME/wgbs-codebank` (or set `WGBS_CODEBANK`) and run its `install/install_wgbs.sh` once per server, which makes
`$COPILOT_HOME/envs/wgbs` (or set `WGBS_RSCRIPT` to its `Rscript`) with Bismark, bowtie2, samtools, Trim Galore, DSS and
bsseq. The site writes a sample sheet and a config, runs `scripts/run_wgbs.R` with that environment's tools first on the
`PATH`, and reads the run folder. Shared genomes go in `$COPILOT_HOME/references/wgbs/<name>/` (a `.fa` and a `.gtf`
each; or set `WGBS_GENOMES`); each genome's Bismark index is built once, in `$COPILOT_HOME/cache/wgbs/`.

1. **Your data:** a folder on the server with either the reads (FASTQ, paired by `_R1`/`_R2` or `_1`/`_2`) or one
   methylation call file per sample (Bismark cytosine reports or `.cov`, allc files as on GEO), and optionally the genome
   (FASTA), a GTF and a sample sheet. Files can be links to data elsewhere on the server. The page recognises each file
   from its contents, pairs the reads and shortens long GEO file names into sample IDs. **Try the example**: real mouse frontal cortex WGBS
   (Lister et al. 2013, GEO GSE47966; NeuN+ neurons vs NeuN- glia, chromosome 19), downloaded once from GEO and UCSC
   by the code bank's `scripts/make_example_data.R` (~520 MB; about 10 minutes to run).
2. **Tell PoleStarAI about the samples** in the chat: which samples are in which group, the reference group, the genome,
   and options (only some chromosomes; non-directional libraries; keep duplicates for RRBS). The setup assistant
   (`/api/wgbs/assist`) uses only sample IDs, groups and genomes that exist.
3. **Check and start:** sample names and groups are editable; checks cover the input kind, files, genome, GTF, groups
   and whether there are enough samples to compare.
4. **Results** (`/wgbs/<id>`): progress per step (reads steps marked "not needed" for calls), then tabs: Overview (in
   short, levels per group, strongest regions and genes), Methylation levels (per sample and context, trinucleotides,
   PCA, correlation), Line plots across genes (mCG / mCA / mCT / mCC, samples and group means, every gene's levels),
   Regions & genes (DMR map and table with genes, region plots CpG by CpG, gene-body mCA volcano and table), Quality
   (conversion, coverage, alignment, label check), Report & methods, Downloads (without BAMs and cytosine reports).

## Spatial lipidomics (`/msi`)

Runs the [msi code bank](https://github.com/N3haRao/msi-codebank) (MALDI mass spectrometry imaging), a separate
repository with its own Python: clone it to `$COPILOT_HOME/msi-codebank` (or set `MSI_CODEBANK`) and run its
`install/install_msi.sh` once per server, which makes `$COPILOT_HOME/envs/msi` (or set `MSI_PYTHON`) and downloads
the reference data into `$COPILOT_HOME/cache/msi` (LIPID MAPS, SwissLipids, HMDB when allowed, the Allen mouse brain
atlas). The site never imports the code bank: it writes a sample sheet and a parameter file, runs `scripts/run_msi.py`
and reads the run folder.

1. **Your images:** a folder on the server with one `.imzML` + `.ibd` pair per slide and ion mode (imaging data is too
   big for the browser), or **Try the example**: the lab's own data on the server. Real
   imaging data are large and often unpublished, so the example is a folder on the server, never part of a code bank:
   link a study's folder (imzML files and a `sample_sheet.csv`) to `$COPILOT_HOME/examples/msi` (or set
   `MSI_EXAMPLE_DIR`), with an optional `example.yaml` (title, description, species, tissue, matrix, pixel_size_um,
   plane, control, case). Without one, the button says there is no example data on this server. The page lists the files with their ion mode and slide
   (read from the file headers and names; editable). A sample sheet in the folder is used as a starting point.
2. **Tell PoleStarAI about the experiment** in the chat: which section is which sample and group (sections are counted
   along the slide, top to bottom), species, tissue and matrix. The setup assistant (`/api/msi/assist`, either model)
   fills in the sample table; it can only use the slides that exist.
3. **Check and start:** every cell can be edited; the setup is checked as it changes (paired by slide or not, sections
   per group, mouse brain → Allen atlas regions, matrix), then one button starts the run.
4. **Results** (`/msi/<id>`): progress per step in plain words, then tabs: Overview (in short, the labelled sections to
   check against the slide layout), What changed (interactive volcano and a sortable, searchable table for the whole
   section, each territory and each atlas region; normalisation-dependent hits flagged), Ion images (a viewer for the
   top lipids in every section on one colour scale, hover for values), Regions (territory and atlas maps, registration
   quality), Lipid classes (class changes, a region heatmap, a section PCA), Figures & downloads (the code bank's
   publication figures as PNG and PDF with legends, Excel workbook, CSVs, methods text, everything as .zip).

Jobs live in `data/msi/jobs/<id>/` (`job.json`, `sample_sheet.csv`, `params.yaml`, `console.log`, `runs/<run folder>/`).
Code: `backend/app/msi.py`, `frontend/src/pages/Msi.tsx`, `MsiRun.tsx`, `components/MsiImages.tsx`; tests:
`backend/tests/test_msi.py` (with `MSI_CODEBANK` and `MSI_PYTHON` set it adds a real run read back through every endpoint).

## Shared by every kind of data

### The chat panel (PoleStarAI)

A chat docked on the right of every page (a bottom sheet on phones; » hides it). A dropdown at its top chooses the
model: **Ollama** (the open-weight model on this computer; nothing leaves it) or **Claude** (Anthropic API; needs the
key in Settings, as the ⓘ next to it says). Each conversation starts with example questions for the page. What it does
depends on the page (`frontend/src/components/Copilot.tsx`, `backend/app/copilot.py`):
- setup pages (bulk and single-cell): the setup assistant, which fills in the setup card; nothing runs until you approve;
- a bulk analysis: Claude's analysis agent (plots, tables, slides, reruns), or the open-weight model answering from the
  run's result files (`/api/runs/<id>/copilot`), with the code bank's sample checks as the only source of sample findings;
- a single-cell analysis: the single-cell chat with either model, with its cell-type, ranking and sample guardrails;
- a spatial lipidomics analysis: the results chat with either model (lipids, regions, classes, normalisation flags);
- on every page, a request to compare studies starts a comparison (see "Comparing studies");
- the home page opens with a "What would you like to do?" box: what you type goes to PoleStarAI in the panel, which
  answers and offers buttons to the right page or example;
- every interactive figure (and the spatial lipidomics ion images, maps and publication figures) has an **Explain**
  button: the panel explains the figure in plain words from a summary of what it shows (axes, groups, the labelled
  points and their numbers; `frontend/src/explain.ts`, `/api/copilot/explain`), using only numbers from that summary;
- every other page: a site guide that answers questions and offers buttons that open a page or start an example
  (only from a fixed list).

### Interactive figures

Every figure the code bank draws has an interactive version on the site, built from the table the figure was drawn
from (`backend/app/figspecs.py`, `GET .../figspec/<figure path>`): bar charts, heatmaps, box plots, density curves,
dot plots and scatter plots (volcano, MA, PCA, UMAP, dPSI, RRHO, dispersion, ...), with hover for the numbers behind
each mark, drag to zoom, click to label, legends that hide a group, and "Save view (PNG)". Each figure card has a
toggle to the code bank's own figure and a PNG download for papers. Since code bank v0.9.0 this includes the DESeq2
dispersion fit, the single-cell marker dot plot and the per-cell QC plots.

The site also draws figures the code bank does not (`GET /api/runs/<id>/viz/<name>`, `GET /api/sc/jobs/<id>/viz/<name>`),
some for a gene or gene set the user picks:
- **Bulk:** gene explorer (a gene's normalised counts per sample; click a row of the gene table), sample correlation,
  the genes that drive the PCA, GSEA running score for any significant pathway, pathways and their genes, and a heatmap
  of your own genes.
- **Single-cell:** gene explorer (any gene on the UMAP and per cell type and group, from the code bank's sparse
  expression export), cell-type shares by group, volcano plots of every cell type side by side, and samples on a
  pseudobulk PCA per cell type.

Results tables sort by any column. Frontend: `frontend/src/components/Chart.tsx`, `Scatter.tsx`, `FigureCard.tsx`,
`InteractivePlots.tsx`, `SortTable.tsx`. Runs made with an earlier code bank keep their images and say when the data
for a new figure is missing.

### Running on Ada (Apptainer)

`containers/` has the Apptainer images (the site with R, the code bank and the FASTQ tools; Ollama for the model), `build.sh`, and SLURM scripts for Ada. `containers/ada/site.slurm` runs the site behind an ssh tunnel, and `containers/ada/upstream.slurm` runs the FASTQ steps as a batch job. See [containers/README.md](containers/README.md).

### Measuring the assistant

`backend/eval/setup_cases.yaml` holds 27 sample tables with the setup a bioinformatician would choose (paired designs, confounded batches, controls named shNT, DMSO, sham, pre, normoxia...). Score a model against it:

```bash
cd backend
.venv/bin/python -m eval.run_setup_eval --rules            # built-in rules: 22/27 (81%)
.venv/bin/python -m eval.run_setup_eval                    # qwen3:8b through Ollama
.venv/bin/python -m eval.run_setup_eval --model qwen3:14b  # any other Ollama model
```

The plan's target is 95% fully correct. Add a case whenever the site gets a setup wrong during the trial.

## Adding a new kind of data (CUT&RUN, ATAC-seq, ...)

1. **A code bank** for the data family, built like rnaseq-codebank: tested R (or other) scripts, a `manifest/tools.yaml`
   with every step, parameter, output, allowed / not-allowed method and figure, test data with planted effects, and a
   release script. One code bank per family keeps each one small, testable and independently versioned; closely related
   assays can share one (bulk and single-cell RNA-seq share rnaseq-codebank and its DESeq2 code).
2. **A workspace on the site**, like single-cell's: inputs (upload or files on the server), a setup chat that reads the
   samples, checks, a background job that runs the code bank, and results pages that read its outputs. Shared pieces
   are reused: the server file picker, jobs and progress, interactive figures, sortable tables, chats with guardrails,
   the code .zip.
3. **An entry in `/api/data-types`** (`backend/app/main.py`), which turns the start page's placeholder card into a
   working one, with the install status of its software.

## Development

```bash
# backend with auto-reload (port 8000)
cd backend && python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/uvicorn app.main:app --reload

# frontend with hot reload (port 5173, forwards /api to the backend)
cd frontend && npm install && npm run dev

# tests (the API tests run the real pipeline and are skipped when R/DESeq2 are missing)
cd backend && .venv/bin/pytest
cd frontend && npm run typecheck
```

Settings (environment variables): `CODEBANK_DIR` (default: `$COPILOT_HOME/codebank-live`, `$COPILOT_HOME/codebank`, `$COPILOT_HOME/rnaseq-codebank` or `../rnaseq-codebank`, the first that exists), `OMICS_DATA_DIR` (default `./data`), `RSCRIPT`, `MAX_UPLOAD_MB` (default 300), `SERVER_FILE_ROOTS` (extra folders the input browser may show; see Splicing & isoforms).

## Layout

```
backend/app/
  main.py             HTTP API (FastAPI); also serves the built frontend
  codebank.py         reads the code bank's manifest, examples and defaults; builds run_pipeline.R commands
  params.py           checks every setting against the manifest's types and allowed values before anything runs
  setup_proposal.py   rule-based suggestion of comparison, control group and covariates (the assistant's fallback)
  agents/executor.py  executor agent: setup proposal, check explanations, run-warning explanations
  agents/reporter.py  report agent: narrative sections of the report, with a template fallback
  agents/grounding.py checks that model-written text only states numbers, genes and pathways from the results
  agents/report_examples/  style examples for the report agent
  report.py           the report: self-contained HTML (figures embedded) and PDF
  chat/               the chat assistant: agent loop, tools, sandbox, system prompt, Claude client
  agents/prompts/     the prompts, as editable text
  llm/                model clients: Ollama (open weights), scripted stand-in for tests
  uploads.py          stores uploads; runs step 01 (input check) on demand
  jobs.py             runs the full pipeline in the background, one at a time; progress from the run log
  results.py          reads a finished run folder for the results tabs
  extras.py           optional analyses on a finished run, driven by the manifest's site blocks
  release/            code bank releases on the server: staging copy, release agent, review, approve (ops/release)
  geo.py              import a public dataset from GEO by GSE ID
  comparisons.py      cross-study comparison of finished runs and published tables (compare module)
  singlecell.py       single-cell RNA-seq: inputs, setup assistant, jobs (scrna module), results, chat with guardrails
  igv.py, sashimi_pgt.py  IGV data for splicing events; sashimi plots (pyGenomeTracks or built in)
  fastq.py            Start from FASTQ: the code bank's upstream pipeline on reads already on the server
  plots.py            data for the volcano/MA, PCA and UMAP plots (every gene, every cell)
  figspecs.py         interactive versions of the code bank's figures, built from the tables they are drawn from
backend/eval/         benchmark of sample tables with expected setups, and the scoring script
frontend/src/
  pages/              OmicsHome (choose the kind of data), Home (bulk: upload / GEO / examples), Dataset (check & set up),
                      Run (progress & results), Igv, Fastq, SingleCell and ScRun (single-cell), Runs,
                      Compare (pick studies) and Comparison (results)
  components/         shared UI, gene table, pathways, splicing & isoforms, interactive charts and figure cards
ops/release           integrate / approve / preview / status / rollback of code bank releases (docs/RELEASES.md)
containers/           Apptainer images and the SLURM jobs for Ada (site, release, FASTQ)
```

## Updating the code bank

**On the server (Ada):** the site runs from `$COPILOT_HOME/copilot` with the code bank in `$COPILOT_HOME/codebank-live`. A bioinformatician releases with `scripts/release.sh`; the site checks itself against the release in a staging copy, the release agent (an open-weight coding model) fixes it if needed, and the bioinformatician who released it approves. Step by step: [docs/RELEASES.md](docs/RELEASES.md).

**Every code bank is its own repository**, found by folder, never a submodule of the site, and every one reaches the
site the same way: a release, the site's check, and an approval ([docs/RELEASES.md](docs/RELEASES.md)). Updating one
never needs a commit to the site:

| Code bank | Folder on the server (or set) | Update |
|---|---|---|
| RNA-seq (bulk, single-cell, rare disease) | `$COPILOT_HOME/codebank` (`CODEBANK_DIR`) | `git pull` there, then `scripts/release.sh X.Y.Z` and `ops/release approve vX.Y.Z` (the site runs the approved release, `codebank-live`) |
| Spatial lipidomics | `$COPILOT_HOME/msi-codebank` (`MSI_CODEBANK`) | `git pull` there, then `scripts/release.sh X.Y.Z` and `ops/release approve vX.Y.Z --bank msi` (the site runs `msi-codebank-live`) |
| DNA methylation | `$COPILOT_HOME/wgbs-codebank` (`WGBS_CODEBANK`) | `git pull` there, then `scripts/release.sh X.Y.Z` and `ops/release approve vX.Y.Z --bank wgbs` (the site runs `wgbs-codebank-live`) |

Every run records the code bank's version and commit in its provenance. On a laptop, clone a code bank next to the site
(`../rnaseq-codebank`) or set its variable in `.env`.

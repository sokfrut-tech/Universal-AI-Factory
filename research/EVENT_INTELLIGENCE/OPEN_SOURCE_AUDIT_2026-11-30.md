# Event Intelligence E0 — open-source source and license audit

- Date: 2026-11-30
- Branch: `research/event-intelligence-e0`
- Status: `SOURCE_AUDIT_PARTIAL`
- Scope: inspect public repository source files, README, manifests and explicit licenses; no packages installed and no code executed.
- Decision: propose a small offline E0 stack; do not adopt dependencies or vendor code yet.

## 1. Executive result

The best approach is a **small custom event-analysis harness** with carefully selected optional research libraries, rather than importing a large causal-discovery framework wholesale.

Recommended E0 candidate:
1. Use a deterministic in-repository synthetic event generator. Use TimeGraph (MIT code) as a source of scenario ideas and optionally adapt selected generator logic only after checking each source file; its datasets have a separate CC BY 4.0 license.
2. Keep the canonical event envelope and temporal motif counting simple and explicit. Do not depend on the 2018 `eventgraphs` package for the first prototype: it is relevant conceptually and Apache-2.0, but its age and current Python compatibility have not been established.
3. Use `ruptures` (BSD-2-Clause) for **offline** change-point detection in E0.
4. Evaluate Hawkes processes as a separate optional experiment with `HawkesPyLib` (MIT). Its current documented models are univariate; it is not a ready multivariate cross-project event engine.
5. For causal-discovery comparisons, evaluate Tigramite PCMCI/LPCMCI in a separate optional environment. It is GPL-3.0 and has explicit assumptions; do not make it a core dependency.
6. Treat IDTxl (GPL-3.0) as optional transfer-entropy research, not a core dependency.
7. Use the TSCD Benchmark repository as a reference for experiment orchestration and evaluation design, not as a dependency to vendor wholesale. Its own code is Apache-2.0, but third-party vendored components retain separate licenses, including GPL-3.0.
8. Do not choose TCDF for E0: its README reports PyTorch 0.4.1-era requirements and the repository is small/old (13 commits reported by GitHub); its license is GPL-3.0.

This is a source-level recommendation, not an execution result. Compatibility, installation, test pass rate, runtime and RAM remain unverified.

## 2. Candidate audit

| Candidate | What it provides | License / provenance | E0 assessment |
|---|---|---|---|
| [TimeGraph](https://github.com/hferdous/TimeGraph) | Synthetic time-series generators with linear/nonlinear structures, confounders, nonstationarity, irregular sampling, trends, seasonality and missingness | Code MIT; datasets separately CC BY 4.0 | **Strong scenario reference.** Its README lists NumPy, pandas, SciPy, Tigramite and Matplotlib. One inspected `Codes/a1.py` begins with notebook magic `!pip install tigramite`, so do not assume every .py file is directly executable. Reimplement a small deterministic generator in our own harness or carefully adapt after file-by-file audit. Attribute if dataset assets are used. |
| [TSCD Benchmark](https://github.com/CHAI-UK/tscd-benchmark) | Snakemake matrix benchmark, synthetic data and FinanceCPT/NetSim fMRI/CausalTime datasets, graph metrics and several causal methods | Top-level Apache-2.0; vendored code/data have their own licenses. Tigramite and TCDF vendored as GPL-3.0; dodiscover MIT; data provenance is in THIRD_PARTY.md | **Best benchmark-design reference.** Do not vendor wholesale. Snakemake and multiple environments are likely excessive for the first tiny E0 harness. Use its explicit third-party inventory and temporal graph evaluation ideas. |
| [ruptures](https://github.com/deepcharles/ruptures) | Offline segmentation/change-point detection for non-stationary signals | BSD-2-Clause | **Recommended optional E0 dependency.** Mature repository, current README advertises Python 3.10–3.14 and tests/workflows; PyPI metadata reports NumPy/SciPy dependencies. Offline only; it does not provide streaming detection or causal explanation. |
| [HawkesPyLib](https://github.com/Simbold/HawkesPyLib) | Hawkes process simulation and maximum-likelihood fitting | MIT; manifest version 0.3.0; Python >=3.10; NumPy, SciPy, Numba | **Optional experiment.** README says active development; documented models are univariate (single/p-sum exponential and approximate power-law kernels plus Poisson). Useful for event clustering/self-excitation but insufficient alone for multivariate causal graphs. |
| [tick](https://github.com/X-DataInitiative/tick) | Point-process models including Hawkes simulation and inference; broader statistical learning | BSD-3-Clause | **Do not select yet.** README documents broad capability, but build/runtime compatibility and current maintenance must be independently verified in a clean environment. Native optimization/build stack adds risk to minimal E0. |
| [eventgraphs](https://github.com/empiricalstateofmind/eventgraphs) | Event graphs, inter-event distributions, temporal motifs, temporal components and event centrality | Apache-2.0 | **Reference only initially.** Excellent conceptual match, but package lineage dates to 2018 and current Python compatibility/test status was not established. Avoid making a potentially stale package a hard dependency. |
| [Tigramite](https://github.com/jakobrunge/tigramite) | PCMCI, PCMCI+, LPCMCI and related time-series causal discovery; conditional-independence tests | GPL-3.0 (confirmed in setup.py) | **Optional isolated causal benchmark.** PCMCI assumes causal stationarity and its variants have different hidden-variable/contemporaneous-link assumptions. Use only where the data satisfy assumptions; a discovered lagged edge is not automatically an intervention-level causal proof. GPL obligations need review before distribution or integration. |
| [IDTxl](https://github.com/pwollstadt/IDTxl) | Multivariate transfer entropy, Granger/MI and information-dynamics analysis | GPL-3.0 | **Optional isolated information-theory benchmark.** Supports CPU/GPU parallel engines, but GPL-3.0 and broader dependency/estimator choices mean it should not be in the minimal core. |
| [TCDF](https://github.com/M-Nauta/TCDF) | Attention-CNN temporal causal graph and lag discovery | GPL-3.0; README says PyTorch 0.4.1 tested | **Not recommended for E0 baseline.** Old framework requirements and small repository history raise reproducibility/compatibility risk. Could revisit only if a maintained fork is found. |

## 3. Primary-source checks performed

- TimeGraph `README.md`, `LICENSE`, `LICENSE-CC-BY-4.0.txt`, and `Codes/a1.py` were fetched from the repository. The README documents confounders, nonlinear relationships, irregular sampling, trends, seasonality, and missing-data patterns. The inspected Python file contains a Jupyter/Colab shell magic at the top, which is not valid ordinary Python script syntax.
- TSCD Benchmark `README.md`, `LICENSE`, and `THIRD_PARTY.md` were fetched. The latter explicitly records that the top-level Apache license does not override vendored third-party licenses.
- HawkesPyLib `README.md`, `LICENSE`, and `pyproject.toml` were fetched. The manifest confirms MIT, Python >=3.10 and NumPy/SciPy/Numba dependencies.
- Tigramite `README.md` and `setup.py` were fetched. The setup metadata explicitly declares GPLv3 and its README documents assumptions for PCMCI variants.
- IDTxl `README.md` and `LICENSE` were fetched; the license text is GPL-3.0.
- eventgraphs `README.md` and `LICENSE` were fetched; license is Apache-2.0.
- ruptures `README.md` and `pyproject.toml` were fetched; package declares BSD-2-Clause, NumPy/SciPy and test configuration.

## 4. Proposed E0 dependency profile

### Core
- Python standard library for event envelope, JSONL I/O, deterministic seeds, provenance and report generation.
- NumPy + SciPy for numeric generation/statistics.
- pandas only if tabular convenience is worth the additional dependency; the canonical source of truth remains JSONL.
- A small in-house event motif counter for bounded motif sizes (2–4) and explicit time windows. Avoid general-purpose temporal graph dependency until correctness and scaling needs are measured.

### Optional analysis extras
- `ruptures`: offline regime/change-point track.
- `HawkesPyLib`: univariate self-excitation track.
- Tigramite: separate GPL-3.0 causal-discovery evaluation environment, not part of core install.
- IDTxl: separate GPL-3.0 transfer-entropy evaluation environment, not part of core install.

### Not in first prototype
- GPU, deep neural networks, graph neural networks, multi-agent LLMs, database server, message broker, streaming infrastructure, cloud API, production connectors.
- No dependency should be installed on a user device or in a production service for E0.

## 5. Benchmark plan refinement

Use TimeGraph-style data complexity, but make an event-native generator with known ground truth:
- event times may be irregular;
- event types and entities are categorical/typed;
- causal/trigger links are known to the evaluator but hidden from discovery algorithms;
- include direct and mediated effects, latent common causes, self-excitation, seasonality, regime change, missing/late/duplicate events and negative controls;
- separate event-arrival process tests (Hawkes) from regularly sampled multivariate series tests (PCMCI/IDTxl/TCDF) so methods are not compared outside their input assumptions.

This distinction is essential: a method designed for regularly sampled multivariate numeric time series cannot be judged as if it were a general event-log causal reasoner.

## 6. Decision gates before implementation

1. Freeze E0 scope and dependency profile in a reproducible environment manifest.
2. Inspect TimeGraph scripts individually before adapting any code; prefer writing a small original event generator.
3. Pin exact dependency versions and licenses.
4. Create two distinct benchmark tracks:
   - Track A: irregular event arrivals and event motifs;
   - Track B: multivariate numeric time series and temporal causal graph recovery.
5. Pre-register train/validation/test time ranges and seeds.
6. Run installation/import smoke checks in isolated CI only after explicit go-ahead for implementation; no test has been run as part of this source audit.

## 7. Source links

- TimeGraph code: https://github.com/hferdous/TimeGraph
- TimeGraph code license: https://github.com/hferdous/TimeGraph/blob/main/LICENSE
- TimeGraph dataset license: https://github.com/hferdous/TimeGraph/blob/main/LICENSE-CC-BY-4.0.txt
- TSCD benchmark: https://github.com/CHAI-UK/tscd-benchmark
- TSCD third-party inventory: https://github.com/CHAI-UK/tscd-benchmark/blob/main/THIRD_PARTY.md
- ruptures: https://github.com/deepcharles/ruptures
- HawkesPyLib: https://github.com/Simbold/HawkesPyLib
- tick: https://github.com/X-DataInitiative/tick
- eventgraphs: https://github.com/empiricalstateofmind/eventgraphs
- Tigramite: https://github.com/jakobrunge/tigramite
- IDTxl: https://github.com/pwollstadt/IDTxl
- TCDF: https://github.com/M-Nauta/TCDF

## 8. Next action

Prepare the implementation plan and minimal environment manifest for E0, keeping optional GPL-3.0 research tools out of the core. Then request/observe the user's established permission boundaries before any benchmark execution. No installation, test, build, runner or production integration has been performed in this audit.

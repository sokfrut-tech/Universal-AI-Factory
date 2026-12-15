# JEPA / World Intelligence — open-source audit and Factory adoption plan

**Date:** 2026-12-15  
**Status:** REVIEWED — research/architecture only; no model integrated  
**Target:** `sokfrut-tech/Universal-AI-Factory`  
**Base reviewed:** `ac365f986b9cdae3f18bf32bc68a7d62d19801aa`

## Executive summary

The open-source ecosystem already contains most of the building blocks for a useful visual world-model stack. The important discovery is not one universal JEPA checkpoint, but a set of complementary components:

1. **V-JEPA 2.1 / V-JEPA 2-AC** — visual and spatiotemporal representations, with action-conditioned robotics variants.
2. **LeWorldModel (LeWM)** — a small end-to-end JEPA baseline with a simple anti-collapse regularizer.
3. **SADL** — an explicit method to prevent representation collapse during JEPA training.
4. **H-JEPA** — hierarchical latent world models for visual-goal-conditioned planning.
5. **INTACT** — goal/intent-to-action mapping intended to reduce or remove online action search in trained control domains.
6. **CLEAR-LeWM** — a reproducible evaluation suite with frozen manifests and task-semantic scoring.
7. **jepa.cpp** — a third-party C++/ggml inference engine with GGUF models and a C API.
8. **vjepa2-executorch** — a community mobile/edge export path for V-JEPA 2 ViT-B, including an ARM64 Android runner experiment.

This is sufficient to prototype a **Gemma + World Model** architecture. It is not evidence that general JEPA or general intelligence has been solved. The viral 13 December 2026 statement that JEPA was completely solved remains unverified as of this audit date: no official paper, code or weights tied to that claim were found. The newly visible `vanwayplus/open_solved_jepa` repository is explicitly an **unofficial community reproduction**, not the original author's release.

## 1. Research status and primary sources

### 1.1 Stable visual/world-model foundations

| Component | Public artifact | What it provides | Current assessment |
|---|---|---|---|
| Meta V-JEPA 2 / 2.1 | https://github.com/facebookresearch/vjepa2 | Video/image latent encoder; 2.1 dense spatial-temporal features; V-JEPA 2-AC action-conditioned variant | Strong visual representation candidate; model-specific licensing must be checked |
| LeWorldModel | https://github.com/lucas-maes/le-wm and https://le-wm.github.io/ | Small end-to-end pixel-to-latent world model, next-embedding prediction plus SIGReg | Strong small baseline; trained for physical control, not a general visual assistant |
| SADL | https://github.com/zju3dv/SADL | Supply-and-demand loss for representation-collapse prevention, without an extra trainable network | High-value training method; not an inference plug-in |
| H-JEPA | https://github.com/kevinghst/H-JEPA and https://huggingface.co/jepa-world-models/h-jepa | Hierarchical action-conditioned latent rollouts; upper levels represent longer time scales; visual goal to planned actions | Most relevant published candidate for hierarchical visual planning |
| INTACT | https://github.com/zju3dv/INTACT-JEPA | Isomorphic intent-to-action mapping intended to avoid broad CEM/MPPI-style online search | Useful control-head candidate in task-trained environments |
| CLEAR-LeWM | https://github.com/DavidSunok/CLEAR-LeWM | Frozen benchmark manifests, task-semantic success predicates, paired random controls, raw run records | High-value evaluation infrastructure; v1.0.0 reports 372 RTX 4090 runs |
| VL-JEPA | https://arxiv.org/abs/2512.10942 | Predicts text embeddings from visual input rather than autoregressively generating text tokens | Relevant vision-language research; no official runnable code/checkpoint was verified in this scan |
| StepJEPA | https://github.com/afz225/stepjepa | Proposed latent-space reasoning for language models | Research-only: repository says code is pending release |

LeWorldModel reports approximately 15M parameters and stable end-to-end training with a next-embedding prediction loss plus a Gaussian latent regularizer. Its paper reports planning speedups on its own control tasks; do not generalize those results to phone/desktop use.

H-JEPA is particularly relevant to the phrase “thinking with images”: it maintains hierarchical latent states, predicts action-conditioned future states at different time scales, and plans from an observation toward a goal image. Public checkpoints cover Visual AntMaze, FourRoom, Cube, Push-T and DROID. The task/environment scope is important: these are not generic arbitrary-image reasoning models.

### 1.2 What the newest Junhan Sun work actually makes available

- **INTACT** paper and source: https://arxiv.org/abs/2607.26056 and https://github.com/zju3dv/INTACT-JEPA
- **SADL** paper and source: https://arxiv.org/abs/2611.21596 and https://github.com/zju3dv/SADL
- **CLEAR-LeWM v1.0.0**: https://github.com/DavidSunok/CLEAR-LeWM

CLEAR-LeWM's 4 December 2026 release records 372 RTX 4090 runs and includes public SADL+INTACT checkpoints. Its v1.0.0 results are separated into Moderate and Strict task-completion modes. This matters because a visually plausible rollout is not necessarily a completed physical task.

The public record must be separated into three distinct things:

- INTACT and SADL are real earlier public research/code releases.
- CLEAR-LeWM is a real public evaluation and checkpoint release.
- The 13 December “completely solved JEPA” announcement is a separate claim. As of 15 December, the official tracker reports no paper, source release, model weights or independent reproduction tied to that claim: https://jepasolved.com/ and https://github.com/hhxpoint/solved-jepa.

### 1.3 The newly found unofficial reproduction: `vanwayplus/open_solved_jepa`

Repository: https://github.com/vanwayplus/open_solved_jepa  
Project page: https://vanwayplus.github.io/open_solved_jepa/

The repository was active on 15 December 2026 and contains source code, a technical report, demo media and JSON benchmark records. It explicitly says it is **not affiliated with Junhan Sun and is not the official release**. It reconstructs a proposed “Platonic INTACT” mechanism from circulating plots and the earlier public SADL/INTACT code.

The visible implementation is not a generic JEPA multimodal model. It is a domain-specific LIBERO robotics policy stack composed of:

- ResNet-18 visual features plus SpatialSoftmax, two camera views and 12-D robot proprioception;
- a latent encoder/projector and action-conditioned forward predictor;
- official SADL/SIGReg regularization;
- frozen SigLIP sentence features with a hand-built lexical polarity/tempo subspace;
- a tangent-space mapping from language instruction and current latent state;
- the official INTACT four-slot action actor.

The project reports 15.29M trainable parameters, 51.7% mean success on its 40-task LIBERO evaluation at 20 demonstrations/task, and 57.5% at 10 demonstrations/task. Those are the project's own results, not independently reproduced results. Its comparison rows include published models trained under different data/pretraining conditions, so the aggregate ranking is not a like-for-like benchmark.

The repository itself exposes source and result JSONs, but the inspected root tree did not contain a trained `.pt` checkpoint. Reproduction requires external LIBERO data, pretrained dependencies and cloning the separate SADL source. A trained artifact, exact dependency lock, data provenance and independent clean-room rerun are still needed before treating the metrics as established.

**Material metric caveat:** the repository's own `results/offline_eval.json` reports unseen-adverb scaling accuracy of 16.25% and a mean fast/slow motor-speed ratio of approximately 1.00. The selected live demo in `results/demos_metrics.json` reports 4.39x between three particular prompts, but the slow and steady cases are marked unsuccessful while the fast case succeeds. Therefore “zero-shot general adverb control” is not established by the current aggregate metrics.

**Additional evaluation caveats:**
- The counterfactual reversal evaluator constructs candidates from `val_episodes + train_episodes[:120]`; it is not a fully held-out test over only unseen episodes.
- The reported LIBERO-10 success is 16.7% in the 20-shot run and 20.0% in the 10-shot run, showing a major long-horizon/multi-subgoal weakness.
- The bimanual stress test reports 0% success with duplicate red distractor objects.
- The same report records 0% Open-vs-Close reversal.
- The paper-like method is an independent reconstruction; leaked/unpublished “original” figures cannot serve as a ground-truth reference.

Disposition: **REVIEWED, not adopted**. It is useful for study and ablation hypotheses, but do not import its model or cite its headline results as proof that JEPA is solved.

## 2. Runtime options and device feasibility

### 2.1 `jepa.cpp`: C++ inference path

Repository: https://github.com/aselimc/jepa.cpp  
Models: https://huggingface.co/jepacpp

The project is MIT-licensed C++17/ggml inference code with GGUF conversion and no Python/PyTorch runtime dependency. It documents support for I-JEPA, V-JEPA 2/2.1, V-JEPA 2-AC, LeJEPA, LeVJEPA, LeWorldModel and H-JEPA, plus a C API and tools including `jepa-plan`.

The H-JEPA GGUF model card describes a goal-image-to-action planning path and author-checkpoint parity tests. An example 3-level AntMaze Q8 model is about 36.6 MB. This makes it a promising low-footprint runtime experiment.

Limits:
- It is a third-party implementation, not Meta's or H-JEPA authors' official runtime.
- The parity evidence is reported by the runtime's maintainer; independent reproduction is still required.
- The documented release artifacts target Linux x86-64; an Android NDK/arm64-v8a build has not been verified in this audit.
- Small GGUF size does not mean a task-specific H-JEPA model generalizes to arbitrary Android screen or camera tasks.

### 2.2 `vjepa2-executorch`: on-device V-JEPA 2 path

Repository: https://github.com/Puiching-Memory/vjepa2-executorch

This community repository has completed host export, ExecuTorch delivery and a host INT8 path for V-JEPA 2 ViT-B/16. Its Android guide records an ARM64 Android `executor_runner` run using XNNPACK: model loaded successfully and one 16-frame 224x224 invocation took approximately 3.27 seconds, returning a `[1, 1568, 768]` tensor.

Important qualification: the guide says the runner's default input is filled with ones. This establishes that the exported model can load and execute on an ARM64 Android runtime, but it does **not** establish correct feature extraction from real video, a camera-to-model pipeline, power/thermal behavior or production latency. The project's own milestones for real video calibration, device INT8 measurement and a mobile demo remain incomplete.

The repository code is Apache-2.0, but its README warns that upstream V-JEPA 2 model code/weights have non-commercial restrictions. Do not assume the runtime's Apache license changes the model-weight license. Verify the exact checkpoint terms before any product use.

## 3. What “Gemma + JEPA intelligence” should mean

Do not wire arbitrary JEPA vectors directly into Gemma and assume Gemma understands them. The embedding spaces are model-specific. A trained adapter, decoder/probe, or a structured semantic bridge is required.

Recommended division of responsibility:

- **Gemma 4** — language, task clarification, symbolic planning, explanation, memory queries and tool selection. Gemma E2B/E4B are already registered in the Factory/Jarvis model shortlist, but weights/default selection were not recorded as completed in the inspected project index.
- **V-JEPA 2.1 or another licensed visual encoder** — compact representations of what changed in a video/image sequence, spatial structure and temporal state.
- **H-JEPA / LeWM-style world model** — predict future latent states under candidate action sequences; test goal-image-conditioned planning in supported environments before transferring the idea to screen interaction.
- **INTACT-style action head** — a search-free action proposal only after training on the target action domain and proving it on held-out states.
- **SADL/SIGReg** — training-time stability/anti-collapse methods, not a runtime reasoning component.
- **Evidence/critic/verifier** — compare predicted and observed outcomes; reject false confidence and retain source/checkpoint/test provenance.

For Jarvis/Android automation, the robotics action space must not be copied literally. A new task-specific dataset would map screen sequences and safe UI actions (tap, swipe, back, launch, wait) to predicted next screen-state representations. Start with read-only prediction and offline replay; only later test bounded UI actions behind the existing permission/confirmation policy.

## 4. Factory integration plan

The Factory's 2026-12-05 Intelligence Core roadmap already contains Research Engine, Evidence/Verification Engine, Memory Engine and an isolated Evolution Lab. JEPA should extend those modules rather than create a parallel dispatcher or another memory database.

| Phase | Deliverable | Gate |
|---|---|---|
| P0 | This source-backed radar entry, exact license/provenance matrix, artifact inventory | Links and source revisions recorded; research-only |
| P1 | Reproduce one small LeWM/SADL experiment and one H-JEPA evaluation in an isolated Linux workspace | Pinned data, code, checkpoint hashes; repeatable seeds; independent scoring |
| P2 | Compare PyTorch outputs with `jepa.cpp` GGUF/C API | Encoder, predictor and rollout tensor parity on fixed fixtures |
| P3 | Android ARM64 prototype: choose either ExecuTorch ViT-B encoder or an NDK port of `jepa.cpp` H-JEPA | Real image/video inputs, accuracy, p50/p95 latency, peak RSS, thermal/battery and model-license check on target device |
| P4 | Implement a versioned `WorldModelAdapter` contract and Gemma semantic bridge | Grounded state summaries and prediction errors; no raw latent-to-Gemma assumption |
| P5 | Evolution Lab: learn from prediction errors using offline replay, SADL-style regularization and held-out task suites | Fixed acceptance tests, holdout data, reproducibility manifest, independent Critic/Verifier, reviewed PR promotion |

Suggested adapter contract:
- input: timestamped frames, optional sensors/proprioception, task/goal representation and action history;
- output: versioned latent-state metadata, structured scene/state summary, predicted future-state identifiers or tensors, confidence/calibration data, model/checkpoint hash;
- feedback: actual next observation, prediction error, outcome label and provenance;
- never: unrestricted shell access, self-granted tool permissions, direct production code edits or self-modification of security/evaluation gates.

## 5. License and risk register

| Candidate | Code/model license observation | Adoption rule |
|---|---|---|
| INTACT-JEPA | MIT code; checkpoint terms still verify per artifact | Candidate for isolated robotics reproduction |
| SADL | MIT | Candidate for training experiments |
| CLEAR-LeWM | MIT | Candidate evaluation tooling; preserve dataset/task licenses |
| H-JEPA | MIT code and listed checkpoints | Best small hierarchical planning research candidate; task-specific |
| jepa.cpp | MIT | Candidate C++ runtime after parity/build audit |
| vjepa2-executorch | Apache-2.0 code; upstream V-JEPA 2 weights have non-commercial terms per repo README | Research-only for restricted weights unless permissions change |
| Meta JEPA-WM model host | CC-BY-NC-4.0 | Do not use in commercial deployment without permission |
| RoboJEPA | CC-BY-NC-SA-4.0 | Research-only absent separate rights |
| open_solved_jepa | MIT independent reproduction | Audit the data/model dependencies and result provenance; do not treat as official research |

Model and dataset terms are separate from source-code terms. Verify the exact model card, checkpoint provenance, dataset licence and upstream notices before downloading, converting or distributing any weights.

## 6. Decision

**Proceed to P1 research prototypes, not production integration.**

Priority order:
1. CLEAR-LeWM + official SADL/INTACT for reproducible benchmark discipline.
2. H-JEPA + jepa.cpp for hierarchical image-goal planning and compact C++ inference.
3. V-JEPA 2.1/ExecuTorch for video feature extraction on Android, with real-input/device measurements.
4. Gemma adapter only after latent-to-semantic translation has a measurable test set.
5. Keep the unofficial `open_solved_jepa` as an audit/ablation candidate; its own results currently show important generalization failures.

No production model, APK, Android service, Factory main-branch code, policy or permission changes are included in this research decision.

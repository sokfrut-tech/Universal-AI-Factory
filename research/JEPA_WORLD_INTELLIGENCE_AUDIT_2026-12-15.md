# JEPA / World Intelligence — open-source audit and Factory adoption plan

**Date:** 2026-12-15  
**Status:** REVIEWED — research/architecture only; no model integrated  
**Target:** `sokfrut-tech/Universal-AI-Factory`  
**Base reviewed:** `ac365f986b9cdae3f18bf32bc68a7d62d19801aa`

## Executive summary

The open-source ecosystem already contains most of the building blocks for a useful visual world-model stack. The important discovery is not one universal JEPA checkpoint, but a set of complementary components:

1. **V-JEPA 2.1 / V-JEPA 2-AC** — visual and spatiotemporal representations, with action-conditioned robotics variants.
2. **LeVJEPA** — released streaming video encoder trained with LeJEPA/SIGReg objective, causal across frames.
3. **LeWorldModel (LeWM)** — a small end-to-end JEPA baseline with a simple anti-collapse regularizer.
4. **SADL** — an explicit method to prevent representation collapse during JEPA training.
5. **H-JEPA** — hierarchical latent world models for visual-goal-conditioned planning.
6. **FlexiWorld** — mixed temporal spans, variable action chunks and autoregressive action feedback.
7. **INTACT** — goal/intent-to-action mapping intended to reduce or remove online action search in trained control domains.
8. **D-JEPA / LeHami** — decision-aligned ranking of candidate futures and symplectic latent dynamics, respectively.
9. **GUI-JEPA** — a published JEPA action policy for mobile GUI agents, with code and model checkpoints.
10. **CLEAR-LeWM** — a reproducible evaluation suite with frozen manifests and task-semantic scoring.
11. **jepa.cpp** — a third-party C++/ggml inference engine with GGUF models and a C API.
12. **vjepa2-executorch** — a community mobile/edge export path for V-JEPA 2 ViT-B, including an ARM64 Android runner experiment.

This is sufficient to prototype a **Gemma + World Model** architecture. It is not evidence that general JEPA or general intelligence has been solved. The viral 13 December 2026 statement that JEPA was completely solved remains unverified as of this audit date: no official paper, code or weights tied to that claim were found. The newly visible `vanwayplus/open_solved_jepa` repository is explicitly an **unofficial community reproduction**, not the original author's release.

## 1. Research status and primary sources

### 1.1 Stable visual/world-model foundations

| Component | Public artifact | What it provides | Current assessment |
|---|---|---|---|
| Meta V-JEPA 2 / 2.1 | https://github.com/facebookresearch/vjepa2 | Video/image latent encoder; 2.1 dense spatial-temporal features; V-JEPA 2-AC action-conditioned variant | Strong visual representation candidate; model-specific licensing must be checked |
| LeVJEPA | https://github.com/MLO-lab/LeVJEPA and https://huggingface.co/galilai-group/LeVJEPA-1.5-Large | Released 303M ViT-L video encoder; single encoder + SIGReg; block-causal streaming features | Strong video backbone candidate; checkpoint/module terms include CC-BY-NC-4.0; not an action-conditioned planner |
| LeWorldModel | https://github.com/lucas-maes/le-wm and https://le-wm.github.io/ | Small end-to-end pixel-to-latent world model, next-embedding prediction plus SIGReg | Strong small baseline; trained for physical control, not a general visual assistant |
| SADL | https://github.com/zju3dv/SADL | Supply-and-demand loss for representation-collapse prevention, without an extra trainable network | High-value training method; not an inference plug-in |
| H-JEPA | https://github.com/kevinghst/H-JEPA and https://huggingface.co/jepa-world-models/h-jepa | Hierarchical action-conditioned latent rollouts; upper levels represent longer time scales; visual goal to planned actions | Most relevant published candidate for hierarchical visual planning |
| FlexiWorld | https://github.com/Shidu-Ren/FlexiWorld and https://huggingface.co/ryanren0330/FlexiWorld | Mixed-span JEPA prediction, variable-size action chunks, autoregressive action feedback; Direct and ARCEM planners; four task checkpoints | Stronger temporal/action planning baseline than the small unofficial reproduction; still benchmark-specific robotics |
| INTACT | https://github.com/zju3dv/INTACT-JEPA | Isomorphic intent-to-action mapping intended to avoid broad CEM/MPPI-style online search | Useful control-head candidate in task-trained environments |
| D-JEPA | https://arxiv.org/abs/2609.24749 | Learns ordinal, decision-relevant ranking of candidate futures from executed outcomes | Important correction to latent-goal-distance ranking; paper verified, public reference implementation not verified in this scan |
| LeHami | https://github.com/rominay/LeHami and https://arxiv.org/abs/2610.15267 | Action-conditioned Hamiltonian flow in structured (q,p) latent space with symplectic integration | Useful long-horizon dynamics/stability method for physical systems; benchmark is mainly pendulum/mechanical systems, not GUI |
| GUI-JEPA | https://github.com/bcwang-sjtu/GUI-JEPA and https://huggingface.co/LilCC/GUI-JEPA | Candidate-conditioned JEPA latent policy for Android/mobile GUI: screen encoder, per-action latent prediction, accessibility-tree action candidates, ranking heads | Highest direct relevance to Jarvis phone control; official code and 1.74GB model bundle exist, but trained on AndroidControl and benchmarked on an H20 GPU, not on Snapdragon/Android runtime |
| CLEAR-LeWM | https://github.com/DavidSunok/CLEAR-LeWM | Frozen benchmark manifests, task-semantic success predicates, paired random controls, raw run records | High-value evaluation infrastructure; v1.0.0 reports 372 RTX 4090 runs |
| VL-JEPA | https://arxiv.org/abs/2512.10942 | Predicts text embeddings from visual input rather than autoregressively generating text tokens | Relevant vision-language research; no official runnable code/checkpoint was verified in this scan |
| StepJEPA | https://arxiv.org/abs/2611.40377 and https://github.com/afz225/stepjepa | Step-to-step latent reasoning for language models, adaptive halting and optional decoding | Paper is public; GitHub repo exists but currently contains only README and says code is pending internal approval; no runnable implementation or license verified |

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
- **LeVJEPA or V-JEPA 2.1** — video/screen temporal features; choose only after exact model license, memory and edge-runtime tests.
- **GUI-JEPA-style screen policy** — produce one candidate-conditioned latent per accessible UI action, then rank candidates. This is the closest published prior for Jarvis GUI control; reproduce it before adapting.
- **H-JEPA / FlexiWorld** — long-horizon latent rollouts and variable time/action chunks; use as architecture references, not as pre-trained Android policies.
- **D-JEPA-style decision alignment** — learn from actual action outcomes to calibrate which predicted future is genuinely better than alternatives.
- **INTACT-style action head** — a search-free action proposal only after training on the target action domain and proving it on held-out states.
- **LeHami-style structured dynamics** — consider only if replay experiments reveal long-rollout latent contraction or velocity drift.
- **SADL/SIGReg** — training-time stability/anti-collapse methods, not a runtime reasoning component.
- **Evidence/critic/verifier** — compare predicted and observed outcomes; reject false confidence and retain source/checkpoint/test provenance.

For Jarvis/Android automation, the robotics action space must not be copied literally. A new task-specific dataset would map screen sequences and safe UI actions (tap, swipe, back, launch, wait) to predicted next screen-state representations. Start with read-only prediction and offline replay; only later test bounded UI actions behind the existing permission/confirmation policy.

## 4. Factory integration plan

The Factory's 2026-12-05 Intelligence Core roadmap already contains Research Engine, Evidence/Verification Engine, Memory Engine and an isolated Evolution Lab. JEPA should extend those modules rather than create a parallel dispatcher or another memory database.

| Phase | Deliverable | Gate |
|---|---|---|
| P0 | This source-backed radar entry, exact license/provenance matrix, artifact inventory | Links and source revisions recorded; research-only |
| P1-GUI | Reproduce released GUI-JEPA checkpoint on desktop AndroidControl; inspect accessibility candidate extraction and all model components | Exact checkpoint revision/hash; reproduce IDD/full/OOD metrics; provenance and privacy audit |
| P1-WM | Reproduce FlexiWorld or H-JEPA on one frozen robotics benchmark; preserve CLEAR-style manifests | Pinned data, code, checkpoint hashes; repeatable seeds; independent scoring |
| P2 | Compare PyTorch outputs with `jepa.cpp` GGUF/C API and selected visual encoder exports | Encoder, predictor and rollout tensor parity on fixed fixtures |
| P3 | Android ARM64 prototype: start with reduced GUI-JEPA policy/encoder or V-JEPA2 ExecuTorch; do not assume H20 figures transfer | Real OPPO screenshots and accessibility tree; accuracy, p50/p95 latency, peak RSS, thermal/battery and model-license gate |
| P4 | Implement a versioned `WorldModelAdapter` and Gemma semantic/goal bridge | Grounded state summaries and prediction errors; no raw latent-to-Gemma assumption |
| P5 | Evolution Lab: learn from prediction errors and action outcomes using offline replay, SADL-style regularization and D-JEPA-style decision labels | Frozen holdout tests, reproducibility manifest, independent Critic/Verifier, reviewed PR promotion |

Suggested adapter contract:
- input: timestamped frames, optional sensors/proprioception, task/goal representation and action history;
- output: versioned latent-state metadata, structured scene/state summary, predicted future-state identifiers or tensors, confidence/calibration data, model/checkpoint hash;
- feedback: actual next observation, prediction error, outcome label and provenance;
- never: unrestricted shell access, self-granted tool permissions, direct production code edits or self-modification of security/evaluation gates.

## 5. License and risk register

| Candidate | Code/model license observation | Adoption rule |
|---|---|---|
| INTACT-JEPA | MIT code; checkpoint terms still verify per artifact | Candidate for isolated robotics reproduction |
| GUI-JEPA | MIT code; checkpoint/data/component licensing still requires per-artifact check | Strong Jarvis GUI research candidate; no phone deployment without edge conversion and license review |
| FlexiWorld | MIT code; verify each downloaded checkpoint and underlying data | Candidate for isolated variable-horizon robotics benchmark |
| LeVJEPA | MIT repository root; adapted module and released weights include CC-BY-NC-4.0 terms | Non-commercial research only unless separate permission is secured |
| LeHami | Apache-2.0 code; third-party baseline/data terms remain separate | Research-only dynamics-stability experiment until full dependency audit |
| SADL | MIT | Candidate for training experiments |
| CLEAR-LeWM | MIT | Candidate evaluation tooling; preserve dataset/task licenses |
| H-JEPA | MIT code and listed checkpoints | Best small hierarchical planning research candidate; task-specific |
| jepa.cpp | MIT | Candidate C++ runtime after parity/build audit |
| vjepa2-executorch | Apache-2.0 code; upstream V-JEPA 2 weights have non-commercial terms per repo README | Research-only for restricted weights unless permissions change |
| Meta JEPA-WMs code, data and model artifacts | Repository LICENSE is CC-BY-NC-4.0; third-party dependencies have separate terms | Research/evaluation only unless separate commercial rights are secured |
| RoboJEPA | CC-BY-NC-SA-4.0 | Research-only absent separate rights |
| open_solved_jepa | MIT independent reproduction | Audit the data/model dependencies and result provenance; do not treat as official research |

Model and dataset terms are separate from source-code terms. Verify the exact model card, checkpoint provenance, dataset licence and upstream notices before downloading, converting or distributing any weights.

## 6. Decision

**Proceed to P1 research prototypes, not production integration.** The most direct practical lead for Jarvis is now GUI-JEPA, not generic V-JEPA: it already models screenshot + accessibility-tree candidates and ranks UI actions, and it has published code plus a checkpoint. Its 0.50B model and 1.74 GB bundle are still too heavy to call phone-ready; first reproduce on desktop, then test distillation/quantization and mobile inference.

Priority order:
1. GUI-JEPA checkpoint/source reproduction against AndroidControl; assess a trace adapter for OPPO/ColorOS.
2. CLEAR-LeWM + SADL/INTACT and FlexiWorld/H-JEPA for rigorously measured world-state prediction and variable-horizon planning.
3. D-JEPA decision alignment as a training/evaluation idea; LeHami as a long-rollout stability idea if needed.
4. LeVJEPA / V-JEPA 2.1 as visual temporal encoders only after license and mobile resource review.
5. Gemma adapter only after latent-to-semantic translation has a measurable test set.
6. Keep the unofficial `open_solved_jepa` as an audit/ablation candidate; its own results currently show important generalization failures.

No production model, APK, Android service, Factory main-branch code, policy or permission changes are included in this research decision.


### 1.4 Newly verified implementations with direct relevance to Jarvis

#### GUI-JEPA — the closest match to Android phone interaction

- Paper: https://arxiv.org/abs/2610.36877
- Official code: https://github.com/bcwang-sjtu/GUI-JEPA
- Released checkpoint: https://huggingface.co/LilCC/GUI-JEPA
- Dataset: AndroidControl; visual pretraining includes GUI-Odyssey and VideoCUA.
- GitHub repository inspected: MIT license, code and final checkpoints announced in October 2026.
- Model bundle: 1.74 GB; 0.50B total parameters (including frozen encoder and text rankers).

This is not just a generic visual encoder. GUI-JEPA uses a frozen JEPA ViT-L encoder on screenshots, takes executable candidates from the Android accessibility tree, predicts a candidate-conditioned latent for each action and scores them in one batched pass against the instruction and history. The candidate action vocabulary includes element clicks, text input, scrolls, Back/Home, wait and open-app. It adds lightweight span/click text rankers for typed input and click selection.

The authors report 84.06 AC-Low / 60.99 AC-High on the 716-episode IDD evaluation, and 78.64 / 53.75 on the full AndroidControl test set. At one H20 GPU, median policy-step latency is reported as 74.3 ms FP32 and 51.5 ms BF16, versus 206.7 ms for their same-protocol Qwen2.5-VL-7B/vLLM comparison; BF16 peak GPU memory is 2.48 GB. These are the paper authors' GPU/benchmark results, not Android-device measurements.

**Why this matters:** this architecture matches Jarvis's screen understanding and AccessibilityService boundary much more directly than robotic PushT/AntMaze JEPA projects. It offers a concrete design to rank possible UI actions by predicted latent outcome instead of asking Gemma to generate every low-level tap/scroll token.

**Limits before adoption:**
- No Android APK, ExecuTorch export or Snapdragon/QNN/Adreno port is established by the repository.
- The complete 1.74 GB checkpoint and approximately 0.50B parameters are not a phone-ready footprint; BF16 H20 metrics cannot be projected onto Snapdragon 8 Gen 2.
- It requires screenshot plus structured accessibility candidates; it is not screenshot-only, nor can it act safely without the existing permission/confirmation layer.
- It must be checked against ColorOS/OPPO accessibility-tree behavior, localized Russian app labels, hidden WebView/custom-canvas controls, overlays, dynamic lists and apps that expose incomplete node bounds.
- The research dataset and checkpoint license/provenance must be reviewed before any redistribution or product use.

Disposition: **P0 research candidate for Jarvis GUI perception/action ranking; no direct deployment claim.** First reproduce the paper checkpoint on a desktop GPU and test the data/action adapter against captured, privacy-redacted OPPO accessibility traces. Then assess distillation, quantization and edge-runtime conversion.

#### FlexiWorld — variable-horizon prediction and action feedback

- Official code: https://github.com/Shidu-Ren/FlexiWorld
- Paper: https://arxiv.org/abs/2609.35138
- Checkpoints: https://huggingface.co/ryanren0330/FlexiWorld
- Code license: MIT.

FlexiWorld jointly trains a JEPA world model with mixed-span goal supervision, causal action encoding and an autoregressive actor that handles variable-length action chunks. It supports a search-free Direct planner and ARCEM residual-action search with feedback inside each chunk. Public pretrained models are provided for PushT, Cube, Reacher and TwoRoom. Paper-reported average success is 86.79% Direct and 89.29% ARCEM across those four benchmarks; training defaults to two CUDA GPUs.

This is a good next benchmark for temporal control because the actor feeds generated actions back within a chunk, unlike the parallel chunk output used by INTACT. The results are still domain-specific; do not treat a robot action chunk as an Android tap plan.

#### LeVJEPA — efficient video encoder, not a planner

- Official code: https://github.com/MLO-lab/LeVJEPA
- Paper/project: https://arxiv.org/abs/2608.27395 and https://levjepa.github.io/
- Checkpoint: https://huggingface.co/galilai-group/LeVJEPA-1.5-Large
- Code root license: MIT, but module.py adapted from Meta remains CC-BY-NC-4.0; released weights are CC-BY-NC-4.0.

LeVJEPA trains one encoder with global/local clip invariance and SIGReg rather than using an EMA target encoder and predictor. Its released ViT-L/16 checkpoint has 303M parameters, was trained on 1.8M clips, and supports block-causal temporal attention suitable for streaming features. It is an alternative visual backbone candidate for video/screen observation, not an action-conditioned model or a stand-alone agent. Commercial/product use is blocked by its non-commercial checkpoint/module terms unless separate permission is obtained.

#### D-JEPA and LeHami — improve the quality of predicted futures

- D-JEPA paper: https://arxiv.org/abs/2609.24749
- LeHami code/paper: https://github.com/rominay/LeHami and https://arxiv.org/abs/2610.15267 (Apache-2.0 code).

D-JEPA addresses a real issue in action planning: the future that appears closest to a goal in latent space may not be the one that succeeds after execution. It learns ordinal relations between candidate futures from executed outcomes and can write decision-aligned structure back into JEPA-compatible representations. The paper reports 87.89% PushT and improvements in RoboTwin/physical-robot experiments; public reference code was not verified in this scan.

LeHami targets another issue: unconstrained predictors can progressively contract latents over long rollouts. It replaces the predictor with an action-conditioned Hamiltonian flow in a structured (q,p) state and a symplectic integrator. Its published validation focuses on visual pendulum and other mechanical-system datasets, so it is a useful dynamics-stability research line rather than a ready Jarvis component.



## 7. Expanded audit — newly verified releases and adjacent world-model families (15 Dec 2026)

This section extends the initial scan after checking repository trees, READMEs, license files, checkpoint listings and paper records. It corrects the StepJEPA status and adds released JEPA-WM/VLA implementations.

### 7.1 Meta FAIR JEPA-WMs — official pretrained physical-planning models

- Official repository: https://github.com/facebookresearch/jepa-wms
- Paper: https://arxiv.org/abs/2512.24497
- Models: https://huggingface.co/facebook/jepa-wms
- Dataset: https://huggingface.co/datasets/facebook/jepa-wms

The repository contains training/evaluation code, data and pretrained weights for JEPA-WM and DINO-WM, plus fixed V-JEPA-2-AC baselines. Released JEPA-WM checkpoints cover DROID/RoboCasa (DINOv3 ViT-L/16, 256px, predictor depth 12), MetaWorld, Push-T, PointMaze and Wall (DINOv2 ViT-S/14, 224px, predictor depth 6). Optional decoder heads are not required for latent planning.

**Critical license correction:** the root LICENSE is CC-BY-NC-4.0, and THIRD-PARTY-LICENSES reiterates non-commercial use for the main project. Official Meta FAIR publication does not make these weights commercially reusable. The project requires Python >=3.10,<3.11 and a substantial robotics/simulation dependency stack; it is a reproducibility benchmark source, not a mobile runtime.

**Factory use:** benchmark/evaluation reference only if license-compatible. It can help determine which JEPA design and encoder quality drive physical planning, but cannot be imported into a commercial Jarvis/Factory product under the current license without separate permission.

### 7.2 JEPA-WAM — a released bridge between a world model and an action policy

- Official repository: https://github.com/SpriteWithoutIce/JEPA_WAM
- Paper: https://arxiv.org/abs/2608.09381
- Checkpoints: https://huggingface.co/CokeAnd1ce/JEPA_WAM
- Related pi0.5 integration: https://github.com/SpriteWithoutIce/openpi_jepawam
- Code license: MIT; verify upstream model and dataset rights separately.

This is a material new finding: the repository states that training and LIBERO-Plus evaluation code, pretrained base VLM and LIBERO policy checkpoint are released. It uses a frozen V-JEPA 2.1 ViT-L encoder for current primary/wrist images, a Qwen2.5-0.5B policy backbone with LoRA, and a GR00T-style flow-matching head for continuous action chunks. During training, policy visual tokens align with detached future V-JEPA targets using dense cosine loss; the auxiliary predictor is training-only, so inference does not need an extra image decoder or second perception pass.

The README records Python 3.10.16, PyTorch 2.2.0, CUDA 12.1, eight GPUs for the full training recipe, a one-GPU smoke test, action horizon 8, 40,000 training steps and 79.2% average success across seven LIBERO-Plus distribution-shift categories.

**What transfers:** this is a concrete example of using JEPA future-state supervision to shape an existing language/action model without requiring Gemma/Qwen to consume arbitrary latent vectors at inference. The policy learns action-relevant visual representations during training while retaining ordinary vision-language/action pathways.

**What does not transfer:** it is a robot manipulation policy, not a generic Android screen agent. It depends on a large V-JEPA 2.1 encoder, robot image streams, LIBERO RLDS data and CUDA training. It is not a ready Snapdragon/Android component. Its license and checkpoint provenance need exact artifact-level review before redistribution.

Disposition: **P1 architecture/reproduction candidate**, especially for the Gemma+world-model training interface; not a Jarvis runtime candidate.

### 7.3 VLA-JEPA — another released vision-language-action implementation

- Official repository: https://github.com/ginwind/VLA-JEPA
- Paper: https://arxiv.org/abs/2602.10098
- Checkpoints: https://huggingface.co/ginwind/VLA-JEPA
- Original code license: Apache-2.0; portions inherited from StarVLA remain MIT and retain their notices.

The source repository includes training scripts, LIBERO, LIBERO-Plus and SimplerEnv evaluation paths, and custom robot/human-video dataset configuration. It combines Qwen3-VL-2B with a V-JEPA2 visual encoder and an action head. The inspected Hugging Face checkpoint VLA-JEPA-pretrain.pt is 6.16 GB; the host publishes SHA-256 fd929c79d9bbd0bda56c0b952c7acb470d93c6241a519013fe5248c3f3ea5fab.

Evaluation scripts expect multi-GPU execution. This is a workstation/research implementation, not a phone-ready model. Apache licensing of original code does not automatically relicense Qwen/V-JEPA checkpoints, datasets or inherited third-party code.

Disposition: **P1 comparison baseline** for JEPA-enhanced VLA training; lower priority than JEPA-WAM for a lean latent-supervision design, and not a Jarvis deployment candidate.

### 7.4 StepJEPA — latent reasoning for the language-model core

- Paper: https://arxiv.org/abs/2611.40377
- Official repository: https://github.com/afz225/stepjepa

The paper proposes encoding logical reasoning steps as compact latent blocks and training a shared causal transformer to predict step-to-step transitions with a JEPA loss, collapse regularization, joint step decoding and adaptive halting. It reports experiments with 19M–164M parameter models, deductive reasoning (ProntoQA), depth extrapolation and multi-hop graph/DAG reasoning.

**Repository status correction:** the GitHub repository does exist, but at the inspected revision it contains only a README. That README says code release is pending internal approval. No training scripts, checkpoints, dependency manifest or license file were present. Therefore the paper is a significant research direction, not a reproducible open implementation today.

**Factory use:** investigate whether latent step transitions can augment Gemma's internal planning or provide a compact specialist reasoner. Do not claim Gemma can be converted into StepJEPA by prompting. A valid experiment needs a published/trained model or a separately labelled reproduction with a small deterministic reasoning benchmark and text-decoding audit.

### 7.5 DreamWAM — non-JEPA, multimodal future-state supervision

- Official code: https://github.com/hustvl/DreamWAM
- Paper: https://arxiv.org/abs/2608.04996
- Weights: https://huggingface.co/hustvl/DreamWAM
- Code license: Apache-2.0; upstream component/model/dataset terms remain separate.

DreamWAM supervises action policies with complementary future signals: RGB, optical flow, depth and DINO features. It uses Wan2.2 TI2V-5B and related visual models during training; beyond-RGB signals shape the policy but RGB-only inference is retained. The published recipe uses eight GPUs, precomputed caches and LIBERO data.

This is not JEPA and not suitable as a mobile inference dependency. It is a competing training idea: richer future-state targets can teach action policies without requiring all auxiliary prediction branches at runtime. Compare conceptually with JEPA-WAM, not as a component to merge wholesale.

### 7.6 Dreamer4 and predictive world-model alternatives

- Paper: https://arxiv.org/abs/2509.24527
- Unofficial PyTorch implementation: https://github.com/nicklashansen/dreamer4
- Dataset/checkpoints: https://huggingface.co/datasets/nicklashansen/dreamer4 and https://huggingface.co/nicklashansen/dreamer4
- Implementation license: MIT; explicitly unofficial and not a complete reproduction.

Dreamer4 uses a causal tokenizer plus an interactive action-conditioned dynamics transformer to imagine future latent trajectories. The inspected PyTorch implementation offers checkpoints and a web demo but is not the original authors' implementation. Its README describes 7,200 trajectories/3.6M frames and substantial reproduction requirements (eight RTX 3090s and approximately 350 GB preprocessed data).

This is a useful alternative baseline for generated/imaginable futures, but its compute and reconstruction-oriented design make it less suitable than latent-only JEPA for an always-on phone assistant.

### 7.7 Adjacent research queue — WAM family

A wider arXiv/GitHub scan surfaced additional world-action-model directions that must not be conflated with JEPA or treated as released implementations without checking each repository:

- CoWAM — https://arxiv.org/abs/2608.02578
- DynamicWAM — https://arxiv.org/abs/2608.00793
- FlowPilot — https://arxiv.org/abs/2608.00635
- SG-WAM (self-guided latent prediction) — https://arxiv.org/abs/2608.01397
- SG-WAM (semantic guidance) — https://arxiv.org/abs/2608.08839
- Vid2WAM — https://arxiv.org/abs/2608.08558
- Robust-WAM — https://arxiv.org/abs/2608.05903
- MobileWAM — https://arxiv.org/abs/2608.04657
- TempoWAM — https://arxiv.org/abs/2608.09492
- SelfWAM — https://arxiv.org/abs/2608.00725
- stage-level JEPA-WAM — https://arxiv.org/abs/2608.10780

These are a **discovery queue**, not an adoption list. For each, the next audit must verify paper version, authors' repository, source completeness, released checkpoint, license, dataset, reproduction protocol, and whether the model predicts latent states, pixels, actions or all three. A paper URL alone is not evidence of an open implementation.

### 7.8 Gemma 4 on-device: a viable language/action coordinator, not a world model

- Google developer release: https://developers.googleblog.com/bring-state-of-the-art-agentic-skills-to-the-edge-with-gemma-4/
- Android developer overview: https://android-developers.googleblog.com/2026/04/gemma-4-new-standard-for-local-agentic-intelligence.html

Google documents Gemma 4 for on-device and edge agentic workflows, visual/audio inputs, tool calling and multi-step planning; E2B/E4B are among the smaller device-oriented options. This supports keeping Gemma as the symbolic coordinator. It does not supply a JEPA latent encoder or a trained bridge from JEPA feature spaces into Gemma. Android AICore/device availability and exact OPPO/ColorOS runtime compatibility must be checked on the actual device; general Android support is not proof of support on the user's handset.

### 7.9 Updated comparative priority

| Direction | Strongest demonstrated role | Relevance to Factory/Jarvis | Current status |
|---|---|---|---|
| GUI-JEPA | Candidate-conditioned screen-action ranking | Highest direct Android GUI relevance | Reproduce on desktop; mobile port absent |
| JEPA-WAM | Future-latent supervision of an existing VLA policy | Best concrete design reference for JEPA-to-language/action policy training | Public code/checkpoint; robotics + 8-GPU recipe |
| StepJEPA | Latent logical-step prediction and adaptive halting | Most direct research path for Gemma's internal reasoning | Paper public; code not yet released |
| H-JEPA / FlexiWorld | Hierarchical and variable-horizon physical planning | World-state and multi-timescale planning research | Public task-specific code/models |
| D-JEPA | Decision-aligned ranking of candidate futures | Prevents choosing a bad action from misleading latent distance | Paper; public reference implementation not verified |
| V-JEPA 2.1 / LeVJEPA | Visual/video temporal representation | Visual observation backbone | Large models; model terms and edge constraints |
| Meta JEPA-WMs | Reproducible physical-planning benchmarks | Scientific comparison | Official code/weights but CC-BY-NC |
| DreamWAM / Dreamer4 | Rich or generative imagined futures | Alternative world-model training/evaluation | High compute; not phone runtime |

### 7.10 Revised implementation order

1. **P0 research hygiene:** freeze this audit as a source/revision/license inventory; keep all new models outside main.
2. **P1-A GUI trace protocol:** define a privacy-preserving Android observation/action dataset contract (screen frame, accessibility nodes, candidate action, predicted state, observed state, outcome, app/version, locale, permission scope). Start with offline replay only.
3. **P1-B JEPA-WAM reproduction:** reproduce the published training/evaluation pipeline on a compatible CUDA environment if one is available; first run smoke test and validate checkpoint/data/license hashes. Compare future-latent supervision to a baseline without the JEPA loss.
4. **P1-C StepJEPA benchmark:** implement only a small, clearly labelled research reproduction if official code remains unavailable; use ProntoQA-like synthetic tasks, depth extrapolation, multi-hop graph reasoning, adaptive halting and decoded-answer verification. Do not modify Gemma weights at this stage.
5. **P1-D world-model comparison:** use a permissively licensed small baseline (LeWM/FlexiWorld where each artifact license permits) and compare latent prediction, decision alignment, stability and compute. Exclude CC-BY-NC weights from commercial artifacts.
6. **P2 adapter contracts:** define separate interfaces for VisualStateEncoder, ActionConditionedPredictor, CandidateActionRanker, LatentReasoningAdapter and OutcomeCalibrator; do not force all projects into one model API.
7. **P3 device qualification:** test on OPPO/Snapdragon only after desktop parity and a reduced model exists; measure real input correctness, peak RSS, p50/p95 latency, thermal throttling and battery. Do not infer phone performance from H20/H100/RTX numbers.
8. **P4 controlled self-improvement:** collect predictions and observed outcomes; train only offline on versioned replay; compare against frozen holdout and negative controls; require Critic + Evidence Gate + independent Verifier; promote via reviewed PR only.

The research architecture should separate three kinds of learning:
- **World learning:** predict what visual state follows an action.
- **Decision learning:** learn which predicted future leads to the best actual outcome.
- **Reasoning learning:** predict the next logical latent state and decide when additional reasoning is needed.

Gemma can coordinate these specialists, but it should not be assumed to share their latent spaces. The system should translate through explicit, trained adapters or structured contracts, and preserve a text/explanation path for auditability.


## 8. World-Action Model frontier — second-pass repository audit

### 8.1 OpenWAM — reusable open research infrastructure, not a single model

- Official repository: https://github.com/OpenWAM-Official/OpenWAM
- Paper: https://arxiv.org/abs/2609.07398
- Models/data: https://huggingface.co/OpenWAM
- Code license: Apache-2.0; model, dataset and upstream component rights remain separate.

OpenWAM is the most substantial reusable WAM research framework found in this second pass. Its stated scope includes OpenWAM-Infra (modular architecture/training/inference/deployment/evaluation), OpenWAM-Study (controlled design studies) and OpenWAM-Alpha (pretrained model trained on 518.5M frames, about 6,400 hours, of human and robot video).

The repository exposes configurable single-system, dual-system and tri-system architectures; shared or separate video/action experts; joint self-attention and cross-attention; inverse-dynamics and video-then-action variants; video backbones including Wan2.2, Wan2.1, Cosmos-Predict2.5 and Cosmos3-Edge; optional Qwen3-VL-2B understanding expert; and multiple robotics benchmarks. The README documents four cleaned robot-data sources and a supported deploy/server/inference path.

**Resource reality:** recommended training is eight GPUs with 80 GB VRAM each for normal configurations. It requires PyTorch >=2.7.1, CUDA-oriented dependencies and DeepSpeed. This is not suitable for OPPO inference or a small free CI runner.

**Factory use:** do not clone its full robot stack into Universal AI Factory. Study and reuse its modular configuration boundaries, architecture registry, checkpoint/config packaging, deployment separation and benchmark contracts as design references. OpenWAM-Infra may be a useful isolated research environment if a compatible GPU host becomes available. Verify model/data licenses independently; Apache-2.0 on source code does not automatically cover all model weights or datasets.

### 8.2 SelfWAM — action-conditioned consequences and robot self-mask

- Official repository: https://github.com/SelfWAM/SelfWAM (release branch)
- Project page: https://selfwam.github.io/
- Code license: MIT with third-party notices and retained upstream terms.

SelfWAM addresses a weakness in action-agnostic future prediction: a plausible future video can be unrelated to the action the policy actually executes. It conditions future RGB and robot self-mask prediction on the demonstrated action chunk, so changing the action changes the predicted future. The project reports 92.6% RoboTwin 2.0 average success and a lower future-video LPIPS than the Fast-WAM baseline; these remain author-reported benchmark results.

The repository contains training, evaluation, reproduction scripts, configs and tests. Its paper-scale setup is eight nodes × eight GPUs per node, global batch 1024, five epochs. A one-node reduced run is documented only as a workflow check and is not numerically comparable to the paper.

**Factory use:** the most transferable idea is to require every predicted future to be explicitly conditioned on the candidate action and to score it against the observed result. This complements D-JEPA decision alignment and the Factory's existing Event Intelligence/negative-control work. It is not a mobile-ready model.

### 8.3 DynamicWAM — explicit motion history for dynamic scenes

- Official implementation: https://github.com/Autumn1337/DynamicWAM
- Paper: https://arxiv.org/abs/2608.00793
- Checkpoint: https://huggingface.co/KhalilGao/DynamicWAM
- Project-owned code license: Apache-2.0.

DynamicWAM uses two motion paths: rendered history-flow frames through a frozen video VAE, and kinematic tokens for displacement, duration, velocity and acceleration. A joint world-action attention stack couples video prediction and action generation; Real-Time Chunking overlaps inference with execution. The inspected repository pins checkpoint revisions and SHA-256 manifests and provides scripts to verify model assets.

The authors report 38.2% success on 35 DOMINO Level-1 tasks and 46.7% average across 12 real-world dynamic-target tasks. The repository's supported path requires Linux x86_64, CUDA/NVIDIA GPU, Python 3.10–3.12 and Wan 5B assets. It also documents an external CuRobo dependency under NVIDIA non-commercial research/evaluation terms; Apache-2.0 for project-owned code does not remove that restriction.

**Factory use:** borrow the data contract and temporal features (history, velocity, acceleration, timing) for a future Android observation stream only if the task genuinely requires motion estimation. For ordinary UI navigation, this is likely unnecessary overhead. For camera-based physical-world Jarvis features, it is a useful candidate.

### 8.4 MobileWAM — paper-only at this audit checkpoint

- Paper: https://arxiv.org/abs/2608.04657

MobileWAM's Chain-of-Foresight predicts intermediate future latent chunks during training, while deployment discards the foresight chain and video generation and retains the policy encoder/action path. The abstract explicitly says code will be released soon. No official runnable source/checkpoint was verified in this scan. Despite the word Mobile in the name, the paper concerns mobile manipulation robotics, not Android phone deployment.

Disposition: discovery-only; recheck for an official code release before adoption.

### 8.5 Research comparison: what is retained at inference?

A key architectural pattern across JEPA-WAM, DreamWAM, SelfWAM and MobileWAM is that expensive future-prediction supervision can be used during training and then removed from the deployed policy. This is materially different from a runtime world simulator that predicts every candidate future on every action.

For Jarvis, test two separate paths rather than assuming one is superior:
- **Runtime predictive path:** GUI-JEPA-style candidate-conditioned next-screen latent scoring. Potentially better when the assistant must compare several UI actions before acting.
- **Training-only foresight path:** JEPA-WAM/SelfWAM/MobileWAM-style future-state supervision that improves a compact policy encoder, then removes the teacher/predictor at inference. Potentially better for a constrained always-on device.

The choice must be made from latency, memory, accuracy and calibration measurements on the target device, not from paper benchmark success alone.

### 8.6 Updated candidate status

| Project | Source status | Compute/runtime implication | Factory disposition |
|---|---|---|---|
| OpenWAM | Official modular code, pretrained models and datasets | 8×80GB GPU training recommendation; CUDA server stack | Study architecture/config/evaluation patterns; optional isolated research host |
| SelfWAM | Official code, scripts, tests and public release branch | Paper-scale 64 GPUs; not phone inference | Study action-conditioned future and self-mask targets |
| DynamicWAM | Official code and pinned checkpoint | Linux x86_64 CUDA + Wan assets; CuRobo restriction | Motion-history research only; not UI baseline |
| MobileWAM | Paper public; code release pending | Robot mobile manipulation, not Android; no verified runtime | Monitor only |
| JEPA-WAM | Official code and weights | 8-GPU training; robot action head | Main training-supervision reference |
| GUI-JEPA | Official code and weights | Large model; Android edge port unverified | First Jarvis GUI reproduction candidate |



## 9. Universal AI Factory integration gap audit (main branch read-only inspection)

Inspected the repository root, Scientific Center package and current main-branch source files. The reviewed main base remains the PR #44 base commit recorded by GitHub; the JEPA research branch is separate.

### Existing capability that should be reused

- The main branch already has a consolidated eight-stage Scientific Center pipeline.
- Stage 2 is a read-only federated search over UPKB indexes with project scoping, SQL FTS, TF-IDF, graph links, RRF ranking and SHA-256 provenance.
- Stages 4–6 bind experiment planning to Event Intelligence E0, isolate synthetic scenarios and run Critic Gate, schema validation and fail-closed Task Evidence v1 checks.
- Stage 8 writes an append-only hash-chained task ledger and re-verifies it.
- This is a strong research governance and evidence path. It should remain the authority for research records and experiment promotion.

### Confirmed missing capability

The inspected Scientific Center pipeline is currently an E0 synthetic-event research workflow. Its input is a text query and local UPKB indexes; it does not yet expose:
- image/video frame ingestion or temporal observation windows;
- a versioned visual encoder interface;
- action-conditioned latent prediction;
- candidate-action ranking or a latent reasoning model;
- real observation/action replay records;
- a prediction-versus-observation calibration loop;
- model artifact/checkpoint registry fields for JEPA weights, processor versions, quantization and runtime compatibility.

Therefore no JEPA inference path was found in the inspected main-branch Scientific Center files. The audit is a research branch document; it does not mean a model is already integrated.

### Recommended module boundary

Do not turn the existing eight-stage E0 pipeline into a multimodal inference loop. Add a separate, optional research package only after the interface and test fixtures are agreed:

- world_intelligence/contracts.py — versioned observation, action candidate, prediction, outcome and model-manifest contracts;
- world_intelligence/adapters/base.py — common typed protocol only; no mandatory heavyweight dependency;
- world_intelligence/adapters/gui_jepa.py — isolated wrapper for desktop reproduction and later Android trace experiments;
- world_intelligence/adapters/latent_world_model.py — task-specific world-model wrapper for LeWM/H-JEPA/FlexiWorld/JEPA-WAM experiments;
- world_intelligence/replay.py — deterministic, privacy-redacted observation/action replay;
- world_intelligence/calibration.py — prediction error, candidate ranking quality, uncertainty and outcome calibration;
- world_intelligence/evaluation.py — frozen train/validation/test splits, negative controls and held-out task metrics;
- tests/ — schema, determinism, leakage, no-action-without-approval, model-manifest and failure-closed adapter tests.

This is a proposed boundary, not a claim that those files already exist. Keep model-specific dependencies optional and lazy-loaded. The base Factory must remain usable without PyTorch, CUDA, video libraries or downloaded weights.

### Minimum contract to freeze before coding

1. Observation: timestamp, frame reference/hash, dimensions, optional accessibility-tree snapshot, locale, app/package version, source permissions and privacy-redaction status.
2. Candidate action: action ID, typed action (tap/swipe/type/back/home/wait/open-app), target node/bounds if applicable, normalized parameters and explicit approval requirement.
3. Prediction: model ID/revision, checkpoint SHA-256, processor version, predicted latent/state reference, uncertainty/calibration, candidate ID and inference timing.
4. Outcome: observed next-frame hash, actual action execution status, task predicate, success/failure/unknown, prediction error and timestamp.
5. Provenance: dataset split, episode ID, source license, data retention rule, hardware/runtime, precision/quantization and exact test manifest.

Raw screenshots and accessibility data must not be sent to external services by default. Begin with local, redacted, offline replay. The model may rank or recommend actions, but the existing Jarvis permission/confirmation boundary remains authoritative and cannot be bypassed by a JEPA output.

### First implementation gate

Before downloading multi-gigabyte weights or changing Jarvis:
- freeze JSON Schemas and a tiny synthetic fixture set;
- write a deterministic fake adapter and tests proving the contract and failure behavior;
- verify the fixture can be replayed and independently scored through the existing evidence workflow;
- only then add one optional GUI-JEPA desktop adapter;
- compare it with a non-JEPA visual/action-ranking baseline on the same held-out episodes.

This creates a measurable seam between the research prototypes and the existing Factory without adding a second database, second orchestrator or parallel security system.


## 10. Recursive self-improvement and autonomous research systems

JEPA solves only part of the world-learning problem. A self-improving intelligence also needs a controlled mechanism to propose changes, run experiments, distinguish real gains from noise, preserve failed attempts and evolve its own workflow without rewriting its evaluator. This is a separate research axis from visual world modeling.

### 10.1 Outerloop — strongest fit for evidence-backed code/model improvement

- Official repository: https://github.com/outerloop-science/outerloop
- Paper/project report: https://outerloop.science/
- Code license: Apache-2.0.

Outerloop runs an agent against a user's repository and benchmark. Its kernel independently re-measures candidate changes against the base tree at the same seed, rejects changes outside an explicit allowed-path scope, enforces run/GPU-hour budgets in code, records failed attempts, and opens a PR only when a measured improvement survives review. The README explicitly warns that the agent workspace is writable and therefore protects the benchmark, contract, roadmap and workflow files outside the allowed edit scope. Default PR integration remains human-reviewed.

**Why it matters to this Factory:** this is directly aligned with our existing Critic Gate, Evidence Gate, task ledger and reviewed-PR promotion. The reusable idea is the outer measurement kernel, not replacing our current governance with another orchestrator. Before any adoption, compare its same-seed remeasurement, immutable benchmark boundary, run budget and report format with the current Event Intelligence E0 and task_ledger.

### 10.2 ScienceEvolve — dual-loop research and workflow evolution

- Official repository: https://github.com/OpenMOSS/ScienceEvolve
- Paper: https://arxiv.org/abs/2607.03863
- Code license: MIT; inspect server, model and skill dependencies separately.

ScienceEvolve separates a **task loop** (execute, receive feedback, improve the method, repeat) from a **process loop** (review results and change agent roles, tools, routing or workflow). It has a TypeScript SDK/CLI and optional web/server entry, workflow search trees, gates, handoffs, tool permissions and interruption recovery. The README describes 875 research methods across 12 areas and a library of example workflows; these are project-maintainer claims, not independently audited scientific coverage.

**Factory use:** useful reference for evolving research workflows and skills without changing the research evidence authority. A workflow proposal should be treated as an untrusted candidate, validated against schema, permission and frozen task-evaluation contracts before application.

### 10.3 CLADE — evolutionary ML research over a lineage graph

- Official repository: https://github.com/Erutaner/CLADE
- Code license: MIT.

CLADE represents candidate model/experiment lineages as a directed acyclic graph, supports branching and recombination, propagates evidence from successes and failures, and explores both incremental changes and different paradigms. Its README reports real long-horizon runs but also explicitly warns about high token consumption, limited scale validation (below 7B models and fewer than 16 GPUs in the described tests) and work-in-progress reliability.

**Factory use:** the lineage graph and preservation of non-winning candidates are useful concepts for Evolution Lab. Do not copy its autonomous engine or assume its reported industrial gains are independently verified. Resource use and deadlock risk make it unsuitable as an always-on, unbounded loop.

### 10.4 Agent0 / Agent0-VL — self-generated curricula and verifier feedback

- Official repository: https://github.com/aiming-lab/Agent0
- Papers: https://arxiv.org/abs/2511.16043 and https://arxiv.org/abs/2511.19900
- Code license: Apache-2.0.

Agent0 pairs a curriculum generator with an executor that solves increasingly difficult self-generated tasks using tools. Agent0-VL extends this with visual reasoning and a solver/verifier loop. The project reports reasoning and visual benchmark gains, but the inspected system is a research training framework around Qwen3 8B-class models, not a lightweight runtime component for OPPO.

**Factory use:** a task generator can produce adversarial/fresh evaluation tasks, but it must not grade its own work alone. Use the independent verifier, held-out tests and negative controls as the authoritative score.

### 10.5 Darwin Gödel Machine and CodeEvolve — open-ended candidate generation

- Darwin Gödel Machine paper: https://arxiv.org/abs/2505.22954
- CodeEvolve paper: https://arxiv.org/abs/2510.14150

DGM evolves an archive of agents by sampling a prior agent, proposing a code modification and empirically evaluating the offspring. CodeEvolve applies population-based evolutionary search and crossover to algorithm implementations. These approaches are useful for broad exploration but amplify selection bias and benchmark gaming unless an outer evaluation kernel is independent and protected.

**Factory use:** borrow candidate diversity, branching and preservation of failed lineages. Keep the evaluator, evidence schemas, security policy and merge gates outside the writable search space.

### 10.6 Combined architecture: three learning loops plus one immutable outer gate

1. **World loop:** JEPA/WAM predicts state transitions and compares them with observations.
2. **Decision loop:** D-JEPA/SelfWAM-style feedback learns which predicted outcomes lead to successful actions.
3. **Reasoning/process loop:** StepJEPA-style latent reasoning and ScienceEvolve-style workflow evolution improve how tasks are decomposed and solved.
4. **Outer verification kernel:** Outerloop-style independent measurement, immutable evaluator, budgets, provenance, Critic/Evidence/Verifier and reviewed PR promotion.

No inner loop can rewrite or weaken the outer gate. The candidate agent may propose changes to its own model, skills, prompts, adapters or workflow, but only in a scoped branch. The benchmark definition, scoring code, data split, permission policy and provenance recorder are protected inputs. Failed attempts remain in the archive and do not disappear when a better candidate is found.

### 10.7 Priority for the existing Factory

| System | Reusable idea | Adoption decision |
|---|---|---|
| Outerloop | Same-seed independent measurement, scope contract, hard budgets, failed-attempt reports | Highest-priority design comparison with existing Critic/Evidence Gate |
| ScienceEvolve | Task loop + process loop, workflow gates and durable recovery | Study for research-workflow evolution; avoid second orchestrator |
| CLADE | DAG lineage, branch/recombine, explore alternative paradigms | Borrow data model concepts; do not adopt unbounded runtime |
| Agent0 / Agent0-VL | Self-generated curriculum and solver/verifier interaction | Offline benchmark/task-generation research only |
| Darwin Gödel Machine / CodeEvolve | Diverse offspring and open-ended search | Candidate generation only; require protected external scoring |

The intended result is not unrestricted recursive self-modification. It is **bounded empirical self-improvement**: propose → isolate → execute → independently measure → verify → record → review → promote. This fits the existing Factory architecture better than a second self-improving agent framework.


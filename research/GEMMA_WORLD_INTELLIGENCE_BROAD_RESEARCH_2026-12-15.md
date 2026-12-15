# Gemma World Intelligence — broad research dossier

**Research date:** 2026-12-15  
**Target:** Universal AI Factory / Jarvis / local-first assistant architecture  
**Related audit:** [JEPA ecosystem audit](JEPA_WORLD_INTELLIGENCE_AUDIT_2026-12-15.md)  
**Status:** RESEARCH / ARCHITECTURE — no model integrated, no runtime changes

## Executive position

The target should not be described as “one JEPA model that thinks like a human.” The evidence points to a modular intelligence stack with multiple distinct competencies:

1. Perception: turn images, audio, video, UI structure and sensors into grounded observations.
2. World learning: maintain a latent or structured estimate of what exists and how it changes.
3. Action-conditioned prediction: estimate what would happen under a candidate action.
4. Decision: compare candidate outcomes, task value, risk and uncertainty.
5. Memory: preserve episodes, semantic facts, procedures and their provenance across time.
6. Reasoning: coordinate goals, rules, constraints, tools and explanations.
7. Improvement: learn from prediction errors and task outcomes under independent evaluation.

JEPA is one important family within world learning; it is not the whole architecture. The central adoption criterion is not whether a model makes a plausible-looking future. It is whether its predictions improve a measurable closed-loop task without breaking safety, privacy, reproducibility or resource limits.

## 1. A better taxonomy for world intelligence

The 2026 world-model literature suggests two useful ways to classify systems.

### 1.1 Capability ladder: plausible → controllable → actionable

The survey “World Models for Embodied Intelligence: From Plausible to Controllable to Actionable” proposes three capability levels:

- **Plausible:** predictions preserve task-relevant temporal, geometric or physical structure.
- **Controllable:** predictions respond correctly to interventions and candidate actions.
- **Actionable:** predictions improve measurable planning, execution, learning, evaluation, verification, recovery or data selection.

This is a critical distinction for the Factory. A video model can predict a convincing next frame and still be useless for deciding which action to take. A world model should not pass adoption merely because generated images look realistic.

Source: https://arxiv.org/abs/2609.16697

### 1.2 Six design dimensions

The open-access 2026 survey of world models for Physical AI organizes systems along six dimensions:

1. **State abstraction:** pixels, latent embeddings, object-centric state, explicit physical variables or belief states.
2. **Temporal dynamics:** deterministic/stochastic, recurrent/transformer, discrete/continuous time, short/long horizon.
3. **Uncertainty:** aleatoric uncertainty, epistemic uncertainty, ensembles, probabilistic outputs or implicit uncertainty.
4. **Structural priors:** unconstrained neural dynamics, object relations, physical constraints, local linearity or compositional structure.
5. **Observation modality:** image, video, audio, proprioception, text, sensors and structured UI state.
6. **Decision coupling:** representation-only, action-conditioned prediction, planner integration or direct policy learning.

It also identifies compounding rollout error, planner exploitation, horizon management, calibration and sim-to-real transfer as central risks.

Source: https://link.springer.com/article/10.1007/s44163-026-02122-1

### 1.3 Separate three different latent spaces

Do not treat every latent vector as the same thing.

- A **perceptual latent** describes what an encoder sees.
- A **predictive latent** is trained to represent how the state changes under time or action.
- A **decision latent** captures which differences between predicted futures matter for successful choices.

They may have different dimensions, invariances, normalization and semantics. Passing arbitrary JEPA embeddings directly into Gemma is not an integration strategy. A trained adapter, decoder, probe or versioned structured representation is required.

## 2. The world-model families that should be understood together

### 2.1 JEPA family

Representative open projects already recorded in the companion audit:

- Meta V-JEPA 2 / 2.1 and V-JEPA 2-AC — video representations and action-conditioned robotics variants.
- LeVJEPA — causal/block-causal video representation learning.
- LeWorldModel — small end-to-end predictive latent baseline.
- H-JEPA — hierarchical action-conditioned future-state prediction.
- FlexiWorld — mixed temporal spans, variable action chunks and feedback.
- SADL / SIGReg — representation-collapse prevention during training.
- INTACT — intent-to-action mapping in trained control domains.
- D-JEPA — decision-aligned ranking of candidate futures.
- LeHami — structured Hamiltonian latent dynamics.
- GUI-JEPA — candidate-conditioned mobile UI action ranking.

JEPA-specific methods should be compared by task and training objective, not pooled into one “JEPA score”.

### 2.2 JEPA-WAM and policy training with future-state supervision

Official source: https://github.com/SpriteWithoutIce/JEPA_WAM  
Paper: https://arxiv.org/abs/2608.09381  
Weights: https://huggingface.co/CokeAnd1ce/JEPA_WAM

JEPA-WAM is an important bridge between world prediction and action policy learning. It uses a frozen V-JEPA 2.1 visual encoder and trains policy visual tokens to align with future visual targets. A shared predictor lets transition supervision shape the backbone used for action generation. The auxiliary predictor is training-time supervision, not a required extra future-image decoder at ordinary inference.

The paper reports 79.2% on LIBERO-Plus for the base approach and 86.3% for its pretrained pi0.5 instantiation. These are author-reported robotics benchmarks, not expected Android outcomes.

**Transferable lesson:** teach a compact action policy using future-state supervision, then consider removing expensive teacher/predictor components at inference. This may be more realistic for an always-on handset than running a large world model for every action.

**Non-transferable part:** robot manipulation action spaces, primary/wrist camera views, robot proprioception, large-scale CUDA training and LIBERO data do not map directly to Android taps or ColorOS UI state.

### 2.3 World-action models beyond JEPA

- **OpenWAM:** modular infrastructure for video/action architectures, datasets, training, deployment and multiple robotics benchmarks. It is useful as a reference for architecture registries and deployment boundaries, but its normal training recommendation is eight 80-GB GPUs. https://github.com/OpenWAM-Official/OpenWAM
- **SelfWAM:** action-conditioned future video and robot self-mask prediction; the important concept is that every predicted future must be conditioned on the action that supposedly causes it. https://github.com/SelfWAM/SelfWAM
- **DynamicWAM:** history optical flow plus kinematic timing/velocity/acceleration tokens for moving-object manipulation. Useful for physical scenes, probably unnecessary overhead for ordinary UI navigation. https://github.com/Autumn1337/DynamicWAM
- **DreamWAM:** adds optical flow, depth and DINO future targets to action-policy training; expensive auxiliary targets are used during training, with RGB-only inference. https://github.com/hustvl/DreamWAM
- **Dreamer4 / model-based RL:** action-conditioned latent rollouts, planning and policy learning. Useful as a competing world-model family, not a replacement for JEPA. https://github.com/nicklashansen/dreamer4
- **Meta JEPA-WMs:** public physical-planning models and benchmark infrastructure, but main project code/data/model license is CC-BY-NC-4.0. Research/evaluation only unless separate rights are obtained. https://github.com/facebookresearch/jepa-wms

The broad lesson: predictive state learning, action conditioning, action generation and evaluation are separate subsystems. A system that predicts future state is not automatically a controller; a controller is not automatically a safe autonomous agent.

## 3. Mobile GUI world models: two different approaches

This area is particularly important for Jarvis because it is close to the OPPO AccessibilityService boundary.

### 3.1 GUI-JEPA — rank candidate actions in latent space

Source: https://github.com/bcwang-sjtu/GUI-JEPA  
Weights: https://huggingface.co/LilCC/GUI-JEPA  
Paper: https://arxiv.org/abs/2610.36877

GUI-JEPA takes a screenshot and structured accessibility candidates, predicts a candidate-conditioned latent for each possible UI action, and ranks those actions. It is the closer published architecture to a phone agent that must choose among taps, text entry, scroll, Back, Home, wait and app launch.

The released model bundle is about 1.74 GB and the reported latency numbers use an NVIDIA H20. No verified Snapdragon/Android execution path was found in the repository audit. It is a desktop reproduction candidate, not an APK component.

### 3.2 gWorld — generate the next screen as renderable code

Source: https://github.com/trillion-labs/gWorld  
Paper: https://arxiv.org/abs/2602.01576  
Models: https://huggingface.co/trillionlabs/gWorld-8B and https://huggingface.co/trillionlabs/gWorld-32B  
Benchmark: https://huggingface.co/datasets/trillionlabs/MWMBench

gWorld receives a mobile screenshot plus a proposed action and predicts the next UI state as HTML/CSS rather than generating pixels. It therefore preserves text and layout structure through code rendering. The README lists 8B/32B variants, recommends an eight-GPU inference configuration, and reports approximately 0.3-second browser rendering after generation. The repository README claims Apache 2.0, but a root LICENSE file was not present in the inspected repository listing; model, base-model and dataset licenses still require exact verification.

**Critical distinction:**
- GUI-JEPA selects/ranks candidate actions using predicted latent outcomes.
- gWorld simulates the probable screen resulting from an action by generating renderable UI code.

These are complementary research paradigms, not equivalent models. gWorld is too large for direct OPPO inference; its main value here is a high-fidelity next-screen simulator and a training/data-generation idea.

### 3.3 Mobile GUI evaluation

MWMBench evaluates next-screen prediction on mobile apps. It includes in-distribution AitW, GUIOdyssey, AndroidControl and AMEX, plus out-of-distribution AndroidWorld and KApps. The benchmark is paired with gWorld and is directly useful for evaluating the “current screen + action → next screen” contract.

Source: https://huggingface.co/datasets/trillionlabs/MWMBench

For Jarvis, the benchmark must be supplemented with ColorOS-specific traces, Russian localization, system overlays, WebView/custom canvas screens, permission dialogs, notifications and app-version changes. Passing AndroidControl does not prove that a model understands OPPO/ColorOS.

## 4. Memory is its own research discipline

A useful assistant needs more than a vector database and more than a long context window. The 2026 memory survey separates non-parametric memory (external text, graphs, multimodal stores and databases), parametric memory (activations, KV/cache, learned adapters or weights) and memory that supports agent evolution. It emphasizes the full lifecycle: construction, maintenance, retrieval, consolidation, forgetting, governance and evaluation.

Source: https://link.springer.com/article/10.1007/s44336-026-00044-1

### 4.1 Distinct memory roles

A practical system should explicitly separate:

- **Working state:** what is needed for the current task; short-lived and disposable.
- **Episodic memory:** what happened, when, under which task, and with what outcome.
- **Semantic memory:** stable facts and relationships distilled from many episodes.
- **Procedural memory:** reusable skills, tool sequences, tested procedures and failure recovery.
- **World-state memory:** time-indexed estimates of entities, objects, screens, environment and current conditions.
- **Provenance memory:** source artifact, observation, model/checkpoint, confidence, timestamp, validity and verification status.

A stable fact must not erase the episode from which it was inferred. New contradictory information should supersede an earlier derived fact while retaining the historical record and source lineage.

### 4.2 M3-Agent — real-time multimodal episodic and semantic memory

Source: https://github.com/ByteDance-Seed/m3-agent  
Paper: https://arxiv.org/abs/2508.09736  
Benchmark: https://huggingface.co/datasets/ByteDance-Seed/M3-Bench

M3-Agent processes visual and audio streams to construct episodic and semantic memory. It represents memory as an entity-centric multimodal graph and runs separate memorization and control paths. The project includes code, model links and M3-Bench (robot-view and web videos).

The README's local pipeline uses speech/face preprocessing, memory-graph construction and an iterative QA/control path; the published system also relies on separately supplied model checkpoints and evaluated answer backends. Therefore the architecture is a useful reference, but not a turnkey offline Jarvis implementation.

### 4.3 WorldMM — adaptive multi-scale visual and textual memory

Source: https://github.com/wgcyeo/WorldMM  
Paper: https://arxiv.org/abs/2512.02425  
Project: https://worldmm.github.io/

WorldMM separates:
- episodic memory across multiple temporal scales,
- semantic memory for evolving concepts,
- visual memory for detailed scene evidence.

At query time an adaptive retrieval agent selects which memory source and temporal scale to consult, iterating until enough evidence has been gathered. The repository supports Qwen3-VL-8B among its backbones, but its default memory-building/evaluation scripts list GPT-5-mini and GPT-5 and use multiple GPUs. Thus its architecture is highly relevant; its default execution path is not a free, local-first phone stack.

### 4.4 Beyond Recall — retrieval is not the same as remembering correctly

Paper: https://arxiv.org/abs/2612.18117  
Code repository: https://github.com/Moritze-Chenyu/BeyondRecall  
Project site: https://beyond-recall.github.io/

The benchmark contains 1,163 trajectories, 1,269 questions and 23,775 timestamped sessions across images, videos and documents. It divides memory capabilities into retrieval, reasoning and management, including temporal anchoring, temporal state evolution, causal/intent inference, conflict detection, refusal when unsupported and memory update.

A notable reported gap: systems may retrieve complete evidence but still answer incorrectly. The paper reports average evidence access of 70.0% and average answer accuracy of 40.7% on those cases. This shows why retrieval recall alone is an inadequate memory metric.

**Licensing warning:** the inspected repository's LICENSE explicitly says the license decision for original code and benchmark text/annotations is pending and that this notice is not an open-source license. Do not copy or redistribute its code/data on the assumption that it is open source. The paper can inform our test design; any use of its dataset must follow the actual dataset/media terms.

### 4.5 OmniMemBench — multimodal memory under long context and distractors

Paper: https://arxiv.org/abs/2611.41580  
Code: https://github.com/jshmshijh/OmniMemBench  
Dataset: https://huggingface.co/datasets/jshmsjh/OmniMemBench

OmniMemBench evaluates multi-session conversations containing text, images, audio and video. Its public release describes 6,655 QA instances, eight task types and four context tiers from 128K to 1M tokens. It separates answer quality from retrieval diagnostics through Clue Coverage and Entry Relevance. It adds unrelated distractor sessions while holding target evidence and answers fixed.

The paper reports that caption representations outperform raw-media indexing in the tested methods overall, while captions can lose perceptual detail, raw-media retrieval can miss the relevant entry, and the answer model can misread correctly retrieved media. More retrieved entries improve QA in its experiments, while a larger memory-construction model gives no consistent improvement.

**Licensing and model warning:** the inspected benchmark code is Apache-2.0, but media has separate upstream terms and the documented nvidia/omni-embed-nemotron-3b embedding model has its own non-commercial license. Do not assume one repository license covers every dataset/model dependency.

### 4.6 Memory frameworks worth comparing, not blindly transplanting

| System | Strong idea | Important limitation for this Factory |
|---|---|---|
| Graphiti | Temporal fact graph, validity windows, source episodes and hybrid retrieval | Requires a graph database, LLM/embedder and surrounding service; not a complete agent-memory product |
| Mem0 | User/session/agent memory levels, entity linking, temporal retrieval and consolidation | OSS benchmark numbers differ from managed-platform numbers; default examples rely on hosted LLM/embeddings unless configured otherwise |
| Letta / Letta Code | Stateful agents, explicit memory blocks and experience-driven agent improvement | A full agent runtime would duplicate the Factory's existing orchestration if imported wholesale |
| MemOS | Unified memory API, multimodal/tool memory, memory correction and local/cloud plugin paths | Full self-hosted stack adds Neo4j/Qdrant and another service boundary; study its memory lifecycle, avoid a second memory authority |
| HippoRAG | Knowledge graph + personalized PageRank for associative retrieval | Primarily a retrieval method; not a full multimodal world-state or action-prediction system |
| WorldMM / M3-Agent | Visual, episodic and semantic memory in a single system | Their model/runtime requirements need separation from their memory architecture |

Sources:
- https://github.com/getzep/graphiti
- https://github.com/mem0ai/mem0
- https://github.com/letta-ai/letta-code
- https://github.com/MemTensor/MemOS
- https://github.com/OSU-NLP-Group/HippoRAG

## 5. Active perception and information-seeking behaviour

Active inference offers a useful idea that is often missing from conventional tool-using agents: sometimes the best next action is not the action that immediately advances the task, but the observation that resolves uncertainty about the world model.

The September 2026 Nature Communications paper formalizes selection of actions using expected information gain about hidden states, parameters or model structure, combined with expected value. It discusses Bayesian Model Reduction as an efficient comparison mechanism for model hypotheses.

Source: https://www.nature.com/articles/s41467-026-77209-5

For Jarvis, this suggests a bounded **epistemic action** layer:
- request or capture another screenshot when a transition is ambiguous;
- wait briefly and observe again when UI animation/loading is incomplete;
- inspect the accessibility tree before tapping;
- compare the current state against an expected state;
- ask the user only when safe local observations cannot resolve ambiguity.

This is not a reason to grant autonomous control over settings, payments, messages or destructive actions. The system can seek information, but all action permissions stay with the existing Android/Jarvis policy.

A small active-inference experiment can be run on synthetic POMDPs using the MIT-licensed pymdp library:
https://github.com/infer-actively/pymdp

This is a formal research testbed, not a drop-in neural world model.

## 6. Continual learning and self-improvement — separate the learning targets

“Self-improvement” contains at least four different mechanisms:

1. **Non-parametric improvement:** update memory, facts, retrieval indexes and tested procedures without changing model weights.
2. **Policy improvement:** improve action ranking or tool selection from labelled outcomes.
3. **Parametric improvement:** fine-tune or distill encoders, predictors or adapters under frozen tests.
4. **Process improvement:** improve research workflows, task curricula, tool routing and agent roles.

The first two are the safest low-cost starting points. Updating model weights should be a later, separate operation. Process evolution must not alter the evaluator or its own safety gates.

A useful active-research reference is the Outerloop same-seed measurement kernel, together with the Factory's existing Critic/Evidence/Verifier and append-only task ledger. The Factory should compare the mechanics, not add a competing orchestrator.

## 7. Benchmarks: every capability needs its own test

| Capability | Candidate benchmark/test | What it actually measures |
|---|---|---|
| Mobile next-screen prediction | MWMBench | Current screenshot + action → predicted next screen |
| Mobile UI action policy | AndroidControl, AndroidWorld, KApps; GUI-JEPA | Whether the selected UI action succeeds and generalizes |
| Long-video multimodal memory | M3-Bench, EgoLifeQA, WorldMM benchmarks | Retrieval and reasoning across long temporal video |
| Long-term multimodal assistant memory | Beyond Recall, OmniMemBench | Retrieval, temporal reasoning, contradiction/update and answer grounding |
| Physical action-conditioned planning | LIBERO-Plus, RoboTwin, DOMINO, MetaWorld, Push-T | Whether predicted futures improve actual control |
| Autonomous scientific research | ResearchClawBench | Whether an agent reproduces or rediscovers scientific results with protocol/evidence fidelity |
| Active inference | POMDP synthetic tests / pymdp | Whether information-seeking actions reduce uncertainty efficiently |

ResearchClawBench reports that current autonomous research systems remain far from reliable rediscovery: the strongest evaluated agent averaged 21.5 on its 40-task benchmark. This is a useful warning against declaring an autonomous research system “scientific” based on polished reports or plausible code.

Source: https://arxiv.org/abs/2606.07591

Never compare raw headline percentages across different benchmarks. Record test split, data availability, judge, hardware, number of trials, model/checkpoint revision and scoring definition.

## 8. Proposed Universal AI Factory architecture

Reuse the existing Scientific Center, UPKB, Event Intelligence, Critic Gate, Evidence Gate, Verification Engine and append-only ledger. Do not create a second database authority or another top-level orchestrator.

### 8.1 Data and memory authority

- **Observation Ledger:** append-only observation/action/outcome events with source hashes and timestamps. The ledger remains the evidence authority.
- **Artifact Store:** raw or redacted image/video/audio files and derived features, content-addressed by hash.
- **Derived Memory Indexes:** search indexes, embeddings, temporal graph and summaries. They are rebuildable projections, not the source of truth.
- **World-State Projection:** current best-known entities and state estimates with valid-time intervals, confidence and source lineage.
- **Procedure Registry:** skills and action sequences linked to test results and supported app/device versions.

A changed fact should generate a new version/supersession event; do not silently overwrite the previous evidence. Each derived fact needs its source episodes, observation time, model/checkpoint and verification status.

### 8.2 Optional research modules

Proposed, not yet implemented:

- world_intelligence/contracts — typed observation/action/prediction/outcome schemas;
- visual_encoder — optional adapters for V-JEPA, LeVJEPA or a lighter visual model;
- action_conditioned_predictor — task-specific next-state prediction;
- candidate_action_ranker — GUI-JEPA-style candidate scoring;
- semantic_bridge — structured scene/state summaries for Gemma;
- temporal_memory — episodic/semantic/visual memory projections with provenance;
- active_observation — information-gain suggestions for safe read-only observations;
- replay_and_calibration — deterministic replay, prediction-error and confidence calibration;
- evaluation — frozen suites, negative controls and held-out tasks.

Model dependencies must be optional and lazy-loaded. The base Factory must remain useful without PyTorch, CUDA, video libraries, graph databases or downloaded weights.

### 8.3 Gemma's role

Gemma should coordinate high-level goals, constraints, natural-language interaction, task decomposition, memory queries and tool selection. It should not be assumed to share the latent spaces of JEPA, GUI-JEPA, V-JEPA or a world-action model.

The bridge should expose an auditable structured state, for example:
- screen/application identity and version;
- visible entities and relevant accessibility nodes;
- current task state and outstanding subgoal;
- candidate actions and their predicted outcomes;
- confidence/uncertainty and source evidence;
- observed result after execution.

This preserves a readable explanation path even when a specialist model operates in latent space.

## 9. Priority experiments

### P0 — contracts and synthetic tests

Freeze schemas for observations, candidate actions, predicted states, outcomes and model manifests. Create tiny deterministic fixtures and a fake adapter. Test timestamp order, idempotency, privacy redaction, provenance, split leakage, adapter failure and permission boundaries. No weights required.

### P1 — memory quality before large models

Use the Factory's existing UPKB and Scientific Center to build a small evaluation set that tests:
- exact fact retrieval and source attribution;
- facts whose value changes over time;
- contradictions from two sources;
- cross-session multimodal evidence pointers;
- refusal when evidence is absent;
- memory update with prior history retained.

Where benchmark terms permit, compare an implementation inspired by Graphiti/WorldMM/M3-Agent with current federated indexes. Benchmark OmniMemBench only after checking media and embedding-model license restrictions. Do not reuse Beyond Recall code/data until its original license decision is resolved.

### P2 — offline GUI replay

Capture privacy-redacted OPPO/ColorOS screenshots, accessibility nodes and known action/result pairs. First run a read-only replay. Establish a non-JEPA baseline before comparing GUI-JEPA. Evaluate success, false taps, uncertainty, missing accessibility nodes, OOD screens, Russian labels and p50/p95 latency.

### P3 — next-screen/world prediction

On desktop GPU, compare GUI-JEPA candidate-latent ranking with gWorld next-screen code generation on common frozen episodes where possible. Measure whether model-predicted state helps choose the successful action. Image similarity alone is not the acceptance metric.

### P4 — world learning and action-conditioned prediction

Reproduce one small permissively licensed LeWM/H-JEPA/FlexiWorld task and JEPA-WAM training supervision if compute is available. Compare:
- no predictive supervision;
- action-agnostic future prediction;
- action-conditioned prediction;
- decision-aligned ranking;
- uncertainty-aware candidate rejection.

Do not move robotics checkpoints into the product or claim transfer to Android without target-domain tests.

### P5 — active observation

Use synthetic POMDP and UI replay experiments to choose between acting, waiting, re-observing, inspecting the tree or asking the user. Score information gain, extra latency and task success. Begin with read-only observation actions.

### P6 — controlled self-improvement

Store prediction errors, successful/failed actions and hypotheses as episodes. Let the research agent propose memory, skill, adapter or model changes in an isolated branch. Run paired-seed benchmarks on the same frozen evaluation. Critic, verifier and evidence gates must be independent from the candidate agent. Failed attempts remain in the ledger.

### P7 — device qualification

Only after desktop parity and a reduced model exists, measure on the actual OPPO Snapdragon 8 Gen 2:
- model and runtime memory;
- p50/p95 latency;
- CPU/GPU/NPU utilization;
- sustained thermal behavior and battery cost;
- visual/action accuracy on real ColorOS traces;
- background operation and Android lifecycle behaviour.

A server GPU result is not a phone-performance estimate.

## 10. Acceptance criteria

A module is not promoted because it has an interesting paper or strong benchmark headline. It must pass all relevant gates:

- exact source revision and checkpoint hash;
- license and data provenance reviewed separately;
- reproducible evaluation with frozen manifest and deterministic split;
- independent scoring and negative controls;
- calibration and explicit uncertainty/abstention;
- no data leakage between train, validation and test;
- demonstrated improvement over a non-specialist baseline;
- bounded resource and latency profile;
- privacy and permission boundaries preserved;
- rollback path and retained history for every promoted revision.

For self-improvement, the evaluator, task ledger, permission policy and evidence schemas are outside the candidate's writable scope.

## 11. Research status ledger

| Work | Evidence level | Disposition |
|---|---|---|
| GUI-JEPA | Public paper, source and checkpoint inspected | Highest-priority Jarvis GUI reproduction; no phone deployment verified |
| gWorld | Public paper, source and 8B/32B model links inspected | Useful next-screen simulator; too large for phone; license needs artifact-level check |
| JEPA-WAM | Public paper, code and checkpoint inspected | Strong training-time future-state supervision reference |
| OpenWAM | Public modular source, configs and released checkpoints inspected | Architecture/evaluation reference; high compute |
| M3-Agent | Public ICLR 2026 source, model and M3-Bench links inspected | Strong multimodal memory reference; runtime/model dependencies need isolation |
| WorldMM | Public CVPR 2026 source, memory scripts and benchmarks inspected | Strong multi-scale visual/episodic/semantic memory reference; default path uses remote model APIs and GPUs |
| Beyond Recall | Paper, code tree and license notice inspected | Evaluation design only until a valid license is supplied |
| OmniMemBench | Paper, Apache-2.0 code and dataset links inspected | High-value benchmark; check separate media and embedding model terms |
| Graphiti | Public Apache-2.0 temporal graph framework inspected | Temporal provenance design reference; not a new source-of-truth database |
| Mem0 | Public Apache-2.0 source inspected | Compare memory extraction/retrieval ideas; managed benchmark scores are not OSS SDK guarantees |
| MemOS | Public Apache-2.0 source inspected | Study local-first lifecycle and feedback; avoid adding its whole service stack without need |
| Letta Code | Public Apache-2.0 current repository inspected | Stateful agent/runtime reference; avoid duplicating Factory orchestration |
| pymdp | Public MIT active-inference library inspected | Small research/synthetic POMDP testbed |

## 12. Bottom line

A capable self-improving assistant requires more than a language model plus JEPA. The promising direction is a layered system:

**Gemma coordinator + visual/world-state models + action-conditioned prediction + temporal multimodal memory + uncertainty-aware decision policy + independent self-improvement kernel.**

The new research changes the priorities:
1. Establish memory and observation contracts before adding more model weights.
2. Treat GUI next-screen prediction and action ranking as separate tasks.
3. Keep predictive training supervision separate from runtime world simulation.
4. Score memory retrieval and final reasoning separately.
5. Use active perception to reduce uncertainty safely.
6. Improve through evidence-backed memory/policy/process changes before attempting weight self-modification.

No model has been installed or integrated by this dossier. It is a source-backed architecture and experiment plan for review in the Factory research branch.

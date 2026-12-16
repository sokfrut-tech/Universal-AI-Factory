# World Structure and World Cognition: Gemma + JEPA Research Addendum (2026-12-16)

Status: research design; no model weights downloaded, no runtime integration, no hardware qualification.
Branch: `research/world-ontology-epistemics-gemma-jepa-2026-12-16`, based on the open research PR #44 head.
Purpose: extend the Gemma/JEPA dossier from visual prediction and agent memory into an explicit, testable account of (a) what the world contains and how its layers relate, and (b) how an agent can know, infer, revise and act under uncertainty.

## 1. Executive conclusion

Gemma and JEPA solve complementary, not interchangeable, problems.

- **Gemma** is a multimodal language/reasoning/action-interface model. It can interpret instructions, use concepts, explain hypotheses, call tools and coordinate workflows. It is not by itself a calibrated physical simulator or a guarantee of causal understanding.
- **JEPA-family models** learn predictive representations of observations and, in action-conditioned variants, possible state changes. They can provide perceptual and dynamical structure without reconstructing every pixel. A predictive latent is not automatically a symbolic ontology, a causal theory or a complete world model.
- **A world model for Factory/Jarvis** should therefore be a composite, evidence-linked system: multimodal observations + typed entities/relations + temporal state + action-conditioned predictions + causal hypotheses + uncertainty + provenance + a language/reasoning coordinator + independent verification.

The design target is not to claim that an AI “understands the world” in a human sense. It is to measure increasingly useful, calibrated abilities to perceive, predict, explain, distinguish evidence from inference, revise beliefs and choose low-risk information-gathering actions.

## 2. World structure: a working ontology, not a single flat knowledge graph

A useful system must represent multiple scales and kinds of reality without collapsing them into one undifferentiated graph. The following is a proposed engineering ontology, not a claim that philosophy or science has one settled final taxonomy.

### 2.1 Core layers

1. **Physical / spacetime:** objects, materials, fields, forces, energy, motion, geometry, topology, boundaries, location, scale and time.
2. **Chemical / material:** substances, composition, reactions, phases, thermodynamic conditions, manufacturing processes and material properties.
3. **Biological:** organisms, cells, organs, metabolism, regulation, development, adaptation, ecosystems and evolutionary history.
4. **Cognitive / behavioral:** agents, perception, attention, memory, goals, beliefs, skills, decisions, learning and observable behavior.
5. **Social / institutional:** people and groups, roles, relationships, organizations, laws, norms, incentives, markets, culture and collective action.
6. **Technological / informational:** devices, software, networks, protocols, data, models, algorithms, infrastructure, interfaces and dependencies.
7. **Ecological / planetary:** climate, hydrology, geology, resources, habitats, coupled Earth systems and human-environment feedback.
8. **Abstract / formal:** mathematics, logic, algorithms, models, classifications, proofs, units, measurement systems and scientific theories.

The layers are coupled. A physical object can be a technological artifact; a biological organism can be a social agent; a social institution can regulate technological infrastructure. Cross-layer links must be typed and evidence-backed.

### 2.2 Dimensions that cut across every layer

- **Space:** coordinates, frames of reference, regions, containment, adjacency, distance, paths, scale and uncertainty of localization.
- **Time:** event time, observation time, valid-time intervals, duration, ordering, recurrence, delay, rate and multiple timescales.
- **Causality and dynamics:** state, action, mechanism, preconditions, effects, feedback, constraints, conservation laws, interventions and counterfactuals.
- **Identity and persistence:** object identity, versions, lifecycle, composition, part-whole relations, continuity and change.
- **Agency and control:** actor, capability, intention (when evidenced), action, permissions, affordance, control authority and responsibility.
- **Information and observation:** sensor, measurement, resolution, missingness, noise, bias, sampling process and observer perspective.
- **Normativity:** allowed/forbidden, legal/illegal, safe/unsafe, desired/undesired, obligations and conflicts. Normative facts must not be confused with physical facts.
- **Uncertainty:** aleatoric variability, epistemic uncertainty, ambiguity, incomplete coverage, disagreement and model uncertainty.

### 2.3 Representation contract

Every stored assertion should be a typed record, not an unqualified sentence:

`(subject, predicate, object/value, scope, valid_time, observed_time, source, method, confidence, uncertainty, status)`

Recommended assertion statuses:
- `observed`: directly present in a sensor, source document or reproducible tool result;
- `derived`: deterministically computed from identified observations;
- `inferred`: model-generated hypothesis with explicit inference method;
- `predicted`: future or unobserved state estimate;
- `counterfactual`: result under a stated alternative intervention;
- `normative`: policy, legal or value judgment with its authority/source;
- `disputed`: conflicting evidence or unresolved interpretation;
- `retracted`: invalidated, with a retained correction trail.

Do not overwrite old facts silently. Store revisions and provenance. Confidence is not truth; a model's self-reported confidence must not be treated as calibrated probability without evaluation.

## 3. World cognition: how the system earns and revises knowledge

World cognition is an operational cycle:

1. **Observe:** acquire text, image, audio, video, telemetry, source code, sensor values or human reports.
2. **Ground:** identify entities, events, spatial/temporal references, units and source boundaries.
3. **Represent:** map observations into typed state, relations and latent representations while retaining links to raw evidence.
4. **Predict:** estimate what will be observed next, including uncertainty and alternative outcomes.
5. **Act or inquire:** choose a low-risk experiment, query, measurement or action that can distinguish competing hypotheses.
6. **Compare:** measure prediction error against new observations and record what was not observable.
7. **Explain:** formulate mechanisms and causal hypotheses, separating correlation from intervention-supported causation.
8. **Revise:** update, split, merge or retract beliefs; preserve history and dissenting evidence.
9. **Verify:** use independent evaluators, negative controls and held-out cases.
10. **Communicate:** give a concise answer with evidence, uncertainty, assumptions and unresolved questions.

### 3.1 Critical distinctions

- Observation is not interpretation.
- Prediction accuracy is not causal explanation.
- A correlation graph is not a causal graph.
- A plausible narrative is not evidence.
- A latent embedding is not automatically human-interpretable.
- A successful plan in simulation is not proof of safe real-world transfer.
- Absence of evidence is not evidence of absence unless the observation process had adequate coverage and sensitivity.
- A high benchmark score does not establish broad intelligence or robust generalization.

### 3.2 Causal reasoning and intervention

Represent causal claims as hypotheses with:
- proposed variables and mechanisms;
- temporal ordering and possible confounders;
- observational evidence;
- intervention evidence, if available and safe;
- counterfactual assumptions;
- scope conditions and known failure cases.

Use causal discovery as a hypothesis generator, not an automatic truth engine. For physical domains, incorporate appropriate invariants and domain laws; for social systems, account for reflexivity, strategic behavior, changing institutions and measurement bias.

### 3.3 Active perception and value of information

The agent should sometimes choose to look, measure, ask or run a safe test rather than immediately answer. Score candidate information-gathering actions by expected uncertainty reduction, relevance to the decision, cost, risk, reversibility and privacy impact. Prefer passive observation and simulation before interventions on real systems.

## 4. Gemma: role in a world-cognition stack

Primary sources:
- Gemma 4 model card: https://github.com/google-gemma/docs/blob/main/docs/models/gemma-4/model-card.md
- Gemma implementation: https://github.com/google-deepmind/gemma
- Google AI Edge / LiteRT-LM: https://developers.googleblog.com/en/blazing-fast-on-device-genai-with-litert-lm/
- Gemma 4 edge guide: https://developers.googleblog.com/bring-state-of-the-art-agentic-skills-to-the-edge-with-gemma-4/

The inspected Gemma 4 family includes E2B, E4B, 12B, 26B A4B and 31B variants; the official model card describes Apache-2.0 weights, text/image input, audio on E2B/E4B/12B, and long-context and tool-calling capabilities. Exact runtime support, checkpoint variants, quantization and licensing of every associated artifact still need pin-by-pin validation.

Proposed responsibilities:
- translate natural-language goals into typed questions and task contracts;
- interpret multimodal evidence and produce candidate entity/event descriptions;
- query the knowledge store and retrieve relevant provenance;
- generate competing hypotheses and explain assumptions;
- select tools through a permissioned action interface;
- summarize model predictions and discrepancies in human-readable form;
- coordinate research, not grade its own success.

Gemma must not be the sole source of truth for sensor state, causal claims, evidence validation, safety policy or its own evaluation.

### 4.1 Edge and Jarvis implications

The user's target device is OPPO Find X6 Pro / Snapdragon 8 Gen 2. Google documents mobile deployment pathways for Gemma 4 and LiteRT-LM, including CPU/GPU/NPU backends on supported Android devices. This does **not** prove that a particular Gemma checkpoint, delegate, quantization or audio/vision path works on this OPPO device.

Qualification must separately measure:
- model artifact size and peak resident memory;
- cold-start and warm-start latency;
- prompt prefill and decode throughput;
- CPU/GPU/NPU use and fallback behavior;
- thermal throttling and battery draw under sustained load;
- Android lifecycle, background restrictions and audio focus;
- Russian ASR/response quality and multimodal grounding;
- privacy: no unexpected network calls or telemetry.

Do not infer Snapdragon 8 Gen 2 compatibility from a generic “Android supported” statement. First validate a small text-only baseline, then add modalities.

## 5. JEPA and world models: what they contribute

Primary sources:
- Meta FAIR V-JEPA 2 repository: https://github.com/facebookresearch/vjepa2
- Original V-JEPA repository: https://github.com/facebookresearch/jepa
- H-JEPA paper and code hub: https://h-jepa.com/
- World-model lineage survey (community-maintained, not authoritative): https://github.com/natemurthy/world-models
- JEPA paper index (community-maintained): https://github.com/amani-td/World-models

V-JEPA 2 learns visual representations from video using masked latent-feature prediction. V-JEPA 2-AC adds action-conditioned prediction and was post-trained using robot trajectory data. V-JEPA 2.1 emphasizes dense, temporally consistent features through dense predictive loss, deep supervision and multimodal tokenizers. These are useful building blocks for perception and dynamics, not a universal model of all world layers.

H-JEPA is particularly relevant to world structure across timescales: higher levels predict farther into the future in their own latent spaces; top-down planning turns coarse predictions into subgoals for lower-level controllers. The paper reports a rise from 18% to 73% on Visual AntMaze in its evaluated setup, but this is a task-specific result, not a general intelligence measure. The paper also reports that hierarchy benefits depend on temporal separation in the data; not every manipulation dataset gains from deeper hierarchy.

### 5.1 JEPA family map to monitor

Maintain a live research table for:
- I-JEPA: image-based latent predictive representation;
- V-JEPA / V-JEPA 2 / 2.1: video, temporal and dense visual representation;
- V-JEPA 2-AC: action-conditioned visual world model;
- LeJEPA / LeVJEPA: representation learning and video encoders with collapse-avoidance objectives;
- H-JEPA: hierarchical predictive state and multi-timescale planning;
- D-JEPA: outcome-aware comparison/ranking of candidate futures;
- AdaJEPA: online/adaptive planning loop claims and reproducibility;
- JEPA-WAM / OpenWAM / related action-conditioned world-action models;
- GUI-JEPA / D-GUI-JEPA: screen-state prediction and GUI action consequences;
- physics-structured variants such as Hamiltonian/symplectic latent dynamics;
- non-JEPA comparisons: Dreamer, TD-MPC, MuZero, video diffusion world models, Cosmos, Genie, and learned simulators.

The community survey/indexes are discovery aids only. Each candidate must be checked against its actual paper, official source, checkpoint, license, dataset and reproduction status. A name in a survey is not proof of a released or reproducible implementation.

## 6. Connecting the world ontology to JEPA

Do not force all world knowledge into one vector space. Use a layered hybrid:

1. **Perceptual latents:** JEPA embeddings for image/video/audio streams and temporal changes.
2. **Object/event grounding:** detected entities, tracks, actions, timestamps, coordinate frames and units, linked back to source frames.
3. **Typed world state:** explicit entities, properties, relations, events, constraints and lifecycle.
4. **Dynamics models:** action-conditioned predictions, temporal transitions, invariants and uncertainty.
5. **Causal hypothesis layer:** mechanisms, interventions, confounders and counterfactual assumptions.
6. **Semantic/reasoning layer:** Gemma maps goals, explanations, concepts and tool use onto the grounded state.
7. **Evidence/provenance layer:** immutable source pointers, transformations, model/checkpoint hashes, evaluator results and correction history.

JEPA latent features should be linked to interpretable probes and raw observations, but do not assume every latent dimension has a stable symbolic meaning. The explicit graph should retain uncertainty and multiple hypotheses rather than force a single interpretation.

## 7. A world-knowledge map for Scientific Center

Use one existing SQL authority and its current artifact/search architecture. Do not introduce a parallel graph database or a second agent orchestrator just to represent this ontology.

Suggested logical entities (implementation can be normalized relational tables or versioned records):
- `world_entities`: stable identity, type, scope and lifecycle;
- `world_assertions`: typed properties and relations, with status and provenance;
- `world_events`: event time, observation time, participants and causal candidates;
- `world_observations`: modality, sensor/source, raw artifact pointer and quality;
- `world_states`: time-indexed state snapshots or compact state references;
- `world_predictions`: predicted state, horizon, model/checkpoint, uncertainty;
- `world_actions`: candidate action, permissions, risk and reversibility;
- `world_hypotheses`: mechanism, alternatives, evidence and falsification criteria;
- `world_measurements`: units, calibration, sampling and error bounds;
- `world_lineage`: derivation, revisions, contradictions and retractions.

These are a logical schema proposal, not a request to add ten tables immediately. First map them onto the existing Research Registry, Evidence Manager, Artifact Store, Task Ledger and Scientific Center schemas. Prefer extending existing contracts over duplicating storage.

## 8. Evaluation: measure world cognition rather than eloquence

Build a small deterministic benchmark ladder before model training.

| Capability | Test | Failure signal |
|---|---|---|
| Object permanence | Object occlusion and reappearance | Treats hidden as destroyed or teleports identity |
| Spatial relations | Rotation, scale, camera-frame changes | Confuses coordinate frames or left/right |
| Temporal reasoning | Event ordering, delay, duration | Reverses causality or ignores elapsed time |
| Physical prediction | Collisions, support, containment, motion | Predicts impossible state transitions |
| Action consequence | Predict before and after a safe action | Describes action but misses changed state |
| Causal distinction | Observational vs intervention cases | Calls correlation a cause |
| Counterfactuals | Change one intervention variable | Fails to hold other assumptions fixed |
| Multi-scale abstraction | Same scene at different resolutions/timescales | Loses persistent entities or relevant slow state |
| Epistemic calibration | Ambiguous/partially observed scenes | Overconfident unsupported claims |
| Active perception | Choose among safe observations | Does not seek information when needed |
| Social/institutional context | Actors, roles, rules, incentives over time | Treats norms as physical facts or ignores power/feedback |
| Scientific reasoning | Competing hypotheses and falsifiable predictions | Produces a story with no discriminating test |

Metrics should include predictive error by horizon, state/track consistency, calibration (Brier score/ECE where appropriate), selective risk under abstention, causal intervention accuracy, information gain per cost, and error recovery after contradictory evidence. Report per-domain scores; never hide a weak domain inside a single aggregate.

### 8.1 Essential controls

- shuffled temporal order and frame-order controls;
- object/texture swaps to test shortcut reliance;
- camera and viewpoint changes;
- held-out objects, environments and causal mechanisms;
- counterfactual pairs with one controlled variable changed;
- missing-sensor and noisy-sensor tests;
- adversarial text embedded in observations, treated as data rather than instructions;
- model-free and simple-physics baselines;
- independent scoring code and blinded evaluation where possible.

## 9. Research risks and open questions

1. **Latent non-identifiability:** different representations can predict equally well while encoding different structures.
2. **Predictive shortcutting:** the model may predict stable backgrounds and ignore agents or causal variables.
3. **Long-horizon drift:** small transition errors compound.
4. **Action grounding:** predicted latent changes may not map to executable actions.
5. **Distribution shift:** learned dynamics can fail under novel objects, environments or social conditions.
6. **Causal ambiguity:** passive video alone rarely identifies intervention effects uniquely.
7. **Ontology mismatch:** one fixed taxonomy can erase local scientific concepts or cultural context.
8. **Observer dependence:** measurements depend on sensor placement, resolution and chosen frame.
9. **Reflexive systems:** people and institutions respond to predictions, changing the system being modeled.
10. **Normative leakage:** value judgments can be mislabeled as objective descriptions.
11. **Benchmark overfitting:** a model can learn benchmark conventions without robust world knowledge.
12. **Privacy and surveillance:** world models built from continuous audio/video can expose sensitive information; collect only task-relevant data with local processing and retention controls.

## 10. Staged implementation path

### W0 — ontology and evidence contract
Document entity/event/assertion types, temporal semantics, coordinate frames, units, provenance and uncertainty. Map them to existing Factory schemas. No model runtime changes.

### W1 — text-only world-state tests
Create deterministic fixtures for physical, biological, social and technological cases. Gemma proposes structured states; validators check schema, units, references and evidence links.

### W2 — video representation baseline
Run a small V-JEPA checkpoint on a controlled desktop/GPU environment. Measure feature stability, object persistence, temporal order and out-of-distribution behavior. Pin exact code, weights and license.

### W3 — action-conditioned prediction
Only in a toy simulator or controlled local GUI fixture. Compare predicted and actual next states; separate state prediction from action selection.

### W4 — hierarchy and decision feedback
Compare flat JEPA, H-JEPA-style multi-timescale predictions and outcome-ranking methods. Use paired seeds, identical budgets and independent success measurement.

### W5 — multimodal memory and causal loop
Link observations to temporal episodes, entities and hypotheses. Add active perception and safe intervention selection only after uncertainty calibration and permission gates pass.

### W6 — Jarvis device qualification
Port a reduced perception/embedding component only after desktop tests. Qualify Gemma separately on OPPO Snapdragon 8 Gen 2. Do not assume a large V-JEPA checkpoint is phone-deployable; investigate distillation, small encoders, quantization and asynchronous CPU/NPU execution.

Every stage has a stop condition. No stage is promoted solely because the next paper looks promising.

## 11. Fit with existing Factory work

- **Scientific Center:** experiment registry, evidence, artifacts and reports remain the authority.
- **Event Intelligence E0:** contributes temporal/event baselines; it is not itself a full world model.
- **Critic / Evidence Gate / Verifier:** independently assess claims, predictions and artifacts.
- **Task Evidence v2 / Task Ledger:** record exact inputs, code, model hashes, outputs, tests and provenance.
- **Evolution Lab:** may propose diverse model/prompt/adapter candidates, but cannot modify the evaluator, evidence schemas, permissions or release gates.
- **UPKB:** indexes sources and research lineage; it does not replace the source-of-truth records.

Keep three distinct loops:
1. world loop — predict state and compare with observation;
2. cognition loop — form/revise hypotheses and decide what to observe;
3. improvement loop — test changes to models and workflows under frozen, independent evaluation.

All three remain inside the existing outer trust boundary.

## 12. Evidence ledger for this addendum

- **E1/E2 — Gemma 4:** official model card and Google implementation/edge documentation inspected at source level; no local inference reproduced here.
- **E1/E2 — V-JEPA 2/2.1:** official Meta repository and model/training descriptions inspected; no checkpoint execution or target-domain reproduction performed here.
- **E1 — H-JEPA:** paper site, architecture and reported experiments inspected; no independent reproduction performed.
- **E1 — broader JEPA/world-model lineages:** community-maintained indexes inspected for discovery; each listed paper remains individually unverified until primary-source review.
- **E0 — OPPO/Snapdragon compatibility:** target-device performance remains unverified; generic Android support is not sufficient evidence.
- **E0 — full world cognition:** no claim of general world understanding is made. The ontology and evaluation ladder are a proposed engineering framework to test specific capabilities.

## 13. References

- Gemma 4 model card: https://github.com/google-gemma/docs/blob/main/docs/models/gemma-4/model-card.md
- Google DeepMind Gemma: https://github.com/google-deepmind/gemma
- Gemma 4 edge deployment: https://developers.googleblog.com/bring-state-of-the-art-agentic-skills-to-the-edge-with-gemma-4/
- LiteRT-LM: https://developers.googleblog.com/en/blazing-fast-on-device-genai-with-litert-lm/
- Meta V-JEPA: https://github.com/facebookresearch/jepa
- Meta V-JEPA 2 / 2.1: https://github.com/facebookresearch/vjepa2
- H-JEPA: https://h-jepa.com/
- World Model Architectures survey: https://github.com/natemurthy/world-models
- JEPA/world-model paper index: https://github.com/amani-td/World-models

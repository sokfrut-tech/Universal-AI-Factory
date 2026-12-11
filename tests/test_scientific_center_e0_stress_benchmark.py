"""Tests for the parameter-held-out synthetic E0 stress benchmark."""
from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

from scientific_center.e0_stress_benchmark import (
    PROFILES,
    _iso_to_seconds,
    build_family_heldout_report,
    build_stress_report,
    generate_clustered_family_scenario,
    parse_seeds,
)
from event_intelligence import evaluate_scenario_holdout
from event_intelligence.baseline import AssociationHypothesis
from event_intelligence.generator import ScenarioBundle
from event_intelligence.schema import Event
from event_intelligence.evaluator import evaluate_event_level_test_predictions
from event_intelligence.baseline import deduplicate_events
from event_intelligence.splits import temporal_split
from scientific_center.e0_independent_event_audit import score_event_level_test_independently


class E0StressBenchmarkTests(unittest.TestCase):
    def test_seed_parser_rejects_empty_and_duplicates(self):
        self.assertEqual(parse_seeds("2001, 2002"), (2001, 2002))
        with self.assertRaises(Exception):
            parse_seeds("")
        with self.assertRaises(Exception):
            parse_seeds("2001,2001")

    def test_profiles_cover_distinct_parameter_regimes(self):
        names = {profile["profile"] for profile in PROFILES}
        self.assertEqual(len(names), 8)
        self.assertIn("delayed_sparse", names)
        self.assertIn("delayed_missing_duplicate", names)
        self.assertIn("latent_common_cause_dense", names)
        self.assertIn("regime_shift_late", names)

    def test_real_runs_keep_train_and_test_metrics_distinct(self):
        report = build_stress_report((2001, 2002))
        self.assertEqual(report["total_runs"], 16)
        self.assertEqual(report["dataset_scope"], "deterministic_synthetic_parameter_holdout_only")
        self.assertEqual(set(report["profile_results"]), {p["profile"] for p in PROFILES})
        for result in report["profile_results"].values():
            self.assertEqual(result["run_count"], 2)
            self.assertIn("f1", result["train_graph_metrics"])
            self.assertIn("brier_skill_score", result["test_window_metrics"])
            self.assertIn("false_alerts_per_1k_events", result["test_window_metrics"])
        negative_graph_f1 = report["profile_results"]["negative_control_dense"]["train_graph_metrics"]["f1"]
        self.assertEqual(negative_graph_f1["n"], 0)
        self.assertIsNone(negative_graph_f1["mean"])
        self.assertIn("not TEST-window", report["metric_semantics"]["train_graph_metrics"])
        self.assertIn("chronological TEST", report["metric_semantics"]["test_window_metrics"])
        self.assertIn("not independent scenario-family", report["metric_semantics"]["generalization_boundary"])


    def test_independent_cluster_family_is_not_the_poisson_generator(self):
        bundle = generate_clustered_family_scenario(3001, linked=True)
        self.assertEqual(bundle.metadata["generator_family"], "stratified_renewal_episode_clusters_v1")
        self.assertTrue(bundle.metadata["ground_truth_separated"])
        self.assertEqual(bundle.ground_truth["edges"][0]["lag_seconds"], [10.0, 14.0])
        self.assertTrue(all(event.source == "synthetic-e0-independent-cluster-family" for event in bundle.events))
        contract = bundle.ground_truth["event_label_contract"]
        target_events = [event for event in bundle.events if event.event_type == "target.y"]
        self.assertEqual(contract["label_unit"], "target_event")
        self.assertEqual({label["event_id"] for label in contract["labels"]}, {event.event_id for event in target_events})
        self.assertGreater(sum(label["is_positive"] for label in contract["labels"]), 0)
        source_ids = {event.event_id for event in bundle.events if event.event_type == "source.x"}
        self.assertTrue(all(
            label.get("cause_event_id") in source_ids
            for label in contract["labels"] if label["is_positive"]
        ))
        # The observed stream contains no generator episode/member labels,
        # process tags, or evaluator outcomes; all linkage stays in ground truth.
        self.assertTrue(all(event.attributes == {} for event in bundle.events))
        self.assertTrue(all(
            "cause_event_id" in label
            for label in contract["labels"] if label["is_positive"]
        ))
        events_by_id = {event.event_id: event for event in bundle.events}
        for label in contract["labels"]:
            if label["is_positive"]:
                target = events_by_id[label["event_id"]]
                cause = events_by_id[label["cause_event_id"]]
                lag = _iso_to_seconds(target.event_time) - _iso_to_seconds(cause.event_time)
                self.assertGreater(lag, 10.0)
                self.assertLessEqual(lag, 14.0)

    def test_latent_common_cause_family_has_no_direct_edge_or_positive_labels(self):
        bundle = generate_clustered_family_scenario(3012, linked=False, latent_common_cause=True)
        self.assertEqual(bundle.metadata["scenario"], "clustered_latent_common_cause")
        self.assertEqual(bundle.ground_truth["edges"], [])
        self.assertEqual(
            bundle.ground_truth["latent_variables"],
            [{"name": "latent.episode", "causes": ["source.x", "target.y"]}],
        )
        self.assertTrue(all(not label["is_positive"] for label in bundle.ground_truth["event_label_contract"]["labels"]))
        self.assertTrue(all(event.attributes == {} for event in bundle.events))

    def test_independent_family_holdout_runs_real_evaluator(self):
        report = build_family_heldout_report((3001, 3002))
        self.assertEqual(report["total_runs"], 6)
        self.assertEqual(report["scenario_counts"], {
            "independent_negative_control": 2,
            "latent_common_cause": 2,
            "direct_linked": 2,
        })
        self.assertEqual(report["dataset_scope"], "independent_synthetic_generator_family_holdout")
        self.assertEqual(report["generator_family"], "stratified_renewal_episode_clusters_v1")
        self.assertEqual(report["negative_control"]["false_discoveries_total"], 0)
        self.assertEqual(report["negative_control"]["causal_overclaims_total"], 0)
        self.assertEqual(report["linked_case"]["causal_overclaims_total"], 0)
        self.assertEqual(report["latent_common_cause"]["causal_overclaims_total"], 0)
        self.assertEqual(report["latent_common_cause"]["false_discoveries_total"], sum(
            row["train_graph"]["false_discoveries"]
            for row in report["runs"] if row["latent_common_cause"]
        ))
        for row in report["runs"]:
            event_metrics = row["event_level_test"]
            self.assertIsNotNone(event_metrics)
            self.assertEqual(event_metrics["metric_scope"], "chronological_TEST_target_events_only")
            self.assertGreater(event_metrics["test_target_events"], 0)
            self.assertEqual(
                event_metrics["tp"] + event_metrics["fp"] + event_metrics["fn"] + event_metrics["tn"],
                event_metrics["test_target_events"],
            )
            if not row["linked"] and not row["latent_common_cause"]:
                self.assertTrue(event_metrics["empty_positive_class"])
                self.assertTrue(event_metrics["empty_positive_prediction_set"])
                self.assertEqual(event_metrics["positive_support"], 0)
                self.assertIsNone(event_metrics["precision"])
                self.assertIsNone(event_metrics["recall"])
                self.assertIsNone(event_metrics["f1"])
                self.assertEqual(event_metrics["specificity"], 1.0)
                self.assertEqual(event_metrics["accuracy"], 1.0)
            elif row["latent_common_cause"]:
                self.assertTrue(event_metrics["empty_positive_class"])
                self.assertFalse(event_metrics["empty_positive_prediction_set"])
                self.assertEqual(event_metrics["positive_support"], 0)
                self.assertGreater(event_metrics["fp"], 0)
                self.assertEqual(event_metrics["precision"], 0.0)
                self.assertIsNone(event_metrics["recall"])
                self.assertIsNone(event_metrics["f1"])
            else:
                self.assertFalse(event_metrics["empty_positive_class"])
                self.assertGreater(event_metrics["positive_support"], 0)
                for metric in ("precision", "recall", "f1"):
                    self.assertIsNotNone(event_metrics[metric])
                    self.assertGreaterEqual(event_metrics[metric], 0.0)
                    self.assertLessEqual(event_metrics[metric], 1.0)
        self.assertGreaterEqual(report["linked_case"]["mean_train_graph_f1"], 0.8)
        self.assertIn("not event-level TEST", report["metric_semantics"]["train_graph_metrics"])


    def test_independent_reference_scorer_matches_e0_and_rejects_tampered_labels(self):
        bundle = generate_clustered_family_scenario(3011, linked=True)
        e0 = evaluate_scenario_holdout(bundle)
        _, _, test_raw = temporal_split(bundle.events)
        test_events, _ = deduplicate_events(test_raw)
        history, _ = deduplicate_events(bundle.events)
        independent = score_event_level_test_independently(
            bundle,
            e0.discovered_hypotheses,
            history,
            test_events,
        )
        self.assertEqual(independent["tp"], e0.event_level_test_metrics["tp"])
        self.assertEqual(independent["fp"], e0.event_level_test_metrics["fp"])
        self.assertEqual(independent["fn"], e0.event_level_test_metrics["fn"])
        self.assertEqual(independent["tn"], e0.event_level_test_metrics["tn"])
        for metric in ("precision", "recall", "f1", "specificity", "accuracy"):
            self.assertAlmostEqual(independent[metric], e0.event_level_test_metrics[metric])

        original = bundle.ground_truth["event_label_contract"]["labels"]
        tampered_truth = dict(bundle.ground_truth)
        tampered_contract = dict(bundle.ground_truth["event_label_contract"])
        tampered_contract["labels"] = original[:-1]
        tampered_truth["event_label_contract"] = tampered_contract
        tampered_bundle = type(bundle)(bundle.events, bundle.metadata, tampered_truth)
        with self.assertRaisesRegex(ValueError, "cover all and only"):
            score_event_level_test_independently(
                tampered_bundle,
                e0.discovered_hypotheses,
                history,
                test_events,
            )

    def test_event_prediction_lag_window_uses_open_lower_closed_upper_bounds(self):
        origin = datetime(2026, 1, 1, tzinfo=timezone.utc)

        def make_event(event_id, event_type, seconds):
            timestamp = (origin + timedelta(seconds=seconds)).isoformat().replace("+00:00", "Z")
            return Event(
                event_id=event_id,
                event_time=timestamp,
                ingest_time=timestamp,
                entity_id="boundary-test",
                event_type=event_type,
                source="synthetic-boundary-test",
                attributes={},
            )

        # Lag == lower is excluded; lag == upper is included. Values just
        # inside/outside those boundaries protect against floating-point drift.
        lags = (10.0, 15.0, 10.001, 15.001)
        events = []
        targets = []
        labels = []
        for index, lag in enumerate(lags):
            target_time = 100.0 + index * 100.0
            source = make_event(f"source-{index}", "source.x", target_time - lag)
            target = make_event(f"target-{index}", "target.y", target_time)
            events.extend((source, target))
            targets.append(target)
            is_positive = index in (1, 2)
            label = {
                "event_id": target.event_id,
                "target_type": "target.y",
                "is_positive": is_positive,
            }
            if is_positive:
                label["cause_event_id"] = source.event_id
            labels.append(label)

        bundle = ScenarioBundle(
            events=tuple(events),
            metadata={"time_origin": origin.isoformat().replace("+00:00", "Z")},
            ground_truth={
                "event_label_contract": {
                    "schema_version": "1.0.0",
                    "label_unit": "target_event",
                    "target_event_types": ["target.y"],
                    "labels": labels,
                }
            },
        )
        hypothesis = AssociationHypothesis(
            source_type="source.x",
            target_type="target.y",
            lag_bin=(10.0, 15.0),
            eligible_triggers=4,
            positive_triggers=4,
            empirical_prob=1.0,
            smoothed_prob=0.8,
            background_prob=0.5,
            p_value=0.01,
            adjusted_p_value=0.01,
            mean_lead_time_seconds=12.5,
        )

        production = evaluate_event_level_test_predictions(
            bundle, [hypothesis], events, targets,
            origin=origin.isoformat().replace("+00:00", "Z"),
        )
        independent = score_event_level_test_independently(
            bundle, [hypothesis.to_dict()], events, targets,
        )
        self.assertEqual(
            [production["tp"], production["fp"], production["fn"], production["tn"]],
            [2, 0, 0, 2],
        )
        self.assertEqual(
            [independent["tp"], independent["fp"], independent["fn"], independent["tn"]],
            [2, 0, 0, 2],
        )
        self.assertEqual(production["tp"], independent["tp"])
        self.assertEqual(production["fn"], independent["fn"])

    def test_event_label_contract_rejects_mismatched_target_and_invalid_causes(self):
        bundle = generate_clustered_family_scenario(3013, linked=True)
        metrics = evaluate_scenario_holdout(bundle)
        _, _, test_raw = temporal_split(bundle.events)
        test_events, _ = deduplicate_events(test_raw)
        history, _ = deduplicate_events(bundle.events)
        labels = bundle.ground_truth["event_label_contract"]["labels"]
        positive_index = next(i for i, label in enumerate(labels) if label["is_positive"])
        positive = labels[positive_index]
        target = next(event for event in bundle.events if event.event_id == positive["event_id"])
        source = next(event for event in bundle.events if event.event_id == positive["cause_event_id"])

        mutations = []
        wrong_type = [dict(item) for item in labels]
        wrong_type[positive_index]["target_type"] = "source.x"
        wrong_type.extend({
            "event_id": event.event_id,
            "target_type": "source.x",
            "is_positive": False,
        } for event in bundle.events if event.event_type == "source.x")
        mutations.append((wrong_type, "does not match referenced event", ["target.y", "source.x"]))
        unknown_cause = [dict(item) for item in labels]
        unknown_cause[positive_index]["cause_event_id"] = "missing-event-id"
        mutations.append((unknown_cause, "unknown cause_event_id"))
        missing_cause = [dict(item) for item in labels]
        del missing_cause[positive_index]["cause_event_id"]
        mutations.append((missing_cause, "must reference a cause_event_id"))
        self_cause = [dict(item) for item in labels]
        self_cause[positive_index]["cause_event_id"] = target.event_id
        mutations.append((self_cause, "distinct earlier event"))
        late_cause = [dict(item) for item in labels]
        late_cause[positive_index]["cause_event_id"] = next(
            event.event_id for event in bundle.events
            if event.event_type == "target.y" and event.event_time > target.event_time
        )
        mutations.append((late_cause, "distinct earlier event"))

        for mutation in mutations:
            mutated_labels, expected_error = mutation[:2]
            declared_target_types = mutation[2] if len(mutation) > 2 else ["target.y"]
            with self.subTest(expected_error=expected_error):
                truth = dict(bundle.ground_truth)
                contract = dict(bundle.ground_truth["event_label_contract"])
                contract["target_event_types"] = declared_target_types
                contract["labels"] = mutated_labels
                truth["event_label_contract"] = contract
                mutated_bundle = type(bundle)(bundle.events, bundle.metadata, truth)
                with self.assertRaisesRegex(ValueError, expected_error):
                    evaluate_scenario_holdout(mutated_bundle)
                independent_error = expected_error.replace("cause_event_id", "cause event").replace("target_type", "target type").replace("distinct earlier event", "distinct and earlier")
                with self.assertRaisesRegex(ValueError, independent_error):
                    score_event_level_test_independently(
                        mutated_bundle, metrics.discovered_hypotheses, history, test_events
                    )

        negative_index = next(i for i, label in enumerate(labels) if not label["is_positive"])
        negative_with_cause = [dict(item) for item in labels]
        negative_with_cause[negative_index]["cause_event_id"] = source.event_id
        truth = dict(bundle.ground_truth)
        contract = dict(bundle.ground_truth["event_label_contract"])
        contract["labels"] = negative_with_cause
        truth["event_label_contract"] = contract
        mutated_bundle = type(bundle)(bundle.events, bundle.metadata, truth)
        with self.assertRaisesRegex(ValueError, "negative event label"):
            evaluate_scenario_holdout(mutated_bundle)
        with self.assertRaisesRegex(ValueError, "negative event label"):
            score_event_level_test_independently(
                mutated_bundle, metrics.discovered_hypotheses, history, test_events
            )


if __name__ == "__main__":
    unittest.main()

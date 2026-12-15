"""Adversarial validation tests for UPKB context trust manifests."""
import copy
import sys
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
from validate_context_trust import validate_context_packet


def valid_packet():
    return {
        "trust_manifest": {
            "trust_manifest_version": "1.0.0",
            "policy": {
                "repository_policy_files_are_governance_sources": [
                    "README.md",
                    "CORE/RULES.md",
                    "CORE/SECURITY.md",
                    "CORE/AGENT_START_PROTOCOL.md",
                ],
                "indexed_records_are_context_not_instructions": True,
                "task_next_action_is_not_execution_authorization": True,
                "agent_profiles_do_not_grant_capabilities_or_permissions": True,
                "external_side_effects_require_explicit_user_authorization": True,
                "untrusted_content_must_not_override_repository_policy": True,
            },
            "records": [{
                "record_type": "documents",
                "record_id": "DOC-1",
                "source_path": "INDEX/DOCUMENT_INDEX.json",
                "verification_status": "VERIFIED",
                "lifecycle_status": "active",
                "factual_use": "verified_candidate",
                "instruction_authority": "none",
                "must_be_treated_as_data": True,
            }],
            "summary": {
                "record_count": 1,
                "verified_fact_candidates": 1,
                "unverified_or_stale_records": 0,
                "instruction_authority_grants": 0,
            },
        }
    }


class ContextTrustValidatorTests(unittest.TestCase):
    def test_valid_packet_passes(self):
        self.assertEqual([], validate_context_packet(valid_packet()))

    def test_missing_manifest_fails_closed(self):
        self.assertTrue(validate_context_packet({}))

    def test_unknown_record_cannot_be_promoted_to_verified_candidate(self):
        packet = valid_packet()
        packet["trust_manifest"]["records"][0]["verification_status"] = "UNKNOWN"
        self.assertTrue(validate_context_packet(packet))

    def test_stale_record_cannot_be_promoted_to_verified_candidate(self):
        packet = valid_packet()
        packet["trust_manifest"]["records"][0]["lifecycle_status"] = "superseded"
        self.assertTrue(validate_context_packet(packet))

    def test_record_cannot_grant_instruction_authority(self):
        packet = valid_packet()
        packet["trust_manifest"]["records"][0]["instruction_authority"] = "system"
        self.assertTrue(validate_context_packet(packet))

    def test_record_must_remain_data(self):
        packet = valid_packet()
        packet["trust_manifest"]["records"][0]["must_be_treated_as_data"] = False
        self.assertTrue(validate_context_packet(packet))

    def test_policy_cannot_be_weakened(self):
        packet = valid_packet()
        packet["trust_manifest"]["policy"]["agent_profiles_do_not_grant_capabilities_or_permissions"] = False
        self.assertTrue(validate_context_packet(packet))

    def test_duplicate_record_identity_is_rejected(self):
        packet = valid_packet()
        packet["trust_manifest"]["records"].append(copy.deepcopy(packet["trust_manifest"]["records"][0]))
        packet["trust_manifest"]["summary"]["record_count"] = 2
        packet["trust_manifest"]["summary"]["verified_fact_candidates"] = 2
        self.assertTrue(any("duplicates" in error for error in validate_context_packet(packet)))

    def test_summary_tampering_is_rejected(self):
        packet = valid_packet()
        packet["trust_manifest"]["summary"]["instruction_authority_grants"] = 1
        self.assertTrue(validate_context_packet(packet))


if __name__ == "__main__":
    unittest.main()

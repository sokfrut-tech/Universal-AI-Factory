

## Opt-in Task Evidence v2 — GitHub-backed verification (2026-12-15)

The existing Scientific Center default remains **offline Task Evidence v1**. No GitHub API call is made unless \`evidence_mode="v2"\` is explicitly selected.

V2 requires:
- an explicit positive \`observer_run_id\`;
- explicit full \`base_commit\` and \`tested_commit\` SHAs;
- a read-only GitHub Actions token (\`GH_TOKEN\` or \`GITHUB_TOKEN\`), or an injected read-only API client;
- a completed trusted observer run on the authoritative repository default branch;
- a context receipt and verifier artifacts from that exact observer run;
- an independent result derived from the exact "Factory Core & Scientific Center Tests" source workflow with the required \`core-tests\` job.

The coordinator maps source workflow names from fresh GitHub API metadata to the only reviewed required jobs (\`UPKB validation\` → \`validate\`; \`Factory Core & Scientific Center Tests\` → \`core-tests\`). The Scientific Center v2 integration additionally pins \`required_source_job="core-tests"\` and rejects a context generated from the weaker UPKB-only run.

CLI example (only after the trusted evidence observer is live on the default branch):

\`\`\`bash
python -m scientific_center.cli \\
  --query "task ledger evidence gate" \\
  --project UNIVERSAL_AI_FACTORY \\
  --output-dir /tmp/sc_mvp_v2 \\
  --evidence-mode v2 \\
  --observer-run-id 123456 \\
  --base-commit <40-character-base-sha> \\
  --tested-commit <40-character-tested-sha>
\`\`\`

The token is supplied through the process environment; never put it in CLI arguments, task text, reports or artifacts.

V2 sends only the \`task.verification_passed\` and \`task.completed\` writes through \`append_verified_task_evidence_v2\`. The coordinator re-fetches/rebuilds GitHub evidence before each event; the ledger checks the same immutable trusted context before and under its lock. Reports identify \`factory.task-verification@2\` and the audit result is \`v2_verified\` only when the trusted context is supplied.

**Limitations:** the trusted observer cannot execute from a Draft PR; it becomes live only after its workflow is present on the default branch. GitHub runner IDs are platform-reported, not cryptographic attestations. V2 is opt-in and does not change the default local/offline workflow.

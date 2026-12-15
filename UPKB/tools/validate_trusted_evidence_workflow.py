"""Static fail-closed policy checks for the trusted workflow_run observer."""
from __future__ import annotations

import argparse
from pathlib import Path
import re
import sys

DEFAULT_WORKFLOW = (
    Path(__file__).resolve().parents[2]
    / ".github"
    / "workflows"
    / "trusted-evidence-collector.yml"
)
EXPECTED_SOURCE_WORKFLOWS = {
    "UPKB validation",
    "Factory Core & Scientific Center Tests",
}
ALLOWED_PERMISSIONS = {"actions": "read", "contents": "read"}
JOB_NAMES = ("collect", "verify", "context")


def _block(text: str, name: str) -> str | None:
    match = re.search(rf"(?m)^  {re.escape(name)}:\s*$", text)
    if not match:
        return None
    tail = text[match.end():]
    next_job = re.search(r"(?m)^  [A-Za-z0-9_-]+:\s*$", tail)
    return tail[:next_job.start()] if next_job else tail


def _top_permissions(text: str) -> dict[str, str] | None:
    match = re.search(r"(?ms)^permissions:[ \t]*\n((?:^[ \t].*\n)*)", text)
    if not match:
        return None
    values: dict[str, str] = {}
    for line in match.group(1).splitlines():
        item = re.fullmatch(r" {2}([a-z0-9_-]+):[ \t]*([a-z]+)[ \t]*", line)
        if item:
            values[item.group(1)] = item.group(2)
        elif line.strip() and not line.lstrip().startswith("#"):
            return None
    return values


def _job_permissions(block: str) -> dict[str, str] | None:
    match = re.search(r"(?ms)^ {4}permissions:[ \t]*\n((?:^ {6}.*\n)*)", block)
    if not match:
        return {}
    values: dict[str, str] = {}
    for line in match.group(1).splitlines():
        item = re.fullmatch(r" {6}([a-z0-9_-]+):[ \t]*([a-z]+)[ \t]*", line)
        if item:
            values[item.group(1)] = item.group(2)
        elif line.strip() and not line.lstrip().startswith("#"):
            return None
    return values


def validate_trusted_evidence_workflow(text: str) -> list[str]:
    """Return policy violations. No YAML parser or network dependency is used."""
    if not isinstance(text, str) or not text.strip():
        return ["workflow file is empty or not text"]
    errors: list[str] = []

    if not re.search(r"(?m)^on:\s*$", text):
        errors.append("workflow must declare a top-level on trigger")
    if not re.search(r"(?m)^  workflow_run:\s*$", text):
        errors.append("workflow must be triggered by workflow_run")
    if not re.search(r"(?m)^\s{4}types:\s*\[completed\]\s*$", text):
        errors.append("workflow_run must observe completed source workflows")

    source_block = re.search(r"(?ms)^    workflows:\s*\n((?:^      - .*\n)+)", text)
    if not source_block:
        errors.append("workflow_run must name the exact source workflows")
    else:
        source_names = set(
            re.findall(r'^      - "([^"]+)"\s*$', source_block.group(1), re.M)
        )
        if source_names != EXPECTED_SOURCE_WORKFLOWS:
            errors.append("source workflow allowlist differs from the reviewed set")

    if _top_permissions(text) != ALLOWED_PERMISSIONS:
        errors.append("top-level permissions must be exactly actions:read and contents:read")

    if "pull_request_target" in text:
        errors.append("pull_request_target is forbidden")
    if re.search(r"(?i)\b(?:contents|actions|checks|statuses|pull-requests|id-token|workflows):\s*write\b", text):
        errors.append("write or id-token permissions are forbidden")
    if re.search(r"\$\{\{\s*secrets\.(?!GITHUB_TOKEN\b)[A-Za-z0-9_]+\s*\}\}", text):
        errors.append("only the repository-scoped GITHUB_TOKEN may be referenced")
    if re.search(r"\$\{\{\s*github\.event\.workflow_run\.head_sha\s*\}\}", text):
        errors.append("checkout of source workflow_run head SHA is forbidden")

    blocks = {name: _block(text, name) for name in JOB_NAMES}
    for name, block in blocks.items():
        if block is None:
            errors.append(f"required job {name!r} is missing")
            continue
        if not re.search(r"(?m)^\s{4}runs-on:\s*ubuntu-latest\s*$", block):
            errors.append(f"job {name!r} must use a separate ubuntu-latest runner")
        timeout = re.search(r"(?m)^\s{4}timeout-minutes:\s*(\d+)\s*$", block)
        if not timeout or int(timeout.group(1)) > 10:
            errors.append(f"job {name!r} must have a timeout of at most 10 minutes")
        perms = _job_permissions(block)
        if perms is None or (perms and perms != ALLOWED_PERMISSIONS):
            errors.append(f"job {name!r} has an invalid permissions block")
        if "actions/checkout@" in block:
            if "ref: ${{ github.event.repository.default_branch }}" not in block:
                errors.append(f"job {name!r} must checkout only the repository default branch")
            if "persist-credentials: false" not in block:
                errors.append(f"job {name!r} must disable persisted checkout credentials")
        if re.search(r"(?i)\b(?:eval|exec)\b", block):
            errors.append(f"job {name!r} contains a forbidden dynamic execution pattern")

    collect = blocks.get("collect") or ""
    if not (
        "github.event.workflow_run.conclusion == 'success'" in collect
        and "github.event.workflow_run.head_repository.full_name == github.event.repository.full_name" in collect
    ):
        errors.append("collect job must require successful same-repository source runs")

    verify = blocks.get("verify") or ""
    if not re.search(r"(?m)^\s{4}needs:\s*collect\s*$", verify):
        errors.append("verify job must depend on collect")
    if "needs.collect.result == 'success'" not in verify:
        errors.append("verify job must run only after successful collection")

    context = blocks.get("context") or ""
    if not re.search(r"(?m)^\s{4}needs:\s*verify\s*$", context):
        errors.append("context job must depend on verify")
    if (
        "needs.verify.result == 'success'" not in context
        or "github.event.workflow_run.event == 'pull_request'" not in context
    ):
        errors.append("context job must run only after successful verification of pull_request events")

    if text.count("actions/checkout@") != 3:
        errors.append("each of the three isolated jobs must checkout the trusted default branch exactly once")
    if text.count("actions/upload-artifact@v4") != 3:
        errors.append("each job must upload its own run-scoped evidence artifact")
    if "actions/download-artifact@v4" not in verify:
        errors.append("verify job must download only the collector artifact from the current observer run")

    forbidden = (
        "github.event.workflow_run.head_repository.clone_url",
        "github.event.workflow_run.head_sha",
        "git checkout",
        "git switch",
        "gh pr merge",
        "gh workflow run",
        "npm install",
        "pip install -r",
    )
    for token in forbidden:
        if token in text:
            errors.append(f"forbidden source execution or side-effect marker found: {token}")

    return sorted(set(errors))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workflow", default=str(DEFAULT_WORKFLOW))
    args = parser.parse_args(argv)
    try:
        text = Path(args.workflow).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        print(f"workflow cannot be read: {exc}", file=sys.stderr)
        return 2
    errors = validate_trusted_evidence_workflow(text)
    if errors:
        for error in errors:
            print(f"ERROR: {error}", file=sys.stderr)
        return 1
    print("Trusted evidence workflow policy checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

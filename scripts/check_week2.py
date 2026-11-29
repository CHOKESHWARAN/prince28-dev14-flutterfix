"""Week 2 self-check: verifies D06-D10 data pipeline, LLM gateway, prompts, queue and worker.

    uv run python scripts/check_week2.py
    uv run python scripts/check_week2.py https://prince28-dev14-flutterfix.onrender.com

Standard library only. Never modifies state; only reads and reports.
"""

import json
import os
import re
import subprocess
import sys
import tomllib
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path.cwd()
OK, BAD, WARN = " ok ", " ✗ ", " ! "
results: list[tuple[str, bool]] = []


def check(day: str, label: str, passed: bool, hint: str = "", warn_only: bool = False) -> None:
    mark = OK if passed else (WARN if warn_only else BAD)
    print(f"{mark}{label}" + ("" if passed or not hint else f"\n     → {hint}"))
    if not warn_only:
        results.append((day, passed))


def run(cmd: list[str]) -> subprocess.CompletedProcess:
    env = {
        **os.environ,
        "DISABLE_SQLALCHEMY_CEXT": "1",
        "PYTEST_DEBUG_TEMPROOT": str(ROOT / ".pytest_tmp"),
    }
    return subprocess.run(cmd, capture_output=True, text=True, cwd=ROOT, env=env)


def exists(path: str) -> bool:
    return (ROOT / path).exists()


def main() -> int:
    live = (
        sys.argv[1].rstrip("/") if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else None
    )
    if not exists("pyproject.toml"):
        print("Run this from your project folder (where pyproject.toml is).")
        return 2

    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    pkg = pyproject["project"]["name"].replace("-", "_")
    readme = (ROOT / "README.md").read_text(encoding="utf-8") if exists("README.md") else ""
    notes = (ROOT / "NOTES.md").read_text(encoding="utf-8") if exists("NOTES.md") else ""
    tracked = run(["git", "ls-files"]).stdout.split()

    print("\n" + "=" * 60)
    print("FlutterFix Week 2 Self-Check (D06 – D10 Verification)")
    print("=" * 60)

    # -------------------------------------------------------------
    # D06 · Corpus Collection
    # -------------------------------------------------------------
    print("\nD06 · Corpus collection (Day 6)")
    check("D06", "crawler implementation exists", exists(f"src/{pkg}/ingest/fetch.py"))
    check("D06", "scripts/fetch.py exists", exists("scripts/fetch.py"))
    check("D06", "DATASET.md exists", exists("DATASET.md"))
    check("D06", "docs/CAPACITY.md exists", exists("docs/CAPACITY.md"))

    manifest_file = ROOT / "data/manifest.jsonl"
    check("D06", "data/manifest.jsonl exists", manifest_file.exists())
    records_count = 0
    if manifest_file.exists():
        try:
            records_count = sum(
                1 for line in manifest_file.read_text(encoding="utf-8").splitlines() if line.strip()
            )
        except Exception:
            records_count = 0
    check(
        "D06",
        f"manifest has downloaded records ({records_count} records)",
        records_count >= 50,
        f"found {records_count} records, expected >= 50",
    )

    raw_committed = any(f.startswith("data/raw/") for f in tracked)
    check(
        "D06",
        "data/raw/ is NOT committed to Git",
        not raw_committed,
        "data/raw/ should be in .gitignore",
    )

    # -------------------------------------------------------------
    # D07 · Parsing
    # -------------------------------------------------------------
    print("\nD07 · Document parsing (Day 7)")
    check("D07", "parser implementation exists", exists(f"src/{pkg}/ingest/parse.py"))
    check("D07", "document storage exists", exists(f"src/{pkg}/ingest/store.py"))

    versions = (
        [f.name for f in (ROOT / "migrations/versions").glob("*.py")]
        if exists("migrations/versions")
        else []
    )
    has_parse_migration = any("0004" in v or "heading" in v or "page" in v for v in versions)
    check(
        "D07",
        "parsing migration exists (0004)",
        has_parse_migration,
        "missing migration for page headings",
    )

    # PyMuPDF < 2 check
    deps = pyproject.get("project", {}).get("dependencies", [])
    pymupdf_dep = next((d for d in deps if "pymupdf" in d.lower()), "")
    check(
        "D07",
        f"PyMuPDF version is below 2 ({pymupdf_dep})",
        "<2" in pymupdf_dep or "< 2" in pymupdf_dep,
        "pin pymupdf<2 in pyproject.toml",
    )

    has_parser_comp = (
        "compare_parsers" in notes or "Parser comparison" in notes or "## D07" in notes
    )
    check(
        "D07",
        "NOTES.md has parser comparison",
        has_parser_comp,
        "document parser benchmarks in NOTES.md",
    )

    # -------------------------------------------------------------
    # D08 · LLM Gateway & Chat
    # -------------------------------------------------------------
    print("\nD08 · LLM gateway & chat (Day 8)")
    check("D08", "LLM gateway exists", exists(f"src/{pkg}/llm/gateway.py"))
    check("D08", "chat API exists", exists(f"src/{pkg}/api/routes/chat.py"))

    chat_prompt = (
        (ROOT / "prompts/chat_system_v1.md").read_text(encoding="utf-8")
        if exists("prompts/chat_system_v1.md")
        else ""
    )
    uncertainty_present = any(
        phrase in chat_prompt.lower()
        for phrase in ["don't know", "do not know", "cannot find", "uncertain", "not in", "outside"]
    )
    check(
        "D08",
        "chat system prompt includes uncertainty response",
        uncertainty_present,
        "system prompt must instruct model when info is missing",
    )

    has_llm_migration = any("0005" in v or "llm_calls" in v for v in versions)
    check(
        "D08",
        "LLM calls migration exists (0005)",
        has_llm_migration,
        "missing migration for llm_calls table",
    )

    env_example = (
        (ROOT / ".env.example").read_text(encoding="utf-8") if exists(".env.example") else ""
    )
    check(
        "D08",
        ".env.example has empty GEMINI_API_KEY",
        "GEMINI_API_KEY=" in env_example and not re.search(r"GEMINI_API_KEY=\S+", env_example),
        "GEMINI_API_KEY in .env.example must be empty",
    )
    check(
        "D08",
        ".env.example has empty GROQ_API_KEY",
        "GROQ_API_KEY=" in env_example and not re.search(r"GROQ_API_KEY=\S+", env_example),
        "GROQ_API_KEY in .env.example must be empty",
    )

    check("D08", ".env is NOT committed", ".env" not in tracked, "git rm --cached .env")

    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8") if exists("Dockerfile") else ""
    check(
        "D08",
        "Dockerfile copies prompts directory",
        "prompts/" in dockerfile or "prompts" in dockerfile,
        "add prompts/ copy to Dockerfile",
    )

    # -------------------------------------------------------------
    # D09 · Prompts & Structured Output
    # -------------------------------------------------------------
    print("\nD09 · Prompts & structured output (Day 9)")
    prompts_dir = ROOT / "prompts"
    classifier_prompts = list(prompts_dir.glob("classify_v*.md")) if prompts_dir.exists() else []
    check(
        "D09",
        f"at least 3 classifier prompt versions ({len(classifier_prompts)} found)",
        len(classifier_prompts) >= 3,
        "classify_v1, classify_v2, classify_v3",
    )

    has_todos = False
    for p in classifier_prompts:
        if "TODO" in p.read_text(encoding="utf-8"):
            has_todos = True
            break
    check(
        "D09",
        "no unfinished TODOs in classifier prompts",
        not has_todos,
        "remove TODO comments from prompts",
    )

    testset_file = ROOT / "eval/prompt_testset.jsonl"
    testset_count = 0
    if testset_file.exists():
        testset_count = sum(
            1 for line in testset_file.read_text(encoding="utf-8").splitlines() if line.strip()
        )
    check(
        "D09",
        f"eval dataset has 20 questions ({testset_count} found)",
        testset_count >= 20,
        "eval/prompt_testset.jsonl must have 20 labeled lines",
    )

    check("D09", "DocMeta contract exists", exists(f"src/{pkg}/llm/doc_meta.py"))
    check("D09", "extract module exists", exists(f"src/{pkg}/llm/extract.py"))
    check("D09", "extraction prompt exists", exists("prompts/extract_v1.md"))
    check(
        "D09",
        "NOTES.md has prompt comparison table",
        "<!-- router_comparison_start -->" in notes or "classify_v2" in notes,
        "compare_prompts accuracy table in NOTES.md",
    )
    check(
        "D09",
        "NOTES.md has corpus extraction results",
        "D09 — Full Parsed Corpus Metadata Extraction" in notes
        or "D09 – Metadata Extraction" in notes,
        "corpus extraction counts in NOTES.md",
    )

    # -------------------------------------------------------------
    # D10 · Queue, Worker & Crash Recovery
    # -------------------------------------------------------------
    print("\nD10 · Queue, worker & crash recovery (Day 10)")
    check(
        "D10",
        "worker package exists",
        exists(f"src/{pkg}/workers/ingest.py") and exists(f"src/{pkg}/workers/queue.py"),
    )
    check("D10", "ingest API routes exist", exists(f"src/{pkg}/api/routes/ingest.py"))

    has_ingest_migration = any("0006" in v or "ingest_jobs" in v for v in versions)
    check(
        "D10",
        "ingest migration exists (0006)",
        has_ingest_migration,
        "missing migration for ingest_jobs and ingest_items",
    )

    docker_compose = (
        (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
        if exists("docker-compose.yml")
        else ""
    )
    check(
        "D10",
        "docker-compose has worker service",
        "worker:" in docker_compose and "arq" in docker_compose,
        "configure worker service in docker-compose.yml",
    )

    check("D10", "docs/INGEST_REPORT.md exists", exists("docs/INGEST_REPORT.md"))
    tag_check = run(["git", "tag", "--list", "week-2"]).stdout.strip()
    check(
        "D10",
        "Git tag week-2 exists",
        "week-2" in tag_check,
        "git tag -a week-2 -m 'Week 2 complete' && git push origin week-2",
    )

    # -------------------------------------------------------------
    # Code Quality & Tests
    # -------------------------------------------------------------
    print("\nQuality gates · Tests & Linting")
    pytest_run = run(["uv", "run", "pytest", "tests/unit"])
    found_tests = re.search(r"(\d+ passed[^\n]*)", pytest_run.stdout)
    summary_text = found_tests.group(1) if found_tests else "no summary"
    check(
        "TESTS",
        f"unit tests pass ({summary_text})",
        pytest_run.returncode == 0,
        "run uv run poe test to inspect failures",
    )

    lint_run = run(["uv", "run", "poe", "lint"])
    check(
        "LINT",
        "ruff lint & format clean",
        lint_run.returncode == 0,
        "run uv run poe lint to inspect errors",
    )

    # -------------------------------------------------------------
    # Live Deployment Probe
    # -------------------------------------------------------------
    url_match = re.search(r"https://[\w.-]+\.onrender\.com", readme)
    target_live = live or (url_match.group(0) if url_match else None)
    if not target_live:
        target_live = "https://prince28-dev14-flutterfix.onrender.com"

    print(f"\nLive API probe · {target_live}")
    try:
        # 1. Health
        with urllib.request.urlopen(f"{target_live}/health", timeout=15) as r:
            body = json.loads(r.read())
            check(
                "LIVE",
                f"GET /health → 200 (version: {str(body.get('version'))[:7]})",
                r.status == 200,
            )

        # 2. Ready
        with urllib.request.urlopen(f"{target_live}/ready", timeout=15) as r:
            ready_body = json.loads(r.read())
            check(
                "LIVE",
                "GET /ready → 200",
                r.status == 200 and ready_body.get("status") == "ready",
            )

        # 3. Usage
        with urllib.request.urlopen(f"{target_live}/v1/usage", timeout=15) as r:
            check("LIVE", "GET /v1/usage → 200", r.status == 200)

        # 4. Ingest unauthorized check (must be rejected)
        req = urllib.request.Request(
            f"{target_live}/v1/ingest",
            data=json.dumps({"limit": 1}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                check(
                    "LIVE",
                    "POST /v1/ingest without token rejected (401)",
                    False,
                    "expected 401 Unauthorized",
                )
        except urllib.error.HTTPError as err:
            check("LIVE", f"POST /v1/ingest without token rejected ({err.code})", err.code == 401)

        # 5. Ingest dead-letter check
        try:
            with urllib.request.urlopen(f"{target_live}/v1/ingest/dead-letter", timeout=15) as r:
                check("LIVE", "GET /v1/ingest/dead-letter → 200", r.status == 200)
        except urllib.error.HTTPError as err:
            check("LIVE", f"GET /v1/ingest/dead-letter → HTTP {err.code}", err.code in (200, 401))

        # 6. Live Chat (one small query)
        chat_req = urllib.request.Request(
            f"{target_live}/v1/chat",
            data=json.dumps({"message": "ping", "stream": False}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(chat_req, timeout=60) as r:
                chat_resp = json.loads(r.read())
                has_answer = bool(chat_resp.get("answer"))
                check("LIVE", "POST /v1/chat (live model answered)", r.status == 200 and has_answer)
        except Exception as err:
            check("LIVE", "POST /v1/chat", False, f"model call failed: {err}", warn_only=True)

    except Exception as exc:
        check("LIVE", f"Connection to {target_live}", False, str(exc), warn_only=True)

    # -------------------------------------------------------------
    # Summary
    # -------------------------------------------------------------
    total = len(results)
    passed = sum(1 for _, ok in results if ok)
    print("\n" + "=" * 60)
    print(f"Summary: {passed} of {total} checks passed.")
    print("=" * 60)

    for day in ["D06", "D07", "D08", "D09", "D10", "TESTS", "LINT"]:
        missing = [ok for d, ok in results if d == day and not ok]
        if missing:
            print(f"Items requiring attention in {day}: {len(missing)} check(s) failed.")
            return 1

    print("Week 2 Self-Check is COMPLETE and all checks passed! 🚀\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())

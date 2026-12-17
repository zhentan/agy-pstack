#!/usr/bin/env python3
"""3-layer progress reporter, dream-decision logger, and failure-to-eval case scaffolder (stdlib only).

Subcommands:
  record-decision  Append sanitized morning triage decisions to metrics/dream_decisions.jsonl.
  add-case         Scaffold a dev or locked holdout eval case under evals/<skill>/.
  report           Compile Layer A (daily telemetry + hygiene), Layer B (eval_log.tsv curves),
                   and Layer C (optional benchmarks/results summaries) into reports/YYYY-Www.md.
"""

from __future__ import annotations

import argparse
import csv
import importlib.util
import json
import os
import re
import stat
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

DEFAULT_PROJECTS_ROOT = Path.home() / "Projects"
DEFAULT_MEMORY_DIR = Path(
    os.environ.get("PSTACK_MEMORY_DIR", str(DEFAULT_PROJECTS_ROOT / ".pstack-evolve" / "memory"))
)
DEFAULT_RULE_PATH = Path.home() / ".gemini" / "config" / "rules" / "pstack-memory.md"
DEFAULT_GRADER_TEMPLATE = Path(__file__).resolve().parents[3] / "schema" / "templates" / "eval-grader-template.md"
DREAM_SCAN_PATH = Path(__file__).resolve().parents[2] / "dream" / "scripts" / "dream_scan.py"

VALID_ACTIONS = frozenset({"approve", "reject", "benchmark", "prune"})
VALID_CATEGORIES = frozenset({"MEMORY_FACT", "TASTE_RULE", "SKILL_PATCH", "NEW_SKILL", "PRUNE_CANDIDATE"})
VALID_SPLITS = frozenset({"dev", "holdout"})
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

CORE_MEMORY_FILES = ("README.md", "me.md", "voice.md", "facts.md", "decisions.md", "taste.md")
MEMORY_FILE_LINE_CAP = 80
POINTER_RULE_BYTE_CAP = 500


_CACHED_REDACTOR = None


def _redact(text: str) -> str:
    global _CACHED_REDACTOR
    if _CACHED_REDACTOR is None and DREAM_SCAN_PATH.is_file():
        spec = importlib.util.spec_from_file_location("_pstack_dream_scan_redactor", str(DREAM_SCAN_PATH))
        if spec and spec.loader:
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            _CACHED_REDACTOR = mod.redact_secrets
    if _CACHED_REDACTOR is not None:
        return _CACHED_REDACTOR(text)
    cleaned = re.sub(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----", "[REDACTED]", text)
    cleaned = re.sub(r"\bsk-(?:proj-|ant-|live-|test-)?[A-Za-z0-9_-]{16,}\b", "[REDACTED]", cleaned)
    cleaned = re.sub(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b", "[REDACTED]", cleaned)
    cleaned = re.sub(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b", "[REDACTED]", cleaned)
    cleaned = re.sub(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{12,}", "[REDACTED]", cleaned)
    cleaned = re.sub(r"(https?://[^/\s:@]+:)[^@\s/]+(@)", r"\1[REDACTED]\2", cleaned)
    cleaned = re.sub(r'(?i)(["\']?(?:password|secret|api[_-]?key|token)["\']?\s*[:=]\s*)"[^"\n]*"', r'\1"[REDACTED]"', cleaned)
    cleaned = re.sub(r'(?i)(\b(?:password|secret|api[_-]?key|token)\s*[:=]\s*)[^\s"\'`,;]+', r"\1[REDACTED]", cleaned)
    return cleaned


def _reject_symlink_ancestors(path: Path) -> None:
    expanded = Path(os.path.abspath(os.path.expanduser(path)))
    cur = Path(expanded.anchor)
    for part in expanded.parts[1:]:
        cur = cur / part
        try:
            st = os.lstat(cur)
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(st.st_mode):
            raise ValueError(f"refusing symlink: {cur}")


def _write_text_nofollow(dest: Path, text: str, mode: int = 0o644) -> None:
    _reject_symlink_ancestors(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    _reject_symlink_ancestors(dest)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dest.name}.tmp-", dir=str(dest.parent))
    tmp_path = Path(tmp_name)
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, dest)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def _append_line_nofollow(dest: Path, line: str) -> None:
    _reject_symlink_ancestors(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    _reject_symlink_ancestors(dest)
    o_nofollow = getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_APPEND | o_nofollow, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as fh:
        fh.write(line)


def _reject_symlink_chain(root: Path, rel_parts: tuple[str, ...]) -> Path:
    if root.is_symlink():
        raise ValueError(f"refusing symlink root: {root}")
    cur = root
    for part in rel_parts:
        if part in ("", ".", "..") or "/" in part or "\\" in part or "\x00" in part:
            raise ValueError(f"invalid path component: {part!r}")
        cur = cur / part
        try:
            st = os.lstat(cur)
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(st.st_mode):
            raise ValueError(f"refusing symlink: {cur}")
    return cur


def _validate_slug(value: str, label: str) -> str:
    val = value.strip()
    if not SLUG_RE.match(val) or ".." in val:
        raise ValueError(f"invalid {label} slug {value!r} (expected lowercase [a-z0-9._-])")
    return val


def record_decision(
    memory_dir: Path,
    *,
    date: str,
    proposal_id: str,
    category: str,
    action: str,
    reason: str = "",
) -> dict[str, Any]:
    """Append one sanitized proposal decision to <memory-dir>/metrics/dream_decisions.jsonl."""
    if not DATE_RE.match(date.strip()):
        raise ValueError(f"invalid date {date!r} (expected YYYY-MM-DD)")
    act = action.strip().lower()
    if act not in VALID_ACTIONS:
        raise ValueError(f"invalid action {action!r}; expected one of {sorted(VALID_ACTIONS)}")
    cat = category.strip().upper()
    if cat not in VALID_CATEGORIES:
        raise ValueError(f"invalid category {category!r}; expected one of {sorted(VALID_CATEGORIES)}")
    pid = proposal_id.strip()
    if not pid or len(pid) > 32:
        raise ValueError(f"invalid proposal_id: {proposal_id!r}")

    log_path = _reject_symlink_chain(memory_dir, ("metrics", "dream_decisions.jsonl"))
    row = {
        "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "date": date.strip(),
        "proposal_id": pid,
        "category": cat,
        "action": act,
        "reason": _redact(" ".join(reason.split()))[:200],
    }
    _append_line_nofollow(log_path, json.dumps(row, sort_keys=True) + "\n")
    return row


def add_eval_case(
    memory_dir: Path,
    *,
    skill: str,
    case_id: str,
    split: str,
    input_text: str,
    expected_text: str = "",
    force: bool = False,
    grader_template: Path = DEFAULT_GRADER_TEMPLATE,
) -> Path:
    """Scaffold a dev or locked holdout eval case under <memory-dir>/evals/<skill>/."""
    skill_slug = _validate_slug(skill, "skill")
    case_slug = _validate_slug(case_id, "case_id")
    sp = split.strip().lower()
    if sp not in VALID_SPLITS:
        raise ValueError(f"invalid split {split!r}; expected 'dev' or 'holdout'")
    if not input_text.strip():
        raise ValueError("input_text must be non-empty")

    subdir = "cases" if sp == "dev" else "holdout_cases"
    skill_dir = _reject_symlink_chain(memory_dir, ("evals", skill_slug))
    case_dir = _reject_symlink_chain(memory_dir, ("evals", skill_slug, subdir, case_slug))
    if case_dir.exists() and not force:
        raise FileExistsError(f"eval case already exists: {case_dir} (pass --force to overwrite)")

    case_dir.mkdir(parents=True, exist_ok=True)
    _write_text_nofollow(case_dir / "input.md", _redact(input_text.rstrip()) + "\n")
    if expected_text.strip():
        _write_text_nofollow(case_dir / "expected.md", _redact(expected_text.rstrip()) + "\n")

    grader_path = skill_dir / "grader.md"
    if not grader_path.exists() and not grader_path.is_symlink():
        if grader_template.is_file():
            _write_text_nofollow(grader_path, grader_template.read_text(encoding="utf-8"))
        else:
            _write_text_nofollow(
                grader_path, "# Binary Eval Grader Rubric\n\nReturn JSON `{checks: [{id, pass, reason}]}`.\n"
            )
    return case_dir


def _read_jsonl(path: Path) -> tuple[list[dict[str, Any]], int]:
    rows: list[dict[str, Any]] = []
    malformed = 0
    if not path.is_file() or path.is_symlink():
        return rows, malformed
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        s = raw.strip()
        if not s:
            continue
        try:
            obj = json.loads(s)
        except json.JSONDecodeError:
            malformed += 1
            continue
        if isinstance(obj, dict):
            rows.append(obj)
        else:
            malformed += 1
    return rows, malformed


def _parse_date(val: Any) -> datetime | None:
    if not isinstance(val, str) or len(val) < 10:
        return None
    try:
        return datetime.strptime(val[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _safe_int(val: Any) -> int:
    if isinstance(val, bool) or val is None:
        return 0
    try:
        return int(val)
    except (ValueError, TypeError):
        return 0


def _window_friction(rows: list[dict[str, Any]]) -> dict[str, Any]:
    convs = sum(_safe_int(r.get("conversations_scanned", 0)) for r in rows)
    corr = sum(_safe_int(r.get("corrections", 0)) for r in rows)
    retries = sum(_safe_int(r.get("retry_loops", 0)) for r in rows)
    spikes = sum(_safe_int(r.get("audit_spikes", 0)) for r in rows)
    errors = sum(_safe_int(r.get("tool_errors", 0)) for r in rows)
    friction_total = corr + retries + spikes
    rate = (friction_total / convs) if convs > 0 else None
    return {
        "days": len({str(r.get("date", ""))[:10] for r in rows if r.get("date")}),
        "conversations": convs,
        "corrections": corr,
        "retry_loops": retries,
        "tool_errors": errors,
        "audit_spikes": spikes,
        "friction_per_conv": round(rate, 3) if rate is not None else None,
    }


def _inspect_memory_hygiene(memory_dir: Path, rule_path: Path | None) -> dict[str, Any]:
    file_lines: dict[str, int] = {}
    bloat_violations: list[str] = []
    for name in CORE_MEMORY_FILES:
        p = memory_dir / name
        if p.is_file() and not p.is_symlink():
            cnt = len(p.read_text(encoding="utf-8", errors="replace").splitlines())
            file_lines[name] = cnt
            if cnt > MEMORY_FILE_LINE_CAP:
                bloat_violations.append(f"{name}: {cnt} lines (> {MEMORY_FILE_LINE_CAP})")

    projects_dir = memory_dir / "projects"
    if projects_dir.is_dir() and not projects_dir.is_symlink():
        for p in sorted(projects_dir.glob("*.md")):
            if p.is_file() and not p.is_symlink():
                cnt = len(p.read_text(encoding="utf-8", errors="replace").splitlines())
                file_lines[f"projects/{p.name}"] = cnt
                if cnt > MEMORY_FILE_LINE_CAP:
                    bloat_violations.append(f"projects/{p.name}: {cnt} lines (> {MEMORY_FILE_LINE_CAP})")

    rule_bytes: int | None = None
    if rule_path is not None and rule_path.is_file() and not rule_path.is_symlink():
        rule_bytes = rule_path.stat().st_size
        if rule_bytes > POINTER_RULE_BYTE_CAP:
            bloat_violations.append(f"pointer rule: {rule_bytes} B (> {POINTER_RULE_BYTE_CAP} B)")

    return {
        "file_lines": file_lines,
        "rule_bytes": rule_bytes,
        "bloat_violations": bloat_violations,
    }


def _inspect_eval_curves(memory_dir: Path) -> list[dict[str, Any]]:
    curves: list[dict[str, Any]] = []
    evals_dir = memory_dir / "evals"
    if not evals_dir.is_dir() or evals_dir.is_symlink():
        return curves
    for sdir in sorted(evals_dir.iterdir()):
        if not sdir.is_dir() or sdir.is_symlink():
            continue
        tsv = sdir / "eval_log.tsv"
        if not tsv.is_file() or tsv.is_symlink():
            continue
        with open(tsv, "r", encoding="utf-8", errors="replace", newline="") as fh:
            reader = csv.DictReader(fh, delimiter="\t")
            rows = list(reader)
        if not rows:
            continue
        baseline_dev: float | None = None
        current_dev: float | None = None
        net_bytes = 0
        kept_iters = 0
        reverted_iters = 0
        overfit_warning = False
        holdout_note = ""
        holdout_delta: float | None = None

        for r in rows:
            dec = str(r.get("decision") or "").upper()
            it = str(r.get("iter") or "").lower()
            try:
                rate = float(r.get("dev_pass_rate")) if r.get("dev_pass_rate") not in (None, "", "-") else None
            except ValueError:
                rate = None
            try:
                bdelta = int(r.get("bytes_delta")) if r.get("bytes_delta") not in (None, "", "-") else 0
            except ValueError:
                bdelta = 0

            if it == "holdout" or "OVERFIT" in dec or dec.startswith("HOLDOUT"):
                if "OVERFIT" in dec:
                    overfit_warning = True
                holdout_note = str(r.get("reason") or dec)
                m = re.search(r"([0-9.]+)\s*->\s*([0-9.]+)", holdout_note)
                if m:
                    holdout_delta = round(float(m.group(2)) - float(m.group(1)), 4)
                continue

            if dec == "BASELINE":
                baseline_dev = rate
                current_dev = rate
                overfit_warning = False
                holdout_note = ""
                holdout_delta = None
            elif dec.startswith("KEEP"):
                kept_iters += 1
                current_dev = rate if rate is not None else current_dev
                net_bytes += bdelta
            elif dec.startswith("REVERT"):
                reverted_iters += 1

        curves.append(
            {
                "skill": sdir.name,
                "baseline_dev": baseline_dev,
                "current_dev": current_dev,
                "kept_iters": kept_iters,
                "reverted_iters": reverted_iters,
                "net_bytes": net_bytes,
                "overfit_warning": overfit_warning,
                "holdout_delta": holdout_delta,
                "holdout_note": holdout_note,
            }
        )
    return curves


def build_progress_report(
    memory_dir: Path = DEFAULT_MEMORY_DIR,
    *,
    rule_path: Path | None = DEFAULT_RULE_PATH,
    benchmarks_results_dir: Path | None = None,
    now: datetime | None = None,
) -> tuple[dict[str, Any], str]:
    """Build structured 3-layer progress report + Markdown summary with honest verdict banner."""
    ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    today = ref_now.replace(hour=0, minute=0, second=0, microsecond=0)
    recent_start = today - timedelta(days=6)
    prior_start = today - timedelta(days=13)

    tel_rows, tel_malformed = _read_jsonl(memory_dir / "metrics" / "daily_telemetry.jsonl")
    recent_rows: list[dict[str, Any]] = []
    prior_rows: list[dict[str, Any]] = []
    for r in tel_rows:
        dt = _parse_date(r.get("date") or r.get("ts"))
        if dt is None:
            continue
        if recent_start <= dt <= today:
            recent_rows.append(r)
        elif prior_start <= dt < recent_start:
            prior_rows.append(r)

    recent_stats = _window_friction(recent_rows)
    prior_stats = _window_friction(prior_rows)
    friction_delta_pct: float | None = None
    if (
        recent_stats["friction_per_conv"] is not None
        and prior_stats["friction_per_conv"] is not None
        and prior_stats["friction_per_conv"] > 0
    ):
        friction_delta_pct = round(
            ((recent_stats["friction_per_conv"] - prior_stats["friction_per_conv"]) / prior_stats["friction_per_conv"])
            * 100.0,
            1,
        )

    dec_rows, dec_malformed = _read_jsonl(memory_dir / "metrics" / "dream_decisions.jsonl")
    dec_counts = {k: 0 for k in sorted(VALID_ACTIONS)}
    for r in dec_rows:
        act = str(r.get("action") or "").lower()
        if act in dec_counts:
            dec_counts[act] += 1
    total_dec = sum(dec_counts.values())
    acceptance_pct = round(((dec_counts["approve"] + dec_counts["prune"]) / total_dec) * 100.0, 1) if total_dec else None
    prune_pct = round((dec_counts["prune"] / total_dec) * 100.0, 1) if total_dec else None

    hygiene = _inspect_memory_hygiene(memory_dir, rule_path)
    eval_curves = _inspect_eval_curves(memory_dir)

    benchmark_summaries: list[str] = []
    if benchmarks_results_dir and benchmarks_results_dir.is_dir() and not benchmarks_results_dir.is_symlink():
        for sm in sorted(benchmarks_results_dir.glob("*/summary.md")):
            if sm.is_file() and not sm.is_symlink():
                benchmark_summaries.append(str(sm))

    # Verdict computation
    total_days = len({str(r.get("date", ""))[:10] for r in tel_rows if r.get("date")})
    has_overfit = any(c["overfit_warning"] for c in eval_curves)
    has_positive_eval = any(
        (c["holdout_delta"] is not None and c["holdout_delta"] > 0)
        or (
            c["holdout_delta"] is None
            and not c["overfit_warning"]
            and c["kept_iters"] > 0
            and c["baseline_dev"] is not None
            and c["current_dev"] is not None
            and c["current_dev"] > c["baseline_dev"]
        )
        for c in eval_curves
    )
    bloat_violated = bool(hygiene["bloat_violations"])

    if bloat_violated or has_overfit or (friction_delta_pct is not None and friction_delta_pct > 20.0):
        verdict = "REGRESSING (PRUNE)"
    elif total_days < 4 and not eval_curves:
        verdict = "INSUFFICIENT DATA"
    elif (friction_delta_pct is not None and friction_delta_pct <= -10.0) or has_positive_eval:
        verdict = "IMPROVING"
    else:
        verdict = "FLAT (TUNE SIGNAL)"

    iso_year, iso_week, _ = ref_now.isocalendar()
    week_id = f"{iso_year}-W{iso_week:02d}"
    data: dict[str, Any] = {
        "generated_at": ref_now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "week_id": week_id,
        "verdict": verdict,
        "telemetry": {
            "total_days": total_days,
            "malformed_lines": tel_malformed,
            "recent_7d": recent_stats,
            "prior_7d": prior_stats,
            "friction_delta_pct": friction_delta_pct,
        },
        "decisions": {
            "total": total_dec,
            "counts": dec_counts,
            "acceptance_pct": acceptance_pct,
            "prune_pct": prune_pct,
            "malformed_lines": dec_malformed,
        },
        "hygiene": hygiene,
        "eval_curves": eval_curves,
        "benchmark_summaries": benchmark_summaries,
    }

    delta_str = f"{friction_delta_pct:+.1f}%" if friction_delta_pct is not None else "n/a"
    acc_str = f"{acceptance_pct:.1f}%" if acceptance_pct is not None else "n/a"
    prune_str = f"{prune_pct:.1f}%" if prune_pct is not None else "n/a"
    rule_bytes = hygiene["rule_bytes"]
    rule_size_str = f"{rule_bytes} B / {POINTER_RULE_BYTE_CAP} B" if rule_bytes is not None else "not checked"
    bloat_str = ", ".join(hygiene["bloat_violations"]) if hygiene["bloat_violations"] else "0 (clean)"

    lines = [
        f"# `pstack-evolve` Progress Report — {week_id}",
        "",
        f"**Verdict:** `{verdict}` *(generated {data['generated_at']})*",
        "",
        "## Layer A — Real-World Session Friction & Memory Hygiene",
        f"- **Recent 7d:** {recent_stats['conversations']} convs, {recent_stats['corrections']} corrections, "
        f"{recent_stats['retry_loops']} retry loops, {recent_stats['audit_spikes']} audit spikes "
        f"(friction/conv: `{recent_stats['friction_per_conv'] if recent_stats['friction_per_conv'] is not None else 'n/a'}`)",
        f"- **Prior 7d:** {prior_stats['conversations']} convs, {prior_stats['corrections']} corrections, "
        f"{prior_stats['retry_loops']} retry loops, {prior_stats['audit_spikes']} audit spikes "
        f"(friction/conv: `{prior_stats['friction_per_conv'] if prior_stats['friction_per_conv'] is not None else 'n/a'}`)",
        f"- **7d vs Prior-7d Friction Delta:** `{delta_str}`",
        f"- **Dreaming Decisions:** {total_dec} total (acceptance: `{acc_str}`, prune ratio: `{prune_str}`)",
        f"- **Pointer Rule Size:** `{rule_size_str}`",
        f"- **Bloat Violations (`>{MEMORY_FILE_LINE_CAP}` lines or `>{POINTER_RULE_BYTE_CAP} B`):** {bloat_str}",
        "",
        "## Layer B — Eval-Gated Skill Evolution (`eval_log.tsv`)",
    ]
    if not eval_curves:
        lines.append("- _No skill evolution runs recorded yet._")
    else:
        lines.append("| Skill | Baseline Dev | Current Dev | Kept / Reverted | Net Bytes | Holdout / Status |")
        lines.append("|---|---:|---:|---:|---:|---|")
        for c in eval_curves:
            b_str = f"{c['baseline_dev']:.3f}" if c["baseline_dev"] is not None else "-"
            cur_str = f"{c['current_dev']:.3f}" if c["current_dev"] is not None else "-"
            status = "OVERFIT_WARNING: " + c["holdout_note"] if c["overfit_warning"] else (c["holdout_note"] or "ok")
            lines.append(
                f"| `{c['skill']}` | {b_str} | {cur_str} | {c['kept_iters']} / {c['reverted_iters']} | "
                f"`{c['net_bytes']:+d} B` | {status} |"
            )

    lines.extend(["", "## Layer C — Coding-Harness Benchmarks"])
    if not benchmark_summaries:
        lines.append("- _No external benchmark summaries supplied (`--benchmarks-results`)._")
    else:
        for p in benchmark_summaries:
            lines.append(f"- `{p}`")
    lines.append("")
    return data, "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="pstack-evolve decision logger, eval case scaffolder, and progress reporter.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_dec = sub.add_parser("record-decision", help="Append a morning triage decision to metrics/dream_decisions.jsonl.")
    p_dec.add_argument("--memory-dir", type=Path, default=DEFAULT_MEMORY_DIR)
    p_dec.add_argument("--date", required=True, help="Proposal date YYYY-MM-DD.")
    p_dec.add_argument("--proposal-id", required=True)
    p_dec.add_argument("--category", required=True, choices=sorted(VALID_CATEGORIES))
    p_dec.add_argument("--action", required=True, choices=sorted(VALID_ACTIONS))
    p_dec.add_argument("--reason", default="")

    p_case = sub.add_parser("add-case", help="Scaffold a dev or holdout eval case under evals/<skill>/.")
    p_case.add_argument("--memory-dir", type=Path, default=DEFAULT_MEMORY_DIR)
    p_case.add_argument("--skill", required=True)
    p_case.add_argument("--case-id", required=True)
    p_case.add_argument("--split", choices=sorted(VALID_SPLITS), default="dev")
    p_case.add_argument("--input", required=True, dest="input_text")
    p_case.add_argument("--expected", default="", dest="expected_text")
    p_case.add_argument("--force", action="store_true")

    p_rep = sub.add_parser("report", help="Compile the 3-layer progress report.")
    p_rep.add_argument("--memory-dir", type=Path, default=DEFAULT_MEMORY_DIR)
    p_rep.add_argument("--rule-path", type=Path, default=DEFAULT_RULE_PATH)
    p_rep.add_argument("--benchmarks-results", type=Path, default=None)
    p_rep.add_argument("--write", action="store_true", help="Write report to <memory-dir>/reports/YYYY-Www.md.")
    p_rep.add_argument("--out", type=Path, default=None)
    p_rep.add_argument("--json", action="store_true")

    args = parser.parse_args(argv)
    try:
        if args.cmd == "record-decision":
            row = record_decision(
                args.memory_dir,
                date=args.date,
                proposal_id=args.proposal_id,
                category=args.category,
                action=args.action,
                reason=args.reason,
            )
            print(json.dumps(row, indent=2, sort_keys=True))
            return 0

        if args.cmd == "add-case":
            cdir = add_eval_case(
                args.memory_dir,
                skill=args.skill,
                case_id=args.case_id,
                split=args.split,
                input_text=args.input_text,
                expected_text=args.expected_text,
                force=args.force,
            )
            print(json.dumps({"case_dir": str(cdir)}, indent=2))
            return 0

        if args.cmd == "report":
            data, md = build_progress_report(
                args.memory_dir,
                rule_path=args.rule_path,
                benchmarks_results_dir=args.benchmarks_results,
            )
            out_path = args.out
            if out_path is None and args.write:
                out_path = _reject_symlink_chain(args.memory_dir, ("reports", f"{data['week_id']}.md"))
            if out_path is not None:
                _write_text_nofollow(out_path, md)
            if args.json:
                print(json.dumps(data, indent=2, sort_keys=True))
            else:
                print(md, end="")
            return 0
    except (ValueError, OSError, FileExistsError) as exc:
        print(f"evolve_report: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

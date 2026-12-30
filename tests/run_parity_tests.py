"""One-command offline regression & cross-platform scoring parity test suite.

Verifies that Python (`src/scoring_engine.py`), GAS server (`gas/Code.gs`),
GAS frontend (`gas/Index.html`), and optional public Demo (`--public-html`)
produce 100% identical scores, red-flag statuses, food-safety counts,
positive annual cap triggers, strong/weak group taint, and Key_Partners alerts
on the shared fixture (`tests/scoring_parity_cases.json`).

Usage:
    python -B tests/run_parity_tests.py
    python -B tests/run_parity_tests.py --public-html <path/to/docs/index.html>
"""

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = ROOT / "src"
TESTS_DIR = ROOT / "tests"
DEFAULT_FIXTURE = TESTS_DIR / "scoring_parity_cases.json"
GAS_TEST_SCRIPT = TESTS_DIR / "test_gas_parity.js"

if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from scoring_engine import (  # noqa: E402
    classify_group_taint,
    evaluate_brand_events,
    match_blacklisted_partners,
)


def check_python_syntax() -> List[str]:
    """In-memory syntax check for every Python file under src/ (creates zero .pyc files)."""
    errors: List[str] = []
    for py_file in sorted(SRC_DIR.glob("*.py")):
        try:
            source = py_file.read_text(encoding="utf-8")
            compile(source, str(py_file), "exec")
        except SyntaxError as exc:
            errors.append(f"{py_file.name}: {exc}")
    return errors


def run_python_cases(fixture: Dict[str, Any]) -> Dict[str, Dict[str, Dict[str, Any]]]:
    """Evaluate all fixture brands in Python under both STANDARD and STRICT modes."""
    current_year = int(fixture["current_year"])
    weights = dict(fixture["weights"])
    brands = fixture["brands"]
    events = fixture["events"]

    events_by_brand: Dict[str, List[Dict[str, Any]]] = {}
    for ev in events:
        bid = str(ev.get("Brand_ID", "") or "").strip()
        if bid:
            events_by_brand.setdefault(bid, []).append(ev)

    results: Dict[str, Dict[str, Dict[str, Any]]] = {}
    for mode in ("STANDARD", "STRICT"):
        evaluated_rows: List[Dict[str, Any]] = []
        raw_evals: Dict[str, Dict[str, Any]] = {}

        for b in brands:
            bid = str(b["Brand_ID"])
            ev_res = evaluate_brand_events(
                brand_row=b,
                brand_events=events_by_brand.get(bid, []),
                weights=weights,
                current_year=current_year,
                decay_mode=mode,
            )
            raw_evals[bid] = ev_res
            updated = dict(b)
            updated["Current_Score"] = ev_res["final_score"]
            updated["Food_Safety_Count"] = ev_res["fs_total"]
            updated["Red_Flag_Status"] = ev_res["red_flag"]
            updated["Red_Flag_Reason"] = ev_res["red_reason"]
            evaluated_rows.append(updated)

        mode_out: Dict[str, Dict[str, Any]] = {}
        for row in evaluated_rows:
            bid = str(row["Brand_ID"])
            ev_res = raw_evals[bid]
            if row["Red_Flag_Status"] != "BLACKLISTED" and row.get("Status") != "PENDING_BACKFILL":
                taint = classify_group_taint(row, evaluated_rows)
            else:
                taint = {"level": "none", "sources": []}
            partners = match_blacklisted_partners(row, evaluated_rows)

            mode_out[bid] = {
                "final_score": int(ev_res["final_score"]),
                "fs_total": int(ev_res["fs_total"]),
                "red_flag": str(ev_res["red_flag"]),
                "red_reason": str(ev_res["red_reason"]),
                "capped_positive_years": sorted(ev_res["capped_positive_years"].keys()),
                "taint_level": str(taint["level"]),
                "taint_sources": sorted(taint["sources"]),
                "partner_matched": sorted(p["matched_brand"] for p in partners),
            }
        results[mode] = mode_out

    return results


def assert_domain_invariants(py_results: Dict[str, Dict[str, Dict[str, Any]]]) -> List[str]:
    """Assert key business-rule expectations on the Python reference outputs."""
    errors: List[str] = []
    std = py_results["STANDARD"]
    strict = py_results["STRICT"]

    def check(cond: bool, msg: str) -> None:
        if not cond:
            errors.append(msg)

    # 1. Pure time decay vs STRICT
    # STANDARD: 60 + 10*1*1.0 - 10*1.2*0.6 - 10*1*0.3 + 10*1*0.3 = 60 + 10 - 7.2 - 3 + 3 = 62.8 -> 63
    # STRICT:   60 + 10 - 12 - 10 + 10 = 58
    check(std["B_DECAY"]["final_score"] == 63, f"B_DECAY STANDARD score expected 63, got {std['B_DECAY']['final_score']}")
    check(strict["B_DECAY"]["final_score"] == 58, f"B_DECAY STRICT score expected 58, got {strict['B_DECAY']['final_score']}")

    # 2. Recidivism reset vs exempt 高層-爭議言論
    # 環境破壞: -20*1.0*1.0 (recidivist reset!) + -10*1.0*1.0 = -30
    # 高層-爭議言論 (weight 0.5, exempt): -8*0.5*0.3 (-1.2) + -4*0.5*1.0 (-2.0) = -3.2
    # STANDARD: 60 - 30 - 3.2 = 26.8 -> 27; never blacklisted
    check(std["B_RECIDIVIST"]["final_score"] == 27, f"B_RECIDIVIST STANDARD score expected 27, got {std['B_RECIDIVIST']['final_score']}")
    check(std["B_RECIDIVIST"]["red_flag"] == "NORMAL", f"B_RECIDIVIST should stay NORMAL, got {std['B_RECIDIVIST']['red_flag']}")

    # 3. Annual positive cap (+25 for 2025, +10 for 2024, -35 uncapped negatives => 60 + 35 - 35 = 60)
    check(std["B_POS_CAP"]["final_score"] == 60, f"B_POS_CAP STANDARD score expected 60, got {std['B_POS_CAP']['final_score']}")
    check(std["B_POS_CAP"]["capped_positive_years"] == ["2025"], f"B_POS_CAP capped years expected ['2025'], got {std['B_POS_CAP']['capped_positive_years']}")

    # 4. Food safety intentional & supplier red flags vs PROBATION
    check(std["B_FS_INTENTIONAL"]["red_flag"] == "BLACKLISTED", "B_FS_INTENTIONAL STANDARD must be BLACKLISTED")
    check(strict["B_FS_INTENTIONAL"]["red_flag"] == "BLACKLISTED", "B_FS_INTENTIONAL STRICT must be BLACKLISTED")
    check(std["B_FS_INTENTIONAL_OLD"]["red_flag"] == "PROBATION", "B_FS_INTENTIONAL_OLD STANDARD must be PROBATION")
    check(strict["B_FS_INTENTIONAL_OLD"]["red_flag"] == "BLACKLISTED", "B_FS_INTENTIONAL_OLD STRICT must be BLACKLISTED")
    check(std["B_FS_SUPPLIER_RECENT"]["red_flag"] == "BLACKLISTED", "B_FS_SUPPLIER_RECENT STANDARD must be BLACKLISTED")
    check(std["B_FS_SUPPLIER_OLD"]["red_flag"] == "PROBATION", "B_FS_SUPPLIER_OLD STANDARD must be PROBATION")
    check(strict["B_FS_SUPPLIER_OLD"]["red_flag"] == "BLACKLISTED", "B_FS_SUPPLIER_OLD STRICT must be BLACKLISTED")

    # 5. Privacy negligence red flags + non-misclassification of 隱私-故意盜賣 + legacy compat
    check(std["B_PRIVACY_RECENT"]["red_flag"] == "BLACKLISTED", "B_PRIVACY_RECENT STANDARD must be BLACKLISTED")
    check(std["B_PRIVACY_RECENT"]["fs_total"] == 0, f"B_PRIVACY_RECENT fs_total must be 0, got {std['B_PRIVACY_RECENT']['fs_total']}")
    check(std["B_PRIVACY_OLD_LEGACY"]["red_flag"] == "PROBATION", "B_PRIVACY_OLD_LEGACY STANDARD must be PROBATION")
    check(strict["B_PRIVACY_OLD_LEGACY"]["red_flag"] == "BLACKLISTED", "B_PRIVACY_OLD_LEGACY STRICT must be BLACKLISTED")
    check(std["B_PRIVACY_OLD_LEGACY"]["fs_total"] == 0, f"B_PRIVACY_OLD_LEGACY fs_total must be 0 (隱私-故意盜賣 must not count as food safety), got {std['B_PRIVACY_OLD_LEGACY']['fs_total']}")

    # 6. Owner_Changed_Year & [前經營團隊紀錄] exclusion from recent-5 red flag
    check(std["B_OWNER_CHANGE"]["red_flag"] == "PROBATION", f"B_OWNER_CHANGE STANDARD expected PROBATION, got {std['B_OWNER_CHANGE']['red_flag']}")
    check(strict["B_OWNER_CHANGE"]["red_flag"] == "BLACKLISTED", f"B_OWNER_CHANGE STRICT expected BLACKLISTED, got {strict['B_OWNER_CHANGE']['red_flag']}")

    # 7. Manual blacklist + strong/weak group taint + Key_Partners
    check(std["B_MANUAL_BL"]["red_flag"] == "BLACKLISTED" and std["B_MANUAL_BL"]["final_score"] == 60, "B_MANUAL_BL must stay BLACKLISTED with score 60")
    check(std["B_GROUP_STRONG"]["taint_level"] == "strong" and std["B_GROUP_STRONG"]["taint_sources"] == ["AlphaManualBL"], f"B_GROUP_STRONG taint mismatch: {std['B_GROUP_STRONG']}")
    check(std["B_GROUP_WEAK"]["taint_level"] == "weak" and std["B_GROUP_WEAK"]["taint_sources"] == ["AlphaManualBL"], f"B_GROUP_WEAK taint mismatch: {std['B_GROUP_WEAK']}")
    check(std["B_GROUP_WEAK"]["partner_matched"] == ["AlphaManualBL"], f"B_GROUP_WEAK partner_matched mismatch: {std['B_GROUP_WEAK']}")
    check(std["B_GROUP_WEAK"]["final_score"] == 75, f"B_GROUP_WEAK partner alert must not deduct score (expected 75, got {std['B_GROUP_WEAK']['final_score']})")

    return errors


def compare_engine_outputs(
    engine_name: str,
    py_results: Dict[str, Dict[str, Dict[str, Any]]],
    other_results: Dict[str, Dict[str, Dict[str, Any]]],
    fields: List[str],
) -> List[str]:
    """Compare every brand & mode field-by-field against Python reference."""
    diffs: List[str] = []
    for mode in ("STANDARD", "STRICT"):
        py_mode = py_results[mode]
        other_mode = other_results.get(mode, {})
        for bid, py_row in py_mode.items():
            if bid not in other_mode:
                diffs.append(f"[{engine_name}][{mode}][{bid}] missing brand in output")
                continue
            other_row = other_mode[bid]
            for f in fields:
                if py_row[f] != other_row.get(f):
                    diffs.append(
                        f"[{engine_name}][{mode}][{bid}].{f}: python={py_row[f]!r} != {engine_name}={other_row.get(f)!r}"
                    )
    return diffs


def main() -> int:
    parser = argparse.ArgumentParser(description="Run cross-platform scoring parity tests.")
    parser.add_argument("--fixture", default=str(DEFAULT_FIXTURE), help="Path to JSON fixture file")
    parser.add_argument("--public-html", default=None, help="Optional path to public template docs/index.html")
    args = parser.parse_args()

    fixture_path = Path(args.fixture).resolve()
    fixture = json.loads(fixture_path.read_text(encoding="utf-8"))

    # Step 1: Python syntax check
    syntax_errors = check_python_syntax()
    if syntax_errors:
        print("[FAIL] Python syntax check errors:")
        for e in syntax_errors:
            print("  -", e)
        return 1
    print(f"[PASS] Python syntax check ({len(list(SRC_DIR.glob('*.py')))} files)")

    # Step 2: Python scoring engine + domain invariants
    py_results = run_python_cases(fixture)
    inv_errors = assert_domain_invariants(py_results)
    if inv_errors:
        print("[FAIL] Python domain invariant errors:")
        for e in inv_errors:
            print("  -", e)
        return 1
    print(f"[PASS] Python scoring invariants ({len(fixture['brands'])} brands x 2 modes)")

    # Step 3: Run Node.js GAS & UI verifier
    cmd = ["node", str(GAS_TEST_SCRIPT), "--fixture", str(fixture_path)]
    if args.public_html:
        cmd.extend(["--public-html", str(Path(args.public_html).resolve())])

    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8")
    if proc.returncode != 0:
        print("[FAIL] Node.js verifier failed:")
        print(proc.stderr or proc.stdout)
        return 1

    js_report = json.loads(proc.stdout)

    # Step 4: GAS static guardrails
    static_res = js_report.get("staticChecks", {})
    if not static_res.get("passed"):
        print("[FAIL] GAS static guardrail checks failed:")
        for e in static_res.get("failures", []):
            print("  -", e)
        return 1
    print("[PASS] GAS static guardrails (no .map(, no backticks, minimal OAuth scope)")

    # Step 4b: Unread NEW notification checks
    unread_checks = js_report.get("unreadChecks", {})
    unread_failures: List[str] = []
    for target_name, res in unread_checks.items():
        if not res.get("passed"):
            unread_failures.extend(res.get("failures", [f"{target_name}: unread check failed"]))
    if unread_failures:
        print("[FAIL] Unread NEW notification checks failed:")
        for e in unread_failures:
            print("  -", e)
        return 1
    if unread_checks:
        print(f"[PASS] Unread NEW notification checks ({', '.join(unread_checks.keys())})")

    # Step 5: Cross-engine parity comparisons
    all_diffs: List[str] = []
    core_fields = ["final_score", "fs_total", "red_flag"]
    ui_fields = [
        "final_score",
        "fs_total",
        "red_flag",
        "capped_positive_years",
        "taint_level",
        "taint_sources",
        "partner_matched",
    ]

    engines = js_report.get("engines", {})
    all_diffs.extend(compare_engine_outputs("gas_code_gs", py_results, engines["gas_code_gs"], core_fields))
    all_diffs.extend(compare_engine_outputs("gas_index_html", py_results, engines["gas_index_html"], ui_fields))
    if "public_docs_html" in engines:
        all_diffs.extend(compare_engine_outputs("public_docs_html", py_results, engines["public_docs_html"], ui_fields))

    if all_diffs:
        print(f"[FAIL] Cross-platform parity drift detected ({len(all_diffs)} mismatches):")
        for d in all_diffs:
            print("  -", d)
        return 1

    checked_engines = ["src/scoring_engine.py", "gas/Code.gs", "gas/Index.html"]
    if "public_docs_html" in engines:
        checked_engines.append(f"public({Path(args.public_html).name})")
    print(f"[PASS] 100% cross-platform parity across: {', '.join(checked_engines)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

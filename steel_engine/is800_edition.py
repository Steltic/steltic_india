"""Resolve the edition recorded in a design configuration or calculation package."""
import math
import json
from pathlib import Path


def design_edition(cfg):
    # Saved models predating the fourth revision did not store an edition.
    edition = str((cfg or {}).get("is800_edition", "2007")).strip()
    if edition not in ("2007", "2026"):
        raise ValueError("is800_edition must be '2007' or '2026'")
    return edition


def apply_job_edition(cfg, job_dir):
    """Use the model, the unit or parent job record, then the historical default."""
    root = Path(job_dir)
    path = root / "is800_basis.json"
    if not path.exists() and root.parent.name == "units":
        path = root.parent.parent / "is800_basis.json"
    if "is800_edition" not in cfg and path.is_file():
        with path.open(encoding="utf-8") as source:
            saved = json.load(source)
        if not isinstance(saved, dict) or "is800_edition" not in saved:
            raise ValueError("is800_basis.json must identify the job's IS 800 edition.")
        cfg["is800_edition"] = design_edition(saved)
    return design_edition(cfg)


def corrugated_web(spec):
    return bool(spec.get("corrugated_web") or
                any("corrugat" in str(spec.get(key, "")).lower() for key in ("type", "web_type", "web_profile")))


MEMBER_CLAUSE = "IS 800:2026 10.8–10.9, 13–16"
REVIEW = ("Fourth-revision review is open for the frame analysis under 11.7, connection limit states outside "
          "the implemented base and seismic checks, and applicable fire, temperature and fabrication provisions. "
          "Calculations labelled IS 800:2007 are reference calculations for that edition.")


def second_order_method(lambda_cr, lambda_p, *, clad, includes_cladding_stiffness):
    """Required treatment for one loading case, using the two frame groups of 11.7.1."""
    if (not isinstance(clad, bool) or not isinstance(includes_cladding_stiffness, bool)
            or not all(isinstance(x, (int, float)) and math.isfinite(x) and x > 0 for x in (lambda_cr, lambda_p))):
        return {"found": False, "cite": "IS 800:2026 11.6–11.7",
                "reason": "Declare cladding, stiffness assumptions, and both positive load factors."}
    simple, amplified = (10, 4.6) if clad and not includes_cladding_stiffness else (20, 5.75)
    ratio = lambda_cr/lambda_p
    if ratio >= simple:
        method = "first-order permitted"
    elif ratio >= amplified:
        method = "amplification or second-order analysis"
    else:
        method = "second-order analysis required"
    return dict(found=True, ratio=ratio, method=method, cite="IS 800:2026 11.7.1–11.7.3")


def analysis_review(cfg, combinations):
    """Expose per-combination stability evidence independently of the OpenSees transformation label."""
    basis = cfg.get("is800_second_order") or {}
    factors = basis.get("load_factors_by_combo") or {}
    missing = []
    rows = {}
    for case in combinations:
        label = case.get("label") if isinstance(case, dict) else case[0]
        item = factors.get(label) or {}
        row = second_order_method(item.get("lambda_cr"), item.get("lambda_p"), clad=basis.get("clad"),
                                  includes_cladding_stiffness=basis.get("includes_cladding_stiffness"))
        if row["found"]:
            rows[label] = row
        else:
            missing.append(label)
    return {"stability": {"cite": "IS 800:2026 11.7", "by_combination": rows, "missing": missing},
            "fire": {"cite": "IS 800:2026 10.3, Table 4 and 22",
                     "imposed_factor_storage": 1.0, "imposed_factor_other": 0.5,
                     "status": "Check restrained expansion and temperature-dependent material strength/stiffness."},
            "temperature": {"cite": "IS 800:2026 10.5", "status": "Check site temperature range, restraint and differential exposure."}}

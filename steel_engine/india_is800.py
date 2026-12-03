"""IS 800:2007 helpers for India HR design: member capacities (WP2.3), SMF SCWB/panel zone, connection worksheets.

Grounded on local India RAG / corpus equations (IS_800_2007 pages 40–41, §12.11).
Never invent capacities: when required inputs are missing, return found:false with
required_inputs listed. Clause citations travel with every result.
"""
from __future__ import annotations

import math
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

# Table 7 — Imperfection Factor α (Clauses 7.1.1 and 7.1.2.1) — corpus page_041
IMPERFECTION_ALPHA = {
    "a": 0.21,
    "b": 0.34,
    "c": 0.49,
    "d": 0.76,
}

E_DEFAULT_MPA = 2.0e5  # IS 800 commonly 2×10^5 MPa
GAMMA_M0_DEFAULT = 1.10  # Table 5

# Required inputs for honest found:false stubs
SCWB_REQUIRED = [
    "column_Mp_above_Nmm (or Zx_col_above_mm3 + fy_MPa)",
    "column_Mp_below_Nmm (or Zx_col_below_mm3 + fy_MPa)",
    "beam_Mp_list_Nmm (or Zx_beam_mm3 list + fy_MPa)",
]
PANEL_ZONE_REQUIRED = [
    "column_d_mm", "column_tw_mm", "column_bf_mm", "column_tf_mm",
    "beam_d_mm", "V_design_N (or Mp_beam_Nmm + L_beam_clear_mm for 12.11.2.2 shear)",
    "fy_col_MPa", "gamma_m0",
]
CONN_COMPONENT_REQUIRED = {
    "gusset": ["demand_N", "capacity_N (from RAG: Whitmore/block shear/yield)", "cited"],
    "bolts": ["demand_N", "capacity_N (from RAG: n×bolt shear/bearing/slip)", "cited"],
    "welds": ["demand_N", "capacity_N (from RAG: throat×fu×length)", "cited"],
}


def alpha_for_class(buckling_class: str) -> Dict[str, Any]:
    """Table 7 α for buckling class a/b/c/d."""
    key = (buckling_class or "").strip().lower()
    if key not in IMPERFECTION_ALPHA:
        return {
            "found": False,
            "alpha": None,
            "buckling_class": buckling_class,
            "cite": "IS 800:2007 Table 7",
            "required_inputs": ["buckling_class in {a,b,c,d}"],
            "note": "Unknown buckling class — retrieve Table 10 classification or supply a/b/c/d",
        }
    return {
        "found": True,
        "alpha": IMPERFECTION_ALPHA[key],
        "buckling_class": key,
        "cite": "IS 800:2007 Table 7 (Clauses 7.1.1, 7.1.2.1)",
    }


def infer_buckling_class_rolled_I(
    h_mm: Optional[float],
    bf_mm: Optional[float],
    tf_mm: Optional[float],
    axis: str = "y",
) -> Dict[str, Any]:
    """Conservative Table 10-ish class for hot-rolled I/H about major (z) or minor (y).

    When geometry is incomplete → found:false (do not invent class).
    Default preference when borderline: more severe class (higher α).
    """
    if not h_mm or not bf_mm or h_mm <= 0 or bf_mm <= 0:
        return {
            "found": False,
            "buckling_class": None,
            "cite": "IS 800:2007 Table 10",
            "required_inputs": ["h_mm", "bf_mm", "tf_mm", "axis"],
            "note": "Cannot classify buckling class without section geometry",
        }
    ratio = float(h_mm) / float(bf_mm)
    tf = float(tf_mm or 0.0)
    ax = (axis or "y").lower()
    # Simplified Table 10 for rolled I-sections (tf ≤ 100 mm typical building stock)
    if ratio > 1.2:
        if ax in ("z", "major", "xx", "x"):
            cls = "a" if tf <= 40 else "b"
        else:
            cls = "b"
    else:
        if ax in ("z", "major", "xx", "x"):
            cls = "b"
        else:
            cls = "c"  # minor axis, stocky flanges — curve c
    return {
        "found": True,
        "buckling_class": cls,
        "h_over_bf": round(ratio, 3),
        "axis": ax,
        "cite": "IS 800:2007 Table 10 (simplified rolled I; verify tf band)",
        "note": "Agent should confirm Table 10 row for the exact section",
    }


def non_dimensional_slenderness(
    KL_mm: float,
    r_mm: float,
    fy_MPa: float,
    E_MPa: float = E_DEFAULT_MPA,
) -> Dict[str, Any]:
    """λ = (KL/r)/π · √(fy/E)  — IS 800 §7.1.2.1."""
    if not KL_mm or not r_mm or r_mm <= 0 or not fy_MPa or not E_MPa or E_MPa <= 0:
        return {
            "found": False,
            "lambda": None,
            "cite": "IS 800:2007 §7.1.2.1",
            "required_inputs": ["KL_mm", "r_mm", "fy_MPa", "E_MPa"],
        }
    KL_r = float(KL_mm) / float(r_mm)
    lam = (KL_r / math.pi) * math.sqrt(float(fy_MPa) / float(E_MPa))
    return {
        "found": True,
        "lambda": lam,
        "KL_over_r": KL_r,
        "fy_MPa": float(fy_MPa),
        "E_MPa": float(E_MPa),
        "cite": "IS 800:2007 §7.1.2.1  λ = (KL/r)/π · √(fy/E)",
    }


def chi_reduction(
    lam: float,
    alpha: float,
) -> Dict[str, Any]:
    """χ from φ = 0.5[1+α(λ−0.2)+λ²], χ = 1/(φ+√(φ²−λ²)) ≤ 1."""
    if lam is None or alpha is None:
        return {
            "found": False,
            "chi": None,
            "phi": None,
            "cite": "IS 800:2007 §7.1.2.1",
            "required_inputs": ["lambda", "alpha (Table 7)"],
        }
    lam = float(lam)
    alpha = float(alpha)
    if lam < 0:
        return {"found": False, "chi": None, "cite": "IS 800:2007 §7.1.2.1",
                "note": "λ must be ≥ 0"}
    phi = 0.5 * (1.0 + alpha * (lam - 0.2) + lam * lam)
    disc = phi * phi - lam * lam
    if disc < 0:
        # numerical guard — clamp
        disc = 0.0
    chi = 1.0 / (phi + math.sqrt(disc))
    if chi > 1.0:
        chi = 1.0
    return {
        "found": True,
        "chi": chi,
        "phi": phi,
        "lambda": lam,
        "alpha": alpha,
        "cite": "IS 800:2007 §7.1.2.1  φ=0.5[1+α(λ−0.2)+λ²]; χ=1/(φ+√(φ²−λ²))",
    }


def design_compressive_strength(
    A_mm2: float,
    fy_MPa: float,
    KL_mm: float,
    r_mm: float,
    buckling_class: Optional[str] = None,
    gamma_m0: float = GAMMA_M0_DEFAULT,
    E_MPa: float = E_DEFAULT_MPA,
    K: float = 1.0,
) -> Dict[str, Any]:
    """Pd = Ae · fcd with fcd = χ fy / γm0  — IS 800 §7.1.2 / §7.1.2.1.

    KL_mm may already include K, or pass bare L with K factor (multiplied here).
    Missing geometry / class → found:false (no silent A·fy/γm0 invention as 'with χ').
    """
    missing = []
    if not A_mm2 or A_mm2 <= 0:
        missing.append("A_mm2")
    if not fy_MPa or fy_MPa <= 0:
        missing.append("fy_MPa")
    if not KL_mm or KL_mm <= 0:
        missing.append("KL_mm (or L_mm with K)")
    if not r_mm or r_mm <= 0:
        missing.append("r_mm (governing radius of gyration)")
    if missing:
        return {
            "found": False,
            "Pd_N": None,
            "chi": None,
            "cite": "IS 800:2007 §7.1.2 / §7.1.2.1",
            "required_inputs": missing,
            "note": "Cannot compute χ-reduced Pd without listed inputs",
        }

    if not buckling_class:
        return {
            "found": False, "Pd_N": None, "chi": None, "cite": "IS 800:2007 Table 10",
            "required_inputs": ["buckling_class from Table 10 (use buckling_class()/buckling_class_for_section())"],
            "note": "No silent default class (HR800-19)",
        }
    ares = alpha_for_class(buckling_class)
    if not ares["found"]:
        return {
            "found": False,
            "Pd_N": None,
            "chi": None,
            "cite": ares["cite"],
            "required_inputs": ares.get("required_inputs"),
            "note": ares.get("note"),
        }

    KL_eff = float(KL_mm) * float(K if K else 1.0)
    # If caller already baked K into KL_mm, pass K=1.0 (default).
    nres = non_dimensional_slenderness(KL_eff, r_mm, fy_MPa, E_MPa)
    cres = chi_reduction(nres["lambda"], ares["alpha"])
    chi = cres["chi"]
    fcd = chi * float(fy_MPa) / float(gamma_m0)
    fcd_cap = float(fy_MPa) / float(gamma_m0)
    if fcd > fcd_cap:
        fcd = fcd_cap
    Pd = float(A_mm2) * fcd  # N (mm²·MPa = N)
    return {
        "found": True,
        "Pd_N": Pd,
        "fcd_MPa": fcd,
        "chi": chi,
        "phi": cres["phi"],
        "lambda": nres["lambda"],
        "KL_over_r": nres["KL_over_r"],
        "KL_mm": KL_eff,
        "r_mm": float(r_mm),
        "A_mm2": float(A_mm2),
        "fy_MPa": float(fy_MPa),
        "gamma_m0": float(gamma_m0),
        "E_MPa": float(E_MPa),
        "buckling_class": ares["buckling_class"],
        "alpha": ares["alpha"],
        "cite": "IS 800:2007 §7.1.2 / §7.1.2.1; Table 7 α; Pd=Ae·fcd; fcd=χ fy/γm0",
    }


def scwb_ratio(
    Mpc_list_Nmm: Optional[Sequence[float]] = None,
    Mpb_list_Nmm: Optional[Sequence[float]] = None,
    *,
    columns: Optional[Sequence[Dict[str, Any]]] = None,
    beams: Optional[Sequence[Dict[str, Any]]] = None,
    fy_MPa: Optional[float] = None,
    gamma_m0: float = GAMMA_M0_DEFAULT,
    limit: float = 1.2,
) -> Dict[str, Any]:
    """ΣMpc / ΣMpb ≥ 1.2 — IS 800:2007 §12.11.3.2 (SMF).

    Accepts either precomputed Mp lists, or dicts with Zx_mm3 / Mp_Nmm.
    When inputs missing → found:false with required_inputs (not always-stub).
    """
    def _mps_from(items, explicit):
        out = []
        if explicit:
            for v in explicit:
                if v is None:
                    continue
                out.append(float(v))
            return out
        for it in items or []:
            if it is None:
                continue
            if isinstance(it, (int, float)):
                out.append(float(it))
                continue
            if it.get("Mp_Nmm") is not None:
                out.append(float(it["Mp_Nmm"]))
                continue
            zx = it.get("Zx_mm3") or it.get("Zx")
            fy = it.get("fy_MPa", fy_MPa)
            r = plastic_moment_Mp(zx, fy)          # Section 12: Mp = Zp fy (no default fy)
            if r["found"]:
                out.append(r["Mp_Nmm"])
        return out

    Mpc = _mps_from(columns, Mpc_list_Nmm)
    Mpb = _mps_from(beams, Mpb_list_Nmm)
    if len(Mpc) < 1 or len(Mpb) < 1:
        return {
            "found": False,
            "ratio": None,
            "Sum_Mpc_Nmm": sum(Mpc) if Mpc else None,
            "Sum_Mpb_Nmm": sum(Mpb) if Mpb else None,
            "pass": None,
            "limit": limit,
            "cite": "IS 800:2007 §12.11.3.2  ΣMpc/ΣMpb ≥ 1.2",
            "required_inputs": list(SCWB_REQUIRED),
            "note": "SCWB numerical ratio needs column and beam plastic moments at the joint",
        }
    sum_c = sum(Mpc)
    sum_b = sum(Mpb)
    if sum_b <= 0:
        return {
            "found": False,
            "ratio": None,
            "cite": "IS 800:2007 §12.11.3.2",
            "required_inputs": list(SCWB_REQUIRED),
            "note": "ΣMpb must be > 0",
        }
    ratio = sum_c / sum_b
    return {
        "found": True,
        "ratio": ratio,
        "Sum_Mpc_Nmm": sum_c,
        "Sum_Mpb_Nmm": sum_b,
        "Mpc_terms_Nmm": list(Mpc),
        "Mpb_terms_Nmm": list(Mpb),
        "pass": bool(ratio >= limit),
        "limit": limit,
        "cite": "IS 800:2007 §12.11.3.2  ΣMpc/ΣMpb ≥ 1.2",
        "note": "Mp = Zp fy (Section 12, characteristic) unless caller supplied Mp_Nmm; per-joint SCWB with axial "
                "reduction and model connectivity: india_is800_s12.scwb_joint / joints_from_model",
    }


def panel_zone_check(
    *,
    d_col_mm: Optional[float] = None,
    tw_mm: Optional[float] = None,
    bf_mm: Optional[float] = None,
    tf_mm: Optional[float] = None,
    d_beam_mm: Optional[float] = None,
    V_design_N: Optional[float] = None,
    fy_MPa: Optional[float] = None,
    gamma_m0: float = GAMMA_M0_DEFAULT,
    doubler_t_mm: float = 0.0,
    Av_override_mm2: Optional[float] = None,
    continuity_plates: bool = True,
    tf_beam_mm: Optional[float] = None,
    n_webs: int = 1,
    doubler_fy_MPa: Optional[float] = None,
    doubler_grade: Optional[str] = None,
) -> Dict[str, Any]:
    """Panel zone - IS 800:2007 12.11.2.3 / 12.11.2.4 (HR800-17).

    fy_MPa is the COLUMN web's fy.  A doubler plate is checked at its OWN fy (engine checks, 2026-11): the IS 2062:2025
    Table 3 band of its grade for its thickness (doubler_grade; fy_is2062), a declared doubler_fy_MPa capped at that band
    (india_connections.plate_fy_band); neither declared -> E250 (the assumption is stated in the record).  The column's
    fy is never used for the doubler.

    12.11.2.4: the INDIVIDUAL thickness of the column web and of each doubler plate shall satisfy
    t >= (dp + bp)/90 (dp = panel depth between continuity plates, bp = width between column flanges).
    12.11.2.3: shear buckling per 8.4.2 at the 12.11.2.2 design shear: each plate's tau_b from 8.4.2.2(a)
    (Kv from c/d with c = dp when continuity plates bound the panel, else 5.35); Vd = sum(bp t_i tau_b_i)/gamma_m0.
    V_design_N = panel shear (see india_is800_s12.panel_zone_design_shear). Missing inputs -> found:false.
    n_webs = number of column web plates in the panel (2 for a built-up box, H09); each is checked individually.
    """
    missing = []
    for name, val in (("column_d_mm", d_col_mm), ("column_tw_mm", tw_mm), ("column_bf_mm", bf_mm),
                      ("column_tf_mm", tf_mm), ("beam_d_mm", d_beam_mm), ("fy_col_MPa", fy_MPa)):
        if val is None or val <= 0:
            missing.append(name)
    if V_design_N is None or V_design_N < 0:
        missing.append("V_design_N")
    if missing:
        return {"found": False, "pass": None, "doubler_required_mm": None,
                "cite": "IS 800:2007 12.11.2.3 / 12.11.2.4 / 8.4.2",
                "required_inputs": list(PANEL_ZONE_REQUIRED), "missing": missing,
                "note": "Panel-zone check cannot run without listed inputs"}
    d_col, tw, tf = float(d_col_mm), float(tw_mm), float(tf_mm)
    fy, V = float(fy_MPa), float(V_design_N)
    t_dbl = float(doubler_t_mm or 0.0)
    dp = float(d_beam_mm) - (float(tf_beam_mm) if tf_beam_mm else 0.0)
    bp = max(d_col - 2.0 * tf, 1.0)
    t_min = (float(d_beam_mm) + bp) / 90.0 if not tf_beam_mm else (dp + bp) / 90.0
    web_ok = tw >= t_min
    dbl_ok = (t_dbl >= t_min) if t_dbl > 0 else None
    thickness_ok = web_ok and (dbl_ok is not False)

    def _dbl_fy(t):
        # engine checks (2026-11): the doubler's own IS 2062:2025 Table 3 fy (never the column's)
        import india_connections as _C
        return _C.plate_fy_band(t if t and t > 0 else None, doubler_grade, fy_MPa=doubler_fy_MPa,
                                what="panel-zone doubler plate")

    fy_d, fy_d_rec = _dbl_fy(t_dbl)
    if doubler_fy_MPa is None and not doubler_grade:
        fy_d_rec = dict(fy_d_rec, grade_basis="doubler grade not declared (joint 'doubler_grade' / 'doubler_fy_MPa'): "
                                              "E250 assumed, IS 2062:2025 Table 3 for its thickness; the column's fy "
                                              "is not used")

    def _tau_b(t, fy_):
        eps = math.sqrt(250.0 / fy_)
        dt = bp / t
        if continuity_plates:
            cd = dp / bp
            Kv = (4.0 + 5.35 / cd ** 2) if cd < 1.0 else (5.35 + 4.0 / cd ** 2)
        else:
            Kv = 5.35
        limit = 67 * eps * math.sqrt(Kv / 5.35)
        if dt <= limit:
            return fy_ / math.sqrt(3.0), dt, Kv, False
        tcr = Kv * math.pi ** 2 * E_DEFAULT_MPA / (12 * (1 - 0.3 ** 2) * dt ** 2)
        lw = math.sqrt(fy_ / (math.sqrt(3.0) * tcr))
        if lw <= 0.8:
            tb = fy_ / math.sqrt(3.0)
        elif lw < 1.2:
            tb = (1 - 0.8 * (lw - 0.8)) * fy_ / math.sqrt(3.0)
        else:
            tb = fy_ / (math.sqrt(3.0) * lw ** 2)
        return tb, dt, Kv, True

    n_webs = max(int(n_webs or 1), 1)
    plates = ([("column web", tw, fy)] if n_webs == 1 else [("column web %d" % (i + 1), tw, fy) for i in range(n_webs)]) + \
        ([("doubler", t_dbl, fy_d)] if t_dbl > 0 else [])
    detail = []
    Vn = 0.0
    for name, t, fy_ in plates:
        tb, dt, Kv, buck = _tau_b(t, fy_)
        Vn += bp * t * tb
        detail.append({"plate": name, "t_mm": t, "t_min_mm": t_min, "t_ok": t >= t_min, "b_over_t": dt,
                       "Kv": Kv, "tau_b_MPa": tb, "shear_buckling": buck, "fy_MPa": fy_})
    if Av_override_mm2:
        Vn = float(Av_override_mm2) * fy / math.sqrt(3.0)
    Vd = Vn / float(gamma_m0)
    dc = V / Vd if Vd > 0 else None
    shear_ok = dc is not None and dc <= 1.0
    t_need_shear = 0.0
    if dc is not None and dc > 1.0:
        # the doubler that closes the shear at its own fy (the band of its grade for the thickness found: 3 passes)
        Vreq = V * float(gamma_m0) * math.sqrt(3.0) / bp - n_webs * tw * fy
        fy_n = _dbl_fy(16.0)[0]
        for _ in range(3):
            t_need_shear = max(0.0, Vreq / fy_n)
            fy_n = _dbl_fy(max(t_need_shear, t_min))[0]
        t_need_shear = max(0.0, Vreq / fy_n)
    # A doubler (if needed for shear) must itself be >= t_min (12.11.2.4); a web thinner than t_min cannot be
    # cured by a doubler -> doubler_required None (change the column section).
    if not web_ok:
        doubler_req = None
    elif t_need_shear > 0:
        doubler_req = max(t_need_shear, t_min)
    else:
        doubler_req = 0.0
    return {
        "found": True, "pass": bool(thickness_ok and shear_ok), "ok": bool(thickness_ok and shear_ok),
        "thickness_ok": bool(thickness_ok), "web_thickness_ok": web_ok, "doubler_thickness_ok": dbl_ok,
        "shear_ok": shear_ok, "t_provided_mm": n_webs * tw + t_dbl, "t_min_mm": t_min, "dp_mm": dp, "bp_mm": bp,
        "n_webs": n_webs,
        "plates": detail, "Vd_N": Vd, "V_design_N": V, "DC_shear": dc, "dc": max(dc or 0.0, (t_min / tw) if tw else 0.0),
        "doubler_required_mm": doubler_req,
        "doubler_provided_mm": t_dbl,
        "doubler_fy": fy_d_rec,
        "clause": "IS 800:2007 12.11.2.3 / 12.11.2.4",
        "cite": "IS 800:2007 12.11.2.4 individual thickness t >= (dp+bp)/90; 12.11.2.3 shear buckling per 8.4.2",
        "note": ("Web alone fails 12.11.2.4; a doubler must itself satisfy t >= (dp+bp)/90 (thicknesses are not "
                 "summed) - replace the column or use a thicker web section" if not web_ok else ""),
        "inputs": {"d_col_mm": d_col_mm, "tw_mm": tw_mm, "bf_mm": bf_mm, "tf_mm": tf_mm, "d_beam_mm": d_beam_mm,
                   "V_design_N": V_design_N, "fy_MPa": fy_MPa, "gamma_m0": gamma_m0, "doubler_t_mm": doubler_t_mm,
                   "doubler_fy_MPa": doubler_fy_MPa, "doubler_grade": doubler_grade},
    }


def fill_connection_component_dc(
    slot: Dict[str, Any],
    *,
    demand_N: Optional[float] = None,
    capacity_N: Optional[float] = None,
    cited: Optional[str] = None,
    size: Optional[str] = None,
    limit_state: Optional[str] = None,
    fy_MPa: Optional[float] = None,
    Ag_mm2: Optional[float] = None,
    demand_factor: Optional[float] = None,
    system: Optional[str] = None,
) -> Dict[str, Any]:
    """Fill a §12 gusset/bolt/weld slot D/C when demand + capacity are both present.

    If demand omitted but fy+Ag given, the brace capacity-design tension is system-aware (HR800-03):
    SCBF 1.1·fy·Ag (IS 800 12.8.3.1a), OCBF 1.2·fy·Ag (12.7.3.1a; the caller must still take the minimum with
    the 12.2.3 force and the system maximum). Without a system (or explicit demand_factor) no demand is formed.
    Never invents capacity_N.
    """
    out = dict(slot or {})
    component = out.get("component") or "component"
    req = list(CONN_COMPONENT_REQUIRED.get(component, ["demand_N", "capacity_N", "cited"]))

    dem = demand_N
    if dem is None and fy_MPa and Ag_mm2:
        sysu = str(system or "").upper()
        if demand_factor is None and "SCBF" in sysu:
            demand_factor, clause = 1.1, "IS 800:2007 12.8.3.1(a) 1.1 fy Ag (SCBF)"
        elif demand_factor is None and ("OCBF" in sysu or "OBF" in sysu):
            demand_factor, clause = 1.2, "IS 800:2007 12.7.3.1(a) 1.2 fy Ag (OCBF; min with 12.2.3 force and system max)"
        else:
            clause = "explicit demand_factor"
        if demand_factor is not None:
            dem = float(demand_factor) * float(fy_MPa) * float(Ag_mm2)  # MPa·mm² = N
            out["demand_basis"] = f"{demand_factor}·fy·Ag ({clause})"
        else:
            out["demand_basis"] = "system (SCBF/OCBF) not given: no capacity-design demand formed"
    if dem is not None:
        out["demand_N"] = float(dem)

    if capacity_N is not None:
        out.setdefault("capacity", {})
        if isinstance(out["capacity"], dict):
            out["capacity"]["Rn_N"] = float(capacity_N)
        else:
            out["capacity"] = {"Rn_N": float(capacity_N)}

    if cited:
        out["cited"] = cited
    if size is not None:
        out["size"] = size
    if limit_state:
        out["limit_state"] = limit_state

    cap_val = None
    if isinstance(out.get("capacity"), dict):
        cap_val = out["capacity"].get("Rn_N") or out["capacity"].get("capacity_N")
    if cap_val is None and capacity_N is not None:
        cap_val = capacity_N

    if out.get("demand_N") is None or cap_val is None:
        missing = []
        if out.get("demand_N") is None:
            missing.append("demand_N (or fy_MPa+Ag_mm2)")
        if cap_val is None:
            missing.append("capacity_N from LIVE RAG (do not invent)")
        out["found"] = False
        out["DC"] = None
        out["required_inputs"] = req
        out["missing"] = missing
        out.setdefault(
            "note",
            "Leave found:false until RAG supplies component capacity; demand alone is not enough.",
        )
        return out

    dc = float(out["demand_N"]) / float(cap_val) if float(cap_val) else None
    out["DC"] = dc
    out["found"] = True
    out.setdefault("note", "D/C from provided demand and RAG capacity — no invented capacity")
    return out


def section12_smf_worksheets_stub() -> Dict[str, Any]:
    """Seed structure for SMF capacity_design SCWB + panel-zone worksheets."""
    return {
        "status": "worksheets",
        "cite": "IS 800:2007 §12.11 SMF",
        "SCWB": {
            "found": False,
            "ratio": None,
            "cite": "IS 800:2007 §12.11.3.2",
            "required_inputs": list(SCWB_REQUIRED),
            "note": "Call india_is800.scwb_ratio(...) when column/beam Mp or Zx available",
        },
        "panel_zone": {
            "found": False,
            "cite": "IS 800:2007 §12.11.2.3–12.11.2.4",
            "required_inputs": list(PANEL_ZONE_REQUIRED),
            "note": "Call india_is800.panel_zone_check(...) when joint geometry + V_design available",
        },
    }


def apply_scwb_to_capacity_design(
    capacity_design: Dict[str, Any],
    scwb_result: Dict[str, Any],
) -> Dict[str, Any]:
    """Merge a scwb_ratio() result into capacity_design['checks']['SCWB']."""
    cd = dict(capacity_design or {})
    checks = dict(cd.get("checks") or {})
    checks["SCWB"] = dict(scwb_result)
    cd["checks"] = checks
    return cd


def apply_panel_zone_to_capacity_design(
    capacity_design: Dict[str, Any],
    pz_result: Dict[str, Any],
) -> Dict[str, Any]:
    cd = dict(capacity_design or {})
    checks = dict(cd.get("checks") or {})
    checks["panel_zone"] = dict(pz_result)
    cd["checks"] = checks
    return cd



BASE_PLATE_REQUIRED = [
    "P_N (column axial demand)", "M_Nmm (optional moment)", "fy_col_MPa",
    "concrete_fck_MPa (or found:false)", "plate_plan_mm (B×L) or size from RAG",
    "anchor bolt grade/n/diameter from RAG",
]
WELD_COMPONENT_REQUIRED = [
    "demand_N_or_Nmm", "throat_mm / size from RAG", "electrode/fu from IS 816 RAG", "length_mm",
]


def resolve_base_or_splice_geometry(cfg=None, *, geometry=None):
    """Pull disclosed base/splice plate + anchor geometry from cfg (wave4).

    Accepts cfg['base_plate_geometry'], cfg['column_base_geometry'],
    cfg['splice_geometry'], cfg['base_plate'], or a direct geometry dict.
    Never invents sizes — returns found:false when nothing disclosed.
    """
    cfg = cfg if isinstance(cfg, dict) else {}
    g = geometry if isinstance(geometry, dict) else {}
    for key in (
        "base_plate_geometry", "column_base_geometry", "splice_geometry",
        "base_plate", "column_splice",
    ):
        block = cfg.get(key)
        if isinstance(block, dict) and block:
            # shallow merge: later explicit geometry wins
            merged = dict(block)
            merged.update(g)
            g = merged
            break
    # Also accept flat cfg keys
    flat_map = {
        "plate_B_mm": ("plate_B_mm", "B_mm", "base_plate_B_mm"),
        "plate_L_mm": ("plate_L_mm", "L_mm", "base_plate_L_mm"),
        "plate_t_mm": ("plate_t_mm", "t_mm", "base_plate_t_mm"),
        "fy_plate_MPa": ("fy_plate_MPa", "fy_MPa", "plate_fy_MPa"),
        "fck_MPa": ("fck_MPa", "concrete_fck_MPa"),
        "cantilever_m_mm": ("cantilever_m_mm", "m_mm", "projection_mm"),
        "anchor_n": ("anchor_n", "n_anchors", "n"),
        "anchor_dia_mm": ("anchor_dia_mm", "dia_mm", "anchor_diameter_mm"),
        "anchor_grade": ("anchor_grade", "grade"),
        "fy_col_MPa": ("fy_col_MPa",),
    }
    out = dict(g) if g else {}
    for dest, keys in flat_map.items():
        if out.get(dest) is not None:
            continue
        for k in keys:
            if g.get(k) is not None:
                out[dest] = g[k]
                break
            if cfg.get(k) is not None and k.startswith(("plate_", "base_plate_", "anchor_", "fck", "cantilever", "fy_")):
                out[dest] = cfg[k]
                break
    has = any(
        out.get(k) is not None
        for k in (
            "plate_B_mm", "plate_L_mm", "plate_t_mm",
            "anchor_n", "anchor_dia_mm", "cantilever_m_mm",
        )
    )
    if not has:
        return {
            "found": False,
            "geometry": {},
            "required_inputs": [
                "cfg base_plate_geometry / column_base_geometry / splice_geometry "
                "(plate_t_mm, plate_B_mm, plate_L_mm, anchor_n, anchor_dia_mm, …)",
            ],
            "note": (
                "No disclosed base/splice plate or anchor geometry in cfg — "
                "found:false (do not invent plate t / B / L / anchors)."
            ),
        }
    return {
        "found": True,
        "geometry": out,
        "cite": out.get("cite") or "cfg-disclosed base/splice geometry",
        "note": "Geometry from cfg / disclosed inputs — sizes not invented.",
    }


def base_plate_bearing_capacity_N(
    *,
    plate_B_mm=None,
    plate_L_mm=None,
    bearing_stress_MPa=None,
    fck_MPa=None,
    bearing_factor=None,
    capacity_N=None,
    cite=None,
):
    """Concrete bearing under a base plate: IS 800:2007 7.4.1 bearing strength 0.6 fck (HR800-12).

    Paths: (1) capacity_N supplied; (2) B×L × bearing_stress; (3) B×L × 0.6 fck (7.4.1; bearing_factor defaults to
    the IS 800 value 0.6 - 0.45 fck 'IS 456' is not the IS 800 LSD value). Concentric load only: for P+M use
    india_connections.base_plate_design (linear bearing).
    """
    cite = cite or "IS 800:2007 7.4.1 bearing strength 0.6 fck"
    if bearing_factor is None and fck_MPa is not None:
        bearing_factor = 0.6
    if capacity_N is not None and float(capacity_N) > 0:
        return {
            "found": True,
            "capacity_N": float(capacity_N),
            "cite": cite,
            "path": "rag_capacity_N",
            "note": "Bearing capacity from LIVE RAG — not invented.",
        }
    missing = []
    stress = bearing_stress_MPa
    if stress is None and fck_MPa is not None and bearing_factor is not None:
        stress = float(bearing_factor) * float(fck_MPa)
    if plate_B_mm is None or plate_L_mm is None:
        missing.append("plate_B_mm and plate_L_mm (cfg-disclosed geometry)")
    if stress is None:
        missing.append(
            "bearing_stress_MPa OR fck_MPa (IS 800 7.4.1: 0.6 fck)"
        )
    if missing:
        return {
            "found": False,
            "capacity_N": None,
            "required_inputs": missing,
            "cite": cite,
            "note": "Bearing found:false — need RAG capacity or geometry + RAG stress/factor.",
        }
    area = float(plate_B_mm) * float(plate_L_mm)
    cap = area * float(stress)
    return {
        "found": True,
        "capacity_N": cap,
        "plate_B_mm": float(plate_B_mm),
        "plate_L_mm": float(plate_L_mm),
        "bearing_stress_MPa": float(stress),
        "area_mm2": area,
        "cite": cite,
        "path": "geometry_x_rag_stress",
        "note": "Bearing = B×L×σ_bearing — plan from cfg; stress/factor from RAG. Not invented.",
    }


def anchor_group_capacity_N(
    *,
    n_anchors=None,
    capacity_one_N=None,
    dia_mm=None,
    grade=None,
    capacity_N=None,
    cite=None,
    limit_state=None,
):
    """Anchor group axial/shear capacity — RAG total or n × RAG per-anchor.

    Never invents per-anchor capacity from dia/grade alone (need RAG V/T one).
    dia/grade may be recorded as disclosed geometry provenance.
    """
    cite = cite or "IS 800:2007 10.3.5 / 10.3.6 anchor rods (embedment outside IS 800)"
    if capacity_N is not None and float(capacity_N) > 0:
        return {
            "found": True,
            "capacity_N": float(capacity_N),
            "cite": cite,
            "path": "rag_capacity_N",
            "anchor_dia_mm": float(dia_mm) if dia_mm is not None else None,
            "anchor_grade": grade,
            "note": "Anchor capacity from LIVE RAG — not invented.",
        }
    missing = []
    if n_anchors is None or int(n_anchors) < 1:
        missing.append("n_anchors (cfg-disclosed)")
    if capacity_one_N is None or float(capacity_one_N) <= 0:
        missing.append("capacity_one_N from LIVE RAG (do not invent from dia/grade alone)")
    if missing:
        return {
            "found": False,
            "capacity_N": None,
            "required_inputs": missing,
            "cite": cite,
            "anchor_dia_mm": float(dia_mm) if dia_mm is not None else None,
            "anchor_grade": grade,
            "note": (
                "Anchors found:false — disclose n (+ dia/grade geometry OK) and RAG "
                "per-anchor capacity; never invent from size alone."
            ),
        }
    return {
        "found": True,
        "capacity_N": float(n_anchors) * float(capacity_one_N),
        "n_anchors": int(n_anchors),
        "capacity_one_N": float(capacity_one_N),
        "anchor_dia_mm": float(dia_mm) if dia_mm is not None else None,
        "anchor_grade": grade,
        "limit_state": limit_state,
        "cite": cite,
        "path": "n_x_rag_one",
        "note": "n × RAG per-anchor capacity — geometry disclosed; capacity not invented.",
    }


def base_plate_worksheet(
    *,
    P_N=None,
    M_Nmm=None,
    fy_col_MPa=None,
    fck_MPa=None,
    plate_B_mm=None,
    plate_L_mm=None,
    plate_t_mm=None,
    capacity_bearing_N=None,
    capacity_anchor_N=None,
    capacity_bending_N=None,
    capacity_bending_Nmm=None,
    fy_plate_MPa=None,
    cantilever_m_mm=None,
    bearing_pressure_MPa=None,
    bearing_stress_MPa=None,
    bearing_factor=None,
    anchor_n=None,
    anchor_dia_mm=None,
    anchor_grade=None,
    capacity_one_anchor_N=None,
    gamma_m0=None,
    cited=None,
    cfg=None,
    geometry=None,
):
    """IS 800 §7.4 / §10 base-plate component worksheet (concentric P; use india_connections.base_plate_design for P+M+V).

    Wave4: cfg-supplied geometry (plate t/B/L, anchors) + RAG capacity formulas
    close slots when present; found:false if neither RAG capacity nor
    (geometry + RAG formula inputs). Never invents plate thickness or anchor capacity.
    """
    # Merge cfg / geometry disclosures (explicit kwargs win)
    geo_res = resolve_base_or_splice_geometry(cfg, geometry=geometry)
    geo = geo_res.get("geometry") or {}
    if plate_B_mm is None:
        plate_B_mm = geo.get("plate_B_mm")
    if plate_L_mm is None:
        plate_L_mm = geo.get("plate_L_mm")
    if plate_t_mm is None:
        plate_t_mm = geo.get("plate_t_mm")
    if fy_plate_MPa is None:
        fy_plate_MPa = geo.get("fy_plate_MPa")
    if fy_col_MPa is None:
        fy_col_MPa = geo.get("fy_col_MPa")
    if fck_MPa is None:
        fck_MPa = geo.get("fck_MPa")
    if cantilever_m_mm is None:
        cantilever_m_mm = geo.get("cantilever_m_mm")
    if anchor_n is None:
        anchor_n = geo.get("anchor_n")
    if anchor_dia_mm is None:
        anchor_dia_mm = geo.get("anchor_dia_mm")
    if anchor_grade is None:
        anchor_grade = geo.get("anchor_grade")
    if bearing_stress_MPa is None and bearing_pressure_MPa is not None:
        bearing_stress_MPa = bearing_pressure_MPa
    missing = []
    if P_N is None:
        missing.append("P_N")
    slots = {
        "bearing": {
            "component": "base_plate_bearing",
            "found": False, "DC": None, "capacity": {},
            "required_inputs": ["P_N", "plate plan BxL", "fck_MPa", "bearing capacity from RAG"],
            "note": "Concrete bearing under plate - IS 800 7.4.1 (0.6 fck); found:false until geometry declared.",
        },
        "plate_bending": {
            "component": "base_plate_bending",
            "found": False, "DC": None, "capacity": {},
            "required_inputs": ["P_N", "M_Nmm", "plate_t_mm", "fy_plate", "cantilever m from RAG"],
            "note": "Plate bending thickness — RAG IS 800; do not invent t.",
        },
        "anchors": {
            "component": "anchor_bolts",
            "found": False, "DC": None, "capacity": {},
            "required_inputs": ["shear/tension demand", "n, dia, grade from RAG", "embedment"],
            "note": "Anchor rods - IS 800 10.3.5/10.3.6; found:false until declared (never sized from demand).",
        },
        "welds": {
            "component": "column_to_plate_welds",
            "found": False, "DC": None, "capacity": {},
            "required_inputs": list(WELD_COMPONENT_REQUIRED),
            "note": "Column-to-plate welds - IS 800 10.5 (12.4.2 CJP in SFRS); found:false until declared.",
        },
    }
    # Prefill demand side only
    if P_N is not None:
        for k in slots:
            slots[k]["demand_N"] = float(P_N) if k != "plate_bending" else None
            if k == "plate_bending" and M_Nmm is not None:
                slots[k]["demand_Nmm"] = float(M_Nmm)
            elif k == "plate_bending" and P_N is not None:
                slots[k]["demand_N"] = float(P_N)
    # Fill D/C when RAG capacities OR (cfg geometry + RAG formula inputs) provided
    if capacity_bearing_N is None:
        br = base_plate_bearing_capacity_N(
            plate_B_mm=plate_B_mm, plate_L_mm=plate_L_mm,
            bearing_stress_MPa=bearing_stress_MPa or bearing_pressure_MPa,
            fck_MPa=fck_MPa, bearing_factor=bearing_factor,
            cite=cited,
        )
        if br.get("found"):
            capacity_bearing_N = br["capacity_N"]
            slots["bearing"]["bearing_capacity_detail"] = br
            cited_br = br.get("cite")
        else:
            slots["bearing"]["missing"] = br.get("required_inputs")
            cited_br = None
    else:
        cited_br = cited or "IS 800:2007 7.4.1 bearing"
    if capacity_bearing_N is not None and P_N is not None:
        slots["bearing"] = fill_connection_component_dc(
            slots["bearing"], demand_N=float(P_N), capacity_N=float(capacity_bearing_N),
            cited=cited_br or cited or "IS 800:2007 7.4.1 bearing",
        )
    if capacity_anchor_N is None:
        an = anchor_group_capacity_N(
            n_anchors=anchor_n, capacity_one_N=capacity_one_anchor_N,
            dia_mm=anchor_dia_mm, grade=anchor_grade, cite=cited,
        )
        if an.get("found"):
            capacity_anchor_N = an["capacity_N"]
            slots["anchors"]["anchor_capacity_detail"] = an
            cited_an = an.get("cite")
        else:
            slots["anchors"]["missing"] = an.get("required_inputs")
            # Still record disclosed geometry on the slot for audit
            if anchor_n is not None or anchor_dia_mm is not None:
                slots["anchors"]["disclosed_geometry"] = {
                    "anchor_n": anchor_n, "anchor_dia_mm": anchor_dia_mm,
                    "anchor_grade": anchor_grade,
                }
            cited_an = None
    else:
        cited_an = cited or "IS 800 anchors"
    if capacity_anchor_N is not None and P_N is not None:
        slots["anchors"] = fill_connection_component_dc(
            slots["anchors"], demand_N=float(P_N), capacity_N=float(capacity_anchor_N),
            cited=cited_an or cited or "IS 800 anchors",
        )
    # Plate bending thickness / capacity — IS 800 LSD cantilever; no invent t
    bend = base_plate_bending_check(
        P_N=P_N,
        M_Nmm=M_Nmm,
        plate_B_mm=plate_B_mm,
        plate_L_mm=plate_L_mm,
        plate_t_mm=plate_t_mm,
        fy_plate_MPa=fy_plate_MPa or fy_col_MPa,
        cantilever_m_mm=cantilever_m_mm,
        bearing_pressure_MPa=bearing_pressure_MPa,
        capacity_bending_N=capacity_bending_N,
        capacity_bending_Nmm=capacity_bending_Nmm,
        gamma_m0=gamma_m0,
        cited=cited,
    )
    slots["plate_bending"] = {**slots["plate_bending"], **{
        k: bend[k] for k in (
            "found", "DC", "capacity", "required_inputs", "note", "cited",
            "t_required_mm", "t_provided_mm", "m_mm", "w_MPa", "missing",
        ) if k in bend
    }}
    if bend.get("found"):
        slots["plate_bending"]["capacity"] = bend.get("capacity") or {
            "t_required_mm": bend.get("t_required_mm"),
            "capacity_N": bend.get("capacity_N"),
            "capacity_Nmm": bend.get("capacity_Nmm"),
        }
        slots["plate_bending"]["cited"] = bend.get("cite") or bend.get("cited")
    else:
        slots["plate_bending"]["missing"] = bend.get("required_inputs") or bend.get("missing")
        slots["plate_bending"]["note"] = bend.get("note") or slots["plate_bending"]["note"]
    any_filled = any(s.get("found") is True for s in slots.values())
    return {
        "status": "worksheets",
        "found": any_filled,  # True only if at least one component closed from RAG
        "cite": "IS 800:2007 7.4 (bases), 10.3 (anchors), 10.5 (welds)",
        "required_inputs": list(BASE_PLATE_REQUIRED) if missing or not any_filled else [],
        "missing_top": missing,
        "geometry": {
            "plate_B_mm": plate_B_mm, "plate_L_mm": plate_L_mm, "plate_t_mm": plate_t_mm,
            "fy_col_MPa": fy_col_MPa, "fck_MPa": fck_MPa,
            "cantilever_m_mm": cantilever_m_mm,
            "anchor_n": anchor_n, "anchor_dia_mm": anchor_dia_mm,
            "anchor_grade": anchor_grade,
            "cfg_geometry_found": bool(geo_res.get("found")),
        },
        "slots": list(slots.values()),
        "policy": (
            "Fill component capacities from LIVE RAG, or cfg-disclosed geometry + RAG "
            "capacity formulas. Demand may be prefilled from analysis; never invent "
            "plate t, bearing stress, anchors, or weld size."
        ),
        "note": (
            "Base-plate worksheet seeded. found:false on slots until RAG capacities "
            "or (cfg geometry + RAG formula inputs) present."
            if not any_filled else
            "One or more base-plate components filled from RAG and/or cfg geometry + RAG formulas."
        ),
    }


def section12_or_base_connection_stubs(role="brace"):
    """Route to brace §12 stubs or base-plate worksheet structure by role."""
    r = (role or "").lower()
    if "base" in r:
        return base_plate_worksheet()
    # default brace/gusset path kept in design_pipeline._section12_component_stubs
    return {
        "status": "defer_to_section12_component_stubs",
        "note": "Use design_pipeline._section12_component_stubs for gusset/bolt/weld",
    }


# --- complete-gap wave2: RAG → component capacity / D/C -----------------------

def fillet_weld_capacity_N(
    *,
    throat_mm=None,
    size_mm=None,
    length_mm=None,
    permissible_stress_MPa=None,
    permissible_stress_kgf_cm2=None,
    cite=None,
    n_sides=1,
    method=None,
):
    """IS 816:1969 WORKING-STRESS fillet weld value (HR800-10). Only with explicit method='WSM'.

    Returns permissible_N (working load) - never capacity_N: a working-stress value must not be compared with a
    factored (LSD) demand. For IS 800 LSD use fillet_weld_capacity_is800_N. Throat = 0.7 s (K, 90-degree faces).
    """
    if str(method or "").upper() != "WSM":
        return {"found": False, "capacity_N": None, "permissible_N": None, "method": method,
                "cite": cite or "IS 816:1969 7.1.2 (working stress)",
                "required_inputs": ["method='WSM' (IS 816 is working stress; use fillet_weld_capacity_is800_N for LSD)"]}
    missing = []
    stress = permissible_stress_MPa
    if stress is None and permissible_stress_kgf_cm2 is not None:
        stress = float(permissible_stress_kgf_cm2) * 0.0980665   # 1 kgf/cm2 = 0.0980665 MPa
    if stress is None:
        missing.append("permissible_stress_MPa or permissible_stress_kgf_cm2 (IS 816)")
    a = throat_mm
    if a is None and size_mm is not None:
        a = 0.70 * float(size_mm)
    if a is None or float(a) <= 0:
        missing.append("throat_mm or size_mm (leg)")
    if length_mm is None or float(length_mm) <= 0:
        missing.append("length_mm")
    if missing:
        return {"found": False, "capacity_N": None, "permissible_N": None, "method": "WSM",
                "cite": cite or "IS 816:1969 §7.1.2", "required_inputs": missing}
    perm = float(stress) * float(a) * float(length_mm) * float(n_sides or 1)
    return {"found": True, "capacity_N": None, "permissible_N": perm, "method": "WSM", "throat_mm": float(a),
            "size_mm": float(size_mm) if size_mm is not None else None, "length_mm": float(length_mm),
            "n_sides": int(n_sides or 1), "stress_MPa": float(stress),
            "cite": cite or "IS 816:1969 §7.1.2 fillet weld permissible stress (working stress)",
            "note": "Working-stress permissible load: compare only with SERVICE-level demand."}


def bolt_group_capacity_N(
    *,
    n_bolts=None,
    V_one_bolt_N=None,
    cite=None,
    limit_state=None,
    d_mm=None,
    grade=None,
    **geometry,
):
    """Bolt-group capacity = n x Vdb (IS 800 10.3.2). With d_mm + grade (+ plate t, fu, e, p, d0) the per-bolt
    value is computed by india_connections.bolt_capacity_is800 (10.3.3 + 10.3.4); a supplied V_one_bolt_N must be an
    IS 800 LSD value with a cite. Never an IS 4000 working value (HR800-09)."""
    if n_bolts and d_mm and grade:
        import india_connections as _C
        g = _C.bolt_group_capacity_is800(n_bolts, d_mm, grade, **geometry)
        g.setdefault("limit_state", limit_state or "10.3.2 min(Vdsb, Vdpb)")
        return g
    missing = []
    if n_bolts is None or int(n_bolts) < 1:
        missing.append("n_bolts")
    if V_one_bolt_N is None or float(V_one_bolt_N) <= 0:
        missing.append("d_mm + grade + plate t/fu/e/p/d0 (IS 800 10.3), or V_one_bolt_N (IS 800 LSD) with cite")
    if missing:
        return {"found": False, "capacity_N": None, "cite": cite or "IS 800:2007 10.3",
                "required_inputs": missing, "note": "Do not invent bolt capacity."}
    return {"found": True, "capacity_N": float(n_bolts) * float(V_one_bolt_N), "n_bolts": int(n_bolts),
            "V_one_bolt_N": float(V_one_bolt_N), "limit_state": limit_state,
            "cite": cite or "IS 800:2007 10.3", "note": "n x supplied per-bolt IS 800 LSD capacity."}


def apply_rag_capacities_to_connection(
    connection: Dict[str, Any],
    *,
    rag_capacities: Optional[Dict[str, Any]] = None,
    demand_N: Optional[float] = None,
) -> Dict[str, Any]:
    """Fill gusset/bolt/weld / base-plate slots from a RAG capacity map.

    rag_capacities keys (any subset):
      welds: {capacity_N|throat_mm+size_mm+length_mm+stress..., cite}
      bolts: {capacity_N|n_bolts+V_one_bolt_N, cite}
      gusset: {capacity_N, cite}
      bearing / anchors: {capacity_N, cite} for base plate

    found:false on any component whose RAG capacity is missing — never invent.
    """
    conn = dict(connection or {})
    rag = rag_capacities or conn.get("rag_capacities") or {}
    dem = demand_N
    if dem is None and isinstance(conn.get("demand"), dict):
        d = conn["demand"]
        # HR800-03: brace connections use the Section 12 capacity-design force when it is recorded
        dem = d.get("Pu_capacity_design_N") or d.get("axial_N") or d.get("P_N") or d.get("V_N")

    # Prefer existing worksheet slots
    ws = conn.get("section12_worksheet") or conn.get("base_plate_worksheet")
    if not isinstance(ws, dict):
        ws = {"status": "stubs", "slots": [], "fill_helper": "india_is800.fill_connection_component_dc"}

    slots = list(ws.get("slots") or [])
    if not slots and conn.get("component_checks"):
        slots = []
        for name, slot in (conn.get("component_checks") or {}).items():
            s = dict(slot or {})
            s.setdefault("component", name)
            slots.append(s)

    def _cap_for(component: str):
        aliases = {
            "welds": ["welds", "weld", "column_to_plate_welds"],
            "bolts": ["bolts", "bolt", "bolt_group"],
            "gusset": ["gusset", "gusset_plate"],
            "base_plate_bearing": ["bearing", "base_plate_bearing"],
            "anchor_bolts": ["anchors", "anchor_bolts", "anchor"],
            "base_plate_bending": ["plate_bending", "base_plate_bending"],
            "end_plate_or_continuity": ["end_plate_or_continuity", "end_plate", "continuity", "gusset"],
            "gusset_whitmore": ["gusset_whitmore", "whitmore", "gusset"],
            "gusset_block_shear": ["gusset_block_shear", "block_shear", "block_shear_gusset"],
            "column_axial_Pn": ["column_axial_Pn", "axial_Pn", "splice_Pn", "base_Pn"],
        }
        # Direct + forward aliases
        keys = list(aliases.get(component, [])) + [component]
        # Reverse: if component is an alias value, include the group keys
        for group, names in aliases.items():
            if component in names or component == group:
                keys.extend(names)
                keys.append(group)
        seen = set()
        for k in keys:
            if k in seen:
                continue
            seen.add(k)
            if k in rag and rag[k] is not None and rag[k] != {}:
                return rag[k]
        return None

    filled_slots = []
    for slot in slots:
        comp = slot.get("component") or "component"
        rag_c = _cap_for(comp)
        cap_N = None
        cited = None
        if isinstance(rag_c, (int, float)):
            cap_N = float(rag_c)
        elif isinstance(rag_c, dict):
            cited = rag_c.get("cite") or rag_c.get("cited")
            if rag_c.get("capacity_N") is not None:
                cap_N = float(rag_c["capacity_N"])
            elif comp in ("welds", "column_to_plate_welds") or "weld" in str(comp):
                if rag_c.get("fu_MPa") is not None:
                    w = fillet_weld_capacity_is800_N(
                        throat_mm=rag_c.get("throat_mm"), size_mm=rag_c.get("size_mm") or rag_c.get("leg_mm"),
                        length_mm=rag_c.get("length_mm"), fu_MPa=rag_c.get("fu_MPa"),
                        n_sides=rag_c.get("n_sides", 1), site=bool(rag_c.get("site")), lj_mm=rag_c.get("lj_mm"),
                        cite=cited,
                    )
                else:
                    w = {"found": False, "required_inputs": [
                        "fu_MPa + size_mm + length_mm (IS 800 10.5.7 LSD); IS 816 working-stress values are not "
                        "compared with factored demand"]}
                if w.get("found"):
                    cap_N = w["capacity_N"]
                    cited = w.get("cite")
                    slot = dict(slot)
                    slot["weld_capacity_detail"] = w
                else:
                    slot = fill_connection_component_dc(slot, demand_N=dem, capacity_N=None)
                    slot["missing_rag"] = w.get("required_inputs")
                    filled_slots.append(slot)
                    continue
            elif "bolt" in str(comp):
                geo = {k: rag_c[k] for k in ("t_mm", "fu_plate_MPa", "e_mm", "p_mm", "d0_mm", "nn", "ns", "lj_mm",
                                             "lg_mm", "hole") if rag_c.get(k) is not None}
                b = bolt_group_capacity_N(
                    n_bolts=rag_c.get("n_bolts") or rag_c.get("n"),
                    V_one_bolt_N=rag_c.get("V_one_bolt_N") or rag_c.get("Vdsb_N"),
                    cite=cited, limit_state=rag_c.get("limit_state"),
                    d_mm=rag_c.get("d_mm") or rag_c.get("diameter_mm"), grade=rag_c.get("grade"), **geo,
                )
                if b.get("found"):
                    cap_N = b["capacity_N"]
                    cited = b.get("cite")
                    slot = dict(slot)
                    slot["bolt_capacity_detail"] = b
                else:
                    slot = fill_connection_component_dc(slot, demand_N=dem, capacity_N=None)
                    slot["missing_rag"] = b.get("required_inputs")
                    filled_slots.append(slot)
                    continue
            elif "bearing" in str(comp) or comp == "base_plate_bearing":
                br = base_plate_bearing_capacity_N(
                    plate_B_mm=rag_c.get("plate_B_mm") or rag_c.get("B_mm"),
                    plate_L_mm=rag_c.get("plate_L_mm") or rag_c.get("L_mm"),
                    bearing_stress_MPa=rag_c.get("bearing_stress_MPa") or rag_c.get("stress_MPa"),
                    fck_MPa=rag_c.get("fck_MPa"),
                    bearing_factor=rag_c.get("bearing_factor"),
                    capacity_N=rag_c.get("capacity_N"),
                    cite=cited,
                )
                if br.get("found"):
                    cap_N = br["capacity_N"]
                    cited = br.get("cite")
                    slot = dict(slot)
                    slot["bearing_capacity_detail"] = br
                else:
                    slot = fill_connection_component_dc(slot, demand_N=dem, capacity_N=None)
                    slot["missing_rag"] = br.get("required_inputs")
                    filled_slots.append(slot)
                    continue
            elif "anchor" in str(comp):
                an = anchor_group_capacity_N(
                    n_anchors=rag_c.get("n_anchors") or rag_c.get("n") or rag_c.get("anchor_n"),
                    capacity_one_N=rag_c.get("capacity_one_N") or rag_c.get("V_one_N"),
                    dia_mm=rag_c.get("dia_mm") or rag_c.get("anchor_dia_mm"),
                    grade=rag_c.get("grade") or rag_c.get("anchor_grade"),
                    capacity_N=rag_c.get("capacity_N"),
                    cite=cited,
                )
                if an.get("found"):
                    cap_N = an["capacity_N"]
                    cited = an.get("cite")
                    slot = dict(slot)
                    slot["anchor_capacity_detail"] = an
                else:
                    slot = fill_connection_component_dc(slot, demand_N=dem, capacity_N=None)
                    slot["missing_rag"] = an.get("required_inputs")
                    filled_slots.append(slot)
                    continue
            elif "end_plate" in str(comp) or "continuity" in str(comp):
                ep = end_plate_or_continuity_capacity_N(
                    capacity_N=rag_c.get("capacity_N") or rag_c.get("Rn"),
                    Rn=rag_c.get("Rn"),
                    cite=cited or rag_c.get("cite"),
                    source=rag_c.get("source") or rag_c.get("Rn_source"),
                    limit_state=rag_c.get("limit_state"),
                    demand_N=dem,
                )
                if ep.get("found"):
                    cap_N = ep["capacity_N"]
                    cited = ep.get("cite")
                    slot = dict(slot)
                    slot["end_plate_detail"] = ep
                else:
                    slot = fill_connection_component_dc(slot, demand_N=dem, capacity_N=None)
                    slot["missing_rag"] = ep.get("required_inputs")
                    filled_slots.append(slot)
                    continue
        slot = fill_connection_component_dc(
            slot, demand_N=dem, capacity_N=cap_N, cited=cited,
        )
        filled_slots.append(slot)

    ws = dict(ws)
    ws["slots"] = filled_slots
    ws["status"] = "filled" if any(s.get("found") for s in filled_slots) else ws.get("status", "stubs")
    if "base_plate" in str(conn.get("type") or "").lower() or conn.get("base_plate_worksheet"):
        conn["base_plate_worksheet"] = ws
    else:
        conn["section12_worksheet"] = ws
    conn["component_checks"] = {
        s.get("component"): {
            "found": s.get("found"), "DC": s.get("DC"),
            "demand_N": s.get("demand_N"), "capacity": s.get("capacity"),
            "cited": s.get("cited"), "note": s.get("note"),
            "required_inputs": s.get("required_inputs"),
            "missing": s.get("missing"),
        }
        for s in filled_slots if s.get("component")
    }
    # Parent connection DC = max of filled component DCs when any found
    dcs = [s["DC"] for s in filled_slots if s.get("found") and s.get("DC") is not None]
    if dcs:
        conn["DC"] = max(dcs)
        conn["found_components"] = True
        conn["limit_state"] = conn.get("limit_state") or "component D/C from RAG capacities"
        if not conn.get("cited"):
            cites = [s.get("cited") for s in filled_slots if s.get("cited")]
            if cites:
                conn["cited"] = cites[0]
    return conn


def scwb_and_panel_from_schedule(
    *,
    column_props: Optional[Sequence[Dict[str, Any]]] = None,
    beam_props: Optional[Sequence[Dict[str, Any]]] = None,
    fy_MPa: Optional[float] = None,
    V_design_N: Optional[float] = None,
    panel_col: Optional[Dict[str, Any]] = None,
    panel_beam_d_mm: Optional[float] = None,
) -> Dict[str, Any]:
    """Compute SCWB + panel-zone when schedule Mp/geometry inputs exist (wave2).

    Returns dict with SCWB / panel_zone results (found:false if inputs missing).
    """
    scwb = scwb_ratio(columns=column_props, beams=beam_props, fy_MPa=fy_MPa)
    pz_kwargs = {}
    pc = panel_col or ((column_props or [None])[0] if column_props else None) or {}
    if isinstance(pc, dict):
        pz_kwargs = dict(
            d_col_mm=pc.get("d_mm") or pc.get("d"),
            tw_mm=pc.get("tw_mm") or pc.get("tw"),
            bf_mm=pc.get("bf_mm") or pc.get("bf"),
            tf_mm=pc.get("tf_mm") or pc.get("tf"),
            fy_MPa=pc.get("fy_MPa", fy_MPa),
        )
    pz_kwargs["d_beam_mm"] = panel_beam_d_mm
    if panel_beam_d_mm is None and beam_props:
        b0 = beam_props[0] if beam_props else {}
        if isinstance(b0, dict):
            pz_kwargs["d_beam_mm"] = b0.get("d_mm") or b0.get("d")
    pz_kwargs["V_design_N"] = V_design_N
    pz = panel_zone_check(**{k: v for k, v in pz_kwargs.items() if v is not None})
    return {"SCWB": scwb, "panel_zone": pz}


# --- IS 4000:1992 Table 2 - WORKING-STRESS permissible applied forces (HR800-09) ---------------------------------
# IS 4000:1992 Table 2 "Maximum Permissible Applied Forces for Joints" (pdf p.4) - working loads, Note 2:
# Vob = 0.25 x Rm,min x stress area. Kept ONLY as permissible_N (serviceability / installation data); IS 800 LSD
# bolt capacity is india_connections.bolt_capacity_is800 (M20 8.8 thread 90.5 kN vs 50.8 kN here).
# M30 10.9 shank prints "148" in the PDF - a misprint: 0.25 x 1040 x 706 = 183.6 kN (thread 146 = 0.25x1040x561).
IS4000_TABLE2_Vob_kN = {
    (16, "8.8", "shank"): 40.2, (16, "8.8", "thread"): 31.4,
    (16, "10.9", "shank"): 52.3, (16, "10.9", "thread"): 40.8,
    (20, "8.8", "shank"): 65.2, (20, "8.8", "thread"): 50.8,
    (20, "10.9", "shank"): 81.6, (20, "10.9", "thread"): 63.7,
    (24, "8.8", "shank"): 93.8, (24, "8.8", "thread"): 73.2,
    (24, "10.9", "shank"): 117.0, (24, "10.9", "thread"): 91.8,
    (30, "8.8", "shank"): 146.0, (30, "8.8", "thread"): 116.0,
    (30, "10.9", "shank"): 183.6, (30, "10.9", "thread"): 146.0,
    (36, "8.8", "shank"): 211.0, (36, "8.8", "thread"): 169.0,
    (36, "10.9", "shank"): 264.0, (36, "10.9", "thread"): 212.0,
}
IS4000_TABLE2_CITE = (
    "IS 4000:1992 Table 2 - Maximum Permissible Applied Forces for Joints (working stress, Vob); "
    "M30 10.9 shank corrected 148 -> 183.6 kN (0.25 Rm As)"
)

# IS 800 Table 5 gamma_mw: shop 1.25, site 1.50
GAMMA_MW_SHOP = 1.25
GAMMA_MW_SITE = 1.50


def is4000_bolt_shear_capacity_N(
    *,
    n_bolts=None,
    diameter_mm=None,
    property_class="8.8",
    plane="thread",
    cite=None,
):
    """n x Vob from IS 4000 Table 2 as a WORKING-STRESS permissible_N (never an LSD capacity_N)."""
    missing = []
    if n_bolts is None or int(n_bolts) < 1:
        missing.append("n_bolts")
    if diameter_mm is None:
        missing.append("diameter_mm (M16/M20/M24/M30/M36)")
    key = None
    if diameter_mm is not None:
        key = (int(diameter_mm), str(property_class), str(plane).lower())
        if key not in IS4000_TABLE2_Vob_kN:
            missing.append("diameter/property_class/plane in IS 4000 Table 2")
    if missing:
        return {"found": False, "capacity_N": None, "permissible_N": None,
                "cite": cite or IS4000_TABLE2_CITE, "required_inputs": missing}
    Vob_kN = IS4000_TABLE2_Vob_kN[key]
    return {
        "found": True, "capacity_N": None, "method": "WSM",
        "permissible_N": float(n_bolts) * Vob_kN * 1000.0,
        "Vob_one_kN": Vob_kN, "n_bolts": int(n_bolts), "diameter_mm": int(diameter_mm),
        "property_class": str(property_class), "plane": str(plane).lower(),
        "cite": cite or IS4000_TABLE2_CITE,
        "note": "Working-stress permissible load (IS 4000). Not an IS 800 LSD capacity: use "
                "india_connections.bolt_capacity_is800.",
    }


def fillet_weld_capacity_is800_N(
    *,
    throat_mm=None,
    size_mm=None,
    length_mm=None,
    fu_MPa=None,
    gamma_mw=None,
    n_sides=1,
    cite=None,
    site=False,
    lj_mm=None,
    angle_deg=90.0,
):
    """IS 800:2007 LSD fillet weld (delegates to india_connections): throat K s (Table 22, 0.70), fwd =
    fu/(sqrt3 gamma_mw) (10.5.7.1.1), gamma_mw 1.25 shop / 1.50 site, long joints beta_lw (10.5.7.3)."""
    import india_connections as _C
    return _C.fillet_weld_capacity_is800_N(size_mm=size_mm, length_mm=length_mm, fu_MPa=fu_MPa, n_sides=n_sides,
                                          angle_deg=angle_deg, site=site, lj_mm=lj_mm, throat_mm=throat_mm,
                                          gamma_mw=gamma_mw, cite=cite)


def panel_zone_doubler_detail(
    pz_result: Optional[Dict[str, Any]] = None,
    *,
    plate_fy_MPa=None,
    plate_fu_MPa=None,
    plate_grade=None,
    electrode=None,
    electrode_cite=None,
    plate_cite=None,
):
    """Attach plate grade / electrode provenance to a panel_zone_check result.

    Thickness (doubler_required_mm) comes from panel_zone_check. Grade/electrode
    must come from IS 2062 (grade) and IS 814 (electrode) - never invented
    or electrode classification.
    """
    pz = dict(pz_result or {})
    t_req = pz.get("doubler_required_mm")
    detail = {
        "doubler_required_mm": t_req,
        "plate_fy_MPa": plate_fy_MPa,
        "plate_fu_MPa": plate_fu_MPa,
        "plate_grade": plate_grade,
        "electrode": electrode,
        "plate_cite": plate_cite,
        "electrode_cite": electrode_cite,
    }
    missing = []
    if t_req is None and not pz.get("found"):
        missing.append("panel_zone_check result with doubler_required_mm")
    if plate_fy_MPa is None and not plate_grade:
        missing.append("plate_fy_MPa or plate_grade (IS 2062)")
    if not electrode:
        missing.append("electrode (IS 814 / IS 816 class) from RAG — do not invent")
    if missing:
        detail.update({
            "found": False,
            "required_inputs": missing,
            "cite": "IS 800:2007 §12.11.2.3–12.11.2.4 doubler; grade/electrode from RAG",
            "note": (
                "Doubler thickness may be flagged by panel_zone_check; plate grade and "
                "electrode remain found:false until declared. E250B (12.8.2.1/12.11.1) is a design "
                "requirement checked by india_is800_s12.material_gate."
            ),
        })
        pz["doubler_detail"] = detail
        return pz

    detail.update({
        "found": True,
        "cite": plate_cite or "IS 2062 plate grade (RAG) + IS 814/816 electrode (RAG)",
        "electrode_cite": electrode_cite or "IS 814 / IS 816 electrode (RAG)",
        "note": (
            "Doubler t≈%.1f mm from panel_zone_check; plate grade/electrode from RAG — "
            "confirm mill cert (H7) before seal." % (float(t_req or 0),)
        ),
    })
    pz["doubler_detail"] = detail
    # Thickness path may still fail shear until doubler is provided in the model
    return pz


# End-plate / continuity capacity (D3 ruling: no "eor_documented" bypass). A capacity is accepted only when it is
# derived from geometry + an IS 800 clause (source rag/corpus/is800/computed) and carries a cite.
END_PLATE_RN_OK_SOURCES = frozenset({"rag", "corpus", "qfm", "live_rag", "is800", "is_800", "computed"})
END_PLATE_RN_REFUSED_SOURCES = frozenset({
    "assumed", "assumption", "silent", "silent_default", "invented", "placeholder", "todo", "tbd", "guess",
    "thin_air", "eor_documented", "eor", "documented", "explicit", "eor_explicit",
})


def _norm_src(s):
    return (str(s or "").strip().lower().replace(" ", "_").replace("-", "_"))


def end_plate_or_continuity_capacity_N(
    *,
    capacity_N=None,
    Rn=None,
    cite=None,
    source=None,
    limit_state=None,
    cfg=None,
    demand_N=None,
):
    """End-plate / continuity capacity. Accepted only with an IS 800-derived source (rag/corpus/is800/computed);
    'eor_documented' / assumed sources are refused (D3: no foreign or undocumented design basis). found:false
    otherwise - never invented. Section 12 demands (1.2 Mp) come from india_is800_s12."""
    cfg = cfg if isinstance(cfg, dict) else {}
    ep = cfg.get("end_plate") if isinstance(cfg.get("end_plate"), dict) else {}
    cont = cfg.get("continuity") if isinstance(cfg.get("continuity"), dict) else {}
    cite = (cite or cfg.get("end_plate_Rn_cite") or cfg.get("end_plate_cite")
            or ep.get("cite") or ep.get("Rn_cite") or cont.get("cite"))
    src = _norm_src(source or cfg.get("end_plate_Rn_source") or cfg.get("end_plate_source")
                    or ep.get("source") or ep.get("Rn_source") or cont.get("source"))
    cap = capacity_N if capacity_N is not None else Rn
    if cap is None:
        cap = (cfg.get("end_plate_capacity_N") or cfg.get("end_plate_Rn") or ep.get("capacity_N") or ep.get("Rn")
               or cont.get("capacity_N") or cont.get("Rn"))
    dem = demand_N if demand_N is not None else ep.get("demand_N")
    default_cite = "IS 800:2007 §10 / §12.11 end-plate / continuity"
    if cap is not None and float(cap) > 0 and (not src or src in END_PLATE_RN_OK_SOURCES) and \
            src not in END_PLATE_RN_REFUSED_SOURCES:
        out = {"found": True, "capacity_N": float(cap), "Rn": float(cap), "limit_state": limit_state,
               "source": src or "rag", "resolved_via": "rag", "cite": cite or default_cite,
               "note": "Capacity from IS 800 geometry + clause (supplied) - not invented."}
        if dem is not None:
            out["DC"] = float(dem) / float(cap)
            out["demand_N"] = float(dem)
        return out
    reasons = []
    if cap is None or float(cap) <= 0:
        reasons.append("capacity_N derived from geometry + IS 800 clause (source rag/is800/computed)")
    if src in END_PLATE_RN_REFUSED_SOURCES:
        reasons.append("source %r refused (D3: no eor_documented / assumed capacities)" % src)
    return {"found": False, "capacity_N": None, "Rn": None, "source": src or None, "resolved_via": "found_false",
            "cite": cite or default_cite, "required_inputs": reasons,
            "note": "End-plate/continuity capacity found:false - derive from geometry + IS 800 clause; never invent.",
            "demand_N": float(dem) if dem is not None else None, "DC": None}


# --- complete-gap wave3: base-plate bending, Whitmore/block shear, Pn, PZ-in-model ---

def base_plate_bending_check(
    *,
    P_N=None,
    M_Nmm=None,
    plate_B_mm=None,
    plate_L_mm=None,
    plate_t_mm=None,
    fy_plate_MPa=None,
    cantilever_m_mm=None,
    bearing_pressure_MPa=None,
    capacity_bending_N=None,
    capacity_bending_Nmm=None,
    gamma_m0=None,
    cited=None,
    a_mm=None,
    b_mm=None,
    tf_col_mm=None,
):
    """IS 800:2007 7.4.3.1 slab-base thickness (concentric axial compression):
    ts = sqrt(2.5 w (a^2 - 0.3 b^2) gamma_m0 / fy) > tf. With only one projection m: b = 0 (a = m).
    DC = (t_req / t_prov)^2 (strength ratio, HR800-12). For P + M use india_connections.base_plate_design.
    found:false when geometry is not declared - thickness is never invented or sized from demand.
    """
    gm0 = float(gamma_m0 if gamma_m0 is not None else GAMMA_M0_DEFAULT)
    cite = cited or "IS 800:2007 7.4.3.1 ts = sqrt(2.5 w (a^2-0.3b^2) gamma_m0/fy) > tf"
    missing = []
    if capacity_bending_N is not None and P_N is not None and float(capacity_bending_N) > 0:
        dc = float(P_N) / float(capacity_bending_N)
        return {"found": True, "DC": dc, "capacity_N": float(capacity_bending_N),
                "capacity": {"capacity_N": float(capacity_bending_N), "path": "supplied_capacity_N"},
                "cite": cite, "cited": cite, "note": "Base-plate D/C from a supplied capacity - t not invented."}
    if capacity_bending_Nmm is not None and M_Nmm is not None and float(capacity_bending_Nmm) > 0:
        dc = float(M_Nmm) / float(capacity_bending_Nmm)
        return {"found": True, "DC": dc, "capacity_Nmm": float(capacity_bending_Nmm),
                "capacity": {"capacity_Nmm": float(capacity_bending_Nmm), "path": "supplied_capacity_Nmm"},
                "cite": cite, "cited": cite, "note": "Base-plate moment D/C from a supplied capacity."}
    if M_Nmm:
        return {"found": False, "DC": None, "capacity": {}, "cite": cite,
                "required_inputs": ["P+M base: use india_connections.base_plate_design (7.4.1 linear bearing)"],
                "missing": ["moment present - 7.4.3.1 applies to axial compression only (7.4.3.2)"],
                "note": "7.4.3.1 is for concentric compression; eccentric bases need 7.4.3.2 special calculation."}
    a = a_mm if a_mm is not None else cantilever_m_mm
    b = b_mm if b_mm is not None else (0.0 if cantilever_m_mm is not None else None)
    fy = fy_plate_MPa
    t_prov = plate_t_mm
    w = bearing_pressure_MPa
    if w is None and P_N is not None and plate_B_mm and plate_L_mm:
        area = float(plate_B_mm) * float(plate_L_mm)
        if area > 0:
            w = float(P_N) / area
    if a is None:
        missing.append("projections a_mm/b_mm (or cantilever_m_mm) - declared geometry")
    if fy is None:
        missing.append("fy_plate_MPa (IS 2062 Table 3 for the plate thickness)")
    if t_prov is None:
        missing.append("plate_t_mm declared (do not invent t)")
    if w is None:
        missing.append("bearing_pressure_MPa or P_N with plate_B_mm x plate_L_mm")
    if missing:
        return {"found": False, "DC": None, "capacity": {}, "t_required_mm": None,
                "t_provided_mm": float(t_prov) if t_prov is not None else None,
                "required_inputs": missing, "missing": missing, "cite": cite,
                "note": "Base-plate thickness found:false - declared geometry required; never invent thickness."}
    a = float(a); b = float(b or 0.0); fy = float(fy); t_prov = float(t_prov); w = float(w)
    t_req = math.sqrt(max(2.5 * w * (a * a - 0.3 * b * b) * gm0 / fy, 0.0))
    dc = (t_req / t_prov) ** 2 if t_prov > 0 else None
    ts_gt_tf = None if tf_col_mm is None else (t_prov > float(tf_col_mm))
    return {
        "found": True, "DC": dc, "t_required_mm": t_req, "t_provided_mm": t_prov, "a_mm": a, "b_mm": b,
        "m_mm": a, "w_MPa": w, "fy_plate_MPa": fy, "gamma_m0": gm0, "ts_gt_tf": ts_gt_tf,
        "capacity": {"t_required_mm": t_req, "t_provided_mm": t_prov, "path": "IS800_7.4.3.1"},
        "capacity_N": None, "cite": cite, "cited": cite,
        "note": "DC = (t_req/t_prov)^2 per 7.4.3.1; ts > tf also required.",
        "pass": (dc is not None and dc <= 1.0 and ts_gt_tf is not False),
    }


def gusset_whitmore_capacity_N(
    *,
    whitmore_width_mm=None,
    t_gusset_mm=None,
    fy_MPa=None,
    L_wt_mm=None,
    w_brace_mm=None,
    gamma_m0=None,
    capacity_N=None,
    cite=None,
):
    """Gusset Whitmore-section yield. The 30-degree Whitmore width is ENGINEERING PRACTICE (not an IS 800 clause);
    yield per IS 800 6.2 (fy/gamma_m0). Compression buckling: india_connections.whitmore_buckling (12.7.3.4/12.8.3.4)."""
    import india_connections as _C
    if capacity_N is not None and float(capacity_N) > 0:
        return {"found": True, "capacity_N": float(capacity_N), "cite": cite or _C.WHITMORE_CITE,
                "path": "supplied_capacity_N"}
    r = _C.whitmore_section(t_gusset_mm=t_gusset_mm, fy_MPa=fy_MPa, w_start_mm=w_brace_mm, L_conn_mm=L_wt_mm,
                            whitmore_width_mm=whitmore_width_mm)
    if r.get("found"):
        r.update(t_gusset_mm=float(t_gusset_mm), fy_MPa=float(fy_MPa), path="whitmore_yield",
                 gamma_m0=float(gamma_m0 or GAMMA_M0_DEFAULT))
    return r


def gusset_block_shear_capacity_N(
    *,
    capacity_N=None,
    Avg_mm2=None,
    Atn_mm2=None,
    fy_MPa=None,
    fu_MPa=None,
    gamma_m0=None,
    gamma_m1=None,
    cite=None,
    Avn_mm2=None,
    Atg_mm2=None,
):
    """Gusset block shear - IS 800 6.4.1: the SMALLER of both expressions (HR800-11). All four areas (Avg, Avn,
    Atg, Atn) are required; with any missing the result is found:false (the first expression alone is +9.5 %
    unconservative on a typical gusset)."""
    if capacity_N is not None and float(capacity_N) > 0:
        return {"found": True, "capacity_N": float(capacity_N), "cite": cite or "IS 800:2007 6.4.1",
                "path": "supplied_capacity_N"}
    r = block_shear_6_4_1(Avg_mm2=Avg_mm2, Avn_mm2=Avn_mm2, Atg_mm2=Atg_mm2, Atn_mm2=Atn_mm2, fy_MPa=fy_MPa,
                          fu_MPa=fu_MPa, gamma_m0=float(gamma_m0 or GAMMA_M0_DEFAULT),
                          gamma_m1=float(gamma_m1 or 1.25))
    r["path"] = "section_6_4_1_both_expressions"
    if r.get("found"):
        r.update(fy_MPa=float(fy_MPa), fu_MPa=float(fu_MPa))
    return r


def column_base_or_splice_Pn_capacity_N(
    *,
    capacity_N=None,
    cite=None,
    limit_state=None,
    demand_P_N=None,
    cfg=None,
    geometry=None,
    plate_B_mm=None,
    plate_L_mm=None,
    plate_t_mm=None,
    bearing_stress_MPa=None,
    fck_MPa=None,
    bearing_factor=None,
    capacity_bearing_N=None,
    anchor_n=None,
    anchor_dia_mm=None,
    anchor_grade=None,
    capacity_one_anchor_N=None,
    capacity_anchor_N=None,
):
    """Column base / splice axial Pn — RAG capacity or cfg geometry + RAG formulas.

    Never reuse beam bolt-group shear on P_N. Paths:
      1) capacity_N from LIVE RAG (direct)
      2) cfg/disclosed plate plan + RAG bearing stress/factor → bearing Pn
      3) cfg/disclosed anchors + RAG per-anchor → anchor Pn
      Governing = min of available component capacities when both present.
    found:false if neither RAG capacity nor (geometry + RAG formula). Optional
    demand_P_N yields DC when capacity present.
    """
    cite = cite or "IS 800:2007 §7.4 / §10 column base or splice axial"
    geo_res = resolve_base_or_splice_geometry(cfg, geometry=geometry)
    geo = geo_res.get("geometry") or {}
    if plate_B_mm is None:
        plate_B_mm = geo.get("plate_B_mm")
    if plate_L_mm is None:
        plate_L_mm = geo.get("plate_L_mm")
    if plate_t_mm is None:
        plate_t_mm = geo.get("plate_t_mm")
    if fck_MPa is None:
        fck_MPa = geo.get("fck_MPa")
    if anchor_n is None:
        anchor_n = geo.get("anchor_n")
    if anchor_dia_mm is None:
        anchor_dia_mm = geo.get("anchor_dia_mm")
    if anchor_grade is None:
        anchor_grade = geo.get("anchor_grade")

    components = {}
    if capacity_N is not None and float(capacity_N) > 0:
        components["rag_direct"] = {
            "found": True, "capacity_N": float(capacity_N), "cite": cite, "path": "rag_capacity_N",
        }

    br = base_plate_bearing_capacity_N(
        plate_B_mm=plate_B_mm, plate_L_mm=plate_L_mm,
        bearing_stress_MPa=bearing_stress_MPa, fck_MPa=fck_MPa,
        bearing_factor=bearing_factor, capacity_N=capacity_bearing_N, cite=cite,
    )
    if br.get("found"):
        components["bearing"] = br

    an = anchor_group_capacity_N(
        n_anchors=anchor_n, capacity_one_N=capacity_one_anchor_N,
        dia_mm=anchor_dia_mm, grade=anchor_grade,
        capacity_N=capacity_anchor_N, cite=cite,
    )
    if an.get("found"):
        components["anchors"] = an

    if not components:
        missing = [
            "capacity_N from LIVE RAG base-plate/anchor/splice "
            "(do not apply beam bolt shear to P_N)",
            "OR cfg plate_B/L + RAG bearing_stress/factor",
            "OR cfg anchor_n + RAG capacity_one_anchor_N",
        ]
        return {
            "found": False,
            "capacity_N": None,
            "DC": None,
            "demand_P_N": float(demand_P_N) if demand_P_N is not None else None,
            "required_inputs": missing,
            "geometry": {
                "plate_B_mm": plate_B_mm, "plate_L_mm": plate_L_mm,
                "plate_t_mm": plate_t_mm, "anchor_n": anchor_n,
                "anchor_dia_mm": anchor_dia_mm, "cfg_geometry_found": bool(geo_res.get("found")),
            },
            "bearing_detail": br,
            "anchor_detail": an,
            "cite": cite,
            "note": (
                "Column splice/base Pn found:false — need RAG axial capacity or "
                "cfg-disclosed plate/anchor geometry + RAG capacity formulas; "
                "beam bolt group must not be applied to P_N."
            ),
        }

    # Governing = min of available component capacities
    caps = [(k, float(v["capacity_N"])) for k, v in components.items() if v.get("capacity_N")]
    gov_key, gov_cap = min(caps, key=lambda x: x[1])
    dc = None
    if demand_P_N is not None and gov_cap > 0:
        dc = float(demand_P_N) / gov_cap
    return {
        "found": True,
        "capacity_N": gov_cap,
        "DC": dc,
        "demand_P_N": float(demand_P_N) if demand_P_N is not None else None,
        "governing": gov_key,
        "components": {k: {"capacity_N": v.get("capacity_N"), "path": v.get("path"), "cite": v.get("cite")}
                       for k, v in components.items()},
        "geometry": {
            "plate_B_mm": plate_B_mm, "plate_L_mm": plate_L_mm,
            "plate_t_mm": plate_t_mm, "anchor_n": anchor_n,
            "anchor_dia_mm": anchor_dia_mm, "cfg_geometry_found": bool(geo_res.get("found")),
        },
        "limit_state": limit_state or "column axial Pn (base/splice)",
        "cite": cite,
        "note": (
            "Axial Pn from RAG and/or cfg geometry + RAG formulas — not invented; "
            "not from beam bolt shear. Governing=%s." % gov_key
        ),
    }


def panel_zone_apply_doubler_in_model(
    pz_result=None,
    *,
    doubler_t_mm_in_model=None,
    cfg=None,
):
    """Re-evaluate panel zone when doubler thickness is present in the model/cfg.

    If doubler_t_mm_in_model (or cfg['panel_zone_doubler_t_mm']) is provided and the
    prior panel_zone_check inputs are retained on pz_result['inputs'], re-run with
    doubler_t_mm. Otherwise document FAIL / found detail until plate is in cfg —
    do not invent doubler thickness.
    """
    pz = dict(pz_result or {})
    cfg = cfg or {}
    t_model = doubler_t_mm_in_model
    if t_model is None:
        t_model = cfg.get("panel_zone_doubler_t_mm") or cfg.get("doubler_t_mm")
    detail = {
        "doubler_t_mm_in_model": float(t_model) if t_model is not None else None,
        "cite": "IS 800:2007 §12.11.2.3–12.11.2.4 doubler in model/cfg",
    }
    if t_model is None:
        detail.update({
            "found": False,
            "required_inputs": ["doubler_t_mm_in_model or cfg['panel_zone_doubler_t_mm']"],
            "note": (
                "Panel-zone shear remains FAIL / pending until doubler plate thickness is "
                "placed in the model or cfg — sizing from panel_zone_check is advisory only; "
                "do not invent plate in model."
            ),
            "panel_zone_pass": pz.get("pass"),
            "doubler_required_mm": pz.get("doubler_required_mm"),
        })
        pz["doubler_in_model"] = detail
        return pz

    inputs = dict(pz.get("inputs") or {})
    need = ("d_col_mm", "tw_mm", "bf_mm", "tf_mm", "d_beam_mm", "V_design_N", "fy_MPa")
    if not all(inputs.get(k) is not None for k in need):
        # Cannot re-run without stored inputs — attach provisionally
        detail.update({
            "found": True,
            "doubler_provided_mm": float(t_model),
            "recomputed": False,
            "required_inputs": ["pz_result['inputs'] with panel_zone_check kwargs to re-run"],
            "note": (
                "Doubler t=%.1f mm disclosed in model/cfg; re-run panel_zone_check with "
                "doubler_t_mm to confirm shear/thickness pass." % float(t_model)
            ),
        })
        pz["doubler_in_model"] = detail
        pz["doubler_provided_mm"] = float(t_model)
        return pz

    recomputed = panel_zone_check(
        d_col_mm=inputs["d_col_mm"],
        tw_mm=inputs["tw_mm"],
        bf_mm=inputs["bf_mm"],
        tf_mm=inputs["tf_mm"],
        d_beam_mm=inputs["d_beam_mm"],
        V_design_N=inputs["V_design_N"],
        fy_MPa=inputs["fy_MPa"],
        doubler_t_mm=float(t_model),
        gamma_m0=inputs.get("gamma_m0", GAMMA_M0_DEFAULT),
        # engine checks (2026-11): the doubler at its own grade / fy (E250 band when not declared), never the column's
        doubler_grade=cfg.get("panel_zone_doubler_grade") or inputs.get("doubler_grade"),
        doubler_fy_MPa=cfg.get("panel_zone_doubler_fy_MPa") or inputs.get("doubler_fy_MPa"),
    )
    detail.update({
        "found": True,
        "recomputed": True,
        "doubler_provided_mm": float(t_model),
        "panel_zone_pass": recomputed.get("pass"),
        "DC_shear": recomputed.get("DC_shear"),
        "note": (
            "Panel zone re-checked with doubler t=%.1f mm in model/cfg." % float(t_model)
        ),
    })
    recomputed["doubler_in_model"] = detail
    if pz.get("doubler_detail"):
        recomputed["doubler_detail"] = pz["doubler_detail"]
    return recomputed


def scwb_multi_joint(
    joints=None,
    *,
    fy_MPa=None,
    representative_only=False,
):
    """Multi-joint SCWB from an explicit joint list. Each joint: {columns: [...], beams: [...], id?}.

    WP2.4: a 'representative joint' is NOT acceptable - every SMF joint from the model connectivity must be
    checked (india_is800_s12.joints_from_model + scwb_joint, with axial-reduced Mpc). Empty -> found:false.
    """
    cite = "IS 800:2007 §12.11.3.2 ΣMpc/ΣMpb ≥ 1.2"
    if not joints:
        return {
            "found": False,
            "scope": "representative_joint_optional_multi",
            "joints": [],
            "cite": cite,
            "required_inputs": ["joints=[{columns, beams, id?}, ...]"],
            "note": ("SCWB must be evaluated at every SMF joint from model connectivity "
                     "(india_is800_s12.joints_from_model / scwb_joint) - no representative joint."),
        }
    results = []
    for i, j in enumerate(joints):
        j = j or {}
        r = scwb_ratio(
            columns=j.get("columns") or j.get("column_props"),
            beams=j.get("beams") or j.get("beam_props"),
            fy_MPa=j.get("fy_MPa", fy_MPa),
        )
        r = dict(r)
        r["joint_id"] = j.get("id") or j.get("joint_id") or "joint_%d" % i
        results.append(r)
    any_found = any(r.get("found") for r in results)
    worst = None
    for r in results:
        if r.get("found") and r.get("ratio") is not None:
            if worst is None or r["ratio"] < worst:
                worst = r["ratio"]
    return {
        "found": any_found,
        "scope": "representative_only" if (representative_only or len(results) == 1) else "multi_joint",
        "n_joints": len(results),
        "worst_ratio": worst,
        "pass": (worst is not None and worst >= 1.2) if any_found else None,
        "joints": results,
        "cite": cite,
        "note": ("SCWB from the provided joint list; worst sum(Mpc)/sum(Mpb) reported. A single joint does not "
                 "demonstrate 12.11.3.2 - use india_is800_s12 for every joint."),
    }



# --- HR polish Wave D: Whitmore / block shear status object -------------------

def gusset_whitmore_block_shear_status(
    *,
    whitmore=None,
    block_shear=None,
    rag_hit=None,
    disclosed=None,
):
    """Consistent status object for gusset Whitmore + block shear (Wave D).

    Prefer RAG numeric capacity or disclosed geometry helpers. Emit found:false
    when corpus misses — never invent Whitmore width / block-shear areas.
    ``disclosed`` carries declared geometry (bw/t/fy or Avg/Avn/Atg/Atn).
    """
    disclosed = disclosed or {}
    rag_hit = rag_hit or {}

    # Whitmore
    if whitmore is None:
        w_kwargs = {}
        if rag_hit.get("whitmore_capacity_N") is not None:
            w_kwargs["capacity_N"] = rag_hit["whitmore_capacity_N"]
            w_kwargs["cite"] = rag_hit.get("whitmore_cite") or rag_hit.get("cite")
        else:
            for k in ("whitmore_width_mm", "t_gusset_mm", "fy_MPa", "L_wt_mm", "w_brace_mm",
                      "gamma_m0", "capacity_N", "cite"):
                if disclosed.get(k) is not None:
                    w_kwargs[k] = disclosed[k]
                elif rag_hit.get(k) is not None:
                    w_kwargs[k] = rag_hit[k]
        whitmore = gusset_whitmore_capacity_N(**w_kwargs) if w_kwargs else gusset_whitmore_capacity_N()

    # Block shear
    if block_shear is None:
        b_kwargs = {}
        if rag_hit.get("block_shear_capacity_N") is not None:
            b_kwargs["capacity_N"] = rag_hit["block_shear_capacity_N"]
            b_kwargs["cite"] = rag_hit.get("block_shear_cite") or rag_hit.get("cite")
        else:
            for k in ("Avg_mm2", "Avn_mm2", "Atg_mm2", "Atn_mm2", "fy_MPa", "fu_MPa", "gamma_m0", "gamma_m1",
                      "capacity_N", "cite"):
                if disclosed.get(k) is not None:
                    b_kwargs[k] = disclosed[k]
                elif rag_hit.get(k) is not None:
                    b_kwargs[k] = rag_hit[k]
        block_shear = (
            gusset_block_shear_capacity_N(**b_kwargs) if b_kwargs
            else gusset_block_shear_capacity_N()
        )

    w_found = bool(whitmore.get("found"))
    b_found = bool(block_shear.get("found"))
    return {
        "component": "gusset_whitmore_block_shear",
        "found": w_found and b_found,
        "whitmore": whitmore,
        "block_shear": block_shear,
        "status": (
            "ok" if (w_found and b_found) else
            "partial" if (w_found or b_found) else
            "found_false"
        ),
        # HR800-11: 12.7.3.2 / 12.8.3.2 make block shear mandatory for brace connections - a missing check blocks
        "blocks_complete": not (w_found and b_found),
        "note": (
            "Whitmore (engineering practice) + block shear (IS 800 6.4.1, both expressions) evaluated."
            if (w_found and b_found) else
            "Whitmore/block shear found:false - IS 800 12.7.3.2/12.8.3.2 require block shear for brace "
            "connections: this BLOCKS COMPLETE until the gusset geometry is declared."
        ),
        "policy": "rag_or_disclosed_else_found_false",
    }



def composite_is11384_worksheet_stubs(cfg=None):
    """WP2.9: composite floor worksheet. Composite beams are IS 11384 (not in the corpus) -> found:false slots.
    Scope 'bare_steel' replaces them with IS 800 8.2 bare-steel + construction-stage checks (see COMPOSITE_INDIA.md)."""
    cfg = cfg or {}
    scope = str(cfg.get("composite_scope") or "").lower()

    def _slot(component, note, cite):
        return {"component": component, "found": False, "DC": None, "capacity": {}, "cited": None,
                "cite": cite, "note": note}
    slots = [
        _slot("is11384_composite_strength", "IS 11384 composite flexure - not in corpus (found:false)", "IS 11384"),
        _slot("is11384_shear_connectors", "IS 11384 shear connectors - not in corpus (found:false)", "IS 11384"),
        _slot("bare_steel_8_2", "bare-steel IS 800 8.2.1.2 / 8.2.2 check of each floor beam",
              "IS 800:2007 8.2"),
        _slot("construction_stage", "unshored wet-concrete stage: 8.2.2 with pre-hardening restraint + camber",
              "IS 800:2007 8.2.2"),
    ]
    return {"status": "stubs", "scope": scope or None,
            "cite": "IS 11384 (not in corpus); IS 800:2007 8.2 bare-steel scope - COMPOSITE_INDIA.md",
            "policy": "found:false until bare_steel (IS 800 8.2 + construction stage) or delegated scope is recorded",
            "blocks_complete": scope not in ("bare_steel", "bare-steel", "delegated"),
            "slots": slots}


def h6_h7_residual_status(cfg=None, pkg=None):
    """H6 / H7 status (WP2.9, HR800-13/14).

    H6 composite floors: composite steel-concrete beams are IS 11384 (not in the corpus) -> found:false. IS 800:2007
    has no composite chapter. Allowed scopes: bare-steel design (IS 800 8.2 incl. construction stage) or delegation.
    H7 E250B: IS 800 12.8.2.1 (SCBF braces) / 12.11.1 (SMF) make IS 2062 E250B a DESIGN requirement (checked by
    india_is800_s12.material_gate) - blocking, not a procurement note.
    """
    cfg = cfg or {}
    pkg = pkg or {}
    composite_declared = bool(cfg.get("composite") or cfg.get("composite_floor")
                              or isinstance(pkg.get("composite_design"), dict)
                              or "composite" in str(cfg.get("floor_system", "")).lower())
    scope = str(cfg.get("composite_scope") or "").lower()
    h6 = {
        "id": "H6",
        "title": "Composite floor (IS 11384 - not in corpus)",
        "found": False,
        "status": ("bare_steel_scope" if scope in ("bare_steel", "bare-steel") else
                   "delegated" if scope == "delegated" else "found_false"),
        "blocking": bool(composite_declared and scope not in ("bare_steel", "bare-steel", "delegated")),
        "pe_stamp": None,
        "pe_stamp_invented": False,
        "slots": ["IS 11384 composite design (found:false)", "bare-steel IS 800 8.2 check",
                  "construction-stage (wet concrete) IS 800 8.2.2 check"],
        "note": ("Composite beams: IS 11384 governs and is not in the corpus (found:false). Declare "
                 "cfg['composite_scope'] = 'bare_steel' (IS 800 8.2 incl. construction stage) or 'delegated'."),
        "cite": "IS 11384 (not in corpus); IS 800:2007 8.2 bare-steel scope - see COMPOSITE_INDIA.md",
        "composite_declared": composite_declared,
    }
    h7 = {
        "id": "H7",
        "title": "IS 2062 E250B for SCBF braces (12.8.2.1) and SMF members (12.11.1)",
        "found": False,
        "status": "design_requirement",
        "blocking": True,
        "pe_stamp": None,
        "pe_stamp_invented": False,
        "note": ("E250B is a design requirement checked per member by india_is800_s12.material_gate; IS 1161 "
                 "YSt tubes do not satisfy it."),
        "cite": "IS 800:2007 12.8.2.1 / 12.11.1",
    }
    return {"H6": h6, "H7": h7, "blocking": bool(h6["blocking"] or h7["blocking"]),
            "status": "residuals", "policy": "no_pe_invent; E250B is a design check"}


# =====================================================================================================
# WP2.3  IS 800:2007 member-capacity layer (N, mm, MPa). Review HR800-08/13/19/20, HREX1-X-02, HREX2-X-01.
# Every result is a dict with the inputs, the clause, and found:false (never a silent default) when an
# input is missing. Clause values were read from the IS 800:2007 PDF (Tables 2, 5, 10, 17, 18, 42; 6.2-6.4;
# 7.1.2; 8.2.1.2; 8.2.2; 8.4; 9.2.2; 9.3; Annex E) and IS 2062 (Part 1):2025 Table 3.
# =====================================================================================================
GAMMA_M1_DEFAULT = 1.25          # IS 800 Table 5 (ultimate stress)
G_DEFAULT_MPA = 0.769e5          # IS 800 2.2.4.1 modulus of rigidity
POISSON = 0.3                    # IS 800 2.2.4.1

# IS 2062 (Part 1):2025 Table 3 "Mechanical Properties": Rm min (MPa) and ReH min (MPa) for thickness bands
# <=16, >16-40, >40-100, >100 mm (pdf pp.8-9; qualities A/BR/B0/C).
IS2062_TABLE3 = {
    "E235": (360.0, (235.0, 225.0, 215.0, 195.0)),
    "E250": (410.0, (250.0, 240.0, 230.0, 210.0)),
    "E275": (430.0, (275.0, 265.0, 255.0, 225.0)),
    "E300": (440.0, (300.0, 290.0, 280.0, 250.0)),
    "E350": (490.0, (350.0, 330.0, 320.0, 290.0)),
    "E410": (540.0, (410.0, 390.0, 380.0, 350.0)),
    "E450": (570.0, (450.0, 430.0, 420.0, 390.0)),
    "E500": (580.0, (500.0, 480.0, 470.0, 450.0)),
    "E550": (650.0, (550.0, 530.0, 520.0, None)),
    "E600": (700.0, (600.0, 580.0, 570.0, None)),
    "E650": (750.0, (650.0, 630.0, 620.0, None)),
}
IS2062_CITE = "IS 2062 (Part 1):2025 Table 3 (ReH min by thickness band; Rm min)"
IS2062_QUALITIES = ("A", "BR", "B0", "C", "B")


def parse_is2062_grade(grade):
    """'E250', 'E 250 BR', 'IS 2062 E250B0', 'E250B' -> ('E250', 'BR'|'B0'|'C'|'A'|'B'|None)."""
    import re as _re
    if not grade:
        return None, None
    s = str(grade).upper().replace("IS2062", "").replace("IS 2062", "").replace(" ", "").replace("-", "")
    m = _re.search(r"E(\d{3})(BR|B0|BO|C|A|B)?", s)
    if not m:
        return None, None
    q = m.group(2)
    if q == "BO":
        q = "B0"
    return "E" + m.group(1), q


def is2062_properties(grade, t_mm):
    """fy (ReH) and fu (Rm) from IS 2062:2025 Table 3 for the element thickness t (mm)."""
    key, quality = parse_is2062_grade(grade)
    if key not in IS2062_TABLE3 or t_mm is None or float(t_mm) <= 0:
        return {"found": False, "fy_MPa": None, "fu_MPa": None, "grade": grade, "t_mm": t_mm,
                "cite": IS2062_CITE,
                "required_inputs": ["IS 2062 grade E235..E650", "governing thickness t_mm"]}
    fu, bands = IS2062_TABLE3[key]
    t = float(t_mm)
    idx = 0 if t <= 16 else 1 if t <= 40 else 2 if t <= 100 else 3
    fy = bands[idx]
    if fy is None:
        return {"found": False, "fy_MPa": None, "fu_MPa": fu, "grade": key, "t_mm": t, "cite": IS2062_CITE,
                "note": "Table 3 gives no ReH for this grade above 100 mm (mutual agreement, Note 4)"}
    band = ("<=16", ">16-40", ">40-100", ">100")[idx]
    return {"found": True, "fy_MPa": fy, "fu_MPa": fu, "grade": key, "quality": quality, "t_mm": t,
            "thickness_band_mm": band, "cite": IS2062_CITE}


def fy_is2062(grade, t_mm):
    """THE IS 2062 (Part 1):2025 Table 3 yield band of the engine (engine checks fix C, 2026-11): ReH min (MPa) of an
    IS 2062 grade for the thickness t_mm of the part -- columns (5)-(8) of Table 3, '<= 16', '> 16 to 40',
    '> 40 to 100', '> 100' mm (corpus documents/standards/IS_2062_Part_1_2025/tables/
    IS_2062_Part_1_2025_p006_010_003_p009.md; e.g. E 250: 250 / 240 / 230 / 210, E 350: 350 / 330 / 320 / 290).
    Every place in the engine that takes fy from a thickness uses it: member sections (material_for_section, max(tf,
    tw)), plates and stiffeners (india_connections.plate_fy_is2062 / plate_fy_band), the PEB knee and fly-brace
    checks, the crane bracket, and the PEB sizer (peb_autosize.plate_fy).  A gold cfg imports it:
        from india_is800 import fy_is2062        # fy_is2062("E250", 18.0) -> 240.0
    grade: 'E250', 'E 250 BR', 'IS 2062 E350B0', ...  Raises when the grade or thickness is unknown (no default 250)."""
    r = is2062_properties(grade, t_mm)
    if not r["found"]:
        raise ValueError("fy_is2062: %s" % (r.get("note") or r.get("required_inputs")))
    return r["fy_MPa"]


def _props(sec):
    if isinstance(sec, dict):
        return sec
    import sections as _S
    return _S.props(sec)


def governing_thickness_mm(p):
    """IS 2062 thickness for fy: max(tf, tw) for rolled I/channel (review HR800-13); t for angles/CHS."""
    vals = [v for v in (p.get("tf"), p.get("tw")) if v]
    return max(vals) if vals else None


def material_for_section(sec, grade=None, *, process=None):
    """fy/fu for a section: IS 1161 grade for CHS, IS 2062 Table 3 with max(tf, tw) otherwise."""
    p = _props(sec)
    if p.get("section_type") == "CHS":
        import sections as _S
        m = _S.chs_material(grade, process)
        m["found"] = bool(m.get("material_found"))
        m["cite"] = m.get("material_cite")
        return m
    r = is2062_properties(grade, governing_thickness_mm(p))
    r["t_governing"] = "max(tf, tw)"
    return r


def _welded_I(p, welded):
    """welded flag for an I-section: the caller's flag, or the section's own record (a welded plate I registered by
    sections.register_welded_I -- PEB 2026-10).  Rolled IS 808 rows and boxes keep the caller's flag."""
    return bool(welded) or (p.get("section_type") == "I" and bool(p.get("welded")))


# ---------------------------------------------------------------- 3.7.2(d) effective section (PEB, 2026-10)
CITE_3_7_2D = ("IS 800:2007 3.7.2(d): slender (Class 4) cross-section -- effective section by deducting the width of "
               "each compression plate element in excess of its semi-compact (Class 3) limit of Table 2")
# Engineering basis (lead ruling, 2026-11-06, engine checks fix B): which Table 2 web limit the effective AREA takes.
# Corpus IS_800_2007.md: 9.3.2.2 "Pdy, Pdz = design strength under axial compression as governed by buckling about
# minor (y) and major (z) axis"; 7.1.2 Pd = Ae fcd, "Ae = effective sectional area as defined in 7.3.2"; 7.3.2 "Except
# as modified in 3.7.2 (Class 4), the gross sectional area shall be taken as the effective sectional area ... so long
# as the section is semi-compact or better"; 3.7.2(d) "deducting width of the compression plate element in excess of
# the semi-compact section limit".  (The ruling's "7.3.2.1" is clause 7.3.2 of the corpus text, which has no 7.3.2.1.)
PD_BASIS_3_7_2D = (
    "Lead ruling 1 (2026-11-06): Pd in 7.1.2 / 9.3.2.2 is the design strength under axial compression alone (9.3.2.2 "
    "'Pdy, Pdz = design strength under axial compression'; 7.1.2 Pd = Ae fcd, Ae as defined in 7.3.2).  For I and box "
    "sections Pd is always taken from the Table 2 class under axial compression alone: a web (or box plate) with "
    "d/t > 42 eps is slender there and Pd uses the 3.7.2(d) effective area with the 42 eps web (7.3.2 as modified in "
    "3.7.2 Class 4) -- one Pd per member and design length, whatever the combination's moments.  Nd (9.3.1), Md, Mdy "
    "and the LTB resistance stay on the combination's class (the 'generally' web rows with its r1 / r2 when it has "
    "major-axis bending; Ze_eff with the web kept to 126 eps / (1 + 2 r2) tw for a slender combination).")
# Steltic ruling D-T11 (lead ruling 2, 2026-11-06): the web class under axial compression with minor-axis bending only.
# Corpus IS_800_2007.md 3.7.1 (OCR order scrambled): "... each element of a cross-section subjected to compression due
# to axial force, moment or shear"; Table 2 web rows: "axial compression ... 42e", "generally ... r1, r2" (WEB_ROWS_CITE).
D_T11_NEGLIGIBLE_MZ = 0.05
D_T11_CITE = (
    "Steltic ruling D-T11 (2026-11-06), IS 800 3.7.1 / Table 2: each element is classified by the stress it carries "
    "(3.7.1 'each element of a cross-section subjected to compression due to axial force, moment or shear').  With "
    "axial compression and no meaningful major-axis moment (|Mz| <= 0.05 Mdz, Mdz the section's 8.2.1.2 design "
    "bending strength about z without axial force -- the H34 negligibility basis) the web lies on the neutral axis of "
    "My and carries the uniform N / A: it is classified on the 'axial compression' row (42 eps) whatever My.  Table 2 "
    "has no biaxial row; this follows the element's stress state and matches the common practice of classifying the "
    "web as in compression for N plus minor-axis bending.  The 'generally' rows with r1 / r2 apply only with "
    "major-axis bending.  This web row is for the member resistance checks in every combination; the Section 12 "
    "section-class gates judge the hinge state instead (D_T11_GATE_CITE).")
# D-T11, Section 12 gates (lead ruling on open point 2, 2026-11-06): 12.11.3.1 and the other Section 12 class
# requirements are about the plastic hinge forming under earthquake, so the gates are judged in the earthquake
# combinations only (IS 800 Table 4 rows with EL and the 12.2.3 rows), each classified in the hinge state.
D_T11_GATE_CITE = (
    "Steltic ruling D-T11, Section 12 gates (lead ruling 2026-11-06), IS 800 12.7.2.4 / 12.8.2.5 / 12.8.4.1 / "
    "12.11.3.1 with Table 2: a Section 12 section-class requirement is about the plastic hinge that forms under "
    "earthquake, so it is judged in the earthquake combinations only (the Table 4 rows with EL and the 12.2.3 rows), "
    "not in the wind or gravity records.  In each of them the web is classified in the hinge state: for the frame's "
    "beams and columns, major-axis plastic bending with the combination's N present -- the 'generally' web rows with "
    "its r1 / r2 (Table 2 Note 5; the mid-depth row with no axial force), not D-T11's 'axial compression' row.  "
    "For a brace (12.7.2.4 / 12.8.2.5; the lead's ruling, 2026-11-06): its hinge is its buckling hinge, about the "
    "axis of the larger KL/r -- about the major axis the same 'generally' rows; about the minor axis (or a tie) the "
    "web lies on the hinge's neutral axis and carries the uniform N, the 'axial compression' row.  The member "
    "resistance checks keep the D-T11 web row in every combination (D_T11_CITE).")


def mdz_without_axial_force(sec, fy_MPa, *, welded=False, gamma_m0=GAMMA_M0_DEFAULT):
    """D-T11: the section's design bending strength about z without axial force, 8.2.1.2 with its N = 0 Table 2 class
    (plastic / compact: Zp fy / gamma_m0 <= 1.2 Ze fy / gamma_m0; semi-compact, and slender taken as the gross elastic
    modulus -- the larger value, so the 0.05 Mdz threshold errs on the strict side: Ze fy / gamma_m0)."""
    p = _props(sec)
    cls = section_class_table2(p, fy_MPa, welded=welded).get("section_class")
    Ze, Zp = float(p["Sx"]), float(p.get("Zx") or p["Sx"])
    if cls in ("plastic", "compact"):
        return min(Zp, 1.2 * Ze) * float(fy_MPa) / gamma_m0
    return Ze * float(fy_MPa) / gamma_m0


def d_t11_axial_row(P_N, Mz_abs_Nmm, sec, fy_MPa, *, welded=False, Mdz_Nmm=None):
    """Steltic ruling D-T11 (D_T11_CITE): True when the web is classified on Table 2's 'axial compression' row --
    the record carries axial compression (P above the Table 3 compression tolerance p_comp_tol) and no meaningful
    major-axis moment (|Mz| <= 0.05 Mdz), whatever its minor-axis moment."""
    p = _props(sec)
    if float(P_N or 0.0) <= p_comp_tol(p.get("A"), fy_MPa):
        return False
    Mdz = Mdz_Nmm if Mdz_Nmm is not None else mdz_without_axial_force(p, fy_MPa, welded=welded)
    return abs(float(Mz_abs_Nmm or 0.0)) <= D_T11_NEGLIGIBLE_MZ * Mdz


def effective_section_3_7_2d(sec, fy_MPa, *, welded=False, gamma_m0=GAMMA_M0_DEFAULT, web_dt_limit=None):
    """IS 800 3.7.2(d) for an I-section (rolled or welded plate I): the effective section is found 'by deducting
    width of the compression plate element in excess of the semi-compact section limit' (the second of the two
    routes the clause allows; it needs nothing outside IS 800).

    Two effective sections are returned, the simplified basis stated in the record:
      * axial compression (7.3.2): every element in compression -- each flange outstand b = bf/2 reduced to its
        Table 2 semi-compact limit (welded 13.6 eps / rolled 15.7 eps) x tf, the web to the 'axial compression' row
        42 eps x tw  ->  A_eff;
      * major-axis bending: the compression flange outstands as above; the web (neutral axis at mid-depth, row
        126 eps) keeps 126 eps tw of its depth -- the excess is deducted from the middle of the compression half of
        the web (the parts next to the compression flange and to the neutral axis are kept); the elastic modulus of
        that effective section about its own (shifted) neutral axis, to the extreme fibre on either side -> Ze_eff.
    The member is then designed as semi-compact with these properties (8.2.1.2 beta_b Zp = Ze_eff, 9.3.1.3 /
    9.3.2.2 with Nd = A_eff fy/gamma_m0, Pd = A_eff fcd).  Minor-axis bending uses the reduced flange outstands.
    web_dt_limit (engine checks fix B, 2026-11): the Table 2 semi-compact d/tw limit of the web for the combination
    (126 eps / (1 + 2 r2) with its axial force, section_class_table2 'web_limits'); the bending effective section
    keeps web_dt_limit x tw of the web instead of 126 eps x tw.  None: the mid-depth row (126 eps)."""
    p = _props(sec)
    if p.get("section_type") != "I":
        return {"found": False, "cite": CITE_3_7_2D, "reason": "3.7.2(d) effective section coded for I-sections only"}
    welded = _welded_I(p, welded)
    eps = math.sqrt(250.0 / float(fy_MPa))
    D, B, tw, tf = float(p["d"]), float(p["bf"]), float(p["tw"]), float(p["tf"])
    R1 = 0.0 if welded else float(p.get("R1") or 0.0)
    d = D - 2.0 * tf - 2.0 * R1                             # web clear depth (Table 2 / Fig. 2)
    b_out = B / 2.0
    lim_f = (13.6 if welded else 15.7) * eps
    b_eff = min(b_out, lim_f * tf)
    # ---- axial compression (7.3.2 Ae)
    d_ax = min(d, 42.0 * eps * tw)
    A_gross = float(p["A"])
    A_ax = A_gross - 4.0 * (b_out - b_eff) * tf - (d - d_ax) * tw
    # ---- major-axis bending: compression = top flange + upper half of the web (sagging; symmetric for hogging)
    lim_w = 126.0 * eps if web_dt_limit is None else float(web_dt_limit)
    d_bd = min(d, lim_w * tw)
    excess = max(d - d_bd, 0.0)
    comp_half = d / 2.0
    excess = min(excess, comp_half)
    # strips: (y_bottom, y_top, width) with y measured from the bottom fibre (tension flange at the bottom)
    strips = []
    strips.append((0.0, tf, B))                                                  # tension flange
    strips.append((tf, tf + R1, tw))                                             # root zones (rolled) as web
    strips.append((tf + R1, tf + R1 + d / 2.0, tw))                              # tension half of the web
    kept = (comp_half - excess) / 2.0                                            # kept next to the NA and the flange
    y0 = tf + R1 + d / 2.0
    strips.append((y0, y0 + kept, tw))                                           # next to the neutral axis
    strips.append((y0 + kept + excess, y0 + comp_half, tw))                      # next to the compression flange
    strips.append((D - tf - R1, D - tf, tw))
    strips.append((D - tf, D, 2.0 * b_eff))                                      # compression flange (outstands cut;
                                                                                 # b = bf/2 measured from the web centre)
    A_bd = sum((y1 - y0_) * w for (y0_, y1, w) in strips if y1 > y0_)
    yc = sum((y1 - y0_) * w * (y0_ + y1) / 2.0 for (y0_, y1, w) in strips if y1 > y0_) / A_bd
    I_bd = sum(w * (y1 - y0_) ** 3 / 12.0 + (y1 - y0_) * w * ((y0_ + y1) / 2.0 - yc) ** 2
               for (y0_, y1, w) in strips if y1 > y0_)
    Ze_eff = I_bd / max(yc, D - yc)
    Ze_eff = min(Ze_eff, float(p["Sx"]))
    # ---- minor axis: both flanges' outstands reduced (each flange has one outstand in compression; both cut,
    # conservative), web about its own axis
    Iy_eff = 2.0 * tf * (2.0 * b_eff) ** 3 / 12.0 + (D - 2.0 * tf) * tw ** 3 / 12.0 if b_eff < b_out else float(p["Iy"])
    Sy_eff = min(Iy_eff / max(b_eff, 1e-9), float(p["Sy"])) if b_eff < b_out else float(p["Sy"])
    return {"found": True, "cite": CITE_3_7_2D, "welded": welded, "eps": eps,
            "flange_outstand_mm": b_out, "flange_outstand_eff_mm": b_eff, "flange_limit": "%.1f eps tf" % (lim_f / eps),
            "web_d_mm": d, "web_d_eff_axial_mm": d_ax, "web_d_eff_bending_mm": d_bd, "web_deducted_bending_mm": excess,
            "A_gross_mm2": A_gross, "A_eff_mm2": A_ax, "Ze_gross_mm3": float(p["Sx"]), "Ze_eff_mm3": Ze_eff,
            "Ze_eff_minor_mm3": Sy_eff, "neutral_axis_shift_mm": D / 2.0 - yc,
            "web_dt_limit_bending": None if lim_w == math.inf else lim_w,
            "web_dt_limit_bending_eps": None if lim_w == math.inf else lim_w / eps,
            "web_dt_limit_axial_eps": 42.0, "Pd_basis": PD_BASIS_3_7_2D,
            "basis": "Ae: every element in compression (web 42 eps, flange outstands at the semi-compact limit); "
                     "Ze_eff: compression flange outstands + web %s kept (the Table 2 semi-compact web limit"
                     "%s), the excess deducted from the middle of the compression half of the web, modulus about the "
                     "shifted neutral axis; designed as semi-compact with the effective properties (9.3.1.3 / 9.3.2.2)"
                     % ("the whole" if lim_w == math.inf else "%.1f eps tw" % (lim_w / eps),
                        " for the mid-depth row" if web_dt_limit is None
                        else " with the combination's axial force, 126 eps / (1 + 2 r2)")}


def effective_area_box_axial(sec, fy_MPa):
    """IS 800 3.7.2(d) effective AREA of a welded box in axial compression (lead ruling 1, 2026-11-06: Pd from the class
    under axial compression alone): each web (d = D - 2 tf) and each flange between the webs (b = B - 2 tw) keeps its
    Table 2 semi-compact width for axial compression, 42 eps t; the excess is deducted.  Radii of gyration stay those
    of the gross section (the deducted strips are at the middle of each plate)."""
    p = _props(sec)
    eps = math.sqrt(250.0 / float(fy_MPa))
    D, B, tw, tf = float(p["d"]), float(p["bf"]), float(p["tw"]), float(p["tf"])
    d, b = D - 2.0 * tf, B - 2.0 * tw
    d_e, b_e = min(d, 42.0 * eps * tw), min(b, 42.0 * eps * tf)
    A_gross = float(p["A"])
    A_eff = A_gross - 2.0 * (d - d_e) * tw - 2.0 * (b - b_e) * tf
    return {"found": True, "cite": CITE_3_7_2D, "section_type": "box", "eps": eps, "web_d_mm": d, "web_d_eff_mm": d_e,
            "flange_b_mm": b, "flange_b_eff_mm": b_e, "A_gross_mm2": A_gross, "A_eff_mm2": A_eff,
            "web_dt_limit_axial_eps": 42.0, "Pd_basis": PD_BASIS_3_7_2D}


def effective_props_3_7_2d(sec, fy_MPa, *, welded=False, web_dt_limit=None):
    """A copy of the section record with the 3.7.2(d) effective properties in place (A = A_eff, Sx = Zx = Ze_eff,
    Sy = Zy = Ze_eff_minor) and '_eff_3_7_2d' = the effective-section record; None when not applicable.
    web_dt_limit: the web's semi-compact d/tw limit for bending (effective_section_3_7_2d)."""
    e = effective_section_3_7_2d(sec, fy_MPa, welded=welded, web_dt_limit=web_dt_limit)
    if not e.get("found"):
        return None
    p = dict(_props(sec))
    p.update(A=e["A_eff_mm2"], Sx=e["Ze_eff_mm3"], Zx=e["Ze_eff_mm3"], Sy=e["Ze_eff_minor_mm3"],
             Zy=e["Ze_eff_minor_mm3"], _eff_3_7_2d=e, _A_gross=e["A_gross_mm2"])
    return p


# ---------------------------------------------------------------- Table 2 classification
_T2 = "IS 800:2007 Table 2 (Limiting width to thickness ratio), eps = (250/fy)^0.5"


def _cls(ratio, limits):
    p, c, s = limits
    if p is not None and ratio <= p:
        return "plastic"
    if c is not None and ratio <= c:
        return "compact"
    if s is not None and ratio <= s:
        return "semi-compact"
    return "slender"


_ORDER = {"plastic": 1, "compact": 2, "semi-compact": 3, "slender": 4}

# Engine checks fix B (2026-11): the web rows of IS 800 Table 2 with the ACTUAL axial force of a combination.  Corpus
# documents/standards/IS_800_2007/tables/IS_800_2007_Table_2_recovered.md (pdf p. 24), web of an I, H or box section:
#   "neutral axis at mid-depth            | d/tw | 84e            | 105e             | 126e"
#   "generally, if r1 is negative         | d/tw | 84e/(1 + r1) but <= 42e | 105.0e/(1 + r1) | 126.0e/(1 + 2r2) but <= 42e"
#   "generally, if r1 is positive         | d/tw | 84e/(1 + r1) but <= 42e | 105.0e/(1 + 1.5r1) but <= 42e |
#                                                  126.0e/(1 + 2r2) but <= 42e"
#   "axial compression                    | d/tw | Not applicable | Not applicable   | 42e"
#   Note 5: "r1 = Actual average axial stress (negative if tensile) / Design compressive stress of web alone;
#            r2 = Actual average axial stress (negative if tensile) / Design compressive stress of overall section".
# Read as (the engine's reading, stated in each record): r1 = (N / (d tw)) / (fy / gamma_m0) -- the axial force taken
# by the web alone (2 d tw for a box); r2 = (N / A) / (fy / gamma_m0); N compression positive.  'but <= 42e' is a floor
# (HR-INTEGRATE decision above).  A row whose denominator is zero or negative (r1 <= -1, or r2 <= -1/2: tension large
# enough that the formula's limit grows without bound) sets no limit for that class -- the web is not a compression
# element there (engine reading; the formulas tend to no limit as the denominator tends to zero).  The 'axial
# compression' row is used when the combination carries axial compression and no meaningful major-axis moment
# (Steltic ruling D-T11, D_T11_CITE: |Mz| <= 0.05 Mdz, whatever My -- the web lies on the neutral axis of My and
# carries the uniform N / A), and for Pd always (lead ruling 1, PD_BASIS_3_7_2D); with major-axis bending the
# 'generally' rows (the rows that take the axial force through r1 and r2); with no axial force the mid-depth row.  Its 'Not
# applicable' plastic and compact cells are read as: the web sets no plastic / compact requirement there (it is
# semi-compact or better up to 42e and slender beyond; the flanges classify the section).
WEB_ROWS_CITE = ("IS 800:2007 Table 2 web of an I, H or box section (mid-depth / generally with r1, r2 of Note 5 / "
                 "axial compression); r1 = (N/(d tw))/(fy/gamma_m0), r2 = (N/A)/(fy/gamma_m0), N compression +; the "
                 "'axial compression' row with no meaningful major-axis moment (Steltic ruling D-T11)")


def _table2_web(d, tw, n_webs, A_mm2, P_N, fy_MPa, eps, gamma_m0, axial_only):
    """(row, limits (plastic, compact, semi-compact; None = 'Not applicable', math.inf = no limit), r1, r2) of the
    IS 800 Table 2 web rows (WEB_ROWS_CITE)."""
    P = float(P_N or 0.0)
    if axial_only and P > 0.0:
        return "axial compression", (None, None, 42.0 * eps), None, None
    if abs(P) < 1e-9:
        return "neutral axis at mid-depth", (84.0 * eps, 105.0 * eps, 126.0 * eps), None, None
    fcd = float(fy_MPa) / float(gamma_m0)
    r1 = (P / (n_webs * d * tw)) / fcd
    r2 = (P / float(A_mm2)) / fcd

    def lim(c, den):
        return max(c * eps / den, 42.0 * eps) if den > 0.0 else math.inf
    lp = lim(84.0, 1.0 + r1)
    lc = lim(105.0, (1.0 + r1) if r1 < 0 else (1.0 + 1.5 * r1))
    ls = lim(126.0, 1.0 + 2.0 * r2)
    return "generally, r1 %s" % ("negative" if r1 < 0 else "positive"), (lp, lc, ls), r1, r2


def _web_class(ratio, limits):
    """Class of a web from its Table 2 row.  'Not applicable' (None, the axial compression row's plastic and compact
    cells): the web sets no plastic / compact requirement -- semi-compact or better up to the semi-compact limit, so
    it does not limit the section there (the flanges classify it), slender beyond.  The classes are nested (a plastic
    web also meets the compact and semi-compact limits): with the r1 and r2 rows under large tension the plastic limit
    (r1) can exceed the semi-compact one (r2), and the stricter governs."""
    lp, lc, ls = (ls_ if x is None else x for x, ls_ in zip(limits, (limits[2],) * 3))
    if ratio <= min(lp, lc, ls):
        return "plastic"
    if ratio <= min(lc, ls):
        return "compact"
    if ratio <= ls:
        return "semi-compact"
    return "slender"


def _web_element(name, ratio, row, limits, r1, r2):
    e = dict(element="%s (%s%s)" % (name, row, "" if r1 is None else ", r1=%.3f, r2=%.3f" % (r1, r2)),
             ratio=ratio, web_row=row)
    e["class"] = _web_class(ratio, limits)
    if r1 is not None:
        e.update(r1=r1, r2=r2)
    if any(x == math.inf for x in limits):
        e["no_limit"] = [k for k, x in zip(("plastic", "compact", "semi-compact"), limits) if x == math.inf]
    e["limits"] = tuple(None if x == math.inf else x for x in limits)        # JSON-safe (no Infinity)
    return e


def section_class_table2(sec, fy_MPa, *, P_N=0.0, welded=False, gamma_m0=GAMMA_M0_DEFAULT, loading="bending",
                         axial_only=False):
    """IS 800 Table 2 classification (flange + web) of an IS 808 / IS 1161 section.

    P_N > 0 = axial compression (uses the 'generally' web rows with r1, r2 of Note 5); P_N < 0 tension (r1, r2
    negative: the 'r1 is negative' row).  axial_only=True (with P_N > 0): the combination carries axial compression
    and no bending moment -- the web of an I / box takes the 'axial compression' row (engine checks fix B, 2026-11;
    see WEB_ROWS_CITE above).
    loading='axial' classifies angles/CHS for pure axial compression.
    Web d = D - 2(tf + R1) for rolled I (clear of root fillets, Fig. 2); D - 2tf for welded.
    Note (decision, HR-INTEGRATE): the printed web limits read 'but <= 42 eps' (pdf p. 24); they are applied as a
    FLOOR of 42 eps -- with r1 = 1 the formulas give exactly 42 eps (= the 'axial compression' row) and a cap would
    make every web carrying any compression 42 eps, discontinuous with the 84 eps mid-depth row; the floor is the
    BS 5950 Table 11 lineage of this table.  Tested in tests/test_india_snow_drift_and_table2.py.
    """
    if not fy_MPa or fy_MPa <= 0:
        return {"found": False, "section_class": None, "cite": _T2, "required_inputs": ["fy_MPa"]}
    p = _props(sec)
    eps = math.sqrt(250.0 / float(fy_MPa))
    st = p.get("section_type")
    welded = _welded_I(p, welded)
    el = []
    if st == "CHS":
        Dt = p["d"] / p["tw"]
        if loading == "axial":
            el.append(dict(element="CHS wall, axial compression", ratio=Dt,
                           limits=(None, None, 88 * eps ** 2)))
        else:
            el.append(dict(element="CHS wall, moment", ratio=Dt, limits=(42 * eps ** 2, 52 * eps ** 2, 146 * eps ** 2)))
    elif st in ("angle", "double_angle"):
        # MSME (2026-10): a double angle on a gusset is classified by its component angle -- Table 2 'single angle, or
        # double angles with the components separated' (axial) and 'angle, compression due to bending' (each leg)
        if st == "double_angle":
            b, d, t = p["leg_outstanding_mm"], p["leg_connected_mm"], p["t_mm"]
        else:
            b, d, t = p["bf"], p["d"], p["tw"]
        if loading == "axial":
            el += [dict(element="angle leg b/t (axial)", ratio=b / t, limits=(None, None, 15.7 * eps)),
                   dict(element="angle leg d/t (axial)", ratio=d / t, limits=(None, None, 15.7 * eps)),
                   dict(element="angle (b+d)/t (axial)", ratio=(b + d) / t, limits=(None, None, 25 * eps))]
        else:
            el += [dict(element="angle b/t (bending)", ratio=b / t, limits=(9.4 * eps, 10.5 * eps, 15.7 * eps)),
                   dict(element="angle d/t (bending)", ratio=d / t, limits=(9.4 * eps, 10.5 * eps, 15.7 * eps))]
    elif st == "box":
        # WP6-fix: built-up welded box -- Table 2 internal elements: compression flange between the webs
        # (29.3 / 33.5 / 42 eps) and the webs as internal elements in bending / with axial (same rows as I webs)
        D, B, tw, tf = p["d"], p["bf"], p["tw"], p["tf"]
        el.append(dict(element="box flange internal element (b - 2 tw)/tf", ratio=(B - 2.0 * tw) / tf,
                       limits=(29.3 * eps, 33.5 * eps, 42 * eps)))
        d = D - 2.0 * tf
        row, lims, r1, r2 = _table2_web(d, tw, 2.0, p["A"], P_N, fy_MPa, eps, gamma_m0, axial_only)
        el.append(_web_element("box web d/tw", d / tw, row, lims, r1, r2))
    else:
        D, B, tw, tf = p["d"], p["bf"], p["tw"], p["tf"]
        R1 = p.get("R1") or 0.0
        b_out = B / 2.0 if st == "I" else B      # channel: full flange width (Fig. 2)
        fl = (8.4 * eps, 9.4 * eps, 13.6 * eps) if welded else (9.4 * eps, 10.5 * eps, 15.7 * eps)
        el.append(dict(element="flange outstand b/tf (%s)" % ("welded" if welded else "rolled"),
                       ratio=b_out / tf, limits=fl))
        d = D - 2.0 * tf - (0.0 if welded else 2.0 * R1)
        if st == "channel":
            el.append(dict(element="web of a channel d/tw", ratio=d / tw, limits=(42 * eps, 42 * eps, 42 * eps)))
        else:
            row, lims, r1, r2 = _table2_web(d, tw, 1.0, p["A"], P_N, fy_MPa, eps, gamma_m0, axial_only)
            el.append(_web_element("web d/tw", d / tw, row, lims, r1, r2))
    for e in el:
        if "class" not in e:
            e["class"] = _cls(e["ratio"], e["limits"])
    worst = max(el, key=lambda e: _ORDER[e["class"]])
    out = {"found": True, "section_class": worst["class"], "eps": eps, "elements": el,
           "governing_element": worst["element"], "cite": _T2 + "; Note 4 least favourable element governs"}
    web = next((e for e in el if e.get("web_row")), None)
    if web is not None:
        out.update(web_row=web["web_row"], web_class=web["class"], web_d_tw=web["ratio"],
                   web_limits=web["limits"], P_N=float(P_N or 0.0), web_rows_cite=WEB_ROWS_CITE)
        if web.get("r1") is not None:
            out.update(r1=web["r1"], r2=web["r2"])
    return out


# ---------------------------------------------------------------- Table 10 buckling class
_T10 = "IS 800:2007 Table 10 (Buckling class of cross-sections)"


def buckling_class(section_type, h=None, b=None, tf=None, axis="z", process=None, *, welded=False, tw=None,
                   thick_welds=False):
    """Full IS 800 Table 10. axis 'z' (major) or 'y' (minor). No silent default: unknown -> found:false."""
    st = (section_type or "").lower()
    ax = "z" if str(axis).lower() in ("z", "zz", "z-z", "major", "x", "xx") else "y"
    out = {"found": False, "buckling_class": None, "cite": _T10, "section_type": section_type, "axis": ax}
    if st in ("chs", "rhs", "shs", "hollow", "tube"):
        pr = (process or "").upper()
        if pr in ("HFS", "HOT", "HOT_ROLLED", "HOT ROLLED", "HOT FINISHED"):
            cls = "a"
        elif pr in ("ERW", "HFIW", "CDS", "COLD", "COLD_FORMED", "COLD FORMED", "HFW"):
            cls = "b"
        else:
            out["required_inputs"] = ["process (HFS -> hot rolled 'a'; ERW/HFIW/CDS -> cold formed 'b')"]
            return out
        out.update(found=True, buckling_class=cls, basis="hollow section, %s" % pr)
        return out
    if st in ("channel", "angle", "tee", "t", "solid", "built-up", "builtup"):
        out.update(found=True, buckling_class="c", basis="channel/angle/T/solid/built-up: any axis c")
        return out
    if st in ("welded_box", "box"):
        cls = "b"
        if thick_welds and ax == "z" and h and tf and h / tf < 30:
            cls = "c"
        if thick_welds and ax == "y" and h and tw and h / tw < 30:
            cls = "c"
        out.update(found=True, buckling_class=cls)
        return out
    if st in ("i", "rolled_i", "h", "i_rolled", "welded_i", "i_welded"):
        if tf is None or (not welded and (h is None or b is None)):
            out["required_inputs"] = ["h", "b", "tf"]
            return out
        tf = float(tf)
        if welded or st in ("welded_i", "i_welded"):
            cls = ("b" if ax == "z" else "c") if tf <= 40 else ("c" if ax == "z" else "d")
            out.update(found=True, buckling_class=cls, basis="welded I, tf %s 40" % ("<=" if tf <= 40 else ">"))
            return out
        hb = float(h) / float(b)
        if hb > 1.2:
            if tf <= 40:
                cls = "a" if ax == "z" else "b"
            elif tf <= 100:
                cls = "b" if ax == "z" else "c"
            else:
                out["note"] = "Table 10 has no rolled-I row for h/b > 1.2 with tf > 100 mm"
                return out
        else:
            cls = ("b" if ax == "z" else "c") if tf <= 100 else "d"
        out.update(found=True, buckling_class=cls, h_over_b=hb, basis="rolled I, h/b %.2f, tf %.1f" % (hb, tf))
        return out
    out["required_inputs"] = ["section_type in {I, welded_I, CHS(+process), channel, angle, tee, box}"]
    return out


def buckling_class_for_section(sec, axis, *, process=None, welded=False):
    p = _props(sec)
    st = p.get("section_type")
    if st == "CHS":
        return buckling_class("CHS", axis=axis, process=process or p.get("process"))
    if st == "angle":
        return buckling_class("angle", axis=axis)
    if st == "double_angle":                       # MSME (2026-10): Table 10 'channel, angle, T ... built-up': c
        return buckling_class("built-up", axis=axis)
    if st == "channel":
        return buckling_class("channel", axis=axis)
    if st == "box":
        # Table 10 welded box: 'generally b'; 'thick welds and b/tf < 30 (z-z) / h/tw < 30 (y-y): c' -- the
        # conservative row c is taken for every built-up box (WP6-fix)
        return buckling_class("box", axis=axis, welded=True, tw=p["tw"], h=p["d"], b=p["bf"], tf=p["tf"],
                              thick_welds=True)
    welded = _welded_I(p, welded)
    return buckling_class("welded_I" if welded else "I", h=p["d"], b=p["bf"], tf=p["tf"], axis=axis, welded=welded)


# ---------------------------------------------------------------- 8.2.1.2 / Mp
def plastic_moment_Mp(Zp_mm3, fy_MPa):
    """Full plastic moment Mp = Zp fy (no gamma, no 1.2Ze cap) - for IS 800 Section 12 capacity design only."""
    if not Zp_mm3 or not fy_MPa:
        return {"found": False, "Mp_Nmm": None, "required_inputs": ["Zp_mm3", "fy_MPa"],
                "cite": "IS 800:2007 12.11 / 12.12 'full plastic moment'"}
    return {"found": True, "Mp_Nmm": float(Zp_mm3) * float(fy_MPa), "Zp_mm3": float(Zp_mm3),
            "fy_MPa": float(fy_MPa), "cite": "IS 800:2007 Section 12: Mp = Zp fy (characteristic, uncapped)"}


def design_moment_8_2_1(Zp_mm3, Ze_mm3, fy_MPa, section_class, *, support="simple", gamma_m0=GAMMA_M0_DEFAULT,
                        V_N=None, Vd_N=None, Mfd_Nmm=None):
    """IS 800 8.2.1.2 laterally supported Md = beta_b Zp fy / gamma_m0 <= 1.2 (1.5 cantilever) Ze fy / gamma_m0.

    High shear (V > 0.6 Vd): 9.2.2 Mdv = Md - beta (Md - Mfd) (plastic/compact; needs Mfd) or Ze fy/gamma_m0
    (semi-compact). Slender sections: found:false (effective section per specialist method not coded).
    """
    cite = "IS 800:2007 8.2.1.2 Md = beta_b Zp fy/gamma_m0; cap 1.2 Ze fy/gamma_m0 (1.5 cantilever)"
    if not (Zp_mm3 and Ze_mm3 and fy_MPa and section_class):
        return {"found": False, "Md_Nmm": None, "cite": cite,
                "required_inputs": ["Zp_mm3", "Ze_mm3", "fy_MPa", "section_class"]}
    if section_class == "slender":
        return {"found": False, "Md_Nmm": None, "cite": cite, "section_class": "slender",
                "note": "slender section: Table 2 Note 1; effective section not coded (found:false)"}
    bb = 1.0 if section_class in ("plastic", "compact") else float(Ze_mm3) / float(Zp_mm3)
    Md = bb * float(Zp_mm3) * float(fy_MPa) / gamma_m0
    capf = 1.5 if str(support).lower().startswith("cant") else 1.2
    cap = capf * float(Ze_mm3) * float(fy_MPa) / gamma_m0
    out = {"found": True, "beta_b": bb, "Md_uncapped_Nmm": Md, "cap_Nmm": cap, "cap_factor": capf,
           "Md_Nmm": min(Md, cap), "cap_governs": cap < Md, "section_class": section_class, "cite": cite}
    if V_N is not None and Vd_N:
        if abs(V_N) > 0.6 * Vd_N:
            if section_class == "semi-compact":
                out.update(Md_Nmm=float(Ze_mm3) * float(fy_MPa) / gamma_m0, high_shear=True,
                           cite_high_shear="IS 800:2007 9.2.2(b) Mdv = Ze fy/gamma_m0")
            elif Mfd_Nmm is None:
                out.update(found=False, Md_Nmm=None, high_shear=True,
                           required_inputs=["Mfd_Nmm (flange-only plastic strength) for 9.2.2(a)"])
            else:
                beta = (2.0 * abs(V_N) / Vd_N - 1.0) ** 2
                Mdv = min(out["Md_Nmm"] - beta * (out["Md_Nmm"] - Mfd_Nmm), 1.2 * float(Ze_mm3) * float(fy_MPa) / gamma_m0)
                out.update(Md_Nmm=Mdv, high_shear=True, beta_high_shear=beta,
                           cite_high_shear="IS 800:2007 9.2.2(a) Mdv = Md - beta(Md - Mfd)")
        else:
            out["high_shear"] = False
    return out


def plastic_moment_Nmm(
    Zx_mm3: float,
    fy_MPa: float,
    gamma_m0: float = GAMMA_M0_DEFAULT,
    beta_b: float = 1.0,
) -> Dict[str, Any]:
    """Legacy helper = beta_b Zp fy / gamma_m0 (UNCAPPED). Do not use as Md (use design_moment_8_2_1 /
    ltb_moment_capacity) and do not use as Mp for Section 12 (use plastic_moment_Mp) - HR800-20."""
    if not Zx_mm3 or Zx_mm3 <= 0 or not fy_MPa or fy_MPa <= 0:
        return {"found": False, "Mp_Nmm": None, "cite": "IS 800:2007 8.2.1.2",
                "required_inputs": ["Zx_mm3", "fy_MPa"]}
    Mp = float(beta_b) * float(Zx_mm3) * float(fy_MPa) / float(gamma_m0)
    return {"found": True, "Mp_Nmm": Mp, "Zx_mm3": float(Zx_mm3), "fy_MPa": float(fy_MPa),
            "gamma_m0": float(gamma_m0), "beta_b": float(beta_b),
            "cite": "IS 800:2007 8.2.1.2 beta_b Zp fy/gamma_m0 (uncapped; see design_moment_8_2_1 for the 1.2Ze cap)"}


# ---------------------------------------------------------------- 8.2.2 LTB (Annex E)
TABLE42_END_MOMENT_C1_K1 = [  # IS 800:2007 Table 42, end moments M and psi*M, K = 1.0: (psi, c1, c3)
    (1.0, 1.000, 1.000), (0.75, 1.141, 0.998), (0.5, 1.323, 0.992), (0.25, 1.563, 0.977), (0.0, 1.879, 0.939),
    (-0.25, 2.281, 0.855), (-0.5, 2.704, 0.676), (-0.75, 2.927, 0.366), (-1.0, 2.752, 0.000)]
TABLE42_TRANSVERSE_K1 = {  # IS 800:2007 Table 42 (concluded), K = 1.0: (c1, c2, c3)
    "udl_simply_supported": (1.132, 0.459, 0.525),
    "udl_fixed_ends": (1.285, 1.562, 0.753),
    "point_mid_simply_supported": (1.365, 0.553, 1.780),
    "point_mid_fixed_ends": (1.565, 1.257, 2.640),
    "two_points_quarter_simply_supported": (1.046, 0.430, 1.120),
}


def c1_from_end_moments(psi):
    """IS 800 Table 42 c1 (K = 1.0) for end moments M and psi*M, linear interpolation between tabulated psi."""
    psi = max(-1.0, min(1.0, float(psi)))
    rows = TABLE42_END_MOMENT_C1_K1
    for (p1, c1a, _), (p2, c1b, _) in zip(rows, rows[1:]):
        if p2 <= psi <= p1:
            return c1a + (c1b - c1a) * (psi - p1) / (p2 - p1)
    return 1.0


def elastic_critical_moment(sec, LLT_mm, *, c1=1.0, c2=0.0, yg_mm=0.0, K=1.0, Kw=1.0,
                            E_MPa=E_DEFAULT_MPA, G_MPa=G_DEFAULT_MPA):
    """Mcr per IS 800 Annex E-1.2 (y_j = 0 for doubly symmetric I). c1 = 1.0, yg = 0 reduce to 8.2.2.1."""
    p = _props(sec)
    Iy, It, Iw = p.get("Iy"), p.get("J"), p.get("Cw")
    cite = "IS 800:2007 Annex E-1.2 (Mcr) with Table 42 c1/c2"
    if not (LLT_mm and Iy and It) or Iw is None:
        return {"found": False, "Mcr_Nmm": None, "cite": cite,
                "required_inputs": ["LLT_mm", "Iy", "It", "Iw (IS 808 column; blank => found:false)"]}
    L = float(LLT_mm)
    a = math.pi ** 2 * E_MPa * Iy / L ** 2
    term = (K / Kw) ** 2 * Iw / Iy + G_MPa * It * L ** 2 / (math.pi ** 2 * E_MPa * Iy) + (c2 * yg_mm) ** 2
    Mcr = c1 * a * (math.sqrt(term) - c2 * yg_mm)
    return {"found": True, "Mcr_Nmm": Mcr, "c1": c1, "c2": c2, "yg_mm": yg_mm, "K": K, "Kw": Kw,
            "LLT_mm": L, "cite": cite}


def ltb_moment_capacity(sec, LLT_mm, fy_MPa, *, welded=False, section_class=None, c1=1.0, c2=0.0, yg_mm=0.0,
                        K=1.0, Kw=1.0, support="simple", gamma_m0=GAMMA_M0_DEFAULT, E_MPa=E_DEFAULT_MPA,
                        G_MPa=G_DEFAULT_MPA, axis="z"):
    """IS 800 8.2.2 major-axis design moment of a laterally unsupported beam.

    LLT_mm = physical unbraced length of the COMPRESSION flange for the moment sign considered (deck braces the top
    flange for sagging only; hogging/uplift needs the fly-brace spacing) times the 8.3 effective-length factor.
    alpha_LT = 0.21 rolled / 0.49 welded; lambda_LT = min(sqrt(beta_b Zp fy/Mcr), sqrt(1.2 Ze fy/Mcr));
    lambda_LT <= 0.4 => 8.2.2(c) no LTB check (Md per 8.2.1.2). Minor axis / hollow => 8.2.2(a)/(b).
    """
    cite = "IS 800:2007 8.2.2 (chi_LT, alpha_LT 0.21/0.49, lambda_LT <= sqrt(1.2 Ze fy/Mcr)); Annex E Mcr"
    p = _props(sec)
    welded = _welded_I(p, welded)
    if section_class is None:
        sc = section_class_table2(p, fy_MPa, welded=welded)
        section_class = sc.get("section_class")
    Zp = p["Zx"] if axis == "z" else p["Zy"]
    Ze = p["Sx"] if axis == "z" else p["Sy"]
    base = design_moment_8_2_1(Zp, Ze, fy_MPa, section_class, support=support, gamma_m0=gamma_m0)
    st = p.get("section_type")
    if axis != "z" or st in ("CHS", "box"):
        base.update(ltb="not applicable (8.2.2 a/b: minor-axis bending or hollow section)", lambda_LT=None,
                    chi_LT=1.0, cite=cite)
        return base
    if st == "angle":
        return {"found": False, "Md_Nmm": None, "cite": cite,
                "note": "%s major-axis LTB: Annex E-1.2 covers sections symmetric about the minor axis only; "
                        "not coded (found:false)" % st}
    if st == "double_angle":
        # MSME (2026-10): a double angle bent in the plane of the truss bends about the axis normal to the gusset; when
        # that is the axis of the smaller second moment of area (Ix <= Iy, always so for equal angles on a gusset) it is
        # minor-axis bending and IS 800 8.2.2(a) needs no LTB check (Md per 8.2.1.2); otherwise LTB of the T-shape is
        # not coded (found:false)
        if p["Ix"] <= p["Iy"]:
            base.update(ltb="not applicable: 8.2.2(a) bending about the minor axis (double angle in the truss plane, "
                            "Ix %.3g <= Iy %.3g mm4)" % (p["Ix"], p["Iy"]), lambda_LT=None, chi_LT=1.0, cite=cite)
            return base
        return {"found": False, "Md_Nmm": None, "cite": cite,
                "note": "double angle with Ix > Iy: LTB of the T-shape not coded (found:false)"}
    ch_note = None
    if st == "channel":
        # H38: a channel bent about its major axis (its axis of symmetry) -> IS 800 Annex E-1.1 general Mcr with
        # yj = 0 (symmetric about the bending axis), It = J and Iw = Cw of the IS 808 row, the load assumed to act
        # through the shear centre (no torsion from the load; yg measured from the shear centre, default 0)
        cite = cite + "; channel: Annex E-1.1 general Mcr (yj = 0), load through the shear centre assumed"
        ch_note = ("channel major-axis LTB via IS 800 Annex E-1.1 (general Mcr, It = J, Iw = Cw, yj = 0): the load is "
                   "assumed to act through the shear centre (purlin / girt cleats or sag rods restraining twist); a "
                   "load at the web face adds torsion that this check does not cover")
    if not LLT_mm:
        return {"found": False, "Md_Nmm": None, "cite": cite,
                "required_inputs": ["LLT_mm (unbraced compression-flange length for this moment sign)"]}
    if not base.get("found"):
        return base
    mcr = elastic_critical_moment(p, LLT_mm, c1=c1, c2=c2, yg_mm=yg_mm, K=K, Kw=Kw, E_MPa=E_MPa, G_MPa=G_MPa)
    if not mcr["found"]:
        mcr["Md_Nmm"] = None
        return mcr
    if ch_note:
        mcr["cite"] = "IS 800:2007 Annex E-1.1 (general Mcr, yj = 0) with Table 42 c1/c2"
    Mcr = mcr["Mcr_Nmm"]
    bb = base["beta_b"]
    lam = min(math.sqrt(bb * Zp * fy_MPa / Mcr), math.sqrt(1.2 * Ze * fy_MPa / Mcr))
    aLT = 0.49 if welded else 0.21
    out = {"found": True, "Mcr_Nmm": Mcr, "lambda_LT": lam, "alpha_LT": aLT, "beta_b": bb, "LLT_mm": float(LLT_mm),
           "section_class": section_class, "c1": c1, "welded": welded, "cite": cite,
           "Md_8_2_1_Nmm": base["Md_Nmm"]}
    if ch_note:
        out.update(note=ch_note, mcr_basis="Annex E-1.1 general Mcr (channel, load through the shear centre)")
    if lam <= 0.4:
        out.update(chi_LT=1.0, phi_LT=None, Md_Nmm=base["Md_Nmm"], ltb="lambda_LT <= 0.4: 8.2.2(c) no LTB reduction")
        return out
    phi = 0.5 * (1 + aLT * (lam - 0.2) + lam ** 2)
    chi = min(1.0, 1.0 / (phi + math.sqrt(max(phi ** 2 - lam ** 2, 0.0))))
    fbd = chi * fy_MPa / gamma_m0
    Md = bb * Zp * fbd
    out.update(chi_LT=chi, phi_LT=phi, fbd_MPa=fbd, Md_Nmm=min(Md, base["Md_Nmm"]), ltb="8.2.2 chi_LT applied")
    return out


# ---------------------------------------------------------------- 8.4 shear
def shear_capacity(sec, fy_MPa, *, axis="z", welded=False, stiffener_spacing_mm=None, V_N=None,
                   gamma_m0=GAMMA_M0_DEFAULT, E_MPa=E_DEFAULT_MPA):
    """IS 800 8.4: Vd = Vn/gamma_m0; Vn = Vp = Av fyw/sqrt(3) or Vcr (8.4.2.2(a) simple post-critical) when
    d/tw > 67 eps (unstiffened) / 67 eps sqrt(Kv/5.35) (stiffened). Av per 8.4.1.1."""
    p = _props(sec)
    st = p.get("section_type")
    welded = _welded_I(p, welded)
    cite = "IS 800:2007 8.4.1 / 8.4.1.1 (Av) / 8.4.2.2(a) (tau_b)"
    if not fy_MPa:
        return {"found": False, "Vd_N": None, "cite": cite, "required_inputs": ["fy_MPa"]}
    eps = math.sqrt(250.0 / fy_MPa)
    if st == "CHS":
        Av = 2.0 * p["A"] / math.pi
        basis = "circular hollow tube: 2A/pi"
    elif st == "box":
        Av = (2.0 * (p["d"] - 2 * p["tf"]) * p["tw"]) if axis == "z" else (2.0 * p["bf"] * p["tf"])
        basis = "welded box: two webs d tw (major) / two flanges b tf (minor) (8.4.1.1 welded plate elements)"
    elif st == "double_angle":
        # MSME (2026-10): the two legs in the plane of the shear (8.4.1.1 by analogy with the web of a rolled section)
        Av = 2.0 * (p["leg_connected_mm"] if axis == "z" else p["leg_outstanding_mm"]) * p["t_mm"]
        basis = "double angle: the two legs parallel to the shear, 2 x leg x t"
    elif axis == "z":
        tf = p["tf"]
        Av = (p["d"] * p["tw"]) if not welded else (p["d"] - 2 * tf) * p["tw"]
        basis = "major axis: %s" % ("h tw (hot rolled)" if not welded else "d tw (welded)")
    else:
        Av = 2.0 * p["bf"] * p["tf"]
        basis = "minor axis: 2 b tf"
    Vp = Av * fy_MPa / math.sqrt(3.0)
    out = {"found": True, "Av_mm2": Av, "Av_basis": basis, "Vp_N": Vp, "eps": eps, "cite": cite}
    Vn = Vp
    if st not in ("CHS", "double_angle") and axis == "z":
        R1 = p.get("R1") or 0.0
        d = p["d"] - 2 * p["tf"] - (0.0 if (welded or st == "box") else 2 * R1)
        dtw = d / p["tw"]
        if stiffener_spacing_mm:
            cd = float(stiffener_spacing_mm) / d
            Kv = (4.0 + 5.35 / cd ** 2) if cd < 1.0 else (5.35 + 4.0 / cd ** 2)
        else:
            Kv = 5.35
        limit = 67 * eps * (math.sqrt(Kv / 5.35) if stiffener_spacing_mm else 1.0)
        out.update(d_over_tw=dtw, shear_buckling_limit=limit, Kv=Kv)
        if dtw > limit:
            tcr = Kv * math.pi ** 2 * E_MPa / (12 * (1 - POISSON ** 2) * dtw ** 2)
            lw = math.sqrt(fy_MPa / (math.sqrt(3.0) * tcr))
            if lw <= 0.8:
                tb = fy_MPa / math.sqrt(3.0)
            elif lw < 1.2:
                tb = (1 - 0.8 * (lw - 0.8)) * fy_MPa / math.sqrt(3.0)
            else:
                tb = fy_MPa / (math.sqrt(3.0) * lw ** 2)
            Vcr = d * p["tw"] * tb
            Vn = min(Vp, Vcr)
            out.update(shear_buckling=True, tau_cr_e_MPa=tcr, lambda_w=lw, tau_b_MPa=tb, Vcr_N=Vcr)
        else:
            out["shear_buckling"] = False
    Vd = Vn / gamma_m0
    out.update(Vn_N=Vn, Vd_N=Vd)
    if V_N is not None:
        out.update(V_N=float(V_N), dc=abs(float(V_N)) / Vd, high_shear=abs(float(V_N)) > 0.6 * Vd,
                   ok=abs(float(V_N)) <= Vd)
    return out


# ---------------------------------------------------------------- Section 6 tension
def block_shear_6_4_1(Avg_mm2=None, Avn_mm2=None, Atg_mm2=None, Atn_mm2=None, fy_MPa=None, fu_MPa=None,
                      gamma_m0=GAMMA_M0_DEFAULT, gamma_m1=GAMMA_M1_DEFAULT):
    """IS 800 6.4.1: Tdb = smaller of [Avg fy/(sqrt3 gm0) + 0.9 Atn fu/gm1] and [0.9 Avn fu/(sqrt3 gm1) + Atg fy/gm0].
    All four areas are required (found:false otherwise; never one expression only)."""
    cite = "IS 800:2007 6.4.1 (block shear, smaller of the two expressions)"
    miss = [n for n, v in (("Avg_mm2", Avg_mm2), ("Avn_mm2", Avn_mm2), ("Atg_mm2", Atg_mm2), ("Atn_mm2", Atn_mm2),
                           ("fy_MPa", fy_MPa), ("fu_MPa", fu_MPa)) if v is None]
    if miss:
        return {"found": False, "Tdb_N": None, "capacity_N": None, "cite": cite, "required_inputs": miss}
    t1 = Avg_mm2 * fy_MPa / (math.sqrt(3.0) * gamma_m0) + 0.9 * Atn_mm2 * fu_MPa / gamma_m1
    t2 = 0.9 * Avn_mm2 * fu_MPa / (math.sqrt(3.0) * gamma_m1) + Atg_mm2 * fy_MPa / gamma_m0
    return {"found": True, "Tdb1_N": t1, "Tdb2_N": t2, "Tdb_N": min(t1, t2), "capacity_N": min(t1, t2),
            "governing": "Tdb1 (shear yield + tension rupture)" if t1 <= t2 else "Tdb2 (shear rupture + tension yield)",
            "Avg_mm2": Avg_mm2, "Avn_mm2": Avn_mm2, "Atg_mm2": Atg_mm2, "Atn_mm2": Atn_mm2, "cite": cite}


def tension_capacity(Ag_mm2, fy_MPa, fu_MPa=None, *, An_mm2=None, member="plate", alpha_bolts=None,
                     Anc_mm2=None, Ago_mm2=None, w_mm=None, t_mm=None, bs_mm=None, Lc_mm=None,
                     block=None, gamma_m0=GAMMA_M0_DEFAULT, gamma_m1=GAMMA_M1_DEFAULT, T_N=None):
    """IS 800 6.1: Td = min(Tdg 6.2, Tdn 6.3, Tdb 6.4). Missing rupture/block-shear inputs => that limit state is
    found:false and the result is incomplete (ok=None), never silently skipped.

    member: 'plate' (6.3.1 Tdn = 0.9 An fu/gm1), 'rod' (6.3.2), 'angle' (6.3.3 with beta shear-lag),
    'other' (6.3.4 via 6.3.3 beta). alpha_bolts (6.3.3 preliminary alpha 0.6/0.7/0.8) is accepted for sizing only.
    block = dict(Avg_mm2, Avn_mm2, Atg_mm2, Atn_mm2) for 6.4.1.
    """
    out = {"cite": "IS 800:2007 6.1-6.4", "limit_states": {}}
    if not Ag_mm2 or not fy_MPa:
        return {"found": False, "Td_N": None, "required_inputs": ["Ag_mm2", "fy_MPa"], "cite": out["cite"]}
    ls = out["limit_states"]
    ls["6.2 yield"] = {"found": True, "T_N": Ag_mm2 * fy_MPa / gamma_m0, "cite": "IS 800:2007 6.2 Tdg = Ag fy/gm0"}
    if member in ("plate", "rod"):
        if An_mm2 and fu_MPa:
            ls["6.3 rupture"] = {"found": True, "T_N": 0.9 * An_mm2 * fu_MPa / gamma_m1,
                                 "cite": "IS 800:2007 6.3.%d Tdn = 0.9 An fu/gm1" % (1 if member == "plate" else 2)}
        else:
            ls["6.3 rupture"] = {"found": False, "T_N": None, "required_inputs": ["An_mm2", "fu_MPa"]}
    else:
        if all(v is not None for v in (Anc_mm2, Ago_mm2, w_mm, t_mm, bs_mm, Lc_mm, fu_MPa)):
            beta = 1.4 - 0.076 * (w_mm / t_mm) * (fy_MPa / fu_MPa) * (bs_mm / Lc_mm)
            beta = max(0.7, min(beta, fu_MPa * gamma_m0 / (fy_MPa * gamma_m1)))
            ls["6.3.3 rupture"] = {"found": True, "beta": beta,
                                   "T_N": 0.9 * Anc_mm2 * fu_MPa / gamma_m1 + beta * Ago_mm2 * fy_MPa / gamma_m0,
                                   "cite": "IS 800:2007 6.3.3 Tdn = 0.9 Anc fu/gm1 + beta Ago fy/gm0"}
        elif alpha_bolts and An_mm2 and fu_MPa:
            ls["6.3.3 rupture (preliminary alpha)"] = {
                "found": True, "T_N": alpha_bolts * An_mm2 * fu_MPa / gamma_m1, "preliminary": True,
                "cite": "IS 800:2007 6.3.3 preliminary Tdn = alpha An fu/gm1"}
        else:
            ls["6.3.3 rupture"] = {"found": False, "T_N": None,
                                   "required_inputs": ["Anc_mm2", "Ago_mm2", "w_mm", "t_mm", "bs_mm", "Lc_mm", "fu_MPa"]}
    b = block_shear_6_4_1(fy_MPa=fy_MPa, fu_MPa=fu_MPa, gamma_m0=gamma_m0, gamma_m1=gamma_m1, **(block or {}))
    ls["6.4 block shear"] = {"found": b["found"], "T_N": b.get("Tdb_N"), "detail": b}
    vals = [v["T_N"] for v in ls.values() if v.get("found")]
    complete = all(v.get("found") for v in ls.values())
    out.update(found=True, Td_N=min(vals), complete=complete,
               governing=min(((k, v["T_N"]) for k, v in ls.items() if v.get("found")), key=lambda x: x[1])[0])
    if T_N is not None:
        dc = abs(T_N) / out["Td_N"]
        out.update(T_N=T_N, dc=dc, ok=(dc <= 1.0) if complete else (False if dc > 1.0 else None))
    return out


# ---------------------------------------------------------------- 7.1.2 member compression
# IS 800:2007 Table 12 (pdf p. 54): constants k1, k2, k3 for single angles loaded through one leg (7.5.1.2)
TABLE12_K = {(">=2", "fixed"): (0.20, 0.35, 20.0), (">=2", "hinged"): (0.70, 0.60, 5.0),
             ("1", "fixed"): (0.75, 0.35, 20.0), ("1", "hinged"): (1.25, 0.50, 60.0)}
T12_CITE = ("IS 800:2007 7.5.1.2 + Table 12 (pdf p. 54): lambda_e = sqrt(k1 + k2 lambda_vv^2 + k3 lambda_phi^2); "
            ">= 2 bolts fixed 0.20/0.35/20, hinged 0.70/0.60/5; 1 bolt fixed 0.75/0.35/20, hinged 1.25/0.50/60")


def single_angle_7_5_1_2(sec, fy_MPa, l_mm, *, n_bolts=2, fixity="hinged", gamma_m0=GAMMA_M0_DEFAULT,
                         E_MPa=E_DEFAULT_MPA):
    """IS 800 7.5.1.2 flexural-torsional buckling of a single angle loaded through one leg.
    lambda_vv = (l/r_vv) / (eps sqrt(pi^2 E/250)); lambda_phi = ((b1+b2)/2t) / (eps sqrt(pi^2 E/250));
    lambda_e = sqrt(k1 + k2 lambda_vv^2 + k3 lambda_phi^2); fcd from 7.1.2 with class c (Table 10) and
    lambda = lambda_e.  Note: the print shows 'pi^2 eps/250' under the root -- dimensionally that must be
    pi^2 E/250 (the Euler stress ratio); E = 2e5 MPa is used, recorded here.  Welded ends count as >= 2 bolts."""
    p = _props(sec)
    if p.get("section_type") != "angle":
        return {"found": False, "Pd_N": None, "cite": T12_CITE, "note": "not an angle section"}
    key = (">=2" if (n_bolts is None or int(n_bolts) >= 2) else "1", "fixed" if str(fixity).lower().startswith("fix") else "hinged")
    k1, k2, k3 = TABLE12_K[key]
    eps = math.sqrt(250.0 / float(fy_MPa))
    den = eps * math.sqrt(math.pi ** 2 * float(E_MPa) / 250.0)
    rvv = p.get("rv") or p["r_min"]
    lam_vv = (float(l_mm) / rvv) / den
    lam_phi = ((p["bf"] + p["d"]) / (2.0 * p["tw"])) / den
    lam_e = math.sqrt(k1 + k2 * lam_vv ** 2 + k3 * lam_phi ** 2)
    ares = alpha_for_class("c")
    cres = chi_reduction(lam_e, ares["alpha"])
    fcd = min(cres["chi"] * float(fy_MPa) / float(gamma_m0), float(fy_MPa) / float(gamma_m0))
    return {"found": True, "Pd_N": p["A"] * fcd, "fcd_MPa": fcd, "chi": cres["chi"], "lambda": lam_e,
            "lambda_vv": lam_vv, "lambda_phi": lam_phi, "k1": k1, "k2": k2, "k3": k3, "end_condition": key,
            "KL_over_r": float(l_mm) / rvv, "KL_mm": float(l_mm), "r_mm": rvv, "A_mm2": p["A"], "fy_MPa": float(fy_MPa),
            "buckling_class": "c", "cite": T12_CITE, "E_note": "E = %g MPa (printed 'pi^2 eps/250' read as pi^2 E/250)" % E_MPa}


def compression_capacity(sec, fy_MPa, *, KLz_mm, KLy_mm, process=None, welded=False, gamma_m0=GAMMA_M0_DEFAULT,
                         E_MPa=E_DEFAULT_MPA, KLv_mm=None, angle_connection=None, section_class=None):
    """Pdz / Pdy per 7.1.2 with the element's own K*L about each axis and the full Table 10 class.
    section_class (engine checks fix B, 2026-11): the Table 2 class of the cross-section under the combination being
    checked (member_check_is800); None classifies here as before (P = 1 N, loading 'axial').
    Angles: minimum axis v-v with class c; a single angle loaded through one leg (angle_connection =
    {n_bolts, fixity: 'fixed'|'hinged', l_mm?}) uses the 7.5.1.2 equivalent slenderness (Table 12 k1, k2, k3).
    Without angle_connection the 7.5.1.2 factors are not applied and the result is flagged."""
    p = _props(sec)
    st = p.get("section_type")
    welded = _welded_I(p, welded)
    if section_class is None:
        # lead ruling 1 (2026-11-06): Pd is the design strength under axial compression ALONE -- an I or box web is
        # classified on Table 2's 'axial compression' row (42 eps); CHS / angles take their own axial rows (loading)
        sc = section_class_table2(p, fy_MPa, P_N=1.0, welded=welded, loading="axial",
                                  axial_only=st in ("I", "box"))
    else:
        sc = {"section_class": section_class}
    out = {"cite": "IS 800:2007 7.1.2 / 7.1.2.1, Table 10 class, Table 7 alpha", "section_class_axial": sc.get("section_class")}
    if sc.get("section_class") == "slender" and st == "box" and not p.get("_eff_3_7_2d"):
        # 3.7.2(d) for a welded box in axial compression: each web and flange plate keeps its 42 eps semi-compact
        # width (Table 2 'axial compression' rows), the excess deducted -- Pd = Ae fcd (7.1.2, 7.3.2)
        eb = effective_area_box_axial(p, fy_MPa)
        p = dict(p, A=eb["A_eff_mm2"], _eff_3_7_2d=eb, _A_gross=eb["A_gross_mm2"])
        out["effective_section"] = eb
        out["note"] = "slender box in axial compression: Pd = Ae fcd with the IS 800 3.7.2(d) effective area (7.3.2)"
    elif sc.get("section_class") == "slender" and p.get("_eff_3_7_2d"):
        # PEB (2026-10): the effective section of IS 800 3.7.2(d) is already in p (A = effective area): Pd = Ae fcd
        out["effective_section"] = p["_eff_3_7_2d"]
        out["note"] = "slender cross-section: Pd = Ae fcd with the IS 800 3.7.2(d) effective area (7.3.2)"
    elif sc.get("section_class") == "slender" and st == "I" and effective_props_3_7_2d(p, fy_MPa, welded=welded):
        # PEB (2026-10): slender I-section (welded plate girder web) -> IS 800 3.7.2(d) effective section, Pd = Ae fcd
        p = effective_props_3_7_2d(p, fy_MPa, welded=welded)
        out["effective_section"] = p["_eff_3_7_2d"]
        out["note"] = "slender cross-section: Pd = Ae fcd with the IS 800 3.7.2(d) effective area (7.3.2)"
    elif sc.get("section_class") == "slender":
        out.update(found=False, Pd_N=None, note="slender cross-section in compression (Table 2 Note 1): 7.3.2 "
                                                  "effective area not coded (found:false)")
        return out
    axes = {"z": (KLz_mm, p["rx"]), "y": (KLy_mm, p["ry"])}
    if st == "angle":
        if angle_connection:
            ac = angle_connection
            r7 = single_angle_7_5_1_2(sec, fy_MPa, ac.get("l_mm") or max(KLz_mm, KLy_mm), n_bolts=ac.get("n_bolts", 2),
                                      fixity=ac.get("fixity", "hinged"), gamma_m0=gamma_m0, E_MPa=E_MPa)
            out.update(found=True, Pd_N=r7["Pd_N"], Pdz_N=r7["Pd_N"], Pdy_N=r7["Pd_N"], axes={"v": r7},
                       KL_over_r_max=r7["KL_over_r"], cite=out["cite"] + "; " + T12_CITE,
                       note="single angle loaded through one leg: 7.5.1.2 equivalent slenderness lambda_e = %.3f" % r7["lambda"])
            return out
        axes = {"v": (KLv_mm or max(KLz_mm, KLy_mm), p.get("rv") or p["r_min"])}
        out["note"] = ("angle: 7.5.1.2 single-angle (one-leg) equivalent slenderness NOT applied -- pass "
                       "angle_connection={n_bolts, fixity} for a single angle loaded through one leg (flag)")
    res = {}
    for ax, (KL, r) in axes.items():
        bc = buckling_class_for_section(p, "z" if ax == "z" else "y", process=process, welded=welded)
        if not bc["found"]:
            res[ax] = {"found": False, "Pd_N": None, "buckling_class": bc}
            continue
        r_ = design_compressive_strength(p["A"], fy_MPa, KL, r, buckling_class=bc["buckling_class"],
                                         gamma_m0=gamma_m0, E_MPa=E_MPa)
        r_["buckling_class_basis"] = bc.get("basis")
        res[ax] = r_
    out["axes"] = res
    if not all(v.get("found") for v in res.values()):
        out.update(found=False, Pd_N=None)
        return out
    out.update(found=True, Pd_N=min(v["Pd_N"] for v in res.values()),
               Pdz_N=res.get("z", {}).get("Pd_N"), Pdy_N=res.get("y", res.get("v", {})).get("Pd_N"),
               KL_over_r_max=max(v["KL_over_r"] for v in res.values()))
    return out


# ---------------------------------------------------------------- 9.3 interaction
def cm_factor(M_end1, M_end2, *, sway=False):
    """IS 800 Table 18 linear gradient: Cm = 0.6 + 0.4 psi >= 0.4, psi = M_small/M_large with the sign of the
    BENDING-MOMENT DIAGRAM values (psi > 0 single curvature). Sway buckling mode: Cm = 0.9."""
    if sway:
        return {"Cm": 0.9, "psi": None, "cite": "IS 800:2007 Table 18 (sway buckling mode Cm = 0.9)"}
    a, b = float(M_end1 or 0.0), float(M_end2 or 0.0)
    big, small = (a, b) if abs(a) >= abs(b) else (b, a)
    if abs(big) < 1e-9:
        return {"Cm": 1.0, "psi": None, "cite": "IS 800:2007 Table 18", "note": "no end moments; Cm = 1.0"}
    psi = small / big
    return {"Cm": max(0.6 + 0.4 * psi, 0.4), "psi": psi, "cite": "IS 800:2007 Table 18: 0.6 + 0.4 psi >= 0.4"}


# Span-moment fix (2026-11-01): Table 18 for a member that carries a uniform load along its span (a wall / gable wind
# column under the member wind).  IS 800:2007 text, corpus documents/standards/IS_800_2007/markdown/IS_800_2007.md
# (9.3.2.2, pdf p. 77):
#   "Cmy, Cmz = equivalent uniform moment factor as per Table 18;"
#   "My, Mz = maximum factored applied bending moments about y and z-axis of the member, respectively;"
#   "CmLT = equivalent uniform moment factor for lateral torsional buckling as per Table 18 corresponding to the
#    actual moment gradient between lateral supports against torsional deformation in the critical region under
#    consideration."
# Table 18 "Equivalent Uniform Moment Factor (Clause 9.3.2.2)" (pdf p. 78; the corpus text is an OCR of the table,
# markdown/pages/page_078.md, e.g. "0,2 + ().8&2 0.4", "O.l- O.8a,20.4", "O.1(1-yr) +.8 a,> 0.4",
# "0095 + 0.05 al,", "0.95 + 0.05 ah (1+2 @"), read as -- column (3) Uniform Loading, Cmy, Cmz, CmLT:
#   end moments M and psi M only, -1 <= psi <= 1 ............................ 0.6 + 0.4 psi >= 0.4
#   end moment Mh (the larger, psi Mh at the other end) and span moment Ms, Mh >= Ms, alpha_s = Ms / Mh:
#     0 <= alpha_s <= 1, -1 <= psi <= 1 ...................................... 0.2 + 0.8 alpha_s >= 0.4
#     -1 <= alpha_s < 0, 0 <= psi <= 1 ....................................... 0.1 - 0.8 alpha_s >= 0.4
#     -1 <= alpha_s < 0, -1 <= psi < 0 ....................................... 0.1 (1 - psi) - 0.8 alpha_s >= 0.4
#   span moment Ms larger than the end moment Mh, alpha_h = Mh / Ms:
#     0 <= alpha_h <= 1, -1 <= psi <= 1 ...................................... 0.95 + 0.05 alpha_h
#     -1 <= alpha_h < 0, 0 <= psi <= 1 ....................................... 0.95 + 0.05 alpha_h
#     -1 <= alpha_h < 0, -1 <= psi < 0 ....................................... 0.95 + 0.05 alpha_h (1 + 2 psi)
#   "For members with sway buckling mode, the equivalent uniform moment factor Cmy = Cmz = 0.9."
#   "Cmy, Cmz, CmLT shall be obtained according to the bending moment diagram between the relevant braced points".
# The OCR lost the bending-moment sketches, so where Ms is measured is read, not quoted: Ms is taken both as the
# moment at mid-length and as the in-span extreme (when the extreme is inside the span) and the larger Cm of the two is
# used (assumption, conservative).  The reading is consistent: with no span load Ms(mid) = Mh (1 + psi) / 2 and the
# Mh >= Ms rows give back 0.6 + 0.4 psi exactly.
TABLE18_CITE = "IS 800:2007 9.3.2.2 / Table 18 (uniform loading)"


def span_moment_diagram(M_i, M_j, M_free):
    """Bending-moment diagram of a member with end moments M_i, M_j (one sign convention along the member) and a
    uniform span load whose free (simply supported) moment at mid-length is M_free:
    M(t) = M_i (1 - t) + M_j t + 4 M_free t (1 - t), t = x / L.  Returns {M_mid, M_ext, t_ext}: the moment at
    mid-length and the signed extreme inside the span with its position (None when the vertex is not inside)."""
    a, b, f = float(M_i or 0.0), float(M_j or 0.0), float(M_free or 0.0)
    out = {"M_mid": 0.5 * (a + b) + f, "M_ext": None, "t_ext": None}
    if f == 0.0:
        return out
    t = 0.5 + (b - a) / (8.0 * f)
    if 1e-6 < t < 1.0 - 1e-6:
        out.update(M_ext=a * (1.0 - t) + b * t + 4.0 * f * t * (1.0 - t), t_ext=t)
    return out


def _table18_uniform(Mh, psi, Ms):
    """Table 18 column (3) uniform loading for one reading of the span moment Ms -> (Cm, row text, alpha)."""
    if abs(Ms) > abs(Mh):
        ah = Mh / Ms + 0.0                      # + 0.0: no "-0.000" in the record
        if ah < 0.0 and psi < 0.0:
            return 0.95 + 0.05 * ah * (1.0 + 2.0 * psi), "Ms > Mh, -1 <= alpha_h < 0, -1 <= psi < 0: 0.95 + 0.05 alpha_h (1 + 2 psi)", ("alpha_h", ah)
        return 0.95 + 0.05 * ah, "Ms > Mh, %s: 0.95 + 0.05 alpha_h" % ("0 <= alpha_h <= 1" if ah >= 0.0 else "-1 <= alpha_h < 0, 0 <= psi <= 1"), ("alpha_h", ah)
    a_s = Ms / Mh + 0.0
    if a_s >= 0.0:
        return max(0.2 + 0.8 * a_s, 0.4), "Mh >= Ms, 0 <= alpha_s <= 1: 0.2 + 0.8 alpha_s >= 0.4", ("alpha_s", a_s)
    if psi >= 0.0:
        return max(0.1 - 0.8 * a_s, 0.4), "Mh >= Ms, -1 <= alpha_s < 0, 0 <= psi <= 1: 0.1 - 0.8 alpha_s >= 0.4", ("alpha_s", a_s)
    return (max(0.1 * (1.0 - psi) - 0.8 * a_s, 0.4),
            "Mh >= Ms, -1 <= alpha_s < 0, -1 <= psi < 0: 0.1 (1 - psi) - 0.8 alpha_s >= 0.4", ("alpha_s", a_s))


def cm_factor_span_load(M_i, M_j, M_free, *, sway=False):
    """IS 800 Table 18 (uniform loading rows, see TABLE18_CITE above) for a member with end moments M_i, M_j and a
    uniform span load of free mid-length moment M_free (span_moment_diagram).  Returns {Cm (for Cmy / Cmz),
    Cm_table18 (the Table 18 row value: CmLT is taken from it, never from the sway note), psi (None: C1 from the end
    moments does not apply under a span load), psi_ends, Mh_Nmm, Ms_Nmm, M_span_Nmm (the in-span extreme or None),
    row, alpha, cite}.  sway = the member has a sway buckling mode about this axis: the Table 18 note sets
    Cm = 0.9 there; the larger of 0.9 and the row value is used (a row above 0.9 is kept: conservative)."""
    a, b = float(M_i or 0.0), float(M_j or 0.0)
    dg = span_moment_diagram(a, b, M_free)
    Mh, Mo = (a, b) if abs(a) >= abs(b) else (b, a)
    psi = (Mo / Mh if abs(Mh) > 1.0 else 0.0) + 0.0
    best = None
    for where, Ms in (("mid-length", dg["M_mid"]), ("in-span extreme", dg["M_ext"])):
        if Ms is None:
            continue
        if abs(Mh) <= 1.0 and abs(Ms) <= 1.0:
            cand = (1.0, "no moment: Cm = 1.0", None)
        else:
            cand = _table18_uniform(Mh, psi, Ms)
        if best is None or cand[0] > best[0][0] + 1e-12:
            best = (cand, where, Ms)
    (cm, row, alpha), where, Ms = best
    out = {"Cm_table18": cm, "Cm": max(cm, 0.9) if sway else cm, "psi": None, "psi_ends": psi, "Mh_Nmm": Mh,
           "Ms_Nmm": Ms, "Ms_where": where, "M_span_Nmm": dg["M_ext"], "M_mid_Nmm": dg["M_mid"], "row": row,
           "alpha": alpha and {alpha[0]: alpha[1]}, "cite": TABLE18_CITE}
    if sway and cm < 0.9:
        out["note"] = "sway buckling mode: Table 18 note Cm = 0.9 (row value %.3f)" % cm
    return out


def interaction_9_3(*, P_N=0.0, Mz_Nmm=0.0, My_Nmm=0.0, Nd_N=None, Pdz_N=None, Pdy_N=None, Mdz_Nmm=None,
                    Mdy_Nmm=None, Mdz_sec_Nmm=None, Mdy_sec_Nmm=None, lambda_z=None, lambda_y=None, lambda_LT=None,
                    Cmz=1.0, Cmy=1.0, CmLT=1.0, section_class="plastic", section_type="I", Ag_mm2=None,
                    Zec_mm3=None, Td_N=None, psi_tension=0.8):
    """IS 800 9.3: section strength 9.3.1 and member buckling 9.3.2 (both 9.3.2.2 equations for compression,
    9.3.2.1 M_eff for tension). P_N > 0 compression, < 0 tension. Mdz_Nmm = LTB design moment (8.2.2);
    Mdz_sec_Nmm / Mdy_sec_Nmm = laterally supported (8.2.1.2) capacities used in 9.3.1."""
    P, Mz, My = float(P_N or 0.0), abs(float(Mz_Nmm or 0.0)), abs(float(My_Nmm or 0.0))
    out = {"cite": "IS 800:2007 9.3.1 (section) + 9.3.2.2 (member, both equations)", "P_N": P, "Mz_Nmm": Mz,
           "My_Nmm": My}
    Mdzs = Mdz_sec_Nmm or Mdz_Nmm
    Mdys = Mdy_sec_Nmm or Mdy_Nmm
    if not (Nd_N and Mdzs and Mdys):
        out.update(found=False, dc=None, required_inputs=["Nd_N", "Mdz", "Mdy"])
        return out
    n = abs(P) / Nd_N
    # 9.3.1
    if section_class in ("plastic", "compact") and section_type in ("angle", "double_angle", "tee", "T"):
        # MSME (2026-10): 9.3.1.2 gives reduced moments for plates, I/H, boxes and tubes only; for angle sections the
        # conservative form of 9.3.1.1 (N/Nd + My/Mdy + Mz/Mdz <= 1) is used
        sec = abs(P) / Nd_N + My / Mdys + Mz / Mdzs
        out["section_9_3_1"] = {"dc": sec, "method": "9.3.1.1 conservative linear form (angle section)", "n": n,
                                "P_over_Nd": n}
    elif section_class in ("plastic", "compact"):
        if section_type == "CHS":
            Mndz = min(1.04 * Mdzs * (1 - n ** 1.7), Mdzs)
            Mndy = min(1.04 * Mdys * (1 - n ** 1.7), Mdys)
            a1 = a2 = 2.0
        else:
            Mndz = min(1.11 * Mdzs * (1 - n), Mdzs)
            Mndy = Mdys if n <= 0.2 else 1.56 * Mdys * (1 - n) * (n + 0.6)
            a1, a2 = max(5.0 * n, 1.0), 2.0
        over = None
        if Mndz <= 0 or Mndy <= 0:
            # H33: P >= Nd -- the 9.3.1.2 reduced moment capacity vanishes; report a finite ratio (never inf, which
            # json writes as Infinity): n = P/Nd itself governs, plus the moment terms against the unreduced Md
            sec = max(n, n + My / Mdys + Mz / Mdzs)
            over = "P >= Nd (n = P/Nd = %.3f): 9.3.1.2 reduced capacity is zero; D/C = n + My/Mdy + Mz/Mdz (finite)" % n
        else:
            sec = (My / Mndy) ** a1 + (Mz / Mndz) ** a2
        out["section_9_3_1"] = {"dc": sec, "method": "9.3.1.1 (Mndy/Mndz per 9.3.1.2, alpha per Table 17)",
                                "n": n, "P_over_Nd": n, "Mndz_Nmm": Mndz, "Mndy_Nmm": Mndy, "alpha1": a1, "alpha2": a2}
        if over:
            out["section_9_3_1"]["note"] = over
            out["note"] = over
    else:
        sec = abs(P) / Nd_N + My / Mdys + Mz / Mdzs
        out["section_9_3_1"] = {"dc": sec, "method": "9.3.1.3 semi-compact linear", "n": n, "P_over_Nd": n}
    dcs = [sec]
    if P > 0:
        if not (Pdz_N and Pdy_N and Mdz_Nmm and Mdy_Nmm and lambda_z is not None and lambda_y is not None):
            out.update(found=False, dc=None, required_inputs=["Pdz_N", "Pdy_N", "Mdz (LTB)", "Mdy", "lambda_z", "lambda_y"])
            return out
        ny, nz = P / Pdy_N, P / Pdz_N
        Ky = min(1 + (lambda_y - 0.2) * ny, 1 + 0.8 * ny)
        Kz = min(1 + (lambda_z - 0.2) * nz, 1 + 0.8 * nz)
        lamLT = lambda_LT or 0.0
        KLT = max(1 - 0.1 * lamLT * ny / (CmLT - 0.25), 1 - 0.1 * ny / (CmLT - 0.25))
        e1 = P / Pdy_N + Ky * Cmy * My / Mdy_Nmm + KLT * Mz / Mdz_Nmm
        e2 = P / Pdz_N + 0.6 * Ky * Cmy * My / Mdy_Nmm + Kz * Cmz * Mz / Mdz_Nmm
        out["member_9_3_2_2"] = {"eq1": e1, "eq2": e2, "Ky": Ky, "Kz": Kz, "KLT": KLT, "ny": ny, "nz": nz,
                                 "Cmy": Cmy, "Cmz": Cmz, "CmLT": CmLT}
        dcs += [e1, e2]
    elif P < 0:
        if Ag_mm2 and Zec_mm3 and Mdz_Nmm:
            Meff = max(Mz - psi_tension * abs(P) * Zec_mm3 / Ag_mm2, 0.0)
            out["member_9_3_2_1"] = {"Meff_Nmm": Meff, "dc": Meff / Mdz_Nmm, "psi": psi_tension}
            dcs.append(Meff / Mdz_Nmm)
        if Td_N:
            out["tension_Td"] = {"dc": abs(P) / Td_N}
            dcs.append(abs(P) / Td_N)
    else:
        if Mdz_Nmm:
            dcs.append(Mz / Mdz_Nmm)
        elif Mz > 0:
            out.update(found=False, dc=None, required_inputs=["Mdz (LTB)"])
            return out
        dcs.append(My / Mdy_Nmm if Mdy_Nmm else 0.0)
    out.update(found=True, dc=max(dcs), ok=max(dcs) <= 1.0, n=n, P_over_Nd=n)
    return out


# ---------------------------------------------------------------- Table 3 slenderness
TABLE3_LIMITS = {
    "compression_DL_LL": 180, "tension_reversal_non_WL_EL": 180, "compression_WL_EL_only": 250,
    "beam_compression_flange_LTB": 300, "tie_reversal_WL_EL": 350, "tension_only": 400}


# ---------------------------------------------------------------- member check per combination
def peb_buckling_section(comp, p, bsec, fy, KLz, KLy, *, process=None, welded=True):
    """PEB (2026-10, owner ruling D-T1): a stepped segment of a tapered member buckles IN-PLANE (major axis z) with
    its member -- fcd,z from the member's governing (smallest) section over KLz, applied to this segment's own
    (effective) area: Pdz = A_seg fcd,z(KLz / r_z of the buckling section); out of plane (minor axis y) the
    segment's own section over KLy (the restraint spacing).  comp = compression_capacity of the local section."""
    pb = _props(bsec)
    if pb.get("section_type") == "I":
        # lead ruling 1: the buckling section's Pd from its class under axial compression alone (42 eps web row)
        scb = section_class_table2(pb, fy, P_N=1.0, welded=_welded_I(pb, welded), loading="axial", axial_only=True)
        if scb.get("section_class") == "slender":
            pb = effective_props_3_7_2d(pb, fy, welded=_welded_I(pb, welded)) or pb
    cb = compression_capacity(pb, fy, KLz_mm=KLz, KLy_mm=KLy, process=process, welded=_welded_I(pb, welded))
    if not cb.get("found") or "z" not in (cb.get("axes") or {}) or "y" not in (comp.get("axes") or {}):
        return comp
    # review R-1 (2026-11-06): the segment's area is its effective area under axial compression alone when comp has
    # one (lead ruling 1: a segment slender on the 42 eps web row keeps Ae, 3.7.2(d)), so every caller gets Ae -- the
    # member check passes the 42 eps props already, the Section 12 tapered-column path the gross segment
    eff = comp.get("effective_section") or {}
    A_seg = float(eff["A_eff_mm2"]) if eff.get("A_eff_mm2") else float(p["A"])
    sc_ = A_seg / float(pb["A"])
    az = dict(cb["axes"]["z"], Pd_N=cb["axes"]["z"]["Pd_N"] * sc_, buckling_section=bsec)
    ay = comp["axes"]["y"]
    out = dict(comp)
    out["axes"] = {"z": az, "y": ay}
    out.update(Pd_N=min(az["Pd_N"], ay["Pd_N"]), Pdz_N=az["Pd_N"], Pdy_N=ay["Pd_N"],
               KL_over_r_max=max(az.get("KL_over_r") or 0.0, ay.get("KL_over_r") or 0.0), buckling_section=bsec,
               A_segment_mm2=A_seg,
               buckling_basis="z: Pd = A_segment x fcd(KLz/r of %s, the member's smallest section), A_segment the "
                              "segment's %s area (%.0f mm2); y: the segment's own section over KLy (D-T1)"
                              % (bsec, "3.7.2(d) effective (ruling 1)" if eff.get("A_eff_mm2") else "gross", A_seg))
    return out


# review 2026-11 (MSME): IS 800 Table 3 row choice -- which combinations are wind / earthquake combinations, and the
# axial force below which a member is not 'in compression' (analysis noise, e.g. 0.3 N in an eave strut)
P_COMP_TOL_N = 1.0
# ... and relative to the member, for the choice between rows (i) and (iii) only: a gravity compression below 0.1 % of
# the squash load Ag fy, in a member whose wind / earthquake compression is larger, does not make it a member carrying
# compressive loads from dead and imposed load (engineering basis, stated in the record).  It covers analysis noise
# (<= 75 N seen in IN_Ex1-9: 2.2 N in an IN_Ex4 CHS168 roof strut, squash load 717 kN) AND small real compression up to
# 0.1 % Ag fy (IN_Ex19 WPB300 braces 1.2-1.4 kN, an IN_Ex9 brace 553 N).  Row (vi) needs no compression above 1 N.
P_COMP_TOL_REL = 1.0e-3


def p_comp_tol(A_mm2, fy_MPa):
    """The axial force below which a member is not 'in compression' for the IS 800 Table 3 row choice."""
    try:
        return max(P_COMP_TOL_N, P_COMP_TOL_REL * float(A_mm2) * float(fy_MPa))
    except (TypeError, ValueError):
        return P_COMP_TOL_N
_LATERAL_TOKEN = re.compile(r"(?:EQ|EL|WL|WM|W_)")
_LATERAL_REGISTRY = {}


def combination_is_lateral(case):
    """True when a combination record (india_loads.Case with .meta, or a combination dict) has a wind or earthquake
    term: kind 'W' / 'EQ', a member-wind pattern (fWM / member_wind), response-spectrum terms (rsa) or vertical
    earthquake (fEv)."""
    meta = getattr(case, "meta", None)
    if meta is None and isinstance(case, dict):
        meta = case
    meta = meta or {}
    return bool(meta.get("kind") in ("EQ", "W") or meta.get("lateral_kind") in ("EQ", "W") or meta.get("fWM")
                or meta.get("member_wind") or "member_wind" in (meta.get("tags") or []) or meta.get("rsa")
                or meta.get("fEv") or meta.get("fE") or meta.get("fW"))


def register_combinations(cases):
    """design_india registers its combinations, so is_lateral_combo classifies a label by its combination record
    (review 2026-11).  The registry is per process (each job runs in its own process)."""
    _LATERAL_REGISTRY.clear()
    for c in cases or []:
        lab = c[0] if isinstance(c, tuple) else (c.get("label") if isinstance(c, dict) else None)
        if lab is not None:
            _LATERAL_REGISTRY[str(lab)] = combination_is_lateral(c)


def is_lateral_combo(label):
    """True for a combination with a wind or earthquake action (IS 800 Table 3 row (iii): 'compression forces
    resulting only from a combination with wind / earthquake actions').  A registered combination is classified by
    its record (register_combinations: its load terms); otherwise by the label: storey wind W_X / W_Y, member wind
    WM0+ / WM90-R / WMX+ / ..., WL, EQ_X / EQ_Y and EL.  Notional loads (N_X) and gravity are not lateral."""
    lab = str(label or "")
    if lab in _LATERAL_REGISTRY:
        return _LATERAL_REGISTRY[lab]
    return bool(_LATERAL_TOKEN.search(lab))


def table3_compression_only_lateral(Ps, member, tol_rel):
    """Re-check 2 (review 2026-11): IS 800 Table 3 row (iii) -- 'compression forces resulting only from a combination
    with wind / earthquake actions' -- holds when the member's largest wind / earthquake compression exceeds 1 N and
    its gravity compression (over ALL its records when the pipeline gives it, else over Ps) is below the relative floor
    tol_rel (0.1 % Ag fy) AND below that wind / earthquake compression.  A member whose only compression is a small
    gravity force (no wind / earthquake compression above it) stays on row (i): the relative floor only decides between
    rows (i) and (iii), never sends a member to row (vi)."""
    lat = max([P for P, lab in Ps if is_lateral_combo(lab)] + [0.0])
    grav = member.get("t3_gravity_compression_N")
    if grav is None:
        grav = max([P for P, lab in Ps if not is_lateral_combo(lab)] + [0.0])
    grav = float(grav)
    return lat > P_COMP_TOL_N and lat > grav and grav <= tol_rel


def table3_row_combo(Ps, row, member=None):
    """The combination a Table 3 row names: row (i) the largest compression of a combination without wind or
    earthquake (the gravity compression that puts the member on row (i)); otherwise the largest compression."""
    if str(row).startswith("(i)") and (member or {}).get("t3_gravity_combo"):
        return member["t3_gravity_combo"]
    if str(row).startswith("(i)"):
        grav = [t for t in Ps if t[0] > P_COMP_TOL_N and not is_lateral_combo(t[1])]
        if grav:
            return max(grav, key=lambda t: t[0])[1]
    return max(Ps, key=lambda t: t[0])[1] if Ps else None


def member_check_is800(member, combo_forces, *, cfg=None):
    """IS 800 member check evaluated PER COMBINATION with concurrent P, Mz, My (HREX1-X-02, HREX2-X-01).

    member = {id, section, grade (IS 2062 'E250'...; IS 1161 'YSt 240' for CHS), process (CHS), role
              ('column'|'beam'|'brace'), L_mm (element length), Kz, Ky (Table 11 / Annex D; default 1.0 with a
              flag), Lz_mm/Ly_mm (optional member lengths if different from L_mm), LLT_sag_mm, LLT_hog_mm (unbraced
              compression-flange lengths for sagging / hogging), welded, support, sway (bool), sway_span_load
              (bool, default sway: the sway note under a span load), fy_MPa (override)}
    combo_forces = [{combo, P_N (+compression), Mz_i_Nmm, Mz_j_Nmm, My_i_Nmm, My_j_Nmm (bending-moment-diagram
              values at the two ends, sagging +), Mz_mid_Nmm (optional span moment), My_mid_Nmm (optional minor-axis
              span moment, third wave), Mz_free_Nmm / My_free_Nmm (optional: the free mid-length moment of a
              uniform span load -- the diagram, both signs and the Table 18 uniform-loading Cm / CmLT follow from
              it, cm_factor_span_load), Vy_N, Vz_N}]
    Returns {governing_combo, dc, ok, per_combo[...], capacities{...}, clause}.
    """
    from is800_edition import design_edition
    if design_edition(cfg if cfg is not None else member) == "2026":
        from india_is800_2026 import member_check
        return member_check(member, combo_forces)
    import sections as _S
    sec = member["section"]
    p = _S.props(sec, grade=member.get("grade"), process=member.get("process")) if str(sec).upper().startswith(("CHS", "NB")) else _S.props(sec)
    mat = material_for_section(p, member.get("grade"), process=member.get("process"))
    fy = member.get("fy_MPa") or mat.get("fy_MPa")
    fu = member.get("fu_MPa") or mat.get("fu_MPa")
    res = {"id": member.get("id"), "section": sec, "role": member.get("role"), "material": mat, "fy_MPa": fy,
           "clause": "IS 800:2007 7.1.2, 8.2, 8.4, 9.3; Table 2/3/10", "flags": []}
    if not fy:
        res.update(found=False, ok=None, dc=None, reason="material grade not resolved (no default fy)")
        return res
    L = float(member.get("L_mm") or 0.0)
    if L <= 0:
        res.update(found=False, ok=None, dc=None, reason="element length L_mm missing")
        return res
    Kz, Ky = member.get("Kz"), member.get("Ky")
    if Kz is None or Ky is None:
        res["flags"].append("K not supplied: K = 1.0 used (Table 11 / Annex D basis must be declared)")
        Kz = 1.0 if Kz is None else Kz
        Ky = 1.0 if Ky is None else Ky
    KLz = Kz * float(member.get("Lz_mm") or L)
    KLy = Ky * float(member.get("Ly_mm") or L)
    welded = _welded_I(p, member.get("welded"))
    p_gross = p
    if member.get("axial_only"):
        # MSME (2026-10): a pin-ended truss member (web, knee brace) -- axial force only (IS 800 6 / 7)
        return axial_member_check_is800(member, combo_forces, cfg=cfg, _pre=(p, mat, fy, fu, KLz, KLy, res))
    support = member.get("support", "simple")
    bsec = member.get("buckling_section")
    # Engine checks fix B (2026-11): IS 800 Table 2 classifies the cross-section under the forces it carries, so the
    # class -- and the capacities that follow it (plastic / compact: Zp and 9.3.1.1; semi-compact: Ze and 9.3.1.3;
    # slender: the 3.7.2(d) effective section designed as semi-compact) -- is found PER COMBINATION with that
    # combination's axial force N (section_class_table2: the 'generally' web rows with r1, r2 of Note 5 with
    # major-axis bending, the 'axial compression' row with compression and no meaningful major-axis moment -- Steltic
    # ruling D-T11, D_T11_CITE -- the mid-depth row when N = 0).  Before this the web was classified with N = 0 (and
    # P = 1 N for the axial terms), so a column web between the r1 / r2 limits and the mid-depth ones was checked as
    # compact or semi-compact when it is semi-compact or slender.  Pd is the exception (lead ruling 1,
    # PD_BASIS_3_7_2D): for I and box sections it comes from the class under axial compression alone, once per member.
    st_g = p_gross.get("section_type")
    pd_axial_alone = st_g in ("I", "box")
    comp_ax = p_ax = None
    if pd_axial_alone:
        comp_ax = compression_capacity(p_gross, fy, KLz_mm=KLz, KLy_mm=KLy, process=member.get("process"),
                                       welded=welded)
        p_ax = p_gross
        if comp_ax.get("effective_section"):
            p_ax = (effective_props_3_7_2d(p_gross, fy, welded=welded) if st_g == "I" else
                    dict(p_gross, A=comp_ax["effective_section"]["A_eff_mm2"])) or p_gross
        if bsec and comp_ax.get("found"):
            comp_ax = peb_buckling_section(comp_ax, p_ax, bsec, fy, KLz, KLy, process=member.get("process"),
                                           welded=welded)
    caps_by_key = {}
    flags_once = set()

    def _flag(msg):
        if msg not in flags_once:
            flags_once.add(msg)
            res["flags"].append(msg)

    def _caps(sc):
        """The capacity set that follows one Table 2 classification (cached per class and web limit)."""
        cls = sc.get("section_class")
        lim_w = None
        if cls == "slender" and p_gross.get("section_type") == "I":
            lim_w = math.inf if "semi-compact" in (sc.get("web_no_limit") or []) else (sc.get("web_limits") or
                                                                                       (None, None, None))[2]
        key = (cls, None if lim_w is None else (round(lim_w, 4) if lim_w != math.inf else "inf"))
        if key in caps_by_key:
            return caps_by_key[key]
        pp, scu, eff_ = p_gross, sc, None
        if cls == "slender" and p_gross.get("section_type") == "I":
            # PEB (2026-10): IS 800 3.7.2(d) -- design the slender section with its effective section as
            # semi-compact; fix B: the bending effective section keeps the web's semi-compact limit for THIS
            # combination (126 eps / (1 + 2 r2), floored at 42 eps), the axial one the 'axial compression' 42 eps
            pe = effective_props_3_7_2d(p_gross, fy, welded=welded, web_dt_limit=lim_w)
            if pe is not None:
                eff_ = pe["_eff_3_7_2d"]
                pp = pe
                scu = dict(sc, section_class="semi-compact", gross_class="slender",
                           note="slender (Table 2); designed with the IS 800 3.7.2(d) effective section as semi-compact")
        # Pd: I / box from the class under axial compression alone (lead ruling 1: comp_ax, one per member); channel:
        # the class of the combination; CHS and angles keep their own 'axial compression' rows (loading 'axial')
        if pd_axial_alone:
            comp_ = comp_ax
        else:
            comp_ = compression_capacity(pp, fy, KLz_mm=KLz, KLy_mm=KLy, process=member.get("process"), welded=welded,
                                         section_class=(None if st_g in ("CHS", "angle", "double_angle") else cls),
                                         angle_connection=member.get("angle_connection"))
            if bsec and comp_.get("found"):
                comp_ = peb_buckling_section(comp_, pp, bsec, fy, KLz, KLy, process=member.get("process"),
                                             welded=welded)
        c = {"p": pp, "sc": scu, "eff": eff_, "comp": comp_, "ltb": {},
             "Md_y": design_moment_8_2_1(pp["Zy"], pp["Sy"], fy, scu["section_class"], support=support),
             "Md_z_sec": design_moment_8_2_1(pp["Zx"], pp["Sx"], fy, scu["section_class"], support=support)}
        caps_by_key[key] = c
        return c

    def _classify(P, axial_row):
        sc = section_class_table2(p_gross, fy, P_N=P, welded=welded, axial_only=axial_row)
        web = next((e for e in sc.get("elements") or [] if e.get("web_row")), None)
        if web is not None and web.get("no_limit"):
            sc = dict(sc, web_no_limit=web["no_limit"])
        return sc

    sc0 = _classify(0.0, False)                 # no axial force: the mid-depth web row (Table 3, record default)
    caps0 = _caps(sc0)
    # D-T11: 'no meaningful major-axis moment' = |Mz| <= 0.05 Mdz, Mdz the section's design bending strength about z
    # without axial force (8.2.1.2, the N = 0 class); 'axial compression' = P above the Table 3 compression tolerance
    Mdz0 = mdz_without_axial_force(p_gross, fy, welded=welded)
    Mz_negl = D_T11_NEGLIGIBLE_MZ * Mdz0
    shz = shear_capacity(p_gross, fy, axis="z", welded=welded)
    shy = shear_capacity(p_gross, fy, axis="y", welded=welded)

    def _mdz(caps, LLT, psi=None, c1_seg=None):
        key = (LLT, None if psi is None else round(psi, 3)) + ((round(c1_seg, 4),) if c1_seg is not None else ())
        ltb_cache = caps["ltb"]
        if key not in ltb_cache:
            if c1_seg is not None:
                c1 = float(c1_seg)              # PEB-LEVERS: ltb_c1 'gradient' -- C1 of the restrained length
            elif member.get("c1") is not None:
                c1 = float(member["c1"])        # PEB (2026-10): C1 over the restrained length, declared (D-T1)
            else:
                c1 = c1_from_end_moments(psi) if psi is not None and member.get("use_c1", True) else 1.0
            ltb_cache[key] = ltb_moment_capacity(caps["p"], LLT, fy, welded=welded,
                                                 section_class=caps["sc"]["section_class"], c1=c1, support=support)
        return ltb_cache[key]

    Td = tension_capacity(p_gross["A"], fy, fu, **(member.get("tension_inputs") or {}))
    comp = caps0["comp"]
    klr = comp.get("KL_over_r_max")
    caps_of = {}
    per = []
    for cf in combo_forces or []:
        P = float(cf.get("P_N") or 0.0)
        Mzi, Mzj = float(cf.get("Mz_i_Nmm") or 0.0), float(cf.get("Mz_j_Nmm") or 0.0)
        Myi, Myj = float(cf.get("My_i_Nmm") or 0.0), float(cf.get("My_j_Nmm") or 0.0)
        Mzm = cf.get("Mz_mid_Nmm")
        Mzf = float(cf.get("Mz_free_Nmm") or 0.0)
        Myf = float(cf.get("My_free_Nmm") or 0.0)
        Mym = cf.get("My_mid_Nmm")              # third wave (2026-10-30): optional minor-axis span moment
        sway = bool(member.get("sway"))
        sway_sl = bool(member.get("sway_span_load", sway))     # gravity columns: no sway mode (design_pipeline)
        # span-moment fix (2026-11-01): a member with a uniform span load (Mz_free_Nmm / My_free_Nmm, the free
        # mid-length moment; columns under the member wind) -- the moment diagram is rebuilt from the end moments and
        # the free moment: its in-span extreme enters the check whatever its sign (9.3.2.2 "maximum factored applied
        # bending moments ... of the member"; each sign with its own LLT below) and Cm comes from the Table 18
        # uniform-loading rows (cm_factor_span_load), also where the end moments govern
        if Mzf:
            cmz = cm_factor_span_load(Mzi, Mzj, Mzf, sway=sway_sl)
        elif Mzm is None:
            cmz = cm_factor(Mzi, Mzj, sway=sway)
        else:
            cmz = {"Cm": 0.9 if sway else 1.0, "note": "span load: Cm=1.0 unless Table 18 row chosen"}
        if Myf:
            cmy = cm_factor_span_load(Myi, Myj, Myf, sway=sway_sl)
        elif Mym is None:
            cmy = cm_factor(Myi, Myj, sway=sway)
        else:
            cmy = {"Cm": 0.9 if sway else 1.0, "note": "span load: Cm=1.0 unless Table 18 row chosen"}
        Mzh = cf.get("Mz_mid_hog_Nmm")          # review finding 4 (2026-11-06): a beam's in-span hogging extreme
        zs = ([Mzi, Mzj] + ([float(Mzm)] if Mzm is not None else []) + ([float(Mzh)] if Mzh is not None else [])
              + ([cmz["M_span_Nmm"]] if cmz.get("M_span_Nmm") is not None else []))
        Mz_sag = max([m for m in zs if m > 0] or [0.0])
        Mz_hog = -min([m for m in zs if m < 0] or [0.0])
        My = max([abs(Myi), abs(Myj)] + ([abs(float(Mym))] if Mym is not None else [])
                 + ([abs(cmy["M_span_Nmm"])] if cmy.get("M_span_Nmm") is not None else []))
        # CmLT (9.3.2.2: "as per Table 18 corresponding to the actual moment gradient between lateral supports"): the
        # Table 18 note on sway buckling covers Cmy / Cmz only, so under a span load CmLT is the row value of the
        # major-axis diagram when the compression flange is unrestrained over the member (LLT >= L); with lateral
        # supports inside the member the gradient between them is not resolved here and the Table 18 upper bound
        # 1.0 is used (conservative).  Without a span load CmLT = Cmz as before.
        cmlt_row = cmz.get("Cm_table18") if Mzf else None
        psi = cmz.get("psi")
        # fix B: the Table 2 class with this combination's N; D-T11: the 'axial compression' row when it carries
        # compression and no meaningful major-axis moment (|Mz| <= 0.05 Mdz), whatever My
        axial_row = d_t11_axial_row(P, max(Mz_sag, Mz_hog), p_gross, fy, welded=welded, Mdz_Nmm=Mdz0)
        sc_c = _classify(P, axial_row)
        caps = _caps(sc_c)
        caps_of[cf.get("combo")] = caps
        p_c, comp_c = caps["p"], caps["comp"]
        rec = {"combo": cf.get("combo"), "P_N": P, "Mz_sag_Nmm": Mz_sag, "Mz_hog_Nmm": Mz_hog, "My_Nmm": My,
               "Cmz": cmz["Cm"], "Cmy": cmy["Cm"], "section_class": caps["sc"]["section_class"],
               "table2": {k: sc_c.get(k) for k in ("section_class", "web_row", "web_class", "web_d_tw", "web_limits",
                                                    "r1", "r2", "governing_element") if sc_c.get(k) is not None}}
        if axial_row and (My > 1.0e3 or max(Mz_sag, Mz_hog) > 1.0e3):
            rec["table2"]["web_row_basis"] = "D-T11: axial compression, |Mz| <= 0.05 Mdz (%.1f kN-m)" % (Mz_negl / 1e6)
        if caps["eff"] is not None:
            rec["effective_section_3_7_2d"] = {k: caps["eff"].get(k) for k in (
                "A_eff_mm2", "Ze_eff_mm3", "web_d_eff_axial_mm", "web_d_eff_bending_mm", "web_dt_limit_bending_eps",
                "web_dt_limit_axial_eps")}
        for ax_, c_ in (("z", cmz), ("y", cmy)):
            if c_.get("row"):
                rec["Cm%s_basis" % ax_] = "%s: %s%s%s" % (
                    c_["cite"], c_["row"],
                    "".join(" (%s = %.3f, Ms at %s)" % (k, v, c_.get("Ms_where")) for k, v in (c_.get("alpha") or {}).items()),
                    "; " + c_["note"] if c_.get("note") else "")
                if c_.get("M_span_Nmm") is not None:
                    rec["M%s_span_Nmm" % ax_] = c_["M_span_Nmm"]
        checks = []
        signs = []
        if Mz_sag > 0 or Mz_hog <= 0:
            signs.append(("sagging", Mz_sag, member.get("LLT_sag_mm")))
        if Mz_hog > 0:
            signs.append(("hogging", Mz_hog, member.get("LLT_hog_mm")))
        for sign, Mz, LLT in signs:
            if LLT is None:
                LLT = L if member.get("LLT_default_to_L", True) else None
                if LLT is not None:
                    _flag("LLT_%s not declared: element length used" % sign[:3])
            ltb = _mdz(caps, LLT, psi, ((member.get("c1_by_combo") or {}).get(cf.get("combo")) or {}).get(sign))  # PEB-LEVERS
            if not ltb.get("found"):
                checks.append({"moment_sign": sign, "found": False, "ltb": ltb})
                continue
            if cmlt_row is None:
                CmLT = cmz["Cm"]
            else:
                CmLT = cmlt_row if (LLT is not None and float(LLT) >= L - 1e-6) else 1.0
            ia = interaction_9_3(P_N=P, Mz_Nmm=Mz, My_Nmm=My, Nd_N=p_c["A"] * fy / GAMMA_M0_DEFAULT,
                                 Pdz_N=comp_c.get("Pdz_N"), Pdy_N=comp_c.get("Pdy_N"), Mdz_Nmm=ltb["Md_Nmm"],
                                 Mdy_Nmm=caps["Md_y"].get("Md_Nmm"), Mdz_sec_Nmm=caps["Md_z_sec"].get("Md_Nmm"),
                                 Mdy_sec_Nmm=caps["Md_y"].get("Md_Nmm"),
                                 lambda_z=(comp_c.get("axes", {}).get("z") or {}).get("lambda"),
                                 lambda_y=(comp_c.get("axes", {}).get("y") or comp_c.get("axes", {}).get("v") or {}).get("lambda"),
                                 lambda_LT=ltb.get("lambda_LT"), Cmz=cmz["Cm"], Cmy=cmy["Cm"], CmLT=CmLT,
                                 section_class=caps["sc"]["section_class"],
                                 section_type=(p_c.get("section_type") if p_c.get("section_type") in ("CHS", "angle", "double_angle")
                                               else "I"),
                                 Ag_mm2=p_gross["A"], Zec_mm3=p_c["Sx"], Td_N=Td.get("Td_N"))
            ia.update(moment_sign=sign, LLT_mm=LLT, Mdz_LTB_Nmm=ltb["Md_Nmm"], chi_LT=ltb.get("chi_LT"),
                      lambda_LT=ltb.get("lambda_LT"), CmLT=CmLT)
            checks.append(ia)
        V = max(abs(float(cf.get("Vy_N") or 0.0)), 0.0)
        if V and shz.get("Vd_N"):
            checks.append({"shear_z": True, "dc": V / shz["Vd_N"], "found": True, "high_shear": V > 0.6 * shz["Vd_N"]})
        Vz = abs(float(cf.get("Vz_N") or 0.0))
        if Vz and shy.get("Vd_N"):
            checks.append({"shear_y": True, "dc": Vz / shy["Vd_N"], "found": True})
        if any(not c.get("found") for c in checks) or not checks:
            rec.update(dc=None, ok=None, checks=checks)
        else:
            rec.update(dc=max(c["dc"] for c in checks), checks=checks)
            rec["ok"] = rec["dc"] <= 1.0
        per.append(rec)
    res["per_combo"] = per
    # the capacities reported are those of the governing combination's class (fix B); the class of each combination
    # is in its per_combo record ('section_class', 'table2')
    _g = max((r for r in per if r.get("dc") is not None), key=lambda r: r["dc"], default=None)
    cg = caps_of.get(_g["combo"], caps0) if _g else caps0
    res["capacities"] = {"compression": cg["comp"], "shear_z": shz, "shear_y": shy, "Mdy": cg["Md_y"],
                         "Mdz_section": cg["Md_z_sec"], "section_class": cg["sc"], "tension": Td,
                         "section_class_without_axial_force": caps0["sc"]}
    res["web_class_basis"] = D_T11_CITE
    if pd_axial_alone:
        res["Pd_basis"] = PD_BASIS_3_7_2D
        if comp_ax.get("effective_section"):
            e_ax = comp_ax["effective_section"]
            res["Pd_effective_section"] = {k: e_ax.get(k) for k in ("A_gross_mm2", "A_eff_mm2", "web_d_eff_axial_mm",
                                                                    "web_d_eff_mm", "flange_b_eff_mm", "eps")
                                           if e_ax.get(k) is not None}
            _flag("Pd from the class under axial compression alone (lead ruling 1): slender there, Pd = Ae fcd with "
                  "A_eff %.0f of %.0f mm2 (3.7.2(d), the 42 eps web)" % (e_ax["A_eff_mm2"], e_ax["A_gross_mm2"]))
    ncls = {}
    for r in per:
        k_ = (r.get("table2") or {}).get("section_class") or r.get("section_class")
        ncls[k_] = ncls.get(k_, 0) + 1
    res["section_class_by_combination"] = ncls
    used_ = {id(c) for c in caps_of.values()}
    effs = [c for c in caps_by_key.values() if c["eff"] is not None and id(c) in used_]
    if effs:
        e_ = cg["eff"] if cg["eff"] is not None else effs[0]["eff"]
        res["effective_section_3_7_2d"] = e_
        res["flags"].append("slender section: IS 800 3.7.2(d) effective section (A_eff %.0f mm2, Ze_eff %.0f mm3)%s"
                            % (e_["A_eff_mm2"], e_["Ze_eff_mm3"],
                               "" if ncls.get("slender", 0) == len(per) else
                               " in %d of %d combinations (Table 2 with each combination's axial force)"
                               % (ncls.get("slender", 0), len(per))))
    # IS 800 Table 3 (3.8) maximum effective slenderness -- the row depends on what the member carries (WP6-fix):
    # (i) 180 for compression from DL + LL; (iii) 250 when the compression arises only in WL / EL combinations;
    # (iv) 300 on the compression flange of a beam (LLT / ry) when the member carries no axial compression at all
    # (an 8.5 m NPB450 floor beam is not a "member carrying compressive loads": row (i) must not fail it).
    if klr is not None:
        Ps = [(r["P_N"], str(r.get("combo") or "")) for r in per]
        Pmax = max([P for P, _ in Ps] or [0.0])
        # MSME (2026-10): a truss chord is a member carrying axial load (rows i / iii / vi), not a beam (row iv)
        is_beam = str(member.get("role") or "").lower() == "beam" and not member.get("truss_chord")
        # review 2026-11 (MSME): one rule for both checks -- the member-wind combinations (WM0+, WM90-R, ...) are wind
        # combinations, and an axial force below P_COMP_TOL_N (analysis noise) is not compression
        tol3 = p_comp_tol(p_gross.get("A"), fy)
        comp_only_lat = table3_compression_only_lateral(Ps, member, tol3)
        # H34: a beam whose axial compression is negligible (<= 0.05 Pd, e.g. a small collector / chord force) is not
        # a 'member carrying compressive loads' in the Table 3 sense and stays on row (iv); the 0.05 threshold is an
        # engineering basis stated in the record (member / cfg 'beam_axial_negligible_ratio' changes it)
        neg_ratio = float(member.get("axial_negligible_ratio") or (cfg or {}).get("beam_axial_negligible_ratio") or 0.05)
        P_neg = neg_ratio * comp["Pd_N"] if comp.get("Pd_N") else 1e-6
        if is_beam and Pmax <= max(P_neg, 1e-6):
            ry = comp.get("axes", {}).get("y", {}).get("r_mm") or p.get("ry") or p.get("r_min")
            LLTs = [v for v in (member.get("LLT_sag_mm"), member.get("LLT_hog_mm")) if v]
            v3 = (max(LLTs) if LLTs else L) / float(ry) if ry else None
            lim = TABLE3_LIMITS["beam_compression_flange_LTB"]
            row = "(iv) compression flange of a beam against LTB: LLT / ry"
            if Pmax > 1e-6:
                row += (" (axial compression %.1f kN <= %.2f Pd = %.1f kN treated as negligible; engineering basis, "
                        "H34)" % (Pmax / 1e3, neg_ratio, P_neg / 1e3))
        elif member.get("truss_chord") and Pmax <= P_COMP_TOL_N:     # row (vi) only without any compression
            rmin_ = p_gross.get("r_min") or min(v for v in (p_gross.get("rx"), p_gross.get("ry")) if v)
            v3, lim, row = L / rmin_, TABLE3_LIMITS["tension_only"], "(vi) member always under tension: L / r_min"
        elif comp_only_lat or member.get("compression_only_from_WL_EL"):
            v3, lim, row = klr, TABLE3_LIMITS["compression_WL_EL_only"], "(iii) compression only from WL / EL combinations"
        else:
            v3, lim, row = klr, TABLE3_LIMITS["compression_DL_LL"], "(i) compression from DL + LL"
        if v3 is not None:
            # RR-BUG-5: the Table 3 row carries its own combination -- the one with the largest axial compression
            # for rows (i) / (iii); none for row (iv) (a geometric LLT / ry limit, no axial compression).  Row (i)
            # names the largest compression of a combination without wind or earthquake (review 2026-11)
            gc3 = (table3_row_combo(Ps, row, member) if (Ps and not row.startswith(("(iv)", "(vi)"))) else None)
            res["table3_slenderness"] = {"value": v3, "limit": lim, "dc": v3 / lim, "ok": v3 <= lim,
                                         "clause": "IS 800:2007 3.8 / Table 3", "cite": "Table 3 %s <= %d" % (row, lim),
                                         "governing_combo": gc3,
                                         "name": "IS 800 Table 3 slenderness"}
    if not per:
        res.update(found=False, ok=None, dc=None, reason="no combination forces")
        return res
    if any(r["dc"] is None for r in per):
        res.update(found=False, ok=None, dc=None, reason="one or more combinations not evaluable (missing capacity input)")
        worst = max((r for r in per if r["dc"] is not None), key=lambda r: r["dc"], default=None)
        res["governing_combo"] = worst and worst["combo"]
        return res
    worst = max(per, key=lambda r: r["dc"])
    dc = worst["dc"]
    cite93 = "IS 800:2007 9.3.2.2 / 9.3.1 per combination (concurrent P, Mz, My)"
    # RR-BUG-5: the 9.3 interaction stays reported as the interaction (interaction_*); when the Table 3 slenderness
    # ratio governs the member D/C (H34), the record names that check with its own value / limit / combination
    res.update(interaction_dc=dc, interaction_governing_combo=worst["combo"], interaction_cite=cite93)
    t3 = res.get("table3_slenderness")
    if t3 and t3.get("dc") is not None and t3["dc"] > dc:      # H34: the Table 3 ratio always enters the member D/C
        res.update(found=True, governing_check="IS 800 Table 3 slenderness", governing_combo=t3.get("governing_combo"),
                   dc=t3["dc"], ok=t3["dc"] <= 1.0, value=t3["value"], limit=t3["limit"],
                   cite="%s (%s); 9.3 interaction %.3f (%s)" % (t3["clause"], t3["cite"], dc, worst["combo"]))
        return res
    res.update(found=True, governing_check="IS 800 9.3 interaction / member resistance",
               governing_combo=worst["combo"], dc=dc, ok=dc <= 1.0, value=dc, limit=1.0, cite=cite93)
    return res


# ---------------------------------------------------------------- MSME (2026-10): pin-ended truss members
def _is_lateral_label(lab):
    return is_lateral_combo(lab)


def axial_member_check_is800(member, combo_forces, *, cfg=None, _pre=None):
    """MSME (2026-10): IS 800 check of a pin-ended truss member that carries axial force only (truss web, knee brace;
    an OpenSees truss element).  Per combination: compression P / Pd (7.1.2; a single angle loaded through one leg by
    the 7.5.1.2 equivalent slenderness with member['angle_connection'] = {n_bolts, fixity}; a double angle on opposite
    sides of a gusset by 7.5.2.1 -- axial, KL in plane Kz L, out of plane Ky L), tension T / Td (6.2 yield, 6.3.3 /
    6.3.4 rupture with shear lag and 6.4.1 block shear from member['tension_inputs'] -- the end connection geometry;
    a missing rupture / block-shear input leaves the check not evaluated), and IS 800 Table 3 slenderness: (i) 180 when
    the member is in compression under dead + imposed load, (iii) 250 when compression arises only in wind /
    earthquake combinations, (vi) 400 for a member always in tension (L / r_min).  Returns the member_check_is800
    record shape."""
    from is800_edition import design_edition
    if design_edition(cfg if cfg is not None else member) == "2026":
        from india_is800_2026 import member_check
        return member_check(dict(member, axial_only=True), combo_forces)
    import sections as _S
    if _pre is None:
        sec = member["section"]
        p = _S.props(sec)
        mat = material_for_section(p, member.get("grade"))
        fy = member.get("fy_MPa") or mat.get("fy_MPa")
        fu = member.get("fu_MPa") or mat.get("fu_MPa")
        L = float(member.get("L_mm") or 0.0)
        Kz = 1.0 if member.get("Kz") is None else float(member["Kz"])
        Ky = 1.0 if member.get("Ky") is None else float(member["Ky"])
        KLz, KLy = Kz * float(member.get("Lz_mm") or L), Ky * float(member.get("Ly_mm") or L)
        res = {"id": member.get("id"), "section": sec, "role": member.get("role"), "material": mat, "fy_MPa": fy,
               "flags": []}
    else:
        p, mat, fy, fu, KLz, KLy, res = _pre
    L = float(member.get("L_mm") or 0.0)
    res["clause"] = "IS 800:2007 6.2-6.4, 7.1.2, 7.5.1.2 / 7.5.2.1, Table 3 (pin-ended truss member, axial force only)"
    res["axial_only"] = True
    st = p.get("section_type")
    ac = member.get("angle_connection")
    if st == "angle" and not ac:
        res.update(found=False, ok=None, dc=None,
                   reason="single angle truss member: angle_connection {n_bolts, fixity} not declared (IS 800 7.5.1.2)")
        return res
    if st == "double_angle":
        # review 2026-11: 7.5.2.1 applies only with >= 2 bolts in line at each end; its effective lengths are bounded
        # (in the plane of the end gusset 0.7 - 0.85 x the distance between intersections, normal to it = that
        # distance).  With one bolt 7.5.2.2 sends the strut to 7.5.1: each angle loaded through one leg.
        nb = (ac or {}).get("n_bolts")
        if nb is None:
            res.update(found=False, ok=None, dc=None,
                       reason="double angle truss member: the bolts at each end (angle_connection n_bolts) are not "
                              "declared -- IS 800 7.5.2.1 needs >= 2 in line")
            return res
        if int(nb) < 2:
            pc = _S.props(p["component"])
            one = compression_capacity(pc, fy, KLz_mm=KLz, KLy_mm=KLy,
                                       angle_connection={"n_bolts": int(nb), "fixity": (ac or {}).get("fixity", "hinged"),
                                                         "l_mm": (ac or {}).get("l_mm") or L})
            comp = dict(one)
            if one.get("found") and one.get("Pd_N"):
                comp["Pd_N"] = 2.0 * one["Pd_N"]
            comp["note"] = ("double angle with %d bolt at each end: IS 800 7.5.2.2 -- designed per 7.5.1, each angle "
                            "loaded through one leg (7.5.1.2, Table 12 one bolt), Pd = 2 x %.1f kN"
                            % (int(nb), (one.get("Pd_N") or 0.0) / 1e3))
            comp["rule"] = "7.5.2.2"
        else:
            Lz_ = float(member.get("Lz_mm") or L)
            Ly_ = float(member.get("Ly_mm") or L)
            notes_ = []
            if KLz < 0.7 * Lz_ - 1e-6:
                notes_.append("KL in the gusset plane raised from %.0f to 0.7 L = %.0f mm" % (KLz, 0.7 * Lz_))
                KLz = 0.7 * Lz_
            if KLy < Ly_ - 1e-6:
                notes_.append("KL normal to the gusset raised from %.0f to L = %.0f mm" % (KLy, Ly_))
                KLy = Ly_
            comp = compression_capacity(p, fy, KLz_mm=KLz, KLy_mm=KLy)
            comp["note"] = ("double angle on opposite sides of the gusset with %d bolts in line at each end: load "
                            "regarded as axial (IS 800 7.5.2.1), KL in the plane of the gusset %.0f mm (0.7 - 0.85 L), "
                            "normal to it %.0f mm (= L); buckling class c (Table 10)%s"
                            % (int(nb), KLz, KLy, ("; " + "; ".join(notes_)) if notes_ else ""))
            comp["rule"] = "7.5.2.1"
    else:
        comp = compression_capacity(p, fy, KLz_mm=KLz, KLy_mm=KLy,
                                    angle_connection=dict(ac, l_mm=ac.get("l_mm") or L) if (st == "angle" and ac) else None)
    ti = dict(member.get("tension_inputs") or {})
    Td = tension_capacity(p["A"], fy, fu, **ti)
    res["capacities"] = {"compression": comp, "tension": Td}
    if not comp.get("found"):
        res.update(found=False, ok=None, dc=None, reason="compression capacity not evaluated: %s" % comp.get("note"))
        return res
    per = []
    for cf in combo_forces or []:
        P = float(cf.get("P_N") or 0.0)
        rec = {"combo": cf.get("combo"), "P_N": P}
        if P > 0:
            rec.update(dc=P / comp["Pd_N"], ok=P <= comp["Pd_N"], mode="compression",
                       checks=[{"compression_7_1_2": True, "dc": P / comp["Pd_N"], "found": True,
                                "Pd_N": comp["Pd_N"]}])
        elif P < 0:
            T = -P
            dct = T / Td["Td_N"] if Td.get("Td_N") else None
            ok_t = (dct <= 1.0) if (dct is not None and Td.get("complete")) else (False if (dct or 0) > 1.0 else None)
            rec.update(dc=dct if Td.get("complete") or (dct or 0) > 1.0 else None, ok=ok_t, mode="tension",
                       checks=[{"tension_6": True, "dc": dct, "found": bool(Td.get("complete")), "Td_N": Td.get("Td_N"),
                                "governing": Td.get("governing")}])
        else:
            rec.update(dc=0.0, ok=True, mode="zero", checks=[])
        per.append(rec)
    res["per_combo"] = per
    Ps = [(r["P_N"], str(r.get("combo") or "")) for r in per]
    Pmax = max([P_ for P_, _ in Ps] or [0.0])
    tol3 = p_comp_tol(p.get("A"), fy)
    if Pmax > P_COMP_TOL_N:                    # row (vi) only when no record has compression above the absolute 1 N
        klr = comp.get("KL_over_r_max")
        if table3_compression_only_lateral(Ps, member, tol3):
            lim, row = TABLE3_LIMITS["compression_WL_EL_only"], "(iii) compression only from WL / EL combinations"
        else:
            lim, row = TABLE3_LIMITS["compression_DL_LL"], "(i) compression from DL + LL"
        gc3 = table3_row_combo(Ps, row, member)
    else:
        rmin = p.get("r_min") or min(v for v in (p.get("rx"), p.get("ry"), p.get("rv")) if v)
        klr = L / rmin
        lim, row, gc3 = TABLE3_LIMITS["tension_only"], "(vi) member always under tension: L / r_min", None
    res["table3_slenderness"] = {"value": klr, "limit": lim, "dc": klr / lim, "ok": klr <= lim,
                                 "clause": "IS 800:2007 3.8 / Table 3", "cite": "Table 3 %s <= %d" % (row, lim),
                                 "governing_combo": gc3, "name": "IS 800 Table 3 slenderness"}
    if not per:
        res.update(found=False, ok=None, dc=None, reason="no combination forces")
        return res
    if any(r["dc"] is None for r in per):
        res.update(found=False, ok=None, dc=None,
                   reason="tension capacity incomplete (6.3 rupture / 6.4 block-shear inputs of the end connection "
                          "missing): %s" % [k for k, v in (Td.get("limit_states") or {}).items() if not v.get("found")])
        return res
    worst = max(per, key=lambda r: r["dc"])
    dc = worst["dc"]
    cite = "IS 800:2007 7.1.2 / 7.5 (compression) and 6.2-6.4 (tension) per combination, axial force only"
    res.update(interaction_dc=dc, interaction_governing_combo=worst["combo"], interaction_cite=cite)
    t3 = res["table3_slenderness"]
    if t3["dc"] > dc:
        res.update(found=True, governing_check="IS 800 Table 3 slenderness", governing_combo=t3.get("governing_combo"),
                   dc=t3["dc"], ok=t3["dc"] <= 1.0, value=t3["value"], limit=t3["limit"],
                   cite="%s (%s); axial %.3f (%s)" % (t3["clause"], t3["cite"], dc, worst["combo"]))
        return res
    res.update(found=True, governing_check="IS 800 %s resistance (axial)" % ("7 compression" if worst["mode"] ==
                                                                              "compression" else "6 tension"),
               governing_combo=worst["combo"], dc=dc, ok=dc <= 1.0, value=dc, limit=1.0, cite=cite)
    return res


def angle_end_connection_inputs(sec, *, n_bolts, d0_mm, pitch_mm, end_mm, gauge_mm, fy_MPa=None, fu_MPa=None):
    """MSME (2026-10): tension_inputs for tension_capacity of an angle member bolted through one leg (single line of
    n_bolts along the member, hole d0, pitch p, end distance e, gauge g = back of the angle to the bolt line):
      6.3.3 (single angle) / 6.3.4 (double angle, the same equation per component, summed):
        Anc = (connected leg - t/2 - d0) t, Ago = (outstanding leg - t/2) t per angle (leg areas to the mid-thickness
        of the other leg); w = outstanding leg; bs = w + g - t (Fig. 6, w1 = g); Lc = (n - 1) p;
      6.4.1 block shear of the connected leg (Fig. 7B, one bolt line): Avg = (e + (n - 1) p) t,
        Avn = (e + (n - 1) p - (n - 0.5) d0) t, Atg = (leg - g) t, Atn = (leg - g - d0/2) t, per angle.
    A double angle doubles every area.  Returns (tension_inputs, record)."""
    import sections as _S
    p = _S.props(sec) if isinstance(sec, str) else sec
    st = p.get("section_type")
    if st == "double_angle":
        Dc, Bo, t, m = p["leg_connected_mm"], p["leg_outstanding_mm"], p["t_mm"], 2.0
    elif st == "angle":
        Dc, Bo, t, m = p["d"], p["bf"], p["tw"], 1.0
    else:
        raise ValueError("angle_end_connection_inputs: %r is not an angle section" % (sec,))
    n = int(n_bolts)
    if n < 1:
        raise ValueError("n_bolts >= 1")
    d0, pp, e, g = float(d0_mm), float(pitch_mm), float(end_mm), float(gauge_mm)
    Anc = (Dc - t / 2.0 - d0) * t
    Ago = (Bo - t / 2.0) * t
    Lc = (n - 1) * pp
    Lv = e + (n - 1) * pp
    blk = {"Avg_mm2": m * Lv * t, "Avn_mm2": m * (Lv - (n - 0.5) * d0) * t,
           "Atg_mm2": m * (Dc - g) * t, "Atn_mm2": m * (Dc - g - d0 / 2.0) * t}
    ti = {"member": "angle" if st == "angle" else "other", "Anc_mm2": m * Anc, "Ago_mm2": m * Ago, "w_mm": Bo,
          "t_mm": t, "bs_mm": Bo + g - t, "Lc_mm": Lc if Lc > 0 else None, "block": blk}
    rec = {"n_bolts": n, "d0_mm": d0, "pitch_mm": pp, "end_mm": e, "gauge_mm": g, "Lc_mm": Lc,
           "basis": "IS 800 6.3.3 / 6.3.4 (Fig. 6) and 6.4.1 (Fig. 7B), one bolt line in the connected leg"}
    if n == 1:
        ti["Lc_mm"] = None
        rec["note"] = "one bolt: Lc = 0 -- 6.3.3 beta not defined; rupture by the preliminary alpha = 0.6 is not used"
    return ti, rec

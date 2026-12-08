"""IS 800 seismic frame checks and IS 18168:2023 EBF links.

Entry point: section12_checks(system, model_data, cfg) -> {system, supported, ok, checks[...], advisories[...]}.

Every check is {id, member, value, limit, dc, ok, clause, cite, source}; ok=None means "not evaluated" (an input is
missing) and blocks COMPLETE exactly like ok=False. Units N, mm, MPa.

Supported systems (decision D3/WP2.8): OCBF (12.7), SCBF (12.8), EBF (IS 18168:2023 cl. 11 / 12.3 - IS 800 12.9 only
refers to specialist literature), OMF (12.10), SMF (12.11). Any other system (BRBF, SPSW, dual, IMF, ...) returns
ok=None with reason "no Indian basis".

Clause text was read from the IS 800:2007 PDF (pp. 87-91) and the IS 18168:2023 PDF (cl. 1.3, 5.2, 5.5, 11, 12.3).

model_data (built by design_pipeline from the analysis model; see the hook list in the WP2.4 report):
  members:  [{id, role: 'brace'|'column'|'beam'|'link', section, grade, process (CHS), L_mm, Kz, Ky,
              node_i, node_j, sfrs: bool, cos_h (horizontal direction cosine, braces), line (brace line id),
              major_axis_plane: 'X'|'Y' (columns), frame_dir: 'X'|'Y' (beams/braces), An_mm2 (braces, net area)}]
  forces:   {member_id: [{combo, family ('table4'|'12.2.3'|...), P_N (+compression), Mz_i_Nmm, Mz_j_Nmm,
                           My_i_Nmm, My_j_Nmm, Vy_N, Vz_N}]}
  joints:   [{id, level, frame_dir, columns: [{member_id, position: 'above'|'below'}],
              beams: [{member_id, L_clear_mm, V_gravity_N (1.2DL+0.5LL end shear)}],
              continuity_plates: bool, doubler_t_mm, connection: {moment_capacity_Nmm, shear_capacity_N, cite,
              type: 'end_plate'|'welded', weld_type, bolt_type}}]   (joints_from_model builds these)
  connections: [{id, member_id, kind: 'brace_end'|'beam_column'|'splice'|'base', weld_type, bolt_type,
              bolts_and_welds_share, system_max_force_N, moment_capacity_Nmm, bolts: {n_bolts, d_mm, grade, t_mm,
              fu_plate_MPa, e_mm, p_mm, d0_mm, lj_mm}, welds: {size_mm, length_mm, fu_MPa, n_sides, site},
              gusset: {t_mm, fy_MPa, w_start_mm, L_conn_mm, L_unbraced_mm, K, Avg_mm2, Avn_mm2, Atg_mm2, Atn_mm2}}]
  bases:    [{id, column_member_id, fixed: bool, plate/anchor geometry for india_connections.base_plate_design}]
  brace_lines: [{id, braces: [member ids], combos: {'+': combo, '-': combo}}]
  links:    [{id, member_id, section, grade, e_mm, bay_L_mm, Vu_N, Pu_N, rotation_rad (or
              drift_ratio_inelastic), end_stiffeners: {both_sides, width_mm, t_mm}, intermediate_stiffener_spacing_mm,
              braced_both_flanges, connected_to_column, doubler}]
  combos_12_2_3_present: bool
cfg: {zone ('II'..'V' or Z), I, brace_config ('X'|'diagonal'|'chevron'|'V'|'K'), height_m, eor_weld_exception}
"""
from __future__ import annotations

import math
import re
from collections import defaultdict
from typing import Any, Dict, List, Optional

import india_is800 as I8
import india_connections as C
import india_is18168 as I18
from is800_edition import design_edition

SRC = "steel_engine/india_is800_s12.py"
SUPPORTED_SYSTEMS = ("OCBF", "SCBF", "EBF", "OMF", "SMF")
_ALIASES = {"OBF": "OCBF", "OCBF": "OCBF", "SCBF": "SCBF", "EBF": "EBF", "OMF": "OMF", "OMRF": "OMF",
            "SMF": "SMF", "SMRF": "SMF"}
NO_BASIS = "no Indian basis"


def normalize_system(system):
    s = str(system or "").upper().replace("-", "").replace("_", "").replace(" ", "")
    if "+" in s:
        s = s.split("+", 1)[0]                     # mixed per-direction system 'OMF+OCBF': the primary (first) one
    return _ALIASES.get(s)


def system_components(system):
    """Canonical components of a system string: 'OMF+OCBF' -> ['OMF', 'OCBF'] (WP6-fix: a transverse moment frame
    with longitudinal braced bays is checked under BOTH Section 12 branches)."""
    out = []
    for part in str(system or "").upper().replace("-", "").replace("_", "").replace(" ", "").split("+"):
        c = _ALIASES.get(part)
        if c and c not in out:
            out.append(c)
    return out


_AUTO = object()


def _chk(id_, value, limit, *, clause, cite, member=None, dc=_AUTO, ok=_AUTO, **extra):
    """Structured check. ok defaults to dc <= 1.0 when a dc can be formed; pass ok explicitly (incl. None).
    H31: a boolean detailing gate (value or limit a bool) or an explicit dc=None carries NO D/C (dc None,
    gate True) -- it passes/fails on ok only and never governs a D/C."""
    if dc is _AUTO:
        dc = None
        if isinstance(value, bool) or isinstance(limit, bool):
            extra.setdefault("gate", True)
        elif value is not None and limit not in (None, 0):
            try:
                dc = abs(float(value)) / float(limit)
            except (TypeError, ValueError):
                dc = None
    elif dc is None and ok is not _AUTO and isinstance(ok, bool):
        extra.setdefault("gate", True)
    if ok is _AUTO:
        ok = (dc <= 1.0) if dc is not None else None
    out = {"id": id_, "member": member, "value": value, "limit": limit, "dc": dc, "ok": ok, "clause": clause,
           "cite": cite, "source": SRC}
    out.update(extra)
    return out


def _na(id_, *, clause, cite, member=None, reason):
    return _chk(id_, None, None, clause=clause, cite=cite, member=member, ok=None, reason=reason)


def is18168_status(system, cfg):
    """IS 18168:2023 applicability for this job (ruling R8, H52): Zones III-V for SMRF/SCBF/EBF when the occupancy
    (cfg['occupancy']) is in the 1.2 list or not declared; cfg['apply_is18168'] True / False overrides (False is
    ignored where 1.2 makes it mandatory)."""
    cfg = cfg or {}
    return I18.applies_for_cfg(system, cfg.get("zone") or cfg.get("Z"), cfg)


def _ry(member, p):
    """IS 18168 Table 1 Ry for the member grade (B0/C); IS 1161 tubes / other steels -> 1.4 per 5.2.1 (flagged)."""
    grade = str(member.get("grade") or "")
    key, q = I8.parse_is2062_grade(grade)
    ry = I18.ry_for_grade(key, q) if key else None
    if ry is None:
        return 1.4, "Ry 1.4 (IS 18168:2023 5.2.1 'other steels'; grade %r not an IS 2062 B0/C grade)" % grade
    return ry, "Ry %.1f (IS 18168:2023 Table 1, %s)" % (ry, key)


# ------------------------------------------------------------------------------------------ zone / material
def _zone_roman(z):
    if z is None:
        return None
    s = str(z).upper().strip().replace("ZONE", "").strip()
    if s in ("II", "III", "IV", "V"):
        return s
    try:
        v = float(s)
        return {0.10: "II", 0.16: "III", 0.24: "IV", 0.36: "V"}.get(round(v, 2))
    except ValueError:
        return None


def zone_gate(system, cfg):
    """OCBF / OMF bans: IS 800 12.7.1.1 / 12.10.1.1 (Zones IV-V; Zone III with I > 1) and IS 1893 (Part 1):2016
    Table 9 Note 1 as amended (Amd 2): steel OMRF and OBF not permitted in Zones III-V (decision D4 - block)."""
    sysn = normalize_system(system)
    zone = _zone_roman((cfg or {}).get("zone") or (cfg or {}).get("Z"))
    I = (cfg or {}).get("I")
    if design_edition(cfg) == "2026" and sysn in ("OMF", "OCBF"):
        return _chk("zone_gate", zone, "II only", member=None, clause="IS 800:2026 18.1.2–18.1.3",
                    cite="Ordinary seismic frames are permitted in Zone II.", dc=None,
                    ok=None if zone is None else zone == "II")
    clause = {"OCBF": "IS 800:2007 12.7.1.1; IS 1893 (Part 1):2016 Table 9 Note 1 (Amd 2)",
              "OMF": "IS 800:2007 12.10.1.1; IS 1893 (Part 1):2016 Table 9 Note 1 (Amd 2)"}.get(sysn)
    if clause is None:
        return None
    cite = "ordinary braced / moment frames not permitted in Zones III-V (IS 1893 Note 1, D4)"
    if zone is None:
        return _na("zone_gate", clause=clause, cite=cite, reason="seismic zone not given")
    banned = zone in ("III", "IV", "V")
    return _chk("zone_gate", zone, "II only", clause=clause, cite=cite, ok=not banned, I=I,
                is800_only_ban=(zone in ("IV", "V") or (zone == "III" and (I or 1.0) > 1.0)))


def material_gate(member, *, clause, props=None, cfg=None, system=None):
    """IS 2062 E250B requirement (12.8.2.1 SCBF braces; 12.11.1 SMF). E250B of IS 800:2007 maps to IS 2062:2025
    E250 with an impact-tested quality (B0 or C; BR only when the RT impact test is specified - Table 3 Note 3).
    IS 1161 YSt tubes are not IS 2062 and fail; IS 18168:2023 5.2 (which governs where applicable) also admits
    E250-E350 (B0 or C) or steels with elongation >= 22 % - IS 1161 Table 2 gives 10-20 %, so tubes still fail."""
    if design_edition(cfg) == "2026":
        return _material_gate_2026(member, props or {}, system)
    cite = "IS 800:2007 %s 'E250B steel of IS 2062'; IS 2062:2025 Table 3 qualities" % clause
    grade = member.get("grade")
    p = props or {}
    if p.get("section_type") == "CHS" or str(grade or "").upper().replace(" ", "").startswith("YST"):
        return _chk("material_E250B", grade, "IS 2062 E250B", clause="IS 800:2007 " + clause, cite=cite,
                    member=member.get("id"), ok=False,
                    reason="IS 1161 YSt tube is not IS 2062 E250B; IS 18168:2023 5.2(b) needs elongation >= 22 % "
                           "(IS 1161 Table 2: YSt 210 20 %, YSt 240 17 %, YSt 310 14 %, YSt 355 10 %)")
    if not grade:
        return _na("material_E250B", clause="IS 800:2007 " + clause, cite=cite, member=member.get("id"),
                   reason="grade not declared")
    key, q = I8.parse_is2062_grade(grade)
    a18 = is18168_status(system, cfg)["applies"] if (cfg is not None and system) else False
    if a18 and key in ("E275", "E300", "E350"):
        # PEB (2026-10, owner ruling D-T2 route B): where IS 18168:2023 applies it governs the material (Foreword /
        # 5.2(a)): E250 / E275 / E300 / E350 of IS 2062 in quality B0 or C.  E250 keeps the IS 800 E250B check below
        # (the same B0 / C qualities), so the jobs designed before this branch existed report unchanged rows.
        return _chk("material_E250B", grade, "IS 18168:2023 5.2(a): E250-E350 (B0 or C)",
                    clause="IS 18168:2023 5.2(a) (governs; IS 800:2007 %s)" % clause,
                    cite="IS 18168:2023 5.2(a) structural steel sections and plates of grades E250 (B0 or C), E275 (B0 "
                         "or C), E300 (B0 or C) or E350 (B0 or C) as per IS 2062",
                    member=member.get("id"), ok=(q in ("B0", "C")),
                    reason=None if q in ("B0", "C") else "IS 18168 5.2(a) needs quality B0 or C (got %s)" % (q or "none"))
    if key != "E250":
        return _chk("material_E250B", grade, "IS 2062 E250B", clause="IS 800:2007 " + clause, cite=cite,
                    member=member.get("id"), ok=False,
                    reason="IS 800 requires E250B (IS 18168:2023 5.2 would admit E250-E350 B0/C where it governs)")
    if q in ("B0", "C", "B"):
        return _chk("material_E250B", grade, "IS 2062 E250B", clause="IS 800:2007 " + clause, cite=cite,
                    member=member.get("id"), ok=True)
    if q == "BR":
        ok = True if member.get("impact_test_specified") else None
        return _chk("material_E250B", grade, "IS 2062 E250B", clause="IS 800:2007 " + clause, cite=cite,
                    member=member.get("id"), ok=ok,
                    reason=None if ok else "E250 BR: impact test optional (Table 3 Note 3) - specify it for E250B")
    return _chk("material_E250B", grade, "IS 2062 E250B", clause="IS 800:2007 " + clause, cite=cite,
                member=member.get("id"), ok=False, reason="quality %s is not E250B" % (q or "unspecified"))


# ------------------------------------------------------------------------------------------ helpers
def _finite_input(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _material_gate_2026(member, props, system):
    """Check the grade prescribed for the member and the companion material qualification."""
    system = normalize_system(system)
    smf = system == "SMF"
    clause = "IS 800:2026 " + ("18.11.1" if smf else "18.8.2.1") + "; IS 18168:2023 5.2"
    grade = member.get("grade")
    allowed = "E250BR or E250B0" if smf else "E250B (IS 2062)"
    if system == "EBF":
        clause, allowed = "IS 18168:2023 5.2", "IS 2062 qualifying structural grade or documented equivalent."
    check_id = "is18168_material" if system == "EBF" else "material_E250B"
    args = dict(member=member.get("id"), clause=clause, cite=allowed, dc=None)
    if not grade:
        return _chk(check_id, None, allowed, ok=None, reason="Steel grade is missing.", **args)
    key, quality = I8.parse_is2062_grade(grade)
    token = re.sub(r"[\s-]", "", str(grade).upper())
    product_grade = bool(re.fullmatch(r"(?:IS2062)?E\d{3}(?:BR|B0|BO|B|C|A)?", token))
    if system == "EBF":
        qualified = product_grade and key in ("E250", "E275", "E300", "E350") and quality in ("B0", "C")
    else:
        if not product_grade or key != "E250" or quality not in (("BR", "B0") if smf else ("BR", "B0", "B")):
            return _chk(check_id, grade, allowed, ok=False, **args)
        qualified = quality == "B0"
    if qualified:
        return _chk(check_id, grade, allowed, ok=True, **args)
    fy, fu = (_fy(member, props, {"is800_edition": "2026"}) if props else
              (_finite_input(member.get("fy_MPa")), _finite_input(member.get("fu_MPa"))))
    elongation = _finite_input(member.get("elongation_percent"))
    impact = _finite_input(member.get("charpy_at_0c_J"))
    criteria = (fy <= 350 if fy else None, fu / fy >= 1.15 if fy and fu else None,
                elongation >= 22 if elongation is not None else None,
                impact >= 27 if impact is not None else None)
    ok = False if False in criteria else (None if None in criteria else True)
    return _chk(check_id, grade, allowed, ok=ok, **args,
                reason=None if ok else "Check the equivalent material properties under IS 18168:2023 5.2(b).")


def _props(member):
    import sections as S
    sec = member["section"]
    if str(sec).upper().startswith(("CHS", "NB")):
        return S.props(sec, grade=member.get("grade"), process=member.get("process"))
    return S.props(sec)


def _fy(member, p, cfg=None):
    if design_edition(cfg or member) == "2026":
        import india_is800_2026 as revision
        m = revision.material(p, member.get("grade"), process=member.get("process"))
    else:
        if member.get("fy_MPa"):
            return float(member["fy_MPa"]), float(member.get("fu_MPa") or 0) or None
        m = I8.material_for_section(p, member.get("grade"), process=member.get("process"))
    return m.get("fy_MPa"), m.get("fu_MPa")


def _compression(member, props, fy, klz, kly, cfg=None):
    args = dict(KLz_mm=klz, KLy_mm=kly, process=member.get("process"))
    if design_edition(cfg or member) == "2026":
        import india_is800_2026 as revision
        return revision.compression_capacity(props, fy, welded=member.get("welded") or props.get("welded", False), **args)
    return I8.compression_capacity(props, fy, **args)


def _forces(model_data, mid):
    return (model_data.get("forces") or {}).get(mid) or []


def _members(model_data, role=None):
    return [m for m in (model_data.get("members") or []) if (role is None or m.get("role") == role)
            and m.get("sfrs", True)]


def _member(model_data, mid):
    for m in model_data.get("members") or []:
        if m.get("id") == mid:
            return m
    return None


def _brace_compression(model_data, m, families=None):
    """Largest brace compression over the member's force records; families=('table4',) restricts it to the IS 800
    Table 4 / IS 1893 design combinations (H07: OCBF / SCBF brace members -- the 12.2.3 / IS 18168 5.5 rows are for
    columns and connections, 12.2.3 / 12.7.3.1; 5.5(c) names braces of EBFs only)."""
    fs = _forces(model_data, m["id"])
    if families is not None:
        fs = [f for f in fs if (f.get("family") or "table4") in families]
    return max([f.get("P_N", 0.0) for f in fs] + [0.0]) if fs else None


_N_DEPENDENT_TYPES = ("I", "box")          # Table 2 web rows that take the axial force (r1 / r2, axial compression)


def no_earthquake_record(model_data, n_records):
    """(not_applicable, reason) of a member with no earthquake record, for the Section 12 class gates and the IS 18168
    Table 2 (ii) Ca (review R2-1, 2026-11-06): a job that declares no_seismic (no earthquake family) has no seismic
    detailing -- the row is not applicable and does not count as an open reason; in a job with a Section 12 seismic
    system the member must carry earthquake combinations -- the row is not evaluated and counts (a model / cfg error)."""
    if (model_data or {}).get("no_seismic"):
        return True, ("no_seismic declared (no earthquake family): no Section 12 / IS 18168 seismic detailing applies -- "
                      "not applicable")
    return False, ("no earthquake combination among the member's %d force records in a job with a Section 12 seismic "
                   "system: a model / cfg error -- give the member its earthquake combinations, or declare no_seismic "
                   "with its basis" % n_records)


def earthquake_record(f):
    """True for a force record of an earthquake combination (Steltic ruling D-T11, Section 12 gates): an IS 800
    Table 4 row with EL (the combination's lateral_kind 'EQ', section12_model_data) or a 12.2.3 / IS 18168 5.5 row."""
    return (f.get("family") == "12.2.3") or str(f.get("lateral_kind") or "").upper() == "EQ"


def table2_class_by_combination(m, p, fy, model_data, *, families=None, loading="bending", hinge="major", cfg=None):
    """The IS 800 Table 2 class of a member for a Section 12 section-class gate (12.7.2.4, 12.8.2.5, 12.8.4.1,
    12.11.3.1), Steltic ruling D-T11 for the gates (india_is800.D_T11_GATE_CITE, lead ruling on open point 2,
    2026-11-06): the gate is about the plastic hinge that forms under earthquake, so it is judged in the earthquake
    combinations only (earthquake_record: the Table 4 rows with EL and the 12.2.3 rows; the wind, gravity and service
    records are not judged), and in each of them the web is classified in the hinge state -- major-axis plastic
    bending with that combination's N: the 'generally' web rows with its r1 / r2 (Note 5), the mid-depth row with no
    axial force, never D-T11's 'axial compression' row (which stays for the member resistance checks).  The least
    favourable class over those records governs (Note 4 / 3.7.2); the governing record is the one with that class and
    the largest compression.  families: restrict the records further (('table4',) for a brace: the Table 4 EL rows).
    Sections whose Table 2 rows do not take the axial force (CHS, angles, channels) are classified once, as before.
    A member with no earthquake record is classified without axial force (mid-depth row), stated.
    hinge: 'major' (beams and columns of the frame: the hinge is major-axis plastic bending) or 'minor' (a brace whose
    buckling hinge forms about its minor axis, brace_hinge_axis: the web lies on that hinge's neutral axis and carries
    the uniform N, so it takes the 'axial compression' row in compression -- the brace's hinge state, not D-T11's
    record test).
    Returns (section_class record of the governing record, basis record for the check row)."""
    welded = m.get("welded")
    st = p.get("section_type")
    fs_all = _forces(model_data, m.get("id"))
    if families is not None:
        fs_all = [f for f in fs_all if (f.get("family") or "table4") in families]
    fs = [f for f in fs_all if earthquake_record(f)]
    n_not = len(fs_all) - len(fs)
    fourth = design_edition(cfg or model_data) == "2026"
    if fourth and fs:
        return _seismic_class_2026(p, fy, fs, loading, hinge, n_not)
    if not fs:
        # review R2-1: no earthquake record -- the gate is not judged (not applicable under no_seismic, else not
        # evaluated), never classified at N = 0 and passed
        na, why = no_earthquake_record(model_data, len(fs_all))
        return {"section_class": None}, {"class_basis": why, "reason": why, "not_applicable": na,
                                         "web_class_basis": I8.D_T11_GATE_CITE, "n_records": len(fs_all),
                                         "n_records_judged": 0, "n_records_not_judged": len(fs_all)}
    if st not in _N_DEPENDENT_TYPES:
        sc = I8.section_class_table2(p, fy, welded=welded, loading=loading)
        return sc, {"class_basis": "Table 2 rows of this section type do not take the axial force",
                    "web_class_basis": I8.D_T11_GATE_CITE, "n_records": len(fs_all), "n_records_judged": len(fs),
                    "n_records_not_judged": n_not}
    by, worst = {}, None
    for f in fs:
        P = float(f.get("P_N") or 0.0)
        # D-T11 (gates): the hinge state -- major-axis plastic bending with this combination's N ('generally' rows);
        # a brace hinging about its minor axis: the web carries the uniform N ('axial compression' row)
        sc = I8.section_class_table2(p, fy, P_N=P, welded=welded, loading=loading, axial_only=(hinge == "minor"))
        cls = sc.get("section_class")
        by[cls] = by.get(cls, 0) + 1
        key = (I8._ORDER.get(cls, 0), P)
        if worst is None or key > worst[0]:
            worst = (key, sc, f)
    sc, f = worst[1], worst[2]
    sc0 = I8.section_class_table2(p, fy, welded=welded, loading=loading)
    hs = ("major-axis plastic bending with its N, the 'generally' web rows with r1 / r2" if hinge != "minor" else
          "the brace's buckling hinge about its minor axis with its N: the web on the hinge's neutral axis carries the "
          "uniform N ('axial compression' row)")
    rec = {"class_basis": "IS 800 Table 2 in the hinge state of each earthquake combination (Table 4 EL rows and "
                          "12.2.3 rows): %s (Steltic ruling D-T11, Section 12 gates); least favourable class governs"
                          % hs,
           "web_class_basis": I8.D_T11_GATE_CITE, "hinge_axis": "minor" if hinge == "minor" else "major",
           "governing_combo": f.get("combo"), "governing_family": f.get("family") or "table4",
           "governing_P_N": float(f.get("P_N") or 0.0), "web_row": sc.get("web_row"), "r1": sc.get("r1"),
           "r2": sc.get("r2"), "web_d_tw": sc.get("web_d_tw"), "web_limits": sc.get("web_limits"),
           "governing_element": sc.get("governing_element"), "classes_by_combination": by,
           "n_records": len(fs_all), "n_records_judged": len(fs), "n_records_not_judged": n_not,
           "class_without_axial_force": sc0.get("section_class")}
    return sc, rec


def _seismic_class_2026(props, fy, forces, loading, hinge, n_not):
    """Keep N and bending moments together for each member end in each earthquake combination."""
    import india_is800_2026 as revision
    worst = None
    for force in forces:
        compression = float(force.get("P_N") or 0)
        for end in ("i", "j"):
            mz = force.get("Mz_" + end + "_Nmm", force.get("Mz_Nmm"))
            my = force.get("My_" + end + "_Nmm", force.get("My_Nmm", 0))
            section = revision.section_class(props, fy, loading=loading,
                axial_only=loading == "axial" or (hinge == "minor" and not (mz or my)),
                P_N=compression, Mz_Nmm=mz, My_Nmm=my)
            category = section.get("section_class")
            rank = I8._ORDER.get(category, 99)
            if worst is None or rank > worst[0]:
                worst = (rank, section, force, end)
    _, section, force, end = worst
    return section, dict(class_basis="IS 800:2026 10.8.2, Table 2; governing earthquake combination and end",
                         governing_combo=force.get("combo"), governing_end=end, hinge_axis=hinge,
                         governing_P_N=force.get("P_N"), n_records_judged=len(forces), n_records_not_judged=n_not)


def _table2_column_row(m, p, fy, model_data, cite):
    """The IS 18168 Table 2 (ii) column row with Ca from the earthquake records (_ca_governing); with no earthquake
    record the row is not judged (ok None, the reason; not_applicable under no_seismic) -- review R2-1."""
    Ca, ca_rec = _ca_governing(m, p, fy, model_data)
    if Ca is None:
        return _chk("is18168_table2_column", None, None, clause="IS 18168:2023 Table 2 / 5.3", member=m["id"], ok=None,
                    cite=cite + "; " + CA_EQ_BASIS, **ca_rec)
    return dict(I18.table2_check("column", p, fy, _ry(m, p)[0], Ca=Ca, member=m["id"]), cite=cite, **ca_rec)


def brace_hinge_axis(m, p):
    """(hinge, record) of a brace for the Section 12 class gates (D-T11 gates: the hinge state): a brace's plastic
    hinge is its buckling hinge, about the axis of the larger slenderness (Kz L / rz major, Ky L / ry minor).  'major':
    the web bends in its plane ('generally' rows with N); 'minor', a tie or an unknown length: the web lies on the
    hinge's neutral axis and carries the uniform N (either hinge can form on a tie)."""
    KLz, KLy, _, _ = _per_axis_KL(m, p)
    if not KLz or p.get("section_type") not in _N_DEPENDENT_TYPES:
        return "minor", {"hinge_basis": "no length / web row without axial force: minor"}
    lz, ly = KLz / p["rx"], KLy / p["ry"]
    h = "major" if lz > ly * (1.0 + 1e-6) else "minor"
    return h, {"hinge_KL_r_major": round(lz, 2), "hinge_KL_r_minor": round(ly, 2),
               "hinge_basis": "brace buckling hinge about the axis of the larger KL/r (a tie: minor)"}


CA_EQ_BASIS = ("Ca = Pu / (Py / gamma_m0) of each earthquake combination (the Table 4 EL rows and the 12.2.3 rows; lead "
               "ruling 2026-11-06, as the Section 12 gates: Ca is the axial ratio at the seismic ductility demand); the "
               "wind, gravity and service records are not judged; the largest Ca governs")


def _ca_governing(m, p, fy, model_data):
    """IS 18168:2023 Table 2 (ii) column web: Ca = Pu / (Py / gamma_m0) (Pu 'maximum factored axial load demand', the
    notation of IS 18168 -- |P|, as before) of each EARTHQUAKE record (earthquake_record: the Table 4 EL rows and the
    12.2.3 rows; lead ruling 2026-11-06, CA_EQ_BASIS); the web limit falls with Ca, so the record with the largest Ca
    governs (the governing combination is reported).  No earthquake record: Ca None and the row is not judged
    (no_earthquake_record, review R2-1).  Returns (Ca, record)."""
    Py = fy * p["A"] / I8.GAMMA_M0_DEFAULT
    fs_all = _forces(model_data, m.get("id"))
    fs = [r for r in fs_all if earthquake_record(r)]            # CA_EQ_BASIS: the earthquake records only
    if not fs:
        # review R2-1: no earthquake record -- Ca is not formed (never 0); the Table 2 (ii) row is not judged
        na, why = no_earthquake_record(model_data, len(fs_all))
        return None, {"Ca_basis": why, "reason": why, "not_applicable": na, "n_records": len(fs_all),
                      "n_records_judged": 0, "n_records_not_judged": len(fs_all)}
    f = max(fs, key=lambda f_: abs(float(f_.get("P_N") or 0.0)))
    Ca = abs(float(f.get("P_N") or 0.0)) / Py
    return Ca, {"Ca_basis": CA_EQ_BASIS,
                "governing_combo": f.get("combo"), "governing_family": f.get("family") or "table4",
                "governing_P_N": float(f.get("P_N") or 0.0), "n_records": len(fs_all), "n_records_judged": len(fs),
                "n_records_not_judged": len(fs_all) - len(fs)}


def _per_axis_KL(m, p):
    """(KLz, KLy, KL/r max, basis) with the member's own K per axis (H07): Kz L on rz (rx, major) and Ky L on ry;
    angles: max(Kz, Ky) L on the minimum radius r_vv."""
    L = m.get("L_mm")
    Kz, Ky = (m.get("Kz") or 1.0), (m.get("Ky") or 1.0)
    if not L:
        return None, None, None, None
    KLz, KLy = Kz * L, Ky * L
    if p.get("section_type") == "angle":
        r = p.get("rv") or p.get("r_min") or min(p["rx"], p["ry"])
        return KLz, KLy, max(KLz, KLy) / r, "max(Kz, Ky) L / r_vv (angle)"
    return KLz, KLy, max(KLz / p["rx"], KLy / p["ry"]), "max(Kz L / rz, Ky L / ry)"


# ------------------------------------------------------------------------------------------ braces
def brace_member_checks(system, m, model_data, cfg):
    """12.7.2 (OCBF) / 12.8.2 (SCBF) member rules for one brace."""
    sysn = normalize_system(system)
    out = []
    try:
        p = _props(m)
    except KeyError as e:
        return [_na("brace_section", clause="IS 800:2007 12.7/12.8", cite="section", member=m.get("id"), reason=str(e))]
    fy, fu = _fy(m, p, cfg)
    sec_cl = "12.7" if sysn == "OCBF" else "12.8"
    if sysn == "SCBF":
        out.append(material_gate(m, clause="12.8.2.1", props=p, cfg=cfg, system=sysn))
    if not fy:
        out.append(_na("brace_fy", clause="IS 800:2007 " + sec_cl, cite="fy from grade", member=m["id"],
                       reason="grade not resolved (no default fy)"))
        return out
    L = m.get("L_mm")
    KLz, KLy, klr, klr_basis = _per_axis_KL(m, p)
    lim = 120 if sysn == "OCBF" else 160
    klr_clause = "IS 800:2007 12.7.2.1" if sysn == "OCBF" else "IS 800:2007 12.8.2.2"
    klr_cite = "slenderness of bracing members shall not exceed %d%s" % (
        lim, "" if sysn == "OCBF" else " (printed '(only hangers)'; applied to braces)")
    a18 = is18168_status(sysn, cfg)
    strict = False
    if sysn == "SCBF" and a18["applies"]:
        # IS 18168 10.2 '< 160' vs IS 800 12.8.2.2 '<= 160': same number, the strict inequality governs; both cited
        klr_clause += " + IS 18168:2023 10.2"
        klr_cite += "; " + I18.CITE_10_2 + " (" + I18.PRECEDENCE + ")"
        strict = True
    out.append(_chk("brace_KL_r", klr, lim, clause=klr_clause, member=m["id"], cite=klr_cite,
                    ok=(klr < lim) if strict else (klr <= lim), Kz=m.get("Kz") or 1.0, Ky=m.get("Ky") or 1.0,
                    L_mm=L, KL_r_basis=klr_basis) if klr else
               _na("brace_KL_r", clause=klr_clause, cite="KL/r", member=m["id"], reason="L_mm missing"))
    comp = _compression(m, p, fy, KLz, KLy, cfg) if L else {"found": False}
    Pc = _brace_compression(model_data, m, families=("table4",))
    fac = 0.8 if sysn == "OCBF" else 1.0
    cl = "IS 800:2007 12.7.2.2" if sysn == "OCBF" else "IS 800:2007 12.8.2.3"
    if comp.get("found") and Pc is not None:
        out.append(_chk("brace_compression", Pc, fac * comp["Pd_N"], clause=cl, member=m["id"],
                        cite="required compressive strength <= %s Pd (7.1.2); demand from the IS 800 Table 4 design "
                             "combinations (12.2.3 rows are for columns / connections)" % ("0.8" if fac < 1 else "1.0"),
                        Pd_N=comp["Pd_N"], KLz_mm=KLz, KLy_mm=KLy, demand_family="table4"))
    else:
        out.append(_na("brace_compression", clause=cl, cite="P <= %.1f Pd" % fac, member=m["id"],
                       reason="Pd or brace forces missing (%s)" % (comp.get("note") or "")))
    # D-T11 (Section 12 gates, 2026-11-06): an I / box brace is classified in the hinge state of each Table 4
    # earthquake combination -- its buckling hinge (brace_hinge_axis): major-axis 'generally' rows with N, or the web
    # carrying the uniform N on a minor-axis hinge; CHS / angles keep their rows, as before
    hinge, hrec = brace_hinge_axis(m, p)
    sc, bas = table2_class_by_combination(m, p, fy, model_data, families=("table4",),
                                          loading="axial" if p.get("section_type") in ("CHS", "angle") else "bending",
                                          hinge=hinge, cfg=cfg)
    sc_m, bas_m = table2_class_by_combination(m, p, fy, model_data, families=("table4",), hinge=hinge, cfg=cfg)
    bas, bas_m = dict(bas, **hrec), dict(bas_m, **hrec)
    if sysn == "OCBF":
        out.append(_chk("brace_not_slender", sc["section_class"], "not slender", clause="IS 800:2007 12.7.2.4",
                        cite="plastic, compact or semi-compact, not slender", member=m["id"],
                        ok=(sc["section_class"] != "slender") if sc["section_class"] else None, **bas))
    else:
        out.append(_chk("brace_plastic", sc_m["section_class"], "plastic", clause="IS 800:2007 12.8.2.5",
                        cite="braced cross-section shall be plastic (3.7.2)", member=m["id"],
                        ok=(sc_m["section_class"] == "plastic") if sc_m["section_class"] else None, **bas_m))
    if design_edition(cfg) == "2026":
        out += built_up_brace_checks(sysn, m, p, klr)
    if sysn == "SCBF" and design_edition(cfg) == "2026":
        # The fourth revision ends the SCBF brace-member provisions at 18.8.2.6.
        return out
    An = m.get("An_mm2")
    gy_cl = "IS 800:2007 12.7.2.6" if sysn == "OCBF" else "IS 800:2007 12.8.2.7"
    if An and fu:
        Tdg = p["A"] * fy / I8.GAMMA_M0_DEFAULT
        Tdn = 0.9 * An * fu / I8.GAMMA_M1_DEFAULT
        out.append(_chk("brace_gross_yield_governs", Tdg, Tdn, clause=gy_cl, member=m["id"],
                        cite="gross area yielding (6.2), not net rupture (6.3), governs"))
    else:
        out.append(_na("brace_gross_yield_governs", clause=gy_cl, cite="6.2 governs over 6.3", member=m["id"],
                       reason="net area An_mm2 / fu not declared"))
    return out


def _is_built_up(m, p):
    lab = str(m.get("section") or "").upper().replace(" ", "")
    return bool(m.get("built_up")) or lab.startswith(("2L", "2ISA", "2C", "2MC", "2ISMC", "DBL")) or         "double" in str(p.get("section_type") or "").lower()


def built_up_brace_checks(sysn, m, p, klr):
    """IS 800:2026 18.7.2.5 (OCBF) / 18.8.2.6 (SCBF), built-up braces (Dec 2026, S5): the slenderness of an individual
    element between tack fasteners <= 0.4 x the governing slenderness of the brace; bolted connections avoided within
    the middle quarter of the clear brace length (OCBF) or anywhere (SCBF).  Declared inputs: tack_spacing_mm,
    element_r_min_mm (least radius of gyration of one element), tack_fastener ('weld' | 'bolt'),
    bolts_in_middle_quarter (OCBF)."""
    if not _is_built_up(m, p):
        return []
    cl = "IS 800:2026 18.7.2.5" if sysn == "OCBF" else "IS 800:2026 18.8.2.6"
    out = []
    s, r_el = m.get("tack_spacing_mm"), m.get("element_r_min_mm")
    if s and r_el and klr:
        out.append(_chk("built_up_tack_spacing", float(s) / float(r_el), 0.4 * klr, clause=cl, member=m["id"],
                        cite="element slenderness between tack fasteners <= 0.4 x governing brace slenderness %.0f" % klr,
                        tack_spacing_mm=s, element_r_min_mm=r_el))
    else:
        out.append(_na("built_up_tack_spacing", clause=cl, member=m["id"], cite="tack fastener spacing",
                       reason="declare tack_spacing_mm and element_r_min_mm for the built-up brace"))
    kind = str(m.get("tack_fastener") or "").lower()
    if sysn == "SCBF":
        out.append(_chk("built_up_no_bolts", kind or None, "welded", clause=cl, member=m["id"], dc=None,
                        cite="bolted connections shall be avoided in SCBF built-up braces",
                        ok=None if not kind else not kind.startswith("bolt")))
    else:
        mq = m.get("bolts_in_middle_quarter")
        ok = True if kind.startswith("weld") else (None if mq is None else not bool(mq))
        out.append(_chk("built_up_bolts_middle_quarter", bool(mq) if mq is not None else None, False, clause=cl,
                        member=m["id"], dc=None, ok=ok,
                        cite="no bolted connections within the middle quarter of the clear brace length"))
    return out


def brace_connection_force(system, m, model_data, *, conn=None, cfg=None):
    """12.8.3.1 SCBF: min(1.1 fy Ag, system max); 12.7.3.1 OCBF: min(1.2 fy Ag, 12.2.3 force, system max).
    IS 18168:2023 10.4.1 (Zones III-V SCBF): expected yield max(1.1 Ry fy Ag, Ru fu An) replaces 1.1 fy Ag (stricter)."""
    sysn = normalize_system(system)
    p = _props(m)
    fy, _ = _fy(m, p, cfg)
    if not fy:
        return {"found": False, "demand_N": None, "reason": "grade/fy not resolved"}
    Ag = p["A"]
    sys_max = (conn or {}).get("system_max_force_N")
    if design_edition(cfg) == "2026" and sys_max is not None:
        sys_max = _finite_input(sys_max)
        if sys_max is None or sys_max <= 0:
            return {"found": False, "demand_N": None, "reason": "The transferable force must be positive."}
    if str(system or "").strip().upper() == "NDF":
        # IS 800:2026 18.13.3 (fix 2026-12): a brace end connection of an industrial NDF carries the full member
        # capacity, the brace's design yield strength in tension fy Ag / gamma_m0 (6.2), with 50 % extra in Zone V
        zone = _zone_roman((cfg or {}).get("zone") or (cfg or {}).get("Z"))
        need = 1.5 if zone == "V" else 1.0
        Td = fy * Ag / I8.GAMMA_M0_DEFAULT
        key = "full member capacity fy Ag / gamma_m0 (6.2)" + (" x 1.5 (Zone V)" if need > 1 else "")
        return {"found": True, "demand_N": need * Td, "basis": key, "candidates": {key: need * Td},
                "Ag_mm2": Ag, "fy_MPa": fy, "clause": "IS 800:2026 18.13.3",
                "cite": "connections of the lateral-force-resisting system for the full member capacity"}
    a18 = is18168_status(sysn, cfg)
    if sysn == "SCBF" and design_edition(cfg) == "2026":
        ry, _ = _ry(m, p)
        key, quality = I8.parse_is2062_grade(str(m.get("grade") or ""))
        ru = I18.RU.get(key, 1.2) if quality in ("B0", "C") else 1.2
        _, fu = _fy(m, p, cfg)
        # The gross section bounds the net area when no hole deductions are available.
        expected_net_area = _finite_input(m.get("An_mm2", Ag))
        if not fu or expected_net_area is None or not 0 < expected_net_area <= Ag:
            return {"found": False, "demand_N": None, "reason": "Valid net area and tensile strength are required."}
        terms = {"expected brace tension": max(1.1 * ry * fy * Ag, ru * fu * expected_net_area)}
        if sys_max is not None and sys_max > 0:
            terms["transferable system force"] = float(sys_max)
        governing = min(terms, key=terms.get)
        return {"found": True, "demand_N": terms[governing], "basis": governing, "candidates": terms,
                "Ag_mm2": Ag, "fy_MPa": fy, "clause": "IS 18168:2023 10.4.1",
                "cite": "IS 800:2026 18.1.2 invokes the companion SCBF connection provisions."}
    if sysn == "SCBF":
        base = 1.1 * fy * Ag
        cands = {"1.1 fy Ag (12.8.3.1a)": base}
        clause = "IS 800:2007 12.8.3.1"
        if a18["applies"]:
            # IS 18168 10.4.1(a): max(1.1 Ry fy Ag, Ru fu An) -- stricter than IS 800's 1.1 fy Ag; both cited
            ry, ry_note = _ry(m, p)
            ru = I18.RU.get(I8.parse_is2062_grade(str(m.get("grade") or ""))[0] or "", 1.2)
            _, fu = _fy(m, p, cfg)
            An = m.get("An_mm2") or Ag
            exp_ = max(1.1 * ry * fy * Ag, (ru * fu * An) if fu else 0.0)
            cands["max(1.1 Ry fy Ag, Ru fu An) (IS 18168 10.4.1a; %s)" % ry_note] = exp_
            # precedence: the stricter of the two 'expected yield' terms is the (a) term
            cands = {k: v for k, v in cands.items() if v == max(base, exp_)}
            clause += " + IS 18168:2023 10.4.1"
        if sys_max:
            cands["system maximum (12.8.3.1b / IS 18168 10.4.1b)"] = float(sys_max)
    elif sysn == "EBF":
        # IS 18168:2023 12.3.2.2: connections are capacity-protected for the link overstrength 1.1 Ry Sh Vd; 5.5(d):
        # all connections for the Omega 2.5 combinations; 10.4.1 tension (expected brace yield) as the upper bound
        # (the brace cannot deliver more than its own expected strength). IS 800 12.9 refers to specialist literature.
        cands = {}
        f55 = [abs(f.get("P_N", 0.0)) for f in _forces(model_data, m["id"]) if f.get("family") == "12.2.3"]
        if f55:
            cands["IS 18168 5.5 overstrength combination (Omega 2.5)"] = max(f55)
        over = _link_overstrength_for_brace(model_data, m["id"])
        if over:
            fs = [f for f in _forces(model_data, m["id"]) if f.get("P_EL_N") is not None]
            if fs:
                cands["IS 18168 12.3.2.2 link overstrength 1.1 Ry Sh Vd (amplification %.2f)" % over["amp"]] = \
                    max(abs(f.get("P_N", 0.0) - f["P_EL_N"] + over["amp"] * f["P_EL_N"]) for f in fs)
        if not cands:
            return {"found": False, "demand_N": None, "reason": "no 5.5 / link-overstrength brace forces"}
        gov = max(cands, key=cands.get)
        ry, ry_note = _ry(m, p)
        cap = 1.1 * ry * fy * Ag
        D = min(cands[gov], cap)
        return {"found": True, "demand_N": D, "basis": gov if D < cap else "expected brace yield 1.1 Ry fy Ag (IS 18168 10.4.1a) "
                "caps the capacity-design force", "candidates": dict(cands, **{"1.1 Ry fy Ag cap (10.4.1a)": cap}),
                "clause": "IS 18168:2023 12.3.2.2 / 5.5(d) / 10.4.1", "Ag_mm2": Ag, "fy_MPa": fy,
                "cite": "EBF brace connections: larger of the 5.5 overstrength and 12.3.2.2 link-overstrength forces, "
                        "not more than the expected brace strength"}
    else:
        base = 1.2 * fy * Ag
        fourth = design_edition(cfg) == "2026"
        cands = {"expected brace yield" if fourth else "1.2 fy Ag (12.7.3.1a)": base}
        f1223 = [abs(f.get("P_N", 0.0)) for f in _forces(model_data, m["id"]) if f.get("family") == "12.2.3"]
        if f1223:
            cands["amplified earthquake force" if fourth else "12.2.3 force (12.7.3.1b)"] = max(f1223)
        if sys_max:
            cands["transferable system force" if fourth else "system maximum (12.7.3.1c)"] = float(sys_max)
        clause = "IS 800:2026 18.7.3.1" if fourth else "IS 800:2007 12.7.3.1"
    gov = min(cands, key=cands.get)
    return {"found": True, "demand_N": cands[gov], "basis": gov, "candidates": cands, "clause": clause,
            "Ag_mm2": Ag, "fy_MPa": fy, "cite": "bracing end connections designed for the minimum of the listed forces"}


def _link_overstrength_for_brace(model_data, brace_id):
    """{amp, link_id} of the link this brace frames into (set by section12_checks after ebf_link_checks)."""
    for ln in model_data.get("links") or []:
        ov = ln.get("_overstrength")
        if ov and brace_id in (ln.get("brace_ids") or []) and ov.get("amplification_braces") is not None:
            return {"amp": max(ov["amplification_braces"], ov.get("amplification_capacity_protected") or 0.0),
                    "link_id": ln.get("id")}
    return None


def ebf_brace_checks(m, model_data, cfg):
    """IS 18168:2023 EBF braces: 5.2 material (Ry), Table 2 (iii) width-thickness (12.3.4.1), 12.3.4.5 tension yield /
    compression buckling at the 1.2 Ry Vd link shear (the axial check itself is ebf_capacity_protected_checks) and
    brace slenderness (IS 800 Table 3 / IS 18168 10.2 as the stricter braced-frame limit, both cited)."""
    out = []
    try:
        p = _props(m)
    except KeyError as e:
        return [_na("brace_section", clause="IS 18168:2023 12.3.4", cite="section", member=m.get("id"), reason=str(e))]
    if design_edition(cfg) == "2026":
        out.append(material_gate(m, clause="5.2", props=p, cfg=cfg, system="EBF"))
    else:
        out.append(material_gate(m, clause="IS 18168:2023 5.2", props=p))
    fy, fu = _fy(m, p)
    if not fy:
        return out + [_na("brace_fy", clause="IS 18168:2023 12.3.4.5", cite="fy from grade", member=m["id"],
                          reason="grade not resolved")]
    ry, _ = _ry(m, p)
    if p.get("section_type") in I18.TABLE2_SECTION_TYPES:
        out.append(dict(I18.table2_check("brace", p, fy, ry, member=m["id"]),
                        cite="12.3.4.1: braces satisfy the Table 2 (iii) width-to-thickness limits"))
    L = m.get("L_mm")
    _, _, klr, klr_basis = _per_axis_KL(m, p)
    out.append(_chk("brace_KL_r", klr, I18.BRACE_KLR_LIMIT, clause="IS 18168:2023 10.2 (braced frames) / IS 800:2007 Table 3",
                    member=m["id"], cite=I18.CITE_10_2 + " (applied to EBF braces as the braced-frame limit; IS 800 "
                    "Table 3 gives 180)", ok=(klr < I18.BRACE_KLR_LIMIT) if klr else None, Kz=m.get("Kz") or 1.0,
                    Ky=m.get("Ky") or 1.0, L_mm=L, KL_r_basis=klr_basis))
    over = _link_overstrength_for_brace(model_data, m["id"])
    fs = [f for f in _forces(model_data, m["id"]) if f.get("P_EL_N") is not None]
    if over and fs:
        Tmax = max(-(f.get("P_N", 0.0) - f["P_EL_N"] + over["amp"] * f["P_EL_N"]) for f in fs)
        Tmin2 = max(-(f.get("P_N", 0.0) - f["P_EL_N"] - over["amp"] * f["P_EL_N"]) for f in fs)
        T = max(Tmax, Tmin2, 0.0)
        Td = I8.tension_capacity(p["A"], fy, None)
        out.append(_chk("12.3.4.5_brace_tension", T, Td["Td_N"], clause="IS 18168:2023 12.3.4.5", member=m["id"],
                        cite="braces shall not yield in tension at 1.2 Ry x the link design strength (6.2 yield)"))
    else:
        out.append(_na("12.3.4.5_brace_tension", clause="IS 18168:2023 12.3.4.5", member=m["id"],
                       cite="tension at 1.2 Ry Vd", reason="link overstrength / EL split unavailable"))
    return out


def brace_connection_checks(system, m, conn, model_data, cfg):
    sysn = normalize_system(system)
    out = []
    fourth = design_edition(cfg) == "2026"
    pre = "12.7.3" if sysn == "OCBF" else "12.8.3"
    if sysn == "EBF":
        # IS 800 12.9 -> specialist literature; the connection limit states are IS 800 Section 10 / 6.4.1 at the
        # IS 18168 12.3.2.2 / 5.5(d) force (brace_connection_force), gusset rules as for SCBF (engineering practice)
        pre = "12.8.3 (as EBF practice; IS 18168 12.3.4.6)"
    cl = "IS 800:2007 " + pre
    if str(system or "").strip().upper() == "NDF":
        cl = "IS 800:2026 18.13.3"
    elif fourth:
        cl = {"OCBF": "IS 800:2026 18.7.3", "SCBF": "IS 18168:2023 10.4",
              "EBF": "IS 18168:2023 12.3.4.6"}[sysn]
    if conn is None:
        return [_na("brace_connection", clause=cl, cite="brace end connection", member=m["id"],
                    reason="no connection data for brace")]
    dem = brace_connection_force(system, m, model_data, conn=conn, cfg=cfg)
    if not dem["found"]:
        cl = "IS 18168:2023 12.3.2.2" if fourth and sysn == "EBF" else cl + ".1"
        return [_na("brace_connection_force", clause=cl, cite="connection force",
                    member=m["id"], reason=dem["reason"])]
    D = dem["demand_N"]
    out.append(_chk("brace_connection_force", D, None, clause=dem["clause"], cite=dem["cite"], member=m["id"],
                    ok=True, basis=dem["basis"], candidates=dem["candidates"]))
    b = conn.get("bolts")
    if b:
        g = C.bolt_group_capacity_is800(b.get("n_bolts"), b.get("d_mm"), b.get("grade", "8.8"),
                                        **{k: v for k, v in b.items() if k not in ("n_bolts", "d_mm", "grade")})
        out.append(_chk("brace_conn_bolts", D, g.get("capacity_N"), clause="IS 800:2007 10.3 at %s.1 force" % pre,
                        cite="n x min(Vdsb, Vdpb)", member=m["id"]) if g.get("found") else
                   _na("brace_conn_bolts", clause="IS 800:2007 10.3", cite="bolts", member=m["id"],
                       reason=str(g.get("required_inputs"))))
    w = conn.get("welds")
    wcj = conn.get("welds_cjp")
    if wcj:
        wc = C.cjp_weld_capacity_N(**wcj)
        out.append(_chk("brace_conn_welds", D, wc.get("capacity_N"), clause="IS 800:2007 10.5.7.1.2 at %s.1 force" % pre,
                        cite="CJP butt weld = parent metal in shear (throat = thinner part)", member=m["id"])
                   if wc.get("found") else
                   _na("brace_conn_welds", clause="IS 800:2007 10.5.7.1.2", cite="CJP welds", member=m["id"],
                       reason=str(wc.get("required_inputs"))))
        w = w or wcj
    elif w:
        wc = C.fillet_weld_capacity_is800_N(**w)
        out.append(_chk("brace_conn_welds", D, wc.get("capacity_N"), clause="IS 800:2007 10.5.7 at %s.1 force" % pre,
                        cite="fillet weld K s fu/(sqrt3 gamma_mw)", member=m["id"]) if wc.get("found") else
                   _na("brace_conn_welds", clause="IS 800:2007 10.5.7", cite="welds", member=m["id"],
                       reason=str(wc.get("required_inputs"))))
    if not b and not w:
        out.append(_na("brace_conn_fasteners", clause="IS 800:2007 10.3/10.5", cite="bolts/welds", member=m["id"],
                       reason="no bolts or welds declared"))
    gus = conn.get("gusset") or {}
    # AUD-2: gusset fy = IS 2062:2025 Table 3 ReH for the gusset thickness when the declared fy is higher
    fyg, _gfy = C.plate_fy_is2062(gus.get("fy_MPa"), gus.get("t_mm"), gus.get("grade") or conn.get("plate_grade"),
                                  job_grade=conn.get("job_steel_grade"), what="gusset plate")
    _n0 = len(out)
    fug = gus.get("fu_MPa")
    bs = C.block_shear(Avg_mm2=gus.get("Avg_mm2"), Avn_mm2=gus.get("Avn_mm2"), Atg_mm2=gus.get("Atg_mm2"),
                       Atn_mm2=gus.get("Atn_mm2"), fy_MPa=fyg, fu_MPa=fug)
    out.append(_chk("brace_conn_block_shear", D, bs.get("Tdb_N"), clause="IS 800:2007 %s.2 / 6.4.1" % pre,
                    cite="tension rupture and block shear under the %s.1 load" % pre, member=m["id"])
               if bs.get("found") else
               _na("brace_conn_block_shear", clause="IS 800:2007 %s.2 / 6.4.1" % pre, cite="block shear",
                   member=m["id"], reason="gusset areas Avg/Avn/Atg/Atn or fy/fu missing"))
    if conn.get("An_conn_mm2") and fug:
        Tdn = 0.9 * conn["An_conn_mm2"] * fug / I8.GAMMA_M1_DEFAULT
        out.append(_chk("brace_conn_net_rupture", D, Tdn, clause="IS 800:2007 %s.2 / 6.3" % pre,
                        cite="tension rupture of the connected section", member=m["id"]))
    wm = C.whitmore_section(t_gusset_mm=gus.get("t_mm"), fy_MPa=fyg, w_start_mm=gus.get("w_start_mm"),
                            L_conn_mm=gus.get("L_conn_mm"), whitmore_width_mm=gus.get("whitmore_width_mm"))
    out.append(_chk("gusset_whitmore_yield", D, wm.get("capacity_N"), clause="engineering practice (Whitmore) + 6.2",
                    cite=C.WHITMORE_CITE, member=m["id"]) if wm.get("found") else
               _na("gusset_whitmore_yield", clause="engineering practice (Whitmore) + 6.2", cite=C.WHITMORE_CITE,
                   member=m["id"], reason="gusset t / Whitmore geometry missing"))
    # 12.x.3.4 gusset out-of-plane buckling: compression = brace buckling strength (IS 18168:2023 10.4.2 wording)
    p = _props(m)
    fy, _ = _fy(m, p, cfg)
    KLz_, KLy_, _, _ = _per_axis_KL(m, p)             # H07: brace buckling strength with its own K per axis
    comp = _compression(m, p, fy, KLz_, KLy_, cfg) \
        if (fy and m.get("L_mm")) else {"found": False}
    if fourth and sysn == "SCBF":
        out.append(_minimum_check("brace_connection_compression", conn.get("compression_capacity_N"),
                                  comp.get("Pd_N"), "IS 18168:2023 10.4.2", m["id"],
                                  "Available compression resistance of the joint versus the brace buckling resistance (N)."))
    if wm.get("found") and comp.get("found"):
        gb = C.whitmore_buckling(whitmore_width_mm=wm["whitmore_width_mm"], t_gusset_mm=gus.get("t_mm"),
                                 fy_MPa=fyg, L_unbraced_mm=gus.get("L_unbraced_mm"), K=gus.get("K"))
        out.append(_chk("gusset_out_of_plane_buckling", comp["Pd_N"], gb.get("Pd_N"),
                        clause="IS 800:2007 %s.4" % pre, member=m["id"],
                        cite="gusset plates checked for buckling out of their plane; demand = brace buckling "
                             "strength (IS 18168:2023 10.4.2)") if gb.get("found") else
                   _na("gusset_out_of_plane_buckling", clause="IS 800:2007 %s.4" % pre, cite="gusset buckling",
                       member=m["id"], reason=str(gb.get("required_inputs"))))
    else:
        out.append(_na("gusset_out_of_plane_buckling", clause="IS 800:2007 %s.4" % pre, cite="gusset buckling",
                       member=m["id"], reason="Whitmore geometry or brace Pd missing"))
    for r_ in out[_n0:]:
        if r_.get("id") in ("brace_conn_block_shear", "gusset_whitmore_yield", "gusset_out_of_plane_buckling"):
            C.tag_plate_fy(r_, _gfy)
    # 12.x.3.3 1.2 Mp about the (critical) buckling axis (SCBF/OCBF; EBF braces pinned to the link -- 12.3.4.6 needs a
    # fully restrained connection only where the brace resists part of the link end moment)
    if fy and sysn == "EBF":
        out.append(_chk("brace_conn_pinned_12.3.4.6", bool(conn.get("resists_link_end_moment")), False,
                        clause="IS 18168:2023 12.3.4.6", member=m["id"], dc=None, gate=True,
                        ok=not conn.get("resists_link_end_moment"),
                        cite="brace connection declared pinned (no share of the link end moment); a moment-sharing "
                             "brace connection must be fully restrained"))
    elif fy and str(system or "").strip().upper() != "NDF":
        # (an NDF brace connection carries the 18.13.3 full-capacity axial force only: the 18.7.3.3 / IS 18168
        # 10.4.3 brace-end moment and rotation rows are ductile-brace provisions, fix 2026-12)
        axis = "y" if (p.get("ry") or 1e9) <= (p.get("rx") or 1e9) else "z"
        if fourth and KLz_ and KLy_:
            axis = "y" if KLy_ / p["ry"] >= KLz_ / p["rx"] else "z"
        Zp = p["Zy"] if axis == "y" else p["Zx"]
        Mdem = 1.2 * Zp * fy
        cap = conn.get("moment_capacity_Nmm")
        cl = "IS 800:2007 %s.3" % pre
        if fourth:
            cl = "IS 800:2026 18.7.3.3" if sysn == "OCBF" else "IS 18168:2023 10.4.3(a)"
            if sysn == "SCBF":
                Mdem = 1.1 * _ry(m, p)[0] * Zp * fy
        description = ("1.1 Ry fy Zp about the critical buckling axis." if fourth and sysn == "SCBF" else
                       "1.2 Mp about the critical buckling axis.")
        out.append(_chk("brace_conn_1p2Mp", Mdem, cap, clause=cl, member=m["id"], cite=description,
                        axis=axis, capacity_cite=conn.get("moment_capacity_cite")) if cap else
                   _chk("brace_conn_1p2Mp", Mdem, None, clause=cl, member=m["id"], ok=None,
                        cite="brace-end moment", reason="connection moment capacity not declared"))
        if fourth:
            if sysn == "OCBF":
                rotation = conn.get("rotation_capacity_rad")
                out.append(_minimum_check("brace_connection_rotation", rotation, 0.02, cl, m["id"],
                                          "Rotation capacity at the required brace-end moment (rad)."))
            else:
                rotation = conn.get("buckling_rotation_demand_rad")
                out.append(_minimum_check("brace_connection_rotation", conn.get("rotation_capacity_rad"), rotation,
                                          "IS 18168:2023 10.4.3(b)", m["id"],
                                          "Rotation capacity and demand under brace buckling (rad)."))
    # 12.4.x gates
    bolted = bool(b or (fourth and conn.get("bolt_type")))
    if not fourth or w or conn.get("weld_type") or not bolted:
        out.append(dict(C.cjp_weld_gate(conn.get("weld_type"), location=conn.get("kind", "brace_end"),
                                        eor_exception=None if fourth else (cfg or {}).get("eor_weld_exception")), id="12.4.2_weld_type",
                        member=m["id"]))
    if bolted:
        if fourth and str(system or "").strip().upper() == "NDF":
            # 18.4.1 qualifies bolts in the critical (dissipative) zones of a ductile system; the NDF route
            # (18.3.5 / 18.13) has none: its connections are designed for full member capacity (18.13.3)
            out.append(_chk("12.4.1_bolt_type", conn.get("bolt_type"), None, member=m["id"],
                            clause="IS 800:2026 18.4.1", cite="Bolt qualification in a seismic critical zone.",
                            dc=None, ok=True, not_applicable=True,
                            reason="NDF route (18.13): no dissipative critical zone; the connection carries the full "
                                   "member capacity (18.13.3)."))
        else:
            out.append(_critical_bolts(conn, m["id"], True) if fourth else
                       dict(C.hsfg_gate(conn.get("bolt_type")), id="12.4.1_bolt_type", member=m["id"]))
    if bolted and w:
        out.append(dict(C.no_load_sharing_gate(conn.get("bolts_and_welds_share")), id="12.4.3_no_load_sharing",
                        member=m["id"]))
    return out


def _minimum_check(check_id, capacity, required, clause, member, cite):
    capacity, required = _finite_input(capacity), _finite_input(required)
    valid = capacity is not None and required is not None and capacity >= 0 and required >= 0
    return _chk(check_id, capacity, required, member=member, clause=clause, cite=cite, sense=">=",
                ok=(capacity >= required) if valid else None,
                dc=(required / capacity) if valid and capacity > 0 else None)


def _moment_frame_class_ok(category, member, require_plastic_at_hinges):
    if not category:
        return None
    if category == "compact" and require_plastic_at_hinges:
        hinge = member.get("potential_plastic_hinge")
        return not hinge if isinstance(hinge, bool) else None
    return category in ("plastic", "compact")


def _critical_bolts(connection, member, critical):
    clause = "IS 800:2026 18.4.1"
    cite = "Bolt qualification in a seismic critical zone."
    if critical is False:
        return _chk("12.4.1_bolt_type", None, None, member=member, clause=clause, cite=cite, dc=None,
                    ok=True, not_applicable=True, reason="Connection lies outside the critical zone.")
    if not isinstance(critical, bool):
        return _na("12.4.1_bolt_type", member=member, clause=clause, cite=cite,
                   reason="Declare the critical zone or the distance from peak moment and the member depth.")
    kind = str(connection.get("bolt_type") or "").lower().replace("-", " ").replace("_", " ")
    if "turned" in kind and "fitted" in kind:
        ok = True
    elif "hsfg" in kind or "friction grip" in kind:
        tensioned = connection.get("fully_tensioned", (connection.get("bolts") or {}).get("fully_tensioned"))
        ok = tensioned if isinstance(tensioned, bool) else (True if kind.startswith("fully tensioned ") else None)
    else:
        ok = False if kind else None
    return _chk("12.4.1_bolt_type", connection.get("bolt_type"), "fully tensioned HSFG or turned and fitted",
                member=member, clause=clause, cite=cite, dc=None, ok=ok)


def tension_share_checks(system, model_data):
    """12.7.2.3 / 12.8.2.4: along any line of bracing the tension braces resist 30-70 % of the lateral load in each
    direction (horizontal components from the per-combination brace forces)."""
    sysn = normalize_system(system)
    cl = "IS 800:2007 12.7.2.3" if sysn == "OCBF" else "IS 800:2007 12.8.2.4"
    cite = "tension braces resist between 30 and 70 percent of the lateral load along any line of bracing"
    out = []
    lines = model_data.get("brace_lines") or []
    if not lines:
        return [_na("brace_tension_share", clause=cl, cite=cite, reason="brace_lines not supplied")]
    for ln in lines:
        for d, combo in (ln.get("combos") or {}).items():
            t = c = 0.0
            ok_inputs = True
            for bid in ln.get("braces") or []:
                m = _member(model_data, bid)
                f = [x for x in _forces(model_data, bid) if x.get("combo") == combo]
                if not m or not f or m.get("cos_h") is None:
                    ok_inputs = False
                    break
                h = abs(f[0].get("P_N", 0.0)) * abs(m["cos_h"])
                if f[0].get("P_N", 0.0) < 0:
                    t += h
                else:
                    c += h
            if not ok_inputs or (t + c) == 0:
                out.append(_na("brace_tension_share", clause=cl, cite=cite, member=ln.get("id"),
                               reason="brace forces / cos_h missing for combo %s" % combo))
                continue
            frac = t / (t + c)
            out.append(_chk("brace_tension_share", frac, "0.30-0.70", clause=cl, cite=cite, member=ln.get("id"),
                            ok=0.30 <= frac <= 0.70, direction=d, combo=combo, dc=None))
    return out


# ------------------------------------------------------------------------------------------ columns / 12.5
def column_checks(system, model_data, cfg):
    sysn = normalize_system(system)
    out = []
    for m in _members(model_data, "column"):
        systems = m.get("section18_systems", [sysn])
        try:
            p = _props(m)
        except KeyError as e:
            out.append(_na("column_section", clause="IS 800:2007 12.5", cite="section", member=m.get("id"),
                           reason=str(e)))
            continue
        fy, _ = _fy(m, p, cfg)
        # D-T11 (Section 12 gates, 2026-11-06): the class gates in the hinge state of each earthquake combination the
        # column carries (the Table 4 EL rows and the 12.2.3 rows, 'generally' web rows with its N); the governing
        # record is reported
        if "SCBF" in systems:
            sc, bas = table2_class_by_combination(m, p, fy, model_data) if fy else ({"section_class": None}, {})
            out.append(_chk("scbf_column_plastic", sc["section_class"], "plastic", clause="IS 800:2007 12.8.4.1",
                            cite="column sections used in SCBF shall be plastic (3.7.2)", member=m["id"],
                            ok=(sc["section_class"] == "plastic") if sc["section_class"] else None, **bas))
        if "SMF" in systems:
            out.append(material_gate(m, clause="12.11.1", props=p, cfg=cfg, system="SMF"))
            sc, bas = table2_class_by_combination(m, p, fy, model_data) if fy else ({"section_class": None}, {})
            out.append(_chk("smf_column_class", sc["section_class"], "plastic or compact",
                            clause="IS 800:2007 12.11.3.1", member=m["id"],
                            cite="beam and column sections plastic or compact (plastic at hinge locations)",
                            ok=_moment_frame_class_ok(sc["section_class"], m, design_edition(cfg) == "2026"), **bas))
        if "SMF" in systems:
            f1223_all = [f for f in _forces(model_data, m["id"]) if f.get("family") == "12.2.3"]
            if f1223_all and fy and m.get("L_mm"):
                mc = I8.member_check_is800(dict(m), f1223_all, **({"cfg": cfg} if design_edition(cfg) == "2026" else {}))
                # RR-BUG-5: the 9.3.2.2 buckling interaction, not the Table 3 slenderness ratio (checked on the member)
                dci = mc.get("interaction_dc", mc.get("dc"))
                out.append(_chk("12.11.3.4_out_of_plane_12.2.3", dci, 1.0, clause="IS 800:2007 12.11.3.4",
                                member=m["id"], ok=(None if dci is None else dci <= 1.0), dc=dci,
                                cite="plane frame non-sway out of plane: buckling check under 12.2.3 (9.3.2.2)",
                                governing_combo=mc.get("interaction_governing_combo", mc.get("governing_combo"))))
            else:
                out.append(_na("12.11.3.4_out_of_plane_12.2.3", clause="IS 800:2007 12.11.3.4", member=m["id"],
                               cite="buckling under 12.2.3", reason="no 12.2.3 forces / fy / L"))
            ls = m.get("lateral_support_both_flanges")
            out.append(_chk("12.11.3.3_column_lateral_support", ls, True, clause="IS 800:2007 12.11.3.3",
                            member=m["id"], dc=None, ok=None if ls is None else bool(ls),
                            cite="lateral support at top and bottom beam flange levels for 2 % of flange strength"))
            if design_edition(cfg) == "2026":
                # S8 (Dec 2026): the 18.11.3.3 restraint force, 2 % of the beam flange strength
                Ff = _column_beam_flange_force(model_data, m, cfg)
                prov = m.get("lateral_support_capacity_N")
                if Ff and prov:
                    out.append(_chk("18.11.3.3_lateral_support_force", 0.02 * Ff, float(prov),
                                    clause="IS 800:2026 18.11.3.3", member=m["id"],
                                    cite="restraint at each beam flange level >= 2 % of beam flange strength bf tf fy"))
                else:
                    out.append(_na("18.11.3.3_lateral_support_force", clause="IS 800:2026 18.11.3.3", member=m["id"],
                                   cite="2 %% of beam flange strength = %s kN" % (
                                       "%.1f" % (0.02 * Ff / 1e3) if Ff else "?"),
                                   reason="declare lateral_support_capacity_N (restraint resistance at the flange "
                                          "levels)" if Ff else "no beam framing into the column ends"))
        if "SCBF" in systems and design_edition(cfg) == "2026" and m.get("splice"):
            out += scbf_splice_checks(m, cfg)
        if not fy or not m.get("L_mm"):
            out.append(_na("12.5.1_column", clause="IS 800:2007 12.5.1", cite="P/Pd > 0.4 -> 12.2.3",
                           member=m["id"], reason="fy or L_mm missing"))
            continue
        # PEB (2026-10): member lengths between restraints (Lz_mm / Ly_mm overrides, e.g. a stepped tapered column
        # base-knee in plane, fly-brace spacing out of plane) and the member's buckling section (D-T1)
        # first wave (2026-10): the same lengths for every member that declares them (cfg['member_overrides'] Lz_mm /
        # Ly_mm), so the Section 12 / IS 18168 7.2 slenderness and the member check use one unbraced length
        KLz_ = (m.get("Kz") or 1.0) * float(m.get("Lz_mm") or m["L_mm"])
        KLy_ = (m.get("Ky") or 1.0) * float(m.get("Ly_mm") or m["L_mm"])
        comp = _compression(m, p, fy, KLz_, KLy_, cfg)
        if m.get("buckling_section") and comp.get("found"):
            if design_edition(cfg) == "2026":
                import india_is800_2026 as _R
                comp = _R.tapered_buckling(comp, p, m["buckling_section"], fy, KLz_, KLy_, process=m.get("process"),
                                           welded=bool(m.get("welded", True)))
            else:
                comp = I8.peb_buckling_section(comp, p, m["buckling_section"], fy, KLz_, KLy_, process=m.get("process"))
        a18 = is18168_status(sysn, cfg)
        if a18["applies"] and comp.get("found"):
            # IS 18168 7.2 (alone: IS 800 Table 3 gives 180 for the same member) -> cite IS 18168
            klr = comp.get("KL_over_r_max")
            out.append(_chk("is18168_7_2_column_KL_r", klr, I18.COLUMN_KLR_LIMIT, clause="IS 18168:2023 7.2",
                            member=m["id"], cite=I18.CITE_7_2, ok=(klr < I18.COLUMN_KLR_LIMIT) if klr is not None else None,
                            note="IS 800:2007 Table 3 (180) is less strict; IS 18168 governs (Foreword)"))
        fs = _forces(model_data, m["id"])
        t4 = [f.get("P_N", 0.0) for f in fs if f.get("family", "table4") != "12.2.3"]
        if not comp.get("found") or not t4:
            out.append(_na("12.5.1_column", clause="IS 800:2007 12.5.1", cite="P/Pd > 0.4 -> 12.2.3",
                           member=m["id"], reason="Pd or Table 4 forces missing"))
            continue
        ratio = max(t4) / comp["Pd_N"]
        if ratio <= 0.4:
            out.append(_chk("12.5.1_trigger", ratio, 0.4, clause="IS 800:2007 12.5.1", member=m["id"],
                            cite="P/Pd <= 0.4: 12.5.1.1 not triggered", ok=True, dc=None))
            continue
        f1223 = [f.get("P_N", 0.0) for f in fs if f.get("family") == "12.2.3"]
        if not f1223:
            out.append(_na("12.5.1.1_column_12.2.3", clause="IS 800:2007 12.5.1.1", member=m["id"],
                           cite="axial strength from 12.2.3 combinations", reason="P/Pd = %.2f > 0.4 but no "
                           "12.2.3 (1.2DL+0.5LL+/-2.5EL, 0.9DL+/-2.5EL) forces" % ratio))
            continue
        Pc = max(f1223)
        Pt = -min(f1223)
        cap = m.get("P_cap_12_5_1_2_N")
        cap_basis = "declared" if cap else None
        if not cap and design_edition(cfg) == "2026":
            cap, terms = transfer_cap_18_5_1_2(model_data, m, cfg)
            cap_basis = ("1.2 x nominal strength of %d connecting beams / braces (bound, S8)" % len(terms)
                         if cap else None)
        if cap:
            Pc, Pt = min(Pc, cap), min(Pt, cap)
        out.append(_chk("12.5.1.1_column_compression", Pc, comp["Pd_N"], clause="IS 800:2007 12.5.1.1 / 12.5.1.2",
                        cite="required axial strength from 12.2.3 (capped per 12.5.1.2 when declared)",
                        member=m["id"], P_over_Pd_table4=ratio, cap_N=cap, cap_basis=cap_basis))
        if Pt > 0:
            Td = I8.tension_capacity(p["A"], fy, None)
            out.append(_chk("12.5.1.1_column_tension", Pt, Td["Td_N"], clause="IS 800:2007 12.5.1.1",
                            cite="axial tension from 12.2.3 vs 6.2 yield (rupture per splice detail)",
                            member=m["id"]))
    return out


def scbf_splice_checks(m, cfg=None):
    """IS 800:2026 18.8.4.2 SCBF column splices (Dec 2026, S6): within the middle third of the column clear height, and
    designed for at least the nominal shear strength of the smaller connected section (Av fy / sqrt(3)).  Declared:
    m['splice'] = {height_mm (above the bottom of the clear height), shear_capacity_N, smaller_section}; clear height
    m['clear_height_mm'] (else L_mm)."""
    sp, out = m["splice"], []
    cl = "IS 800:2026 18.8.4.2"
    Hc = m.get("clear_height_mm") or m.get("L_mm")
    z = sp.get("height_mm")
    if Hc and z is not None:
        ok = Hc / 3.0 - 1e-6 <= float(z) <= 2.0 * Hc / 3.0 + 1e-6
        out.append(_chk("scbf_splice_location", float(z), "%.0f-%.0f mm" % (Hc / 3.0, 2.0 * Hc / 3.0), clause=cl,
                        member=m["id"], dc=None, ok=ok, cite="splice within the middle one-third of the clear height"))
    else:
        out.append(_na("scbf_splice_location", clause=cl, member=m["id"], cite="middle third of the clear height",
                       reason="declare splice height_mm and the column clear height"))
    try:
        ps = _props(dict(m, section=sp.get("smaller_section") or m["section"]))
        fy, _ = _fy(m, ps, cfg)
        Vn = ps["d"] * ps["tw"] * fy / math.sqrt(3.0) if fy and ps.get("section_type") == "I" else None
    except KeyError:
        Vn = None
    cap = sp.get("shear_capacity_N")
    if Vn and cap:
        out.append(_chk("scbf_splice_shear", Vn, float(cap), clause=cl, member=m["id"],
                        cite="splice shear >= nominal shear strength of the smaller section Av fy / sqrt(3)"))
    else:
        out.append(_na("scbf_splice_shear", clause=cl, member=m["id"], cite="nominal shear of the smaller section",
                       reason="declare splice shear_capacity_N" if Vn else "smaller section not an I section"))
    return out


def _at_nodes(model_data, nodes, roles=("beam", "brace")):
    """Members of the given roles with an end at one of the nodes."""
    return [o for o in model_data.get("members") or [] if o.get("role") in roles
            and ({o.get("node_i"), o.get("node_j")} & set(nodes))]


def _column_stack_nodes(model_data, m):
    """The top node of the column and of every column element above it (stepped / spliced columns), bottom up."""
    cols = [o for o in model_data.get("members") or [] if o.get("role") == "column"]
    out, node, seen = [], m.get("node_j"), set()
    while node is not None and node not in seen:
        seen.add(node)
        out.append(node)
        nxt = next((o for o in cols if o.get("node_i") == node), None)
        node = nxt.get("node_j") if nxt else None
    return out


def transfer_cap_18_5_1_2(model_data, m, cfg=None):
    """IS 800:2026 18.5.1.2 (Dec 2026, S8): the column force need not exceed the force transferred to it by 1.2 x the
    nominal strength of the connecting beams and braces.  Conservative bound: at the column top and at every joint
    of the column stack above, each beam delivers 1.2 x its nominal shear strength Av fy / sqrt(3) and each brace
    1.2 x Ag fy, taken wholly vertical.  Returns (cap_N, terms) or (None, reason)."""
    nodes = _column_stack_nodes(model_data, m)
    if not nodes:
        return None, "column connectivity (node_i / node_j) not available"
    cap, terms = 0.0, []
    for o in _at_nodes(model_data, nodes):
        try:
            po = _props(o)
        except KeyError:
            return None, "section of %s not resolved" % o.get("id")
        fyo, _ = _fy(o, po, cfg)
        if not fyo:
            return None, "grade of %s not resolved" % o.get("id")
        if o["role"] == "beam":
            if po.get("section_type") != "I":
                return None, "beam %s is not an I section" % o.get("id")
            F = 1.2 * po["d"] * po["tw"] * fyo / math.sqrt(3.0)
        else:
            F = 1.2 * po["A"] * fyo
        cap += F
        terms.append({"member": o.get("id"), "role": o["role"], "F_N": F})
    if not terms:
        return None, "no beam or brace connects to the column stack"
    return cap, terms


def _column_beam_flange_force(model_data, m, cfg=None):
    """Largest beam flange strength bf tf fy among the beams framing into the column ends."""
    best = None
    for o in _at_nodes(model_data, [n for n in (m.get("node_i"), m.get("node_j")) if n is not None], ("beam",)):
        try:
            po = _props(o)
        except KeyError:
            continue
        fyo, _ = _fy(o, po, cfg)
        if fyo and po.get("bf") and po.get("tf"):
            f = po["bf"] * po["tf"] * fyo
            best = f if best is None else max(best, f)
    return best


def _column_frame_axes(m, model_data):
    """Column axes ('z' major / 'y' minor) in which the column belongs to an SFRS frame (H08): the frame directions of
    the SFRS braces and rigid-ended SFRS beams meeting its end nodes, mapped through major_axis_plane.  None when
    model_data carries no connectivity (callers then use the base's declared axis)."""
    ends = {n for n in (m.get("node_i"), m.get("node_j")) if n is not None}
    if not ends:
        return None
    dirs = set()
    for o in model_data.get("members") or []:
        if o.get("role") not in ("brace", "beam") or not o.get("sfrs", True) or not o.get("frame_dir"):
            continue
        ni, nj = o.get("node_i"), o.get("node_j")
        if o.get("role") == "beam":
            rel = o.get("release_major") or "none"
            rigid = {n for n, r in ((ni, "I"), (nj, "J")) if rel not in ("both", r)}
            if not (rigid & ends):
                continue
        elif not ({ni, nj} & ends):
            continue
        dirs.add(o["frame_dir"])
    if not dirs:
        return None
    mp = m.get("major_axis_plane")
    if mp is None:
        return {"z", "y"} if len(dirs) > 1 else {"z"}
    return {"z" if d == mp else "y" for d in dirs}


def base_clear_height(declared, element_length, segmented_parent, fourth_revision):
    """Return the section 9 height and its basis, retaining the historic 2007 fallback."""
    if declared is None and fourth_revision and segmented_parent:
        return None, "Physical clear height required for the subdivided column."
    source = "Declared Hc_mm" if declared is not None else "Column element length"
    try:
        raw = declared if declared is not None else element_length
        height = float(raw)
        if not isinstance(raw, bool) and math.isfinite(height) and height > 0:
            return height, source
    except (TypeError, ValueError):
        pass
    return None, source + " must be a positive finite length in mm."


def base_checks(system, model_data, cfg):
    """12.12 / IS 18168 9 column bases, per load case (H08):
    - every SFRS base (fixed or pinned): shear max(case, 1.2 Vd) (IS 800 12.12.2) in every case;
    - fixed SFRS base: the capacity moment mfac x Mpc (IS 800 12.12.1 1.2; IS 18168 9.3 1.1 Ry, Mpc reduced for the
      concurrent P per IS 800 9.3.1.2) and the 9.3 shear 2.2 Ry Mpc / Hc are paired only with the seismic cases (EL,
      12.2.3, 5.5), about each column axis in which the column belongs to an SFRS frame (one sub-case per axis);
    - pinned SFRS base (IS 18168): the 9.4 minimum moment 0.5 Ry Myc (Sy for the minor axis) inside each case;
    - Mz and My kept per case: plate / anchors checked about both axes with the combined corner-anchor tension;
    - governing case ordered (fails, not evaluated, dc); per_case records the moments actually checked."""
    out = []
    sysn = normalize_system(system)
    fourth = design_edition(cfg) == "2026"
    base_clause = "IS 800:2026 18.12" if fourth else "IS 800:2007 12.12"
    cols = {m["id"]: m for m in (model_data.get("members") or []) if m.get("role") == "column"}
    bases = model_data.get("bases") or []
    if not bases:
        return [_na("12.12_bases", clause=base_clause, cite="column bases 1.2 Mp / 1.2 Vd",
                    reason="no base data")]
    for b in bases:
        m = cols.get(b.get("column_member_id"))
        if not m:
            continue
        sfrs = bool(m.get("sfrs", True))
        p = _props(m)
        fy, _ = _fy(m, p, cfg)
        import inspect as _insp
        _allowed = set(_insp.signature(C.base_plate_design).parameters) | {"load_cases", "Hc_mm", "fck_upgrade",
                                                                          "fck_max_MPa"}
        geo = {k: v for k, v in b.items() if k in _allowed and k not in ("sfrs_fixed_base", "col_Zp_mm3", "col_fy_MPa",
                                                                       "col_Vd_N", "sfrs_moment_factor", "col_A_mm2")}
        if cfg.get("base_concrete_upgrade") is False:      # the concrete grade rule (C.base_plate_design_biaxial)
            geo["fck_upgrade"] = False
        elif cfg.get("base_fck_max_MPa") and "fck_max_MPa" not in geo:
            geo["fck_max_MPa"] = float(cfg["base_fck_max_MPa"])
        if fourth:
            # This describes the base throughout the job, including its gravity load cases.
            geo.update(is800_edition="2026",
                       transfers_earthquake=bool(b.get("transfers_earthquake") or (sfrs and not model_data.get("no_seismic"))))
        embedded = str(b.get("type") or "").lower() == "embedded"         # X03: socket base, EOR capacity
        need = (() if embedded else ("B_mm", "L_mm", "t_plate_mm", "fy_plate_MPa", "fck_MPa")) + \
            (() if geo.get("load_cases") else ("P_N",))
        if not all(geo.get(k) is not None for k in need):
            out.append(_na("12.12_base", clause=base_clause, cite="base plate + anchors",
                           member=b.get("id"), reason="base geometry/forces missing: %s" %
                           [k for k in need if geo.get(k) is None]))
            continue
        geo.setdefault("col_d_mm", p["d"]); geo.setdefault("col_bf_mm", p["bf"]); geo.setdefault("col_tf_mm", p["tf"])
        geo.setdefault("col_tw_mm", p.get("tw")); geo.setdefault("col_shape", p.get("section_type"))
        geo.setdefault("col_r_mm", p.get("R1") or 0.0)
        segmented_parent = b.get("analysis_column_segment_of")
        Hc, height_basis = base_clear_height(geo.pop("Hc_mm", None), m.get("L_mm"),
                                             segmented_parent, fourth)
        fixed = bool(b.get("fixed")) and sfrs
        axes = _column_frame_axes(m, model_data) if sfrs else None
        if not axes:
            axes = {"z" if b.get("axis", "z") == "z" else "y"}
        Vd = {}
        if sfrs and fy:
            for ax in ("z", "y"):
                Vd[ax] = I8.shear_capacity(p, fy, axis=ax).get("Vd_N")
        a18 = is18168_status(sysn, cfg)
        use18 = bool(sfrs and a18["applies"] and fy)
        ry, ry_note = _ry(m, p) if use18 else (None, None)
        mfac = max(1.2, 1.1 * ry) if (fixed and use18) else 1.2
        if fourth:
            cl = "IS 800:2026 14.4" + (", 18.12" if sfrs else "")
            ct = "Column base bearing, plate and anchors under biaxial loads."
            if sfrs:
                ct += " Shear is at least 1.2 times the column shear resistance."
            if fixed:
                ct += (" Moment is at least 1.2 times the full column plastic moment, paired with the earthquake "
                       "combinations (owner ruling S10).")
            if use18:
                cl += " + IS 18168:2023 " + ("9.3" if fixed else "9.4")
        elif not sfrs:
            cl, ct = "IS 800:2007 7.4 / 10.3", "gravity column base: bearing 0.6 fck, anchors, plate (7.4); P, Mz, My per case"
        else:
            cl = "IS 800:2007 12.12 / 7.4 / 10.3"
            ct = "all SFRS bases: shear max(case, 1.2 Vd) in every case (12.12.2; owner ruling O1: literal)"
            if (cfg or {}).get("peb_rules"):                     # PEB-LEVERS: base_shear_key 'analysis'
                import peb_levers as _PL0
                if _PL0.base_shear_note(cfg):
                    ct = "all SFRS bases: " + _PL0.base_shear_note(cfg)
            if fixed:
                ct += "; fixed base: %.2f x Mpc (concurrent P, 9.3.1.2) paired with the seismic cases (12.12.1%s)" % (
                    mfac, "; IS 18168:2023 9.3 1.1 Ry Mpc, shear 2.2 Ry Mpc/Hc, %s" % ry_note if use18 else "")
                if use18:
                    cl += " + IS 18168:2023 9.3"
            elif use18:
                cl += " + IS 18168:2023 9.4"
                ct += "; IS 18168:2023 9.4: pinned base minimum moment 0.5 Ry Myc (Sy about y) in each case, shear " \
                      "1.1 Ry Mpc/Hc (%s)" % ry_note
        ct += "; frame axes %s" % sorted(axes)
        if embedded:
            ct += "; embedded/socket base checked against the EOR capacity record (source + cite, VERIFY)"
        elif b.get("stiffeners") and not fourth:
            ct += "; gusseted base (IS 800 7.4.2): plate panels by the strip method (EOR method, VERIFY), gussets, welds"
        cases = geo.pop("load_cases", None) or [{"combo": "declared", "P_N": geo.get("P_N"),
                                                 "M_Nmm": geo.get("M_Nmm", 0.0), "V_N": geo.get("V_N", 0.0),
                                                 "My_Nmm": b.get("My_Nmm", 0.0), "seismic": b.get("seismic", True)}]
        for k in ("P_N", "M_Nmm", "V_N"):
            geo.pop(k, None)
        worst, per_case = None, []
        for lc in cases:
            P = float(lc.get("P_N") or 0.0)
            Mz0 = abs(float(lc.get("Mz_Nmm", lc.get("M_Nmm")) or 0.0))
            My0 = abs(float(lc.get("My_Nmm") or 0.0))
            if b.get("axis", "z") == "y" and "Mz_Nmm" not in lc and not lc.get("My_Nmm"):
                Mz0, My0 = 0.0, Mz0                         # a declared single moment about the minor axis
            V0 = abs(float(lc.get("V_N") or 0.0))
            if "seismic" in lc:
                seismic = bool(lc["seismic"])
            else:                                           # label: Table 4 EL / 12.2.3 / 5.5 rows carry 'EQ' / 'EL'
                lab_ = str(lc.get("combo") or "")
                seismic = lab_ == "declared" or "EQ" in lab_ or "EL" in lab_
            subs = [(None, Mz0, My0, V0, [])]
            if sfrs and fy:
                vmin12 = max([1.2 * Vd[ax] for ax in axes if Vd.get(ax)] or [0.0])
                # PEB-LEVERS: base_shear_key 'analysis' -- the case's own (factored) base shear, no 1.2 Vd floor
                import peb_levers as _PL
                _bnote = None if fourth else _PL.base_shear_note(cfg)
                if _bnote:
                    vmin12 = 0.0
                # PEB-LEVERS: end
                if fixed and seismic:            # owner ruling S10 (Dec 2026): 18.12.1 with the EQ combinations only
                    subs = []
                    for ax in sorted(axes):
                        Mpc, n, mform = mpc_9_3_1_2(p, fy, P, ax, welded=m.get("welded"))
                        Mcap = mfac * Mpc
                        moment_basis = "%.2f x Mpc about %s (n = P/Py = %.3f, %s)" % (mfac, ax, n, mform)
                        if fourth:
                            full = 1.2 * p["Zx" if ax == "z" else "Zy"] * fy
                            Mcap = max(full, 1.1 * ry * Mpc) if use18 else full
                            moment_basis = "Full column plastic capacity about %s, multiplied by 1.2." % ax
                            if use18:
                                moment_basis += " Also checked against 1.1 Ry Mpc under the concurrent axial load."
                        Vcap = (2.2 * ry * Mpc / Hc) if (use18 and Hc) else 0.0
                        mz, my = (max(Mz0, Mcap), My0) if ax == "z" else (Mz0, max(My0, Mcap))
                        subs.append((ax, mz, my, max(V0, vmin12, Vcap),
                                     [("12.12.1_moment_demand", Mcap, base_clause + ".1" + (" + IS 18168:2023 9.3" if use18 else ""),
                                       moment_basis)]
                                     + ([("is18168_9_3_shear_demand", Vcap, "IS 18168:2023 9.3", "2.2 Ry Mpc/Hc")] if Vcap else [])))
                elif not fixed and use18:
                    subs = []
                    for ax in sorted(axes):
                        Mmin = 0.5 * ry * (p["Sx"] if ax == "z" else p["Sy"]) * fy
                        Mpc, _n, _f = mpc_9_3_1_2(p, fy, P, ax, welded=m.get("welded"))
                        Vmin = (1.1 * ry * Mpc / Hc) if Hc else 0.0
                        mz, my = (max(Mz0, Mmin), My0) if ax == "z" else (Mz0, max(My0, Mmin))
                        subs.append((ax, mz, my, max(V0, vmin12, Vmin),
                                     [("is18168_9_4_min_moment", Mmin, "IS 18168:2023 9.4",
                                       "0.5 Ry Myc about %s (%s)" % (ax, "Sx" if ax == "z" else "Sy"))]))
                else:
                    subs = [(None, Mz0, My0, max(V0, vmin12), [])]
                for sub in subs:
                    sub[4].append(("12.12.2_shear_demand", vmin12, base_clause + ".2",
                                   _bnote or                     # PEB-LEVERS: base_shear_key 'analysis'
                                   "full shear under the case or 1.2 x column shear capacity, whichever is higher "
                                   "(owner ruling O1: literal, pinned braced-frame bases included)"))
            for ax, mz, my, v, info in subs:
                g2 = dict(geo)
                if embedded:
                    r = C.embedded_base_checks(P_N=P, Mz_Nmm=mz, My_Nmm=my, V_N=v,
                                               embedded=b.get("embedded") or {k: b.get(k) for k in (
                                                   "capacity_Nmm", "capacity_Nmm_y", "capacity_N", "capacity_P_N",
                                                   "capacity_T_N", "source", "cite") if b.get(k) is not None})
                else:
                    r = C.base_plate_design_biaxial(P_N=P, Mz_Nmm=mz, My_Nmm=my, V_N=v, **g2)
                for nm, val, cl_, ct_ in info:
                    r["checks"][nm] = {"value": val, "clause": cl_, "cite": ct_, "ok": True, "dc": None}
                if b.get("anchor_layout_note"):
                    # india_connection_design.base_entry laid the declared anchors out again clear of the column
                    # (a boolean gate row with 'limit' so the calc package's connection table carries it)
                    r["checks"]["anchor_layout"] = {"value": len((b.get("anchors") or {}).get("points_mm") or []),
                                                    "limit": None, "ok": True, "gate": True, "dc": None,
                                                    "points_mm": (b.get("anchors") or {}).get("points_mm"),
                                                    "clause": "detailing (outside IS 800; EOR VERIFY)",
                                                    "cite": b["anchor_layout_note"]}
                r["combo"] = lc.get("combo") + ("" if ax is None else " [capacity/minimum about %s]" % ax)
                per_case.append({"combo": r["combo"], "seismic": seismic, "axis": ax, "dc": r.get("dc"), "ok": r.get("ok"),
                                 "P_N": P, "Mz_Nmm": r["demands"].get("Mz_Nmm", mz), "My_Nmm": my,
                                 "M_Nmm": r["demands"].get("M_Nmm", mz), "V_N": r["demands"].get("V_N", v),
                                 "T_corner_anchor_N": r["demands"].get("T_corner_anchor_N"),
                                 "fck_required_MPa": r.get("fck_required_MPa")})
                key = (r.get("ok") is False, r.get("ok") is None, r.get("dc") if r.get("dc") is not None else -1)
                if worst is None or key > worst[0]:
                    worst = (key, r)
        r = worst[1]
        not_eval = [c["combo"] for c in per_case if c["ok"] is None]
        # the concrete grade rule: the base's foundation / pedestal concrete is the highest grade any case required
        fck_req = max([c["fck_required_MPa"] for c in per_case if c.get("fck_required_MPa")] or [0.0]) or None
        out.append(_chk("12.12_base" if sfrs else "7.4_base", r.get("dc"), 1.0, clause=cl, member=b.get("id"), cite=ct,
                        ok=r.get("ok"), dc=r.get("dc"), detail=r, governing_combo=r.get("combo"), n_cases=len(per_case),
                        per_case=per_case, not_evaluated_cases=not_eval, sfrs=sfrs, frame_axes=sorted(axes),
                        fck_required_MPa=fck_req, fck_declared_MPa=geo.get("fck_MPa"),
                        Hc_mm=Hc, Hc_basis=height_basis, physical_column=segmented_parent,
                        base_type="embedded" if embedded else ("stiffened" if b.get("stiffeners") else "slab"),
                        found=r.get("found", True)))
        if use18 and Hc is None:
            reason = height_basis + " Declare Hc_mm between the governing physical connections."
            if out[-1]["ok"] is not False:
                out[-1].update(ok=None, found=False, reason=reason)
            out.append(_na("is18168_base_clear_height", clause="IS 18168:2023 " + ("9.3" if fixed else "9.4"),
                           cite="Column base capacity shear", member=b.get("id"), reason=reason))
    return out


# ------------------------------------------------------------------------------------------ SMF / OMF
def panel_zone_design_shear(Mp_beams_Nmm, d_beam_mm, tf_beam_mm, V_col_N=0.0, factor=1.2):
    """Panel shear at the 12.11.2.2 connection design moments: sum(1.2 Mp_b/(d_b - tf_b)) - V_column
    (standard free-body; EOR-documented form of 12.11.2.2 / 12.11.2.3, HR800-17). IS 18168:2023 8.3.1 uses
    Vpzd = sum(1.1 Ry fy Zpb/0.95 db) where IS 18168 governs."""
    arm = float(d_beam_mm) - float(tf_beam_mm)
    return max(sum(factor * float(M) for M in Mp_beams_Nmm) / arm - abs(float(V_col_N or 0.0)), 0.0)


def _mpc_reduced(p, fy, P, axis):
    """Column plastic moment reduced for axial load (IS 800 9.3.1.2(c) form with Mp = Zp fy; n = P/(A fy))."""
    n = max(float(P or 0.0), 0.0) / (p["A"] * fy)
    if axis == "z":
        Mp = p["Zx"] * fy
        return min(1.11 * Mp * (1 - n), Mp), n
    Mp = p["Zy"] * fy
    return (Mp if n <= 0.2 else 1.56 * Mp * (1 - n) * (n + 0.6)), n


def mpc_9_3_1_2(p, fy, P, axis, welded=None):
    """X03: column plastic moment reduced for axial force by the IS 800 9.3.1.2 form of the section (Mp = Zp fy,
    n = P/(A fy); the base capacity moment of IS 800 12.12.1 / IS 18168 9.3).  Returns (Mpc, n, form):
    (b) welded I/H: Mndz = Mdz (1-n)/(1-0.5a) <= Mdz, Mndy = Mdy [1 - ((n-a)/(1-a))^2] for n >= a, a = (A-2btf)/A <= 0.5;
    (c) standard (rolled) I/H: Mndz = 1.11 Mdz (1-n) <= Mdz, Mndy = Mdy (n <= 0.2) else 1.56 Mdy (1-n)(n+0.6);
    (d) RHS / welded box: Mndz = Mdz (1-n)/(1-0.5aw) <= Mdz, Mndy = Mdy (1-n)/(1-0.5af) <= Mdy, aw = (A-2btf)/A,
        af = (A-2htw)/A (each <= 0.5);  (e) CHS: Mnd = 1.04 Md (1-n^1.7) <= Md.
    Other shapes keep form (c) (as _mpc_reduced)."""
    st = str(p.get("section_type") or "")
    A = float(p["A"])
    n = min(max(float(P or 0.0), 0.0) / (A * fy), 1.0)
    Mp = (p["Zx"] if axis == "z" else p["Zy"]) * fy
    if st == "box" or st.upper() == "RHS":
        aw = min((A - 2.0 * p["bf"] * p["tf"]) / A, 0.5)
        af = min((A - 2.0 * p["d"] * p["tw"]) / A, 0.5)
        a_ = aw if axis == "z" else af
        return min(Mp * (1.0 - n) / (1.0 - 0.5 * a_), Mp), n, "IS 800 9.3.1.2(d) box/RHS"
    if st == "CHS":
        return min(1.04 * Mp * (1.0 - n ** 1.7), Mp), n, "IS 800 9.3.1.2(e) CHS"
    if st == "I" and (welded if welded is not None else p.get("welded")):
        a_ = min((A - 2.0 * p["bf"] * p["tf"]) / A, 0.5)
        if axis == "z":
            return min(Mp * (1.0 - n) / (1.0 - 0.5 * a_), Mp), n, "IS 800 9.3.1.2(b) welded I"
        return (Mp if n <= a_ else Mp * (1.0 - ((n - a_) / (1.0 - a_)) ** 2)), n, "IS 800 9.3.1.2(b) welded I"
    Mpc, n_ = _mpc_reduced(p, fy, P, axis)
    return max(Mpc, 0.0), n_, "IS 800 9.3.1.2(c) standard I/H"


IS18168_6_2_CITE = ("IS 18168:2023 6.2: Lb/ry shall not exceed 25 for a distance of 2 db from the end of the beam to "
                    "column connection; Lb/ry for the remaining portion of the beam shall not exceed 0.10 E/(Ry fy)")


def is18168_6_2_beam_checks(model_data, cfg):
    """First wave item 6: IS 18168:2023 6.2 lateral bracing of SMRF beams (rolled / welded prismatic beams; the PEB
    stepped rafters are checked in peb_checks.is18168_6_2_records from cfg['flange_braces']).  The bracing is a drawing
    requirement, so it is declared: cfg['beam_lateral_bracing'] = {role or 'default': {'near_end_mm', 'elsewhere_mm',
    'basis'}} -- the spacing of points where both flanges are braced (deck / purlins on the top flange, stays or fly
    braces on the bottom flange) within 2 db of the beam-to-column connection and elsewhere.  Undeclared -> not
    evaluated (blocks COMPLETE)."""
    out, seen = [], set()
    decl = (cfg or {}).get("beam_lateral_bracing")
    for j in model_data.get("joints") or []:
        for b in j.get("beams") or []:
            m = _jm(model_data, b)
            mid = m.get("id")
            if not mid or mid in seen or m.get("buckling_section"):
                continue
            seen.add(mid)
            p = _props(m)
            fy, _ = _fy(m, p)
            ry_mm = p.get("ry")
            if not fy or not ry_mm:
                out.append(_na("is18168_6_2_beam_bracing", clause="IS 18168:2023 6.2", cite=IS18168_6_2_CITE,
                               member=mid, reason="beam grade or ry not resolved"))
                continue
            Ry, ry_note = _ry(m, p)
            lim_far = 0.10 * 2.0e5 / (Ry * fy)
            spec = None
            if isinstance(decl, dict):
                spec = decl.get(m.get("role")) or decl.get("default") or (decl if "elsewhere_mm" in decl else None)
            if not spec:
                out.append(_na("is18168_6_2_beam_bracing", clause="IS 18168:2023 6.2", cite=IS18168_6_2_CITE,
                               member=mid, reason="declare cfg['beam_lateral_bracing'] (spacing of the points where "
                               "both flanges are braced, within 2 db of the joint and elsewhere): needs Lb <= %.0f mm "
                               "within %.0f mm of the column face and Lb <= %.0f mm elsewhere for %s"
                               % (25.0 * ry_mm, 2.0 * p["d"], lim_far * ry_mm, m.get("section"))))
                continue
            if spec.get("provide_at_required"):
                # the design engineer adopts the 6.2 spacings as a drawing requirement: stays / fly braces to the
                # compression flange at the largest 50 mm multiple inside each limit (a detailing output, stated)
                Ln = max(50.0, math.floor(25.0 * ry_mm / 50.0) * 50.0)
                Lf = max(Ln, math.floor(lim_far * ry_mm / 50.0) * 50.0)
                basis = ("%s -- adopted at the 6.2 spacings: compression-flange restraints at <= %.0f mm within %.0f mm "
                         "of each column face and <= %.0f mm elsewhere (drawing requirement)"
                         % (spec.get("basis") or "cfg['beam_lateral_bracing'] provide_at_required", Ln, 2.0 * p["d"], Lf))
            else:
                Ln = float(spec.get("near_end_mm") or spec.get("elsewhere_mm"))
                Lf = float(spec.get("elsewhere_mm") or Ln)
                basis = spec.get("basis") or "declared cfg['beam_lateral_bracing']"
            # adopted at the 6.2 spacings: a drawing requirement met by construction -> a gate, not a D/C near 1.0
            gate = {"dc": None, "ok": True, "gate": True} if spec.get("provide_at_required") else {}
            out.append(_chk("is18168_6_2_beam_bracing_2db", Ln / ry_mm, 25.0, clause="IS 18168:2023 6.2",
                            cite=IS18168_6_2_CITE, member=mid, Lb_mm=Ln, ry_mm=round(ry_mm, 2), db_mm=p["d"],
                            zone_mm=2.0 * p["d"], basis=basis, **gate))
            out.append(_chk("is18168_6_2_beam_bracing", Lf / ry_mm, lim_far, clause="IS 18168:2023 6.2",
                            cite=IS18168_6_2_CITE + "; %s, fy %.0f MPa" % (ry_note, fy), member=mid, Lb_mm=Lf,
                            ry_mm=round(ry_mm, 2), basis=basis, **gate))
    return out


def _jm(model_data, x):
    """Joint member record; PEB (2026-10, owner ruling D-T7): a stepped tapered member enters the joint with the
    section at the joint face (x['face_section'], set by the pipeline from peb_build)."""
    m = _member(model_data, x["member_id"]) or x
    if x.get("face_section") and x["face_section"] != m.get("section"):
        m = dict(m, section=x["face_section"], face_section_basis="D-T7: section at the joint face")
    return m


def scwb_joint(joint, model_data, *, ordinary=False):
    """12.11.3.2 sum(Mpc)/sum(Mpb) >= 1.2 at one joint, columns above/below with the axis in the frame plane and
    Mpc reduced for the joint column axial load (12.2.3 family when present, else the Table 4 maximum)."""
    cols, beams = joint.get("columns") or [], joint.get("beams") or []
    fourth = design_edition(model_data) == "2026"
    clause = ("IS 800:2026 18.10.4.2" if ordinary else "IS 800:2026 18.11.3.2") if fourth else "IS 800:2007 12.11.3.2"
    check_id = "omf_column_beam_strength" if ordinary else "12.11.3.2_SCWB"
    minimum = 1.0 if ordinary else 1.2
    if ordinary and fourth and cols and (joint.get("roof") or not any(c.get("position") == "above" for c in cols)):
        # owner ruling R5 (Dec 2026): the 18.10.4.2 strong column / weak beam ratio is not applied at roof knees
        return _chk(check_id, None, None, clause=clause, member=joint.get("id"), ok=True, dc=None,
                    cite="Roof knee (no column above): strong column / weak beam not required (owner ruling R5).",
                    note="roof joint")
    if not cols or not beams:
        return _na(check_id, clause=clause, cite="Sum of column-to-beam moment strengths at the joint.",
                   member=joint.get("id"), reason="joint has no columns or beams")
    sMpc, terms_c = 0.0, []
    for c in cols:
        m = _jm(model_data, c)
        p = _props(m)
        fy, _ = _fy(m, p)
        if not fy:
            return _na(check_id, clause=clause, cite="SCWB", member=joint.get("id"),
                       reason="column grade not resolved")
        axis = "z" if (m.get("major_axis_plane") in (None, joint.get("frame_dir"))) else "y"
        fs = _forces(model_data, m["id"])
        f1223 = [f.get("P_N", 0.0) for f in fs if f.get("family") == "12.2.3"]
        P = c.get("P_N") if c.get("P_N") is not None else (max(f1223) if f1223 else max([f.get("P_N", 0.0) for f in fs] + [0.0]))
        if fourth:
            if p.get("section_type") not in ("I", "box", "RHS", "CHS") or (not fs and c.get("P_N") is None):
                return _na(check_id, clause=clause, cite="Column axial force and section reduction for the frame axis.",
                           member=m.get("id"), reason="A verified section and concurrent column force are required.")
            Mpc, n, _ = mpc_9_3_1_2(p, fy, P, axis, welded=m.get("welded"))
        else:
            Mpc, n = _mpc_reduced(p, fy, P, axis)
        sMpc += Mpc
        terms_c.append({"member": m["id"], "section": m["section"], "axis": axis, "P_N": P, "n": n, "Mpc_Nmm": Mpc})
    sMpb, terms_b = 0.0, []
    for b in beams:
        m = _jm(model_data, b)
        p = _props(m)
        fy, _ = _fy(m, p)
        if not fy:
            return _na(check_id, clause=clause, cite="Sum of beam strengths.", member=m.get("id"),
                       reason="Beam grade not resolved.")
        Mpb = p["Zx"] * fy
        sMpb += Mpb
        terms_b.append({"member": m["id"], "section": m["section"], "Mpb_Nmm": Mpb})
    ratio = sMpc / sMpb
    return _chk(check_id, ratio, minimum, clause=clause, member=joint.get("id"),
                cite="Column moment strengths include the axial force at the beam-column joint.",
                dc=minimum / ratio if ratio > 0 else None,
                # owner ruling R5 (Dec 2026): the 2026 OMF ratio passes at 1.0 (18.10.4.2 gives no number)
                ok=ratio >= minimum if (fourth or not ordinary) else ratio > minimum,
                sense=">=" if (fourth or not ordinary) else ">",
                level=joint.get("level"), columns=terms_c, beams=terms_b)


def scwb_joint_is18168(joint, model_data, cfg=None):
    """IS 18168:2023 8.2: sum Zpc fyc (1 - Pu/Pd) / sum 1.1 Ry Zpb fyb > 1.4 (Pu = max factored axial compression,
    Pd = 7.1.2 design compressive strength of the column); 8.2.1: not required at the roof level.  Stricter than
    IS 800 12.11.3.2 (1.2, no Ry) -> governs where IS 18168 applies (both records kept)."""
    cols, beams = joint.get("columns") or [], joint.get("beams") or []
    cid = "is18168_8_2_SCWB"
    # ruling R3 / H46: Pu = maximum factored axial compression over ALL design combinations (8.2 literal, default);
    # cfg['scwb_pu_basis'] = 'seismic' restricts it to the IS 800 Table 4 earthquake combinations
    basis = str((cfg or {}).get("scwb_pu_basis") or "all").lower()
    if basis not in ("all", "seismic"):
        return _na(cid, clause="IS 18168:2023 8.2", cite=I18.CITE_8_2, member=joint.get("id"),
                   reason="cfg['scwb_pu_basis'] = %r (allowed: 'all', 'seismic')" % basis)
    pu_cite = ("Pu = max factored axial compression over all design combinations (8.2 literal; ruling R3)"
               if basis == "all" else "Pu = max factored axial compression over the IS 800 Table 4 earthquake "
                                      "combinations (cfg['scwb_pu_basis'] = 'seismic', ruling R3 option)")
    if joint.get("roof") or not any(c.get("position") == "above" for c in cols):
        return _chk(cid, None, None, clause="IS 18168:2023 8.2.1", cite="need not be satisfied at the roof level",
                    member=joint.get("id"), ok=True, dc=None, note="roof joint")
    if not cols or not beams:
        return _na(cid, clause="IS 18168:2023 8.2", cite=I18.CITE_8_2, member=joint.get("id"),
                   reason="joint has no columns or beams")
    sMpc, terms_c = 0.0, []
    for c in cols:
        m = _jm(model_data, c)
        p = _props(m)
        fy, _ = _fy(m, p)
        if not fy or not m.get("L_mm"):
            return _na(cid, clause="IS 18168:2023 8.2", cite=I18.CITE_8_2, member=joint.get("id"),
                       reason="column grade / L_mm not resolved")
        axis = "z" if (m.get("major_axis_plane") in (None, joint.get("frame_dir"))) else "y"
        fs = _forces(model_data, m["id"])
        if basis == "seismic":
            fs = [f for f in fs if (f.get("family") or "table4") == "table4" and "EQ" in str(f.get("combo") or "")]
        Pu = max([f.get("P_N", 0.0) for f in fs] + [0.0])
        comp = _compression(m, p, fy, (m.get("Kz") or 1.0) * m["L_mm"], (m.get("Ky") or 1.0) * m["L_mm"], cfg)
        if not comp.get("found"):
            return _na(cid, clause="IS 18168:2023 8.2", cite=I18.CITE_8_2, member=joint.get("id"),
                       reason="column Pd (7.1.2) not computed")
        Zp = p["Zx"] if axis == "z" else p["Zy"]
        Mpc = Zp * fy * max(1.0 - Pu / comp["Pd_N"], 0.0)
        sMpc += Mpc
        terms_c.append({"member": m["id"], "section": m["section"], "axis": axis, "Pu_N": Pu, "Pd_N": comp["Pd_N"],
                        "Mpc_Nmm": Mpc})
    sMbo, terms_b = 0.0, []
    for b in beams:
        m = _jm(model_data, b)
        p = _props(m)
        fy, _ = _fy(m, p)
        if not fy:
            return _na(cid, clause="IS 18168:2023 8.2", cite=I18.CITE_8_2, member=joint.get("id"),
                       reason="beam grade not resolved")
        ry, ry_note = _ry(m, p)
        Mbo = 1.1 * ry * p["Zx"] * fy
        sMbo += Mbo
        terms_b.append({"member": m["id"], "section": m["section"], "Ry": ry, "Ry_basis": ry_note, "Mbo_Nmm": Mbo})
    ratio = sMpc / sMbo
    return _chk(cid, ratio, I18.SCWB_MIN, clause="IS 18168:2023 8.2", member=joint.get("id"),
                cite=I18.CITE_8_2 + " (" + I18.PRECEDENCE + "; IS 800 12.11.3.2 gives 1.2 without Ry); " + pu_cite,
                dc=I18.SCWB_MIN / ratio if ratio else None, ok=ratio > I18.SCWB_MIN, sense=">", level=joint.get("level"),
                columns=terms_c, beams=terms_b, Pu_basis=basis)


def rbs_minimum_strength(rbs, m, p, fy, Mp, fourth=True):
    """IS 800:2026 18.11.2.1 / 2007 12.11.2.1 (Dec 2026, S7): a reduced beam section keeps a flexural strength of at
    least 0.8 Mp of the unreduced section.  rbs = {'Zp_mm3': plastic modulus at the cut} or {'c_mm': flange cut depth
    on each side of each flange}: each flange loses 2c of width, so Zp = Zp0 - 2 c tf (d - tf).  rbs = True alone
    cannot be checked (open row)."""
    cl = "IS 800:2026 18.11.2.1" if fourth else "IS 800:2007 12.11.2.1"
    r = rbs if isinstance(rbs, dict) else {}
    Zr = r.get("Zp_mm3")
    if Zr is None and r.get("c_mm") and p.get("tf") and p.get("d"):
        Zr = p["Zx"] - 2.0 * float(r["c_mm"]) * p["tf"] * (p["d"] - p["tf"])
    if not Zr or Zr <= 0:
        return _na("rbs_minimum_strength", clause=cl, member=m.get("id"), cite="RBS >= 0.8 Mp of the unreduced section",
                   reason="declare rbs Zp_mm3 or the flange cut c_mm")
    Mr = float(Zr) * fy
    return _chk("rbs_minimum_strength", 0.8 * Mp, Mr, clause=cl, member=m.get("id"), Zp_rbs_mm3=Zr,
                cite="reduced beam section flexural strength >= 0.8 x Mp of the unreduced section")


def smf_joint_checks(joint, model_data, cfg, *, system="SMF"):
    """Per-joint 12.11.2.1 (1.2 Mp), 12.11.2.2 (shear), 12.11.2.3/.4 (panel zone), 12.11.2.5 (continuity plates)
    for SMF; 12.10.2.1/12.10.2.4/12.10.2.5 for OMF."""
    sysn = normalize_system(system)
    out = []
    conn = joint.get("connection") or {}
    fourth = design_edition(cfg) == "2026"
    rigidity = str(conn.get("connection_rigidity") or "").lower().replace("-", "_").replace(" ", "_")
    beams = joint.get("beams") or []
    Mp_list = []
    for b in beams:
        m = _jm(model_data, b)
        p = _props(m)
        fy, _ = _fy(m, p, cfg)
        if not fy:
            out.append(_na("beam_Mp", clause="IS 800:2007 12.11.2.1", cite="1.2 Mp", member=m.get("id"),
                           reason="beam grade not resolved"))
            continue
        Mp = p["Zx"] * fy
        Mp_list.append((b, m, p, fy, Mp))
        if sysn == "SMF":
            out.append(material_gate(m, clause="12.11.1", props=p, cfg=cfg, system=sysn))
            # D-T11 (Section 12 gates, 2026-11-06): in the hinge state of each of the beam's earthquake combinations
            sc, bas = table2_class_by_combination(m, p, fy, model_data, cfg=cfg)
            out.append(_chk("smf_beam_class", sc["section_class"], "plastic (hinge) / compact",
                            clause="IS 800:2007 12.11.3.1", cite="plastic or compact; plastic at hinge locations",
                            member=m["id"], ok=_moment_frame_class_ok(sc["section_class"], m, fourth), **bas))
        Mdem = 1.2 * Mp
        cl = "IS 800:2007 12.11.2.1" if sysn == "SMF" else "IS 800:2007 12.10.2.1"
        if fourth:
            cl = "IS 800:2026 18.11.2.1" if sysn == "SMF" else "IS 800:2026 18.10.4.1"
            if sysn == "OMF":
                Mdem = (0.5 if rigidity == "semi_rigid" else 1.2) * Mp
                transfer = _finite_input(conn.get("max_deliverable_moment_Nmm"))
                if transfer is not None and transfer > 0:
                    factor = float(conn.get("deliverable_factor", 1.2))
                    Mdem = min(Mdem, transfer if rigidity == "semi_rigid" else factor * transfer)
        elif sysn == "OMF" and conn.get("max_deliverable_moment_Nmm"):
            Mdem = min(Mdem, float(conn["max_deliverable_moment_Nmm"]))
        if sysn == "SMF" and b.get("rbs"):
            out.append(rbs_minimum_strength(b["rbs"], m, p, fy, Mp, fourth))
        cap = conn.get("moment_capacity_Nmm")
        out.append(_chk("connection_moment", Mdem, cap, clause=cl, member=m["id"],
                        cite="beam-to-column moment demand for the selected connection rigidity",
                        capacity_cite=conn.get("cite")) if cap else
                   _chk("connection_moment", Mdem, None, clause=cl, member=m["id"], ok=None,
                        cite="1.2 Mp beam", reason="connection moment capacity not declared"))
        Lc = b.get("L_clear_mm")
        Vg = b.get("V_gravity_N")
        vcl = "IS 800:2007 12.11.2.2" if sysn == "SMF" else "IS 800:2007 12.10.2.4"
        if Lc and Vg is not None:
            Vdem = abs(Vg) + 2 * Mdem / Lc
            if sysn == "SMF" and b.get("V_12_2_3_N") is not None:
                Vdem = min(Vdem, abs(b["V_12_2_3_N"]))
            vcap = conn.get("shear_capacity_N")
            out.append(_chk("connection_shear", Vdem, vcap, clause=vcl, member=m["id"],
                            cite="shear from 1.2DL+0.5LL plus 2 x (1.2 Mp)/L'") if vcap else
                       _chk("connection_shear", Vdem, None, clause=vcl, member=m["id"], ok=None,
                            cite="connection shear", reason="connection shear capacity not declared"))
        else:
            out.append(_na("connection_shear", clause=vcl, cite="1.2DL+0.5LL + 2 Mconn/L'", member=m["id"],
                           reason="L_clear_mm / V_gravity_N missing"))
    if fourth:
        acceptable = ("rigid", "fully_restrained") if sysn == "SMF" else ("rigid", "fully_restrained", "semi_rigid")
        ref = "IS 800:2026 18.11.2.1" if sysn == "SMF" else "IS 800:2026 18.10.4.1"
        out.append(_chk("joint_rigidity", rigidity or None, " / ".join(acceptable), member=joint.get("id"),
                        clause=ref, cite="Joint classification under Annex F.", dc=None,
                        ok=rigidity in acceptable if rigidity else None))
        if sysn == "OMF" and rigidity == "semi_rigid":
            theta = _finite_input(conn.get("rotation_at_design_moment_rad"))
            out.append(_chk("omf_rotation_at_moment", theta, 0.01, member=joint.get("id"), clause=ref,
                            cite="Rotation at the design moment (rad).", ok=0 <= theta <= 0.01 if theta is not None else None))
            accounted = conn.get("semi_rigid_in_analysis")
            out.append(_chk("omf_joint_stiffness", accounted, True, member=joint.get("id"), clause=ref,
                            cite="Frame stability analysis includes the joint stiffness and strength.",
                            dc=None, ok=accounted if isinstance(accounted, bool) else None))
    # panel zone (strong-axis joints)
    cols = joint.get("columns") or []
    below = next((c for c in cols if c.get("position") == "below"), cols[0] if cols else None)
    if sysn == "SMF" and below and Mp_list:
        cm = _jm(model_data, below)
        cp = _props(cm)
        fyc, _ = _fy(cm, cp)
        strong = cm.get("major_axis_plane") in (None, joint.get("frame_dir"))
        is_box = cp.get("section_type") == "box"
        if (strong or is_box) and fyc:
            bp0 = Mp_list[0][2]
            Vcol = below.get("V_N") or 0.0
            Vpz = panel_zone_design_shear([x[4] for x in Mp_list], bp0["d"], bp0["tf"], Vcol)
            if strong:
                geo = dict(d_col_mm=cp["d"], tw_mm=cp["tw"], bf_mm=cp["bf"], tf_mm=cp["tf"])
            else:
                # H09: a box column framed in its second direction -- the panel is bounded by the flange plates,
                # which act as the two webs (d_col = B, web t = tf, 'flange' t = tw)
                geo = dict(d_col_mm=cp["bf"], tw_mm=cp["tf"], bf_mm=cp["d"], tf_mm=cp["tw"])
            # engine checks (2026-11): the doubler at its own grade / fy (joint 'doubler_grade' / 'doubler_fy_MPa', from
            # the beam_column connection spec; E250 when not declared), never the column's fy
            pz = I8.panel_zone_check(d_beam_mm=bp0["d"], tf_beam_mm=None, V_design_N=Vpz, fy_MPa=fyc,
                                     doubler_t_mm=joint.get("doubler_t_mm") or 0.0,
                                     doubler_grade=joint.get("doubler_grade"),
                                     doubler_fy_MPa=joint.get("doubler_fy_MPa"),
                                     continuity_plates=bool(joint.get("continuity_plates")),
                                     n_webs=2 if is_box else 1, **geo)
            out.append(_chk("12.11.2.3_panel_zone", pz.get("dc"), 1.0, clause="IS 800:2007 12.11.2.3 / 12.11.2.4",
                            member=joint.get("id"), ok=pz.get("pass"), dc=pz.get("dc"),
                            cite="panel zone shear buckling (8.4.2) at the 12.11.2.2 shear; individual t >= (dp+bp)/90"
                                 + ("; built-up box: both web plates" if is_box else "")
                                 + ("" if strong else " (box panel in the second frame direction: flange plates as webs)"),
                            detail=pz, frame_dir=joint.get("frame_dir"), column_axis="major" if strong else "minor"))
        elif not strong:
            out.append(_chk("12.11.2.3_panel_zone", None, None, clause="IS 800:2007 12.11.2.3", member=joint.get("id"),
                            cite="column strong-axis connections only", ok=True, note="weak-axis joint"))
    if sysn == "SMF":
        typ = str(conn.get("type") or "").lower()
        if "end_plate" in typ or "end plate" in typ:
            out.append(_chk("12.11.2.5_continuity_plates", None, None, clause="IS 800:2007 12.11.2.5",
                            member=joint.get("id"), cite="continuity plates except in end plate connection", ok=True))
        else:
            cp_ = joint.get("continuity_plates")
            out.append(_chk("12.11.2.5_continuity_plates", cp_, True, clause="IS 800:2007 12.11.2.5",
                            member=joint.get("id"), cite="continuity plates in all strong-axis welded connections",
                            ok=None if cp_ is None else bool(cp_), dc=None))
        out.append(scwb_joint(joint, model_data))
        if is18168_status(sysn, cfg)["applies"]:
            out.append(scwb_joint_is18168(joint, model_data, cfg))
    else:
        typ = str(conn.get("type") or "").lower()
        if fourth:
            out.append(scwb_joint(joint, model_data, ordinary=True))
        if "weld" in typ:
            tcp, tfb = joint.get("continuity_plate_t_mm"), (Mp_list[0][2]["tf"] if Mp_list else None)
            # provided-vs-required row: D/C = required / provided (dc=None would form provided / required, WP6-fix)
            dc_cp = (float(tfb) / float(tcp)) if (tcp and tfb) else None
            out.append(_chk("12.10.2.5_continuity_plates", tcp, tfb, clause="IS 800:2007 12.10.2.5",
                            member=joint.get("id"), cite="continuity plates t >= beam flange t (rigid welded)",
                            ok=None if (tcp is None or tfb is None) else tcp >= tfb, dc=dc_cp, sense=">="))
    if conn:
        has_bolts = conn.get("bolt_type") is not None or conn.get("bolts")
        has_welds = bool(conn.get("weld_type") or conn.get("welds") or conn.get("welds_cjp"))
        if not fourth or has_welds or not has_bolts:
            out.append(dict(C.cjp_weld_gate(conn.get("weld_type"), location="beam_column",
                                            eor_exception=None if fourth else (cfg or {}).get("eor_weld_exception")),
                            id="12.4.2_weld_type", member=joint.get("id")))
        if has_bolts:
            if fourth:
                critical = conn.get("critical_zone")
                distance = _finite_input(conn.get("distance_from_max_moment_mm"))
                depth = _finite_input(conn.get("member_depth_mm"))
                if distance is not None and depth is not None and distance >= 0 and depth > 0:
                    critical = distance <= 2 * depth
                out.append(_critical_bolts(conn, joint.get("id"), critical))
                if has_welds:
                    out.append(dict(C.no_load_sharing_gate(conn.get("bolts_and_welds_share")),
                                    id="12.4.3_no_load_sharing", member=joint.get("id")))
            else:
                out.append(dict(C.hsfg_gate(conn.get("bolt_type")), id="12.4.1_bolt_type", member=joint.get("id")))
    else:
        out.append(_na("beam_column_connection", clause="IS 800:2007 12.11.2 / 12.10.2", cite="connection data",
                       member=joint.get("id"), reason="no connection declared at joint"))
    return out


def omf_orthogonal_columns(joints, model_data, cfg=None):
    """IS 800:2026 18.10.2 (Dec 2026, S4): where moment frames in the two plan directions share a column, beam
    yielding in both directions at once is considered.  At each such node the plastic moments of the beams of the
    two directions are applied together, shared equally between the column above and below (if any), and each
    column is checked with the 16.3.1 conservative linear interaction Mz/Mdz + My/Mdy <= 1.0, its plastic moments
    reduced for the 18.2.3 axial force (mpc_9_3_1_2).  Engine method (the clause names no method)."""
    by_node = {}
    for j in joints:
        if j.get("node") is not None:
            by_node.setdefault(j["node"], {})[j.get("frame_dir")] = j
    out = []
    for node, dirs in sorted(by_node.items(), key=lambda kv: str(kv[0])):
        if not {"X", "Y"} <= set(dirs):
            continue
        Mb = {}
        for d in ("X", "Y"):
            tot = 0.0
            for b in dirs[d].get("beams") or []:
                mb = _jm(model_data, b)
                pb = _props(mb)
                fyb, _ = _fy(mb, pb, cfg)
                if not fyb:
                    tot = None
                    break
                tot += pb["Zx"] * fyb
            Mb[d] = tot
        cols = dirs["X"].get("columns") or []
        if None in Mb.values() or not cols:
            out.append(_na("18.10.2_orthogonal_column", clause="IS 800:2026 18.10.2", member="node %s" % node,
                           cite="simultaneous beam yielding in both directions", reason="beam grade or column missing"))
            continue
        share = 1.0 / len(cols)
        for c in cols:
            m = _jm(model_data, c)
            p = _props(m)
            fy, _ = _fy(m, p, cfg)
            f1223 = [f.get("P_N", 0.0) for f in _forces(model_data, m["id"]) if f.get("family") == "12.2.3"]
            if not fy or p.get("section_type") != "I":
                out.append(_na("18.10.2_orthogonal_column", clause="IS 800:2026 18.10.2", member=m.get("id"),
                               cite="biaxial column demand", reason="column grade or I section required"))
                continue
            P = max(f1223 + [0.0])
            mp = m.get("major_axis_plane") or "X"
            Mdz, _, _ = mpc_9_3_1_2(p, fy, P, "z", welded=m.get("welded"))
            Mdy, _, _ = mpc_9_3_1_2(p, fy, P, "y", welded=m.get("welded"))
            Mz = share * Mb[mp]
            My = share * Mb["Y" if mp == "X" else "X"]
            dc = Mz / Mdz + My / Mdy if Mdz and Mdy else None
            out.append(_chk("18.10.2_orthogonal_column", dc, 1.0, clause="IS 800:2026 18.10.2", member=m["id"], dc=dc,
                            cite="beams of both directions yielding together: Mz/Mdz + My/Mdy <= 1 (16.3.1, engine "
                                 "method), Mp of the column reduced for the 18.2.3 axial force",
                            node=node, Mz_Nmm=Mz, My_Nmm=My, P_N=P))
    return out


def joints_from_model(nodes, elements, *, frame_members=None):
    """Build SMF/OMF joints from model connectivity (never a 'representative joint').

    nodes: {id: (x, y, z)}; elements: [{id, role 'beam'|'column', node_i, node_j, section, ...}].
    frame_members: optional set of element ids that belong to the moment frames (others are gravity).
    A joint is every node where >= 1 frame beam meets >= 1 frame column; beams are grouped by frame direction
    (X or Y from their plan orientation) so each (node, direction) is one joint."""
    fm = set(frame_members) if frame_members is not None else None
    by_node = {}
    for e in elements:
        if fm is not None and e["id"] not in fm:
            continue
        for end in ("node_i", "node_j"):
            by_node.setdefault(e[end], []).append(e)
    joints = []
    for nid, els in by_node.items():
        x0, y0, z0 = nodes[nid]
        cols, beams = [], {"X": [], "Y": []}
        for e in els:
            other = e["node_j"] if e["node_i"] == nid else e["node_i"]
            x1, y1, z1 = nodes[other]
            if e.get("role") == "column":
                crel = e.get("release_end") or "none"
                if crel == "both" or (crel == "I" and e["node_i"] == nid) or (crel == "J" and e["node_j"] == nid):
                    continue          # PEB (2026-10): column pinned at this end delivers no moment to the joint
                cols.append({"member_id": e["id"], "position": "above" if z1 > z0 else "below"})
            elif e.get("role") == "beam":
                rel = e.get("release_major") or "none"
                if rel == "both" or (rel == "I" and e["node_i"] == nid) or (rel == "J" and e["node_j"] == nid):
                    continue          # pinned at this end: delivers no moment to the joint (WP6-fix)
                d = "X" if abs(x1 - x0) >= abs(y1 - y0) else "Y"
                beams[d].append({"member_id": e["id"], "L_clear_mm": e.get("L_clear_mm"),
                                 "V_gravity_N": e.get("V_gravity_N")})
        for d, bl in beams.items():
            if bl and cols:
                joints.append({"id": "J%s-%s" % (nid, d), "node": nid, "level": z0, "frame_dir": d,
                               "columns": cols, "beams": bl})
    return joints


# ------------------------------------------------------------------------------------------ EBF (IS 18168)
IS18168_RY = {"E250": 1.4, "E275": 1.4, "E300": 1.3, "E350": 1.2}      # Table 1 (B0 or C)
IS18168_SH = {"I": 1.25, "box": 1.4}                                   # cl. 4 / 12.3.2.2
IS18168_LINK_ROTATION_LIMIT = 0.08                                     # 12.3.3.1


def ebf_link_checks(link, model_data=None, cfg=None):
    """IS 18168:2023 shear links (EBF): 11.1 section, 11.2 design shear strength, 11.3 length, 12.3.2.1 demand,
    12.3.3.1 rotation <= 0.08 rad, 11.4 stiffeners, 12.3.1 no link-to-column, 12.3.3.2 bracing, and the
    capacity-design forces of 12.3.2.2 (1.1 Ry Sh Vd_link) / 12.3.4.5 (braces 1.2 Ry Vd_link)."""
    out = []
    lid = link.get("id")
    import sections as S
    try:
        p = S.props(link["section"])
    except KeyError as e:
        return [_na("link_section", clause="IS 18168:2023 11.1", cite="link section", member=lid, reason=str(e))]
    st = p.get("section_type")
    out.append(_chk("11.1_link_section", st, "I-shaped (rolled/built-up) or built-up box; no HSS",
                    clause="IS 18168:2023 11.1", cite="HSS sections shall not be used as links", member=lid,
                    ok=st == "I", dc=None))
    if link.get("doubler"):
        out.append(_chk("11.1a_no_doubler", True, False, clause="IS 18168:2023 11.1(a)", member=lid,
                        cite="single-thickness web; doubler plates and web penetrations not permitted", ok=False,
                        dc=None))
    key, q = I8.parse_is2062_grade(link.get("grade"))
    fy = link.get("fy_MPa") or (I8.fy_is2062(link["grade"], I8.governing_thickness_mm(p)) if key in I8.IS2062_TABLE3
                                 else None)
    if design_edition(cfg) == "2026":
        fy, _ = _fy(link, p, cfg)
    Ry = IS18168_RY.get(key) if q in ("B0", "C") else (1.4 if link.get("other_steel_5_2b") else None)
    if not fy:
        out.append(_na("link_material", clause="IS 18168:2023 5.2", cite="IS 2062 E250-E350 (B0 or C)", member=lid,
                       reason="link grade not resolved"))
        return out
    if Ry is None:
        out.append(_chk("5.2_material", link.get("grade"), "IS 2062 E250/E275/E300/E350 (B0 or C)",
                        clause="IS 18168:2023 5.2 / Table 1", cite="material grades; Ry from Table 1",
                        member=lid, ok=False, dc=None))
        Ry = None
    Sh = IS18168_SH["I"] if st == "I" else IS18168_SH["box"]
    gm0 = 1.1
    d, tf, tw = p["d"], p["tf"], p["tw"]
    if Ry and st in I18.TABLE2_SECTION_TYPES:
        out.append(dict(I18.table2_check("link", p, fy, Ry, member=lid),
                        cite="11.1: flange and web width-to-thickness less than Table 2 (iv) links"))
    AwL = (d - 2 * tf) * tw
    Py = fy * p["A"]
    Pu = abs(float(link.get("Pu_N") or 0.0))
    r = Pu / Py
    VpL = fy * AwL / math.sqrt(3.0) * (1.0 if r <= 0.15 else math.sqrt(max(1 - r ** 2, 0.0)))
    MpL = fy * p["Zx"] * (1.0 if r <= 0.15 else (1 - r))
    e = link.get("e_mm")
    if not e:
        out.append(_na("11.3_link_length", clause="IS 18168:2023 11.3", cite="e < 1.6 MpL/VpL", member=lid,
                       reason="link length e_mm missing"))
        return out
    Vd = min(VpL / gm0, 2 * MpL / (e * gm0))
    out.append({"id": "11.2_link_design_shear", "member": lid, "value": Vd, "VpL_N": VpL, "MpL_Nmm": MpL,
                "Pu_over_Py": r, "clause": "IS 18168:2023 11.2", "ok": True, "dc": None, "limit": None,
                "cite": "lower of VpL/gamma_m0 and 2 MpL/(e gamma_m0), gamma_m0 = 1.1", "source": SRC})
    elim = 1.6 * MpL / VpL
    Vu = link.get("Vu_N")
    if r > 0.15 and Vu:
        Vy = fy * AwL / math.sqrt(3.0)
        rho = r / (abs(Vu) / Vy)
        if rho > 0.5:
            elim = 1.6 * MpL * (1.15 - 0.3 * rho) / VpL
    out.append(_chk("11.3_link_length", e, elim, clause="IS 18168:2023 11.3", member=lid,
                    cite="e < 1.6 MpL/VpL (shear links only; reduced for Pu/Py > 0.15)", ok=e < elim))
    if Vu is not None:
        out.append(_chk("12.3.2.1_link_shear", abs(Vu), Vd, clause="IS 18168:2023 12.3.2.1 / 11.2", member=lid,
                        cite="link shear demand from IS 1893 analysis <= link design shear strength"))
    else:
        out.append(_na("12.3.2.1_link_shear", clause="IS 18168:2023 12.3.2.1", cite="link shear", member=lid,
                       reason="Vu_N missing"))
    rot = link.get("rotation_rad")
    basis = "declared"
    if rot is None and link.get("drift_ratio_inelastic") is not None and link.get("bay_L_mm"):
        rot = link["bay_L_mm"] / e * link["drift_ratio_inelastic"]
        basis = "gamma = (L/e) theta_p (rigid-plastic mechanism, engineering practice)"
    out.append(_chk("12.3.3.1_link_rotation", rot, IS18168_LINK_ROTATION_LIMIT, clause="IS 18168:2023 12.3.3.1",
                    member=lid, cite="link rotation angle shall not exceed 0.08 rad", basis=basis) if rot is not None else
               _na("12.3.3.1_link_rotation", clause="IS 18168:2023 12.3.3.1", cite="<= 0.08 rad", member=lid,
                   reason="link rotation (or inelastic drift ratio + bay length) missing"))
    es = link.get("end_stiffeners") or {}
    if st == "I":
        need_w = p["bf"] - 2 * tw
        need_t = max(0.75 * tw, 10.0)
        ok_es = (bool(es.get("both_sides")) and (es.get("width_mm") or 0) >= need_w and (es.get("t_mm") or 0) >= need_t) \
            if es else None
        out.append(_chk("11.4.1_end_stiffeners", es or None, {"both_sides": True, "combined_width_mm": need_w,
                                                               "t_min_mm": need_t},
                        clause="IS 18168:2023 11.4.1", member=lid, ok=ok_es, dc=None,
                        cite="full-depth both sides; combined width >= bf - 2tw; t >= max(0.75tw, 10 mm)"))
        smax = 30 * tw - 0.2 * d
        s = link.get("intermediate_stiffener_spacing_mm")
        out.append(_chk("11.4.2_intermediate_stiffeners", s, smax, clause="IS 18168:2023 11.4.2", member=lid,
                        cite="intermediate web stiffeners at spacing <= (30 tw - 0.2 d)") if s is not None else
                   _na("11.4.2_intermediate_stiffeners", clause="IS 18168:2023 11.4.2", cite="<= 30tw - 0.2d",
                       member=lid, reason="stiffener spacing not declared"))
    ctc = link.get("connected_to_column")
    out.append(_chk("12.3.1_link_not_at_column", ctc, False, clause="IS 18168:2023 12.3.1", member=lid,
                    cite="links shall not be connected directly to columns", ok=None if ctc is None else not ctc,
                    dc=None))
    br = link.get("braced_both_flanges")
    out.append(_chk("12.3.3.2_link_bracing", br, True, clause="IS 18168:2023 12.3.3.2 / 6.3.3", member=lid,
                    cite="bracing at top and bottom flanges at link ends", ok=None if br is None else bool(br), dc=None))
    if Ry:
        out.append({"id": "12.3.2.2_link_overstrength", "member": lid, "value": 1.1 * Ry * Sh * Vd, "Ry": Ry, "Sh": Sh,
                    "clause": "IS 18168:2023 12.3.2.2 / 12.3.4.5", "ok": True, "dc": None, "limit": None,
                    "brace_design_shear_N": 1.2 * Ry * Vd,
                    "cite": "capacity-protected elements for 1.1 Ry Sh x link design strength; braces 1.2 Ry",
                    "source": SRC,
                    "amplification_capacity_protected": (1.1 * Ry * Sh * Vd / abs(Vu)) if Vu else None,
                    "amplification_braces": (1.2 * Ry * Vd / abs(Vu)) if Vu else None})
    return out


def ebf_capacity_protected_checks(link_result, model_data, link):
    """Apply the 12.3.2.2 / 12.3.4.5 amplification to the EL part of the forces of the braces/columns/beam
    associated with a link ({brace_ids, column_ids, beam_ids} on the link) - axial check P <= Pd."""
    over = next((c for c in link_result if c["id"] == "12.3.2.2_link_overstrength"), None)
    out = []
    if not over or over.get("amplification_capacity_protected") is None:
        return [_na("12.3.2.2_capacity_protected", clause="IS 18168:2023 12.3.2.2", cite="link overstrength",
                    member=link.get("id"), reason="link overstrength / Vu unavailable")]
    for role, ids, amp in (("brace", link.get("brace_ids") or [], over["amplification_braces"]),
                           ("column", link.get("column_ids") or [], over["amplification_capacity_protected"]),
                           ("beam", link.get("beam_ids") or [], over["amplification_capacity_protected"] *
                            (0.9 if link.get("continuous_link_beam") else 1.0))):
        for mid in ids:
            m = _member(model_data, mid)
            if not m:
                continue
            p = _props(m)
            fy, _ = _fy(m, p)
            fs = [f for f in _forces(model_data, mid) if f.get("P_EL_N") is not None]
            if not fs or not fy or not m.get("L_mm"):
                out.append(_na("12.3.2.2_%s_axial" % role, clause="IS 18168:2023 12.3.2.2", member=mid,
                               cite="capacity-protected axial", reason="P_EL_N split / fy / L missing"))
                continue
            Preq = max(f.get("P_N", 0.0) - f["P_EL_N"] + amp * f["P_EL_N"] for f in fs)
            comp = _compression(m, p, fy, (m.get("Kz") or 1.0) * m["L_mm"], (m.get("Ky") or 1.0) * m["L_mm"])
            out.append(_chk("12.3.2.2_%s_axial" % role, Preq, comp.get("Pd_N"),
                            clause="IS 18168:2023 %s" % ("12.3.4.5" if role == "brace" else "12.3.2.2"), member=mid,
                            cite="axial with EL amplified to link overstrength (%.2f)" % amp)
                       if comp.get("found") else
                       _na("12.3.2.2_%s_axial" % role, clause="IS 18168:2023 12.3.2.2", member=mid, cite="Pd",
                           reason="Pd not computed"))
    return out


def ebf_beam_column_checks(links, model_data, cfg):
    """IS 18168:2023 12.3.4.4: where a brace / gusset connects to both members at a beam-to-column connection, the
    connection assembly resists the beam moment 1.1 Ry fyb Zpb (a fully restrained CJP-welded connection, whose
    welds are parent metal per IS 800 10.5.7.1.2, develops the beam at its expected strength) and the sum of the
    expected column flexural strengths at the joint exceeds 1.1 Ry fyb Zpb.  Joints are read from model_data
    ['joints'] (joints_from_model) for the beams outside the links; the expected column flexural strength is
    Ry Zpc fyc (the clause names no axial reduction; Pu/Py of the columns is recorded for information)."""
    out = []
    beam_ids = set()
    for ln in links:
        beam_ids.update(ln.get("beam_ids") or [])
    if not beam_ids:
        return out
    # H36 (CFS-D-05): the clause applies only 'where a brace or gusset plate connects to both members at a
    # beam-to-column connection' -> joints at which an EBF brace end node coincides with the beam-column node
    brace_nodes = set()
    for m in (model_data.get("members") or []):
        if m.get("role") == "brace":
            brace_nodes.update(n for n in (m.get("node_i"), m.get("node_j")) if n is not None)
    joints = [j for j in (model_data.get("joints") or []) if any(b["member_id"] in beam_ids for b in j.get("beams") or [])
              and (j.get("brace_at_joint") or (j.get("node") is not None and j.get("node") in brace_nodes))]
    # a brace node at a beam-outside-link end that is also a column node, but no (rigid) joint was built there:
    # the clause applies and the joint is missing -> not evaluated (never 'not applicable')
    col_nodes = set()
    beam_nodes = set()
    for m in (model_data.get("members") or []):
        ends = {n for n in (m.get("node_i"), m.get("node_j")) if n is not None}
        if m.get("role") == "column":
            col_nodes |= ends
        elif m.get("id") in beam_ids:
            beam_nodes |= ends
    have = {j.get("node") for j in joints}
    missing = sorted(n for n in (brace_nodes & beam_nodes & col_nodes) if n not in have)
    if missing:
        out.append(_na("12.3.4.4_beam_column", clause="IS 18168:2023 12.3.4.4", member="nodes %s" % missing,
                       cite="1.1 Ry fyb Zpb connection assembly where a brace / gusset connects at the beam-column joint",
                       reason="a brace frames into the beam-to-column connection at node(s) %s but no rigid joint is "
                              "modelled there (12.3.4.4 needs the connection assembly and column strengths)" % missing))
    if not joints and not missing:
        return [_chk("12.3.4.4_beam_column", None, None, clause="IS 18168:2023 12.3.4.4", ok=True, dc=None,
                     applies=False, gate=True,
                     cite="12.3.4.4 applies 'where a brace or gusset plate connects to both members at a beam-to-column "
                          "connection'",
                     reason="not applicable: no EBF brace / gusset frames into a beam-to-column connection (e.g. a "
                            "centre-link chevron with the braces at the link ends)")]
    for j in joints:
        bl = [b for b in j.get("beams") or [] if b["member_id"] in beam_ids]
        mb = _member(model_data, bl[0]["member_id"])
        pb = _props(mb); fyb, _ = _fy(mb, pb)
        if not fyb:
            out.append(_na("12.3.4.4_connection_moment", clause="IS 18168:2023 12.3.4.4", member=j.get("id"),
                           cite="Expected beam moment at the joint.", reason="Beam material strength unavailable."))
            continue
        ryb, _ = _ry(mb, pb)
        Mdem = 1.1 * ryb * fyb * pb["Zx"]
        cn = j.get("connection") or {}
        typ = str(cn.get("type") or "").lower()
        wt = str(cn.get("weld_type") or "").lower()
        cap = cn.get("moment_capacity_Nmm")
        develops = typ in ("welded", "cjp") and wt == "cjp"
        if develops:
            out.append(_chk("12.3.4.4_connection_moment", Mdem, Mdem, clause="IS 18168:2023 12.3.4.4", member=j.get("id"),
                            ok=True, dc=None, connection=typ,
                            cite="fully restrained CJP flange + web welds: parent metal (IS 800 10.5.7.1.2) develops the "
                                 "beam at 1.1 Ry fyb Zpb"))
        elif cap:
            out.append(_chk("12.3.4.4_connection_moment", Mdem, cap, clause="IS 18168:2023 12.3.4.4", member=j.get("id"),
                            cite="connection assembly moment capacity vs 1.1 Ry fyb Zpb", connection=typ))
        else:
            out.append(_na("12.3.4.4_connection_moment", clause="IS 18168:2023 12.3.4.4", member=j.get("id"),
                           cite="1.1 Ry fyb Zpb", reason="no beam_column connection declared for %s" % mb["section"]))
        Ssum = 0.0
        pupy = []
        for c in j.get("columns") or []:
            mc = _member(model_data, c["member_id"])
            if not mc:
                continue
            pc = _props(mc); fyc, _ = _fy(mc, pc); ryc, _ = _ry(mc, pc)
            if not fyc:
                out.append(_na("12.3.4.4_column_material", clause="IS 18168:2023 12.3.4.4", member=mc.get("id"),
                               cite="Expected column moment at the joint.", reason="Column material strength unavailable."))
                continue
            Pu = max([abs(f.get("P_N", 0.0)) for f in _forces(model_data, mc["id"]) if f.get("family") == "table4"] + [0.0])
            Py = fyc * pc["A"]
            pupy.append(round(Pu / Py, 3))
            Zpc = pc["Zx"] if (mc.get("major_axis_plane") in (None, j.get("frame_dir"))) else pc["Zy"]
            Ssum += ryc * fyc * Zpc
        out.append(_chk("12.3.4.4_column_strength", Mdem, Ssum, clause="IS 18168:2023 12.3.4.4", member=j.get("id"),
                        Pu_over_Py=pupy,
                        cite="sum of the expected column flexural strengths Ry fyc Zpc (about the frame axis) exceeds "
                             "1.1 Ry fyb Zpb of the beam outside the link (no axial reduction in the clause; Pu/Py recorded)") if Ssum > 0 else
                   _na("12.3.4.4_column_strength", clause="IS 18168:2023 12.3.4.4", member=j.get("id"),
                       cite="expected column strengths", reason="no columns at the joint"))
    return out


def _additional_section18_checks(model_data, components, prior):
    checks = []
    has_moment = any(s in ("OMF", "SMF") for s in components)
    checked = {r.get("member") for r in prior if r["id"] in ("smf_beam_class", "smf_column_class")}
    if has_moment:
        for member in _members(model_data):
            role = member.get("role")
            if role not in ("beam", "column"):
                continue
            if "section18_systems" in member and not {"OMF", "SMF"}.intersection(member["section18_systems"]):
                continue
            m_id = member.get("id")
            ordinary = "OMF" in components and "SMF" not in components
            if not ordinary and m_id in checked:
                continue
            check_id = "frame_member_class" if ordinary else "smf_%s_class" % role
            clause = ("IS 800:2026 18.10.3.1" if role == "beam" else "IS 800:2026 18.10.3.2") if ordinary else "IS 800:2026 18.11.3.1"
            try:
                props = _props(member)
            except (KeyError, ValueError):
                checks.append(_na(check_id, clause=clause, member=m_id, cite="Frame member section class.",
                                  reason="Section properties could not be resolved."))
                continue
            fy, _ = _fy(member, props)
            if not fy:
                checks.append(_na(check_id, clause=clause, member=m_id, cite="Frame member section class.",
                                  reason="The steel grade could not be resolved."))
                continue
            section, basis = table2_class_by_combination(member, props, fy, model_data)
            category = section.get("section_class")
            ok = _moment_frame_class_ok(category, member, require_plastic_at_hinges=not ordinary)
            checks.append(_chk(check_id, category, "plastic or compact" if ordinary else
                               "plastic at a potential hinge; otherwise plastic or compact", member=m_id,
                               clause=clause, cite="Section class in the seismic force combinations.",
                               dc=None, ok=ok, **basis))
    if any(s in ("OCBF", "SCBF", "EBF") for s in components):
        for joint in model_data.get("joints") or []:
            connection = joint.get("connection") or {}
            if not (connection.get("bolts") or connection.get("bolt_type")):
                continue
            braced_joint = joint.get("braced_frame") if has_moment else True
            if braced_joint:
                checks.append(_critical_bolts(connection, joint.get("id"), True))
    return checks


def _mixed_frame_membership(model, cfg, components):
    """Assign the mixed lateral systems from directions, connected braces and moment-transferring joints."""
    from india_seismic_gates import parse_systems
    moment = set(components).intersection(("OMF", "SMF"))
    braced = set(components).intersection(("OCBF", "SCBF", "EBF"))
    canonical = {"steel_omrf": "OMF", "steel_smrf": "SMF", "obf": "OCBF",
                 "sbf_concentric": "SCBF", "sbf_eccentric": "EBF"}
    by_axis = {}
    for axis in ("X", "Y"):
        parsed = parse_systems(cfg.get("system_" + axis.lower()), fourth_revision=True,
                               imf_as_smrf=bool(cfg.get("imf_as_smrf")))
        by_axis[axis] = {canonical[p] for p in parsed if p in canonical}.intersection(components)
    assigned = defaultdict(set)
    braced_nodes = defaultdict(set)
    braced_at_axis = defaultdict(set)
    cols_at_node = defaultdict(list)
    by_id = {m["id"]: m for m in _members(model)}
    missing = set()
    checks = []
    for m in _members(model):
        mid = m["id"]
        axis = m.get("section18_frame_dir", m.get("frame_dir"))
        axis_systems = by_axis.get(axis) or set()
        if m.get("role") == "brace":
            # The physical diagonal establishes braced participation even when its
            # direction is absent, if the job declares only one braced system.
            systems = axis_systems & braced or (braced if len(braced) == 1 and not axis_systems else set())
            assigned[mid].update(systems)
            for nd in (m.get("node_i"), m.get("node_j")):
                if nd is not None:
                    braced_nodes[nd].update(systems)
                    braced_at_axis[(nd, axis)].update(systems)
        elif m.get("role") == "beam":
            if m.get("release_major") in ("none", "I", "J"):
                assigned[mid].update(axis_systems & moment)
            if m.get("braced_bay") or m.get("release_major") == "both" or not (axis_systems & moment):
                assigned[mid].update(axis_systems & braced)
        elif m.get("role") == "column":
            for end in ("i", "j"):
                nd = m.get("node_" + end)
                if nd is not None:
                    cols_at_node[nd].append((m, end.upper()))

    moment_joints = []
    for j in model.get("joints") or []:
        declared = by_axis.get(j.get("frame_dir")) or set()
        if not declared:
            missing.add(j.get("id"))
            missing.update(m["member_id"] for m in (j.get("beams") or []) + (j.get("columns") or []))
            continue
        beams = [b for b in j.get("beams") or [] if by_id.get(b["member_id"], {}).get(
            "section18_frame_dir", j.get("frame_dir")) == j.get("frame_dir")]
        if len(beams) != len(j.get("beams") or []):
            missing.add(j.get("id"))
        mf = moment & declared
        if mf and beams:
            moment_joints.append(dict(j, beams=beams))
            for member in beams + (j.get("columns") or []):
                assigned[member["member_id"]].update(mf)
        # The shared joint can belong to a moment frame and to a braced bay.
        if braced.intersection(declared, braced_at_axis.get((j.get("node"), j.get("frame_dir")), set())):
            j["braced_frame"] = True
    model["section18_moment_joints"] = moment_joints

    # A single storey column may be divided by section changes or by mesh nodes.
    # Carry participation across continuous pieces at that level, up to a release.
    neighbours = defaultdict(set)
    for nd, columns in cols_at_node.items():
        for col, end in columns:
            assigned[col["id"]].update(braced_nodes.get(nd, ()))
        continuous = [(m["id"], m.get("section18_storey", m.get("level"))) for m, end in columns
                      if m.get("release_end") not in ("both", end)]
        if len(continuous) == 2:
            (a, a_level), (b, b_level) = continuous
            if a_level is not None and a_level == b_level:
                neighbours[a].add(b)
                neighbours[b].add(a)
    visited = set()
    for first in neighbours:
        if first in visited:
            continue
        chain, stack = set(), [first]
        while stack:
            current = stack.pop()
            if current not in chain:
                chain.add(current)
                stack.extend(neighbours[current] - chain)
        visited.update(chain)
        systems = set().union(*(assigned[mid] for mid in chain))
        for mid in chain:
            assigned[mid].update(systems)
    for m in _members(model):
        if m.get("role") not in ("beam", "column", "brace"):
            continue
        m["section18_systems"] = sorted(assigned[m["id"]])
        if not assigned[m["id"]]:
            missing.add(m["id"])
    for mid in sorted(missing, key=str):
        checks.append(_na("frame_participation", member=mid, clause="IS 800:2026 18.1.2–18.1.4",
                          cite="System-specific detailing of lateral-force-resisting members.",
                          reason="Resolve frame participation from the directional system, connectivity and end releases."))
    return checks


def _section18_sources(checks, braced, moment):
    """Record the fourth-revision clauses independently verified for these checks.

    Retain original provenance on supplementary design methods and keep their review open.
    Existing result IDs are also used by the reports and autosizer.
    """
    references = {
        "12.2.3_combinations": ("18.2.3", "Amplified earthquake combinations for the designated checks."),
        "12.4.2_weld_type": ("18.4.2", "CJP butt welds in seismic frames; column splice exceptions under 18.5.2."),
        "12.4.3_no_load_sharing": ("18.4.3", "Bolts and welds sharing a faying surface have separate load paths."),
        "scbf_column_plastic": ("18.8.4.1", "SCBF column plasticity under Table 2."),
        "smf_column_class": ("18.11.3.1", "SMF column classification under Table 2."),
        "smf_beam_class": ("18.11.3.1", "SMF beam classification under Table 2."),
        "12.11.3.4_out_of_plane_12.2.3": ("18.11.3.4", "Out-of-plane stability under the amplified earthquake combinations."),
        "12.11.3.3_column_lateral_support": ("18.11.3.3", "Lateral support at the beam flange levels."),
        "12.5.1_column": ("18.5.1", "Column axial force compared with design compression strength."),
        "12.5.1_trigger": ("18.5.1", "Column compression ratio for the amplified-load check."),
        "12.5.1.1_column_compression": ("18.5.1.1–18.5.1.2", "Amplified column compression with the declared transfer limit."),
        "12.5.1.1_column_tension": ("18.5.1.1", "Column axial tension under the amplified earthquake combinations."),
        "12.5.1.1_column_12.2.3": ("18.5.1.1", "Axial demand from the amplified combinations."),
        "12.11.2.5_continuity_plates": ("18.11.2.5", "Continuity plates at strong-axis welded joints."),
        "12.10.2.5_continuity_plates": ("18.10.4.1(e)", "Thickness of continuity plates in a fully welded rigid joint."),
        "connection_shear": ("18.10.4.1(d)" if moment == "OMF" else "18.11.2.2",
                             "Gravity end shear with the shear from the connection design moments."),
    }
    if braced in ("SCBF", "OCBF"):
        ordinary = braced == "OCBF"
        references.update({
            "brace_configuration": ("18.7.1.2" if ordinary else "18.8.1.2", "Seismic brace configuration."),
            "brace_compression": ("18.7.2.2" if ordinary else "18.8.2.3", "Brace compression resistance under the design combinations."),
            "brace_not_slender": ("18.7.2.4", "Ordinary brace section classification."),
            "brace_plastic": ("18.8.2.5", "Special brace section classification."),
        })
        for row in checks:
            if row["id"] == "brace_KL_r":
                row["clause"] = "IS 800:2026 18.7.2.1" if ordinary else "IS 18168:2023 10.2; IS 800:2026 18.8.2.2"
                row["cite"] = "Effective slenderness about the governing brace axis."
            elif row["id"] == "brace_connection_force" and ordinary:
                row["clause"] = "IS 800:2026 18.7.3.1"
            elif row["id"] == "brace_gross_yield_governs" and ordinary:
                row["clause"] = "IS 800:2026 18.7.2.6 / 13.2–13.3"
                row["cite"] = "Compare gross-section yielding with net-section rupture."
    for row in checks:
        if row["id"] in references:
            section, description = references[row["id"]]
            row.update(clause="IS 800:2026 " + section, cite=description)
    from is800_edition import translate_clauses
    translate_clauses(checks)        # S13: verified 2007 -> 2026 renumbering; anything unmapped stays below
    outstanding = sorted({r["clause"] for r in checks if "IS 800:2007" in (r.get("clause") or "")})
    if outstanding:
        checks.append(_na("fourth_revision_detail_review", clause="IS 800:2026 17–18",
                          cite="Supplementary calculations retain their original edition.",
                          reason="Fourth-revision verification remains open for calculations labelled " + ", ".join(outstanding)))


# ------------------------------------------------------------------------------------------ entry point
def ndf_checks(cfg):
    """IS 800:2026 18.3.5 / 18.13 industrial non-ductile frames (Dec 2026, S3).  Declared cfg['ndf'] = {height_mm
    (overall frame height), span_mm, width_mm (overall building width), storeys, regular (bool),
    connection_strength_ratio (least connection resistance / full member capacity over the lateral-force-resisting
    connections)}; storeys falls back to len(cfg['heights']).  Rows:
      18.13.1 single storey, regular configuration, frame height / span < 1.0;
      18.3.5 overall height / overall width <= 1.0;
      18.13.3 connections for full member capacity (x 1.5 in Zone V)."""
    nd = cfg.get("ndf") or {}
    out = []
    st = nd.get("storeys", len(cfg.get("heights") or []) or None)
    out.append(_chk("ndf_single_storey", st, 1, clause="IS 800:2026 18.13.1", member="building", dc=None,
                    ok=None if st is None else int(st) == 1, cite="single-storey industrial building"))
    rg = nd.get("regular")
    out.append(_chk("ndf_regular", rg, True, clause="IS 800:2026 18.13.1", member="building", dc=None,
                    ok=None if rg is None else bool(rg), cite="regular configuration (IS 1893 7.1)"))
    H, S, W = nd.get("height_mm"), nd.get("span_mm"), nd.get("width_mm")
    if H and S:
        r = float(H) / float(S)
        out.append(_chk("ndf_height_span", r, 1.0, clause="IS 800:2026 18.13.1", member="building", dc=r, ok=r < 1.0,
                        sense="<", cite="frame height / span less than 1.0"))
    else:
        out.append(_na("ndf_height_span", clause="IS 800:2026 18.13.1", member="building", cite="height / span < 1.0",
                       reason="declare cfg['ndf'] height_mm and span_mm"))
    if H and W:
        r = float(H) / float(W)
        out.append(_chk("ndf_height_width", r, 1.0, clause="IS 800:2026 18.3.5", member="building", dc=r,
                        cite="overall height / overall width not exceeding 1.0"))
    else:
        out.append(_na("ndf_height_width", clause="IS 800:2026 18.3.5", member="building", cite="height / width <= 1.0",
                       reason="declare cfg['ndf'] height_mm and width_mm"))
    zone = _zone_roman(cfg.get("zone") or cfg.get("Z"))
    need = 1.5 if zone == "V" else 1.0
    cr = nd.get("connection_strength_ratio")
    if cr is not None:
        out.append(_chk("ndf_connection_strength", need, float(cr), clause="IS 800:2026 18.13.3", member="connections",
                        cite="connections of the lateral-force-resisting system for full member capacity%s"
                             % (" plus 50 % (Zone V)" if need > 1 else "")))
    else:
        out.append(_na("ndf_connection_strength", clause="IS 800:2026 18.13.3", member="connections",
                       cite="connections for %.1f x full member capacity" % need,
                       reason="declare cfg['ndf'] connection_strength_ratio (least connection / member capacity)"))
    return out


def ndf_joint_checks(model_data, cfg):
    """IS 800:2026 18.13.3 at every moment joint of a non-PEB industrial NDF (fix 2026-12): the connections of the
    lateral-force-resisting frames carry the full member capacity, checked joint by joint as the PEB knees are
    (owner ruling D-T7: 1.2 Mp of the beam at the joint, x 1.5 in Zone V) with the shear of the gravity load plus
    2 Mdem / L'.  Before, the NDF route took only the declared connection_strength_ratio, so a hot-rolled NDF
    portal's knee was never checked for moment.  PEB jobs are skipped: peb_checks designs their knees, apexes and
    splices at D-T7 already."""
    if model_data.get("peb_job"):
        return []
    zone = _zone_roman(cfg.get("zone") or cfg.get("Z"))
    need = 1.5 if zone == "V" else 1.0
    cl = "IS 800:2026 18.13.3"
    out = []
    for j in model_data.get("joints") or []:
        conn = j.get("connection") or {}
        for b in j.get("beams") or []:
            m = _jm(model_data, b)
            p = _props(m)
            fy, _ = _fy(m, p, cfg)
            if not fy:
                out.append(_na("ndf_connection_moment", clause=cl, cite="1.2 Mp", member=m.get("id"),
                               reason="beam grade not resolved"))
                continue
            Mdem = need * 1.2 * p["Zx"] * fy
            cite = ("connection of the lateral-force-resisting frame for the full member capacity: 1.2 Mp of the "
                    "beam (owner ruling D-T7, as the PEB knees)%s; joint %s" % (" x 1.5 (Zone V)" if need > 1 else "",
                                                                                 j.get("id")))
            cap = conn.get("moment_capacity_Nmm")
            out.append(_chk("ndf_connection_moment", Mdem, cap, clause=cl, member=m["id"], cite=cite,
                            capacity_cite=conn.get("cite")) if cap else
                       _chk("ndf_connection_moment", Mdem, None, clause=cl, member=m["id"], ok=None, cite=cite,
                            reason="connection moment capacity not declared (cfg['connections']['beam_column'])"))
            Lc, Vg = b.get("L_clear_mm"), b.get("V_gravity_N")
            if Lc and Vg is not None:
                vcap = conn.get("shear_capacity_N")
                Vdem = abs(Vg) + 2.0 * Mdem / Lc
                vcite = "shear of 1.2DL+0.5LL plus 2 x (1.2 Mp)/L' (with the joint moment); joint %s" % j.get("id")
                out.append(_chk("ndf_connection_shear", Vdem, vcap, clause=cl, member=m["id"], cite=vcite) if vcap else
                           _chk("ndf_connection_shear", Vdem, None, clause=cl, member=m["id"], ok=None, cite=vcite,
                                reason="connection shear capacity not declared"))
    return out


def section12_checks(system, model_data, cfg=None):
    """Check the selected IS 800 edition and applicable IS 18168 frame provisions."""
    cfg = cfg or {}
    model_data = model_data or {}
    fourth = design_edition(cfg) == "2026"
    extra_systems = []
    if fourth:
        from india_seismic_gates import parse_systems
        canonical = {"steel_omrf": "OMF", "steel_smrf": "SMF", "obf": "OCBF",
                     "sbf_concentric": "SCBF", "sbf_eccentric": "EBF"}
        components = [c for part in str(system or "").split("+")
                      for c in parse_systems(part, fourth_revision=True, imf_as_smrf=bool(cfg.get("imf_as_smrf")))]
        if "nonductile" in components:
            extra_systems += ndf_checks(cfg)
        if "ordinary_ebf" in components:
            extra_systems.append(_na("ordinary_ebf", clause="IS 800:2026 18.1.2–18.1.3, 18.3.2, 18.9.1",
                                     cite="Ordinary eccentrically braced frame, R = 4.5.",
                                     reason="Verify frame eligibility and specialist connection and link design for the OEBF."))
        supported = [canonical[c] for c in components if c in canonical]
        if supported:
            system = "+".join(dict.fromkeys(supported))
        elif extra_systems and "ordinary_ebf" not in components:
            # S3 (Dec 2026): an industrial NDF is checked against its 18.3.5 / 18.13 conditions; the ductility
            # provisions of 18.4-18.12 do not apply to it
            # the 14.4 column bases still apply (Dec 2026 re-size): every base as a non-SFRS base (no 18.12 capacity
            # moment or 1.2 Vd), a base of a lateral column still transferring earthquake forces (14.4.3 six anchors)
            cols = {m["id"]: m for m in model_data.get("members") or [] if m.get("role") == "column"}
            seismic = not model_data.get("no_seismic")
            md_ndf = dict(model_data, is800_edition="2026",
                          members=[dict(m, is800_edition="2026", sfrs=False) for m in model_data.get("members") or []],
                          bases=[dict(b, transfers_earthquake=bool(
                              b.get("transfers_earthquake",
                                    seismic and bool((cols.get(b.get("column_member_id")) or {}).get("sfrs", True)))))
                              for b in model_data.get("bases") or []])
            checks_ndf = extra_systems + (base_checks("NDF", md_ndf, cfg) if md_ndf["bases"] else [])
            checks_ndf += ndf_joint_checks(model_data, cfg)
            conns_ndf = {c.get("member_id"): c for c in (model_data.get("connections") or [])
                         if c.get("kind") == "brace_end"}
            for m in _members(model_data, "brace"):
                checks_ndf += brace_connection_checks("NDF", m, conns_ndf.get(m["id"]), model_data, cfg)
            oks = [c.get("ok") for c in checks_ndf]
            ok = False if False in oks else (None if None in oks else True)
            dcs = [c["dc"] for c in checks_ndf if isinstance(c.get("dc"), (int, float))]
            return {"system": "NDF", "supported": True, "ok": ok, "dc_max": max(dcs) if dcs else None,
                    "n_checks": len(checks_ndf), "n_fail": oks.count(False), "n_not_evaluated": oks.count(None),
                    "checks": checks_ndf, "advisories": [], "blocks_complete": ok is not True,
                    "cite": "IS 800:2026 18.3.5 / 18.13 (industrial NDF, R = 1.5); 14.4 column bases"}
        elif extra_systems:
            na = next(c for c in extra_systems if c.get("ok") is None)
            return {"system": system, "supported": False, "ok": None, "blocks_complete": True,
                    "reason": na.get("reason"), "cite": na["clause"], "checks": extra_systems}
        model_data = dict(model_data, is800_edition="2026",
                          members=[dict(m, is800_edition="2026") for m in model_data.get("members") or []])
    sysn = normalize_system(system)
    if sysn is None:
        if fourth:
            clause = "IS 800:2026 18"
            reason = "The selected seismic system is outside this implementation."
            return {"system": system, "supported": False, "ok": None, "blocks_complete": True, "reason": reason,
                    "cite": clause, "checks": [_na("system_basis", clause=clause, cite="System applicability.", reason=reason)]}
        return {"system": system, "supported": False, "ok": None, "reason": NO_BASIS,
                "checks": [_na("system_basis", clause="IS 800:2007 12 / IS 1893 Table 9 / IS 18168:2023 1.3",
                               cite="supported: OCBF, SCBF, EBF (IS 18168), OMF, SMF", reason=NO_BASIS)],
                "note": "Decision D3: BRBF, SPSW, dual, IMF and other systems have no Indian design basis."}
    checks: List[Dict[str, Any]] = extra_systems
    advisories: List[Dict[str, Any]] = []
    comps = system_components(system) or [sysn]
    if fourth and any(c in ("OMF", "OCBF") for c in comps):
        # owner ruling R6 (Dec 2026): ordinary frames are designed to IS 800:2026 Section 18 only; the IS 18168 system
        # provisions are those of the special moment, special concentric and eccentric braced frames (18.1.2)
        checks.append(_chk("ordinary_is18168_scope", True, True, clause="IS 800:2026 18.1.2–18.1.3 / IS 18168:2023 1.3",
                           cite="Ordinary frames: IS 800:2026 Section 18 only (Steltic owner ruling R6); IS 18168 "
                                "system provisions apply to SMF, SCBF and EBF.", ok=True, dc=None, gate=True))
    for cs_ in comps:
        zg = zone_gate(cs_, cfg)
        if zg:
            checks.append(zg)
    has_braces = any(c in ("OCBF", "SCBF") for c in comps)
    has_joints = any(c in ("OMF", "SMF") for c in comps)
    sys_br = next((c for c in comps if c in ("OCBF", "SCBF")), None)
    sys_mf = next((c for c in comps if c in ("OMF", "SMF")), None)
    if fourth and has_joints and any(c in ("OCBF", "SCBF", "EBF") for c in comps):
        model_data["joints"] = [dict(j) for j in model_data.get("joints") or []]
        checks += _mixed_frame_membership(model_data, cfg, comps)
    if len(comps) > 1:
        advisories.append({"clause": "IS 800:2007 12 / IS 1893 Table 9", "applies": True,
                           "note": "mixed per-direction system %s: brace rules (12.7 / 12.8) for the braced bays and "
                                   "moment-frame joint rules (12.10 / 12.11) for the portal joints; column / base rules of "
                                   "the primary system %s; R = min over the components" % (" + ".join(comps), sysn)})
    a18 = is18168_status(system if fourth else sysn, cfg)
    companion = system if fourth else sysn
    if a18["applies"]:
        g = I18.system_gate(companion, cfg.get("zone") or cfg.get("Z"), cfg.get("height_m"))
        g["source"] = SRC
        checks.append(g)
        p55 = model_data.get("combos_is18168_5_5_present")
        checks.append(_chk("is18168_5_5_combinations", bool(p55), True, clause="IS 18168:2023 5.5", cite=I18.CITE_5_5,
                           ok=bool(p55), dc=None, Omega=I18.omega(companion)["Omega"]) if p55 is not None else
                      _na("is18168_5_5_combinations", clause="IS 18168:2023 5.5", cite=I18.CITE_5_5,
                          reason="not reported by the load plan"))
    # all Section 12 systems
    if model_data.get("combos_12_2_3_present") is None:
        checks.append(_na("12.2.3_combinations", clause="IS 800:2007 12.2.3",
                          cite="1.2DL+0.5LL+/-2.5EL and 0.9DL+/-2.5EL", reason="not reported by the load plan"))
    else:
        checks.append(_chk("12.2.3_combinations", bool(model_data["combos_12_2_3_present"]), True,
                           clause="IS 800:2007 12.2.3", cite="1.2DL+0.5LL+/-2.5EL; 0.9DL+/-2.5EL",
                           ok=bool(model_data["combos_12_2_3_present"]), dc=None))
    checks += column_checks(sysn, model_data, cfg)
    checks += base_checks(sysn, model_data, cfg)
    conns = {c.get("member_id"): c for c in (model_data.get("connections") or []) if c.get("kind") == "brace_end"}
    # H05 (E4, HR-C-14): IS 18168:2023 5.3 / Table 2 width-to-thickness limits are LIVE whenever IS 18168 applies
    # (braces (iii), columns (ii) with Ca, SFRS beams (i)); built-up boxes are checked with the closed-box rows.
    # cfg['is18168_table2'] = False is honoured only outside Zones III-V (Zone II opt-in jobs); EBF members are
    # checked in their own branch (links, braces, beams outside links, columns), without duplicates.
    t2_done = set()
    link_ids = {ln.get("member_id") for ln in (model_data.get("links") or [])}
    zone_r = _zone_roman(cfg.get("zone") or cfg.get("Z"))
    t2_live = bool(a18["applies"])
    if t2_live and cfg.get("is18168_table2") is False:
        if fourth or zone_r in ("III", "IV", "V"):
            advisories.append({"clause": "IS 18168:2023 5.3 / Table 2", "applies": True, "live": True,
                               "note": "cfg['is18168_table2'] = False ignored: IS 18168 5.3 is mandatory in Zone %s "
                                       "(the opt-out is honoured only outside Zones III-V)" % zone_r})
        else:
            t2_live = False
            advisories.append({"clause": "IS 18168:2023 5.3 / Table 2", "applies": True, "live": False,
                               "note": "Table 2 width-to-thickness checks switched off by cfg['is18168_table2'] = False "
                                       "(Zone %s, IS 18168 applied by opt-in)" % zone_r})
    t2_skipped = []
    if t2_live and any(c in ("SCBF", "SMF") for c in comps):
        for m in _members(model_data):
            if m.get("role") not in ("brace", "column", "beam") or (m.get("role") == "beam" and not m.get("sfrs")):
                continue
            if m.get("id") in link_ids or (m.get("role") == "brace" and "EBF" in comps and "SCBF" not in comps):
                continue                               # EBF links / braces: IS 18168 11.1 / 12.3.4.1 in the EBF branch
            try:
                pm = _props(m)
            except KeyError:
                continue
            fym, _ = _fy(m, pm)
            if not fym:
                continue
            if pm.get("section_type") not in I18.TABLE2_SECTION_TYPES:
                t2_skipped.append("%s (%s, %s)" % (m.get("id"), m.get("section"), pm.get("section_type")))
                continue
            comp = {"brace": "brace", "column": "column", "beam": "beam"}[m["role"]]
            cite_t2 = ("IS 18168:2023 5.3: sections of the lateral load resisting system within Table 2 (%s)"
                       % {"brace": "iii", "column": "ii", "beam": "i"}[comp])
            if comp == "column":
                checks.append(_table2_column_row(m, pm, fym, model_data, cite_t2))
            else:
                checks.append(dict(I18.table2_check(comp, pm, fym, _ry(m, pm)[0], Ca=None, member=m["id"]),
                                   cite=cite_t2))
            t2_done.add(m["id"])
    if t2_skipped:
        if fourth:
            checks.append(_na("companion_section_class", clause="IS 18168:2023 5.3 / Table 2",
                              cite="Seismic member width-to-thickness limits.",
                              reason="Section proportions require review for " + ", ".join(t2_skipped)))
        advisories.append({"clause": "IS 18168:2023 5.3 / Table 2", "applies": True,
                           "note": "no Table 2 row for these SFRS section types (not checked): %s" % ", ".join(t2_skipped)})
    if has_braces:
        sysn_b = sys_br
        cfgb = str(cfg.get("brace_config") or "").lower()
        cl = "IS 800:2007 12.7.1.2" if sysn_b == "OCBF" else "IS 800:2007 12.8.1.2"
        if not cfgb:
            checks.append(_na("brace_configuration", clause=cl, cite="diagonal and X-bracing only",
                              reason="brace_config not declared"))
        else:
            okc = cfgb in ("x", "diagonal", "single_diagonal", "x-bracing")
            checks.append(_chk("brace_configuration", cfgb, "diagonal or X", clause=cl, dc=None,
                               cite="provisions apply to diagonal and X-bracing only; K-bracing not permitted; "
                                    "V/inverted-V -> specialist literature (no Indian basis, D3)", ok=okc))
        braces = _members(model_data, "brace")
        if not braces:
            checks.append(_na("braces", clause=cl, cite="brace members", reason="no brace members in model_data"))
        for m in braces:
            checks += brace_member_checks(sysn_b, m, model_data, cfg)
            checks += brace_connection_checks(sysn_b, m, conns.get(m["id"]), model_data, cfg)
        checks += tension_share_checks(sysn_b, model_data)
    if "EBF" in comps:                         # H06 (E2): the EBF link chain runs whenever EBF is any component
        links = model_data.get("links") or []
        if not links:
            checks.append(_na("ebf_links", clause="IS 18168:2023 11 / 12.3", cite="links modelled and designed",
                              reason="no links in model_data (an EBF analysed without links is not an EBF)"))
        for ln in links:
            lr = ebf_link_checks(ln, model_data, cfg)
            ln["_overstrength"] = next((c for c in lr if c["id"] == "12.3.2.2_link_overstrength"), None)
            checks += lr
            checks += ebf_capacity_protected_checks(lr, model_data, ln)
        # 12.3.4.1 width-thickness (Table 2) of the beams outside the links and the SFRS columns
        seen = set()
        for ln in links:
            for bid in ln.get("beam_ids") or []:
                if bid in seen or bid in t2_done:
                    continue
                seen.add(bid)
                mb = _member(model_data, bid)
                if not mb:
                    continue
                pb = _props(mb); fyb, _ = _fy(mb, pb)
                if fyb and pb.get("section_type") in I18.TABLE2_SECTION_TYPES:
                    checks.append(dict(I18.table2_check("beam", pb, fyb, _ry(mb, pb)[0], member=bid),
                                       cite="12.3.4.1: beams outside the links satisfy Table 2 (i)"))
        for mc in _members(model_data, "column"):
            if mc["id"] in t2_done:
                continue
            pc = _props(mc); fyc, _ = _fy(mc, pc)
            if fyc and pc.get("section_type") in I18.TABLE2_SECTION_TYPES:
                checks.append(_table2_column_row(mc, pc, fyc, model_data,
                                                 "12.3.4.1: columns satisfy Table 2 (ii), Ca = Pu/(Py/gamma_m0)"))
        for m in _members(model_data, "brace"):
            checks += ebf_brace_checks(m, model_data, cfg)
            checks += brace_connection_checks("EBF", m, conns.get(m["id"]), model_data, cfg)
        checks += ebf_beam_column_checks(links, model_data, cfg)
        advisories.append({"note": "IS 800:2007 12.9 refers EBF to specialist literature; IS 18168:2023 cl. 11/12.3 "
                                   "applied (decision D2)."})
    if has_joints:
        joints = model_data.get("section18_moment_joints", model_data.get("joints")) or []
        knees = model_data.get("truss_knees") or []
        if knees and sys_mf == "OMF":
            # MSME (2026-10): knee-braced truss portals -- the truss is pinned on the column cap and the frame moment
            # passes through the knee-brace / heel couple; 12.10.2.1 / 12.10.2.4 at every knee (truss_design)
            import truss_design as _TD
            for kn in knees:
                checks += _TD.knee_checks(kn, model_data, cfg, nodes=kn["coords"],
                                          member_capacity=kn.get("member_capacity"))
            advisories.append({"clause": "IS 800:2007 12.10.2", "applies": True,
                               "note": "knee-braced truss portals: the truss seat is pinned, the knee brace and the heel "
                                       "seat form the moment connection; checked at %d knees" % len(knees)})
        elif knees:
            checks.append(_na("truss_knees", clause="IS 800:2007 12.11", cite="knee-braced truss portal",
                              reason="knee-braced truss portals are covered for OMF (12.10) only"))
        if not joints and not knees:
            checks.append(_na("moment_frame_joints", clause="IS 800:2007 12.11 / 12.10",
                              cite="every frame joint from model connectivity", reason="no joints in model_data"))
        for j in joints:
            checks += smf_joint_checks(j, model_data, cfg, system=sys_mf)
        if fourth and sys_mf == "OMF":
            checks += omf_orthogonal_columns(joints, model_data, cfg)
        if sys_mf == "SMF" and a18["applies"]:                    # first wave item 6: IS 18168 6.2
            checks += is18168_6_2_beam_checks(dict(model_data, joints=joints), cfg)
    # IS 18168:2023 advisories (governs over IS 800 Section 12 where applicable - lead/EOR decision)
    zone = _zone_roman(cfg.get("zone") or cfg.get("Z"))
    if a18["applies"]:
        advisories.append({"clause": "IS 18168:2023 1.2 / Foreword", "applies": True, "mandatory": a18["mandatory"],
                           "note": a18["note"] if fourth else I18.PRECEDENCE, "live_checks": ["is18168_1_3_system", "is18168_5_5_combinations",
                           "is18168_7_2_column_KL_r", "brace_KL_r (10.2)", "brace_connection_force (10.4.1)",
                           "is18168_8_2_SCWB", "12.12_base (9.3/9.4)", "EBF links (11, 12.3)",
                           "is18168_table2 (5.3)", "column splices (7.5, 12.2.4.6 / 12.3.4.7)"],
                           "occupancy_basis": a18.get("occupancy_basis"), "applicability_note": a18.get("note")})
    elif sysn in ("SCBF", "SMF", "EBF") and zone in ("III", "IV", "V"):
        advisories.append({"clause": "IS 18168:2023 1.2", "applies": False, "occupancy_basis": a18.get("occupancy_basis"),
                           "note": a18.get("note") or "IS 18168 not applied (ruling R8)"})
    elif sysn in ("SCBF", "SMF", "EBF") and zone == "II":
        advisories.append({"clause": "IS 18168:2023 1.2", "applies": False,
                           "note": "Zone II: IS 18168 optional (set cfg['apply_is18168'] to apply it); Omega "
                                   "2.5 SCBF/EBF, 3.0 SMRF (5.5) - see india_omega_is18168.resolve_omega"})
    if fourth:
        checks += _additional_section18_checks(model_data, comps, checks)
        _section18_sources(checks, sys_br, sys_mf)
    oks = [c.get("ok") for c in checks]
    ok = False if any(o is False for o in oks) else (None if any(o is None for o in oks) else True)
    failing = [c for c in checks if c.get("ok") is False]
    missing = [c for c in checks if c.get("ok") is None]
    dcs = [c["dc"] for c in checks if isinstance(c.get("dc"), (int, float))]
    return {"system": sysn, "supported": True, "ok": ok, "dc_max": max(dcs) if dcs else None,
            "n_checks": len(checks), "n_fail": len(failing), "n_not_evaluated": len(missing),
            "checks": checks, "advisories": advisories,
            "blocks_complete": ok is not True,
            "cite": ("IS 800:2026 Clause 18" if fourth else "IS 800:2007 Section 12")
                    + (" + IS 18168:2023" if fourth and a18["applies"] else
                       " + IS 18168:2023 (EBF links)" if "EBF" in comps else "")}

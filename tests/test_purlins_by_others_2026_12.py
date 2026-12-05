"""Owner decision 2026-12 (D-T5 rewritten): the PEB purlins and girts are positioned only -- declared section and
spacing, design by others (manufacturer load-span tables).  The engine no longer runs the CFS engine
(steltic_CFS_india) for them.

* the by-others record: id, kind, section, span, spacing, continuity, nominal mass, no checks, no D/C;
* a legacy cfg['peb_secondary'] record with the CFS engine's check rows / result file does not crash and is read as
  by others (the file is never opened);
* the records are neutral for the design status: they are in pkg['secondary_by_others'], never in the designed
  records, so a job is not made PARTIAL by them;
* the take-off: 'secondary - by others (nominal)' apart, outside the designed kg/m2 (peb_checks, the BOM, the report,
  the lever study);
* the auto-sizer never runs the CFS engine or a job's secondary/ script, whatever it is passed.
"""
import csv
import os
import shutil
import subprocess
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
for p in (os.path.join(ROOT, "steel_engine"), os.path.join(ROOT, "scripts")):
    if p not in sys.path:
        sys.path.insert(0, p)

import design_pipeline as DP      # noqa: E402

LEGACY = {"id": "purlin", "kind": "purlin", "section": "LZ200X60X20X2", "span_mm": 7500.0, "spacing_mm": 1500.0,
          "continuity": "lapped", "mass_kg": 2400.0, "file": "secondary/does_not_exist.json", "sha256": "0" * 64,
          "design_basis": "IS 801:1975 working stress (CFS engine)",
          "checks": [{"name": "bending", "value": 1.3, "limit": 1.0, "dc": 1.3, "ok": False, "clause": "IS 801 6.1"}]}
NEW = {"id": "girt", "kind": "girt", "section": "LZ200X60X20X2", "span_mm": 7500.0, "spacing_mm": 1800.0,
       "continuity": "lapped", "mass_kg": 1600.0}


# ------------------------------------------------------------------------------------------- the record
def test_by_others_record_shape():
    r = DP.peb_secondary_record({}, NEW)
    assert {k: r[k] for k in ("id", "kind", "section", "span_mm", "spacing_mm", "continuity", "mass_kg")} == NEW
    assert r["design"] == "by others" and r["by_others"] is True
    assert r["design_basis"] == "by others (manufacturer load-span tables)"
    assert "checks" not in r and "DC" not in r and "note" not in r
    assert "assumption" in r["restraint_assumption"] and "purlin / girt designer" in r["restraint_assumption"]


def test_legacy_cfs_rows_are_ignored_and_the_file_is_not_read(monkeypatch):
    import builtins
    real_open = builtins.open

    def guarded(path, *a, **k):
        assert "does_not_exist" not in str(path), "the legacy CFS result file was opened"
        return real_open(path, *a, **k)
    monkeypatch.setattr(builtins, "open", guarded)
    r = DP.peb_secondary_record({}, LEGACY)
    assert r["design"] == "by others" and "checks" not in r and "DC" not in r
    assert "legacy CFS-engine design data" in r["note"] and "checks" in r["note"] and "file" in r["note"]
    assert r["mass_kg"] == 2400.0


def test_records_go_to_the_by_others_list_not_the_designed_records():
    pkg = {}
    DP._secondary_member_demands({"peb_secondary": [LEGACY, NEW]}, pkg, None, None, None)
    assert [r["id"] for r in pkg["secondary_by_others"]] == ["purlin", "girt"]
    assert "secondary_members" not in pkg


# ------------------------------------------------------------------------------------------- status neutrality
def _status_reasons(pkg):
    import india_seismic_gates as G
    cfg = {"seis": {"zone": "II", "I": 1.0}, "system": "OMRF", "R": 3.0}
    return set(G.design_status(cfg, pkg)["reasons"])


def test_by_others_records_do_not_change_the_design_status():
    """The same package with and without the by-others purlins / girts gives the same reasons; the old placement in
    the designed records (pkg['secondary_members']) would have added open items for them."""
    base = {"members": [{"id": "m1", "DC": 0.5, "checks": [{"name": "bending", "value": 50.0, "limit": 100.0,
                                                             "dc": 0.5, "ok": True}]}],
            "connections": [{"id": "c1", "DC": 0.5, "checks": [{"name": "bolts", "value": 5.0, "limit": 10.0,
                                                                 "dc": 0.5, "ok": True}]}]}
    pkg = dict(base)
    DP._secondary_member_demands({"peb_secondary": [LEGACY, NEW]}, pkg, None, None, None)
    with_bo = _status_reasons(pkg)
    assert with_bo == _status_reasons(base)
    assert not [r for r in with_bo if "purlin" in r or "girt" in r]
    old = dict(base, secondary_members=pkg["secondary_by_others"])
    assert [r for r in _status_reasons(old) if "'purlin'" in r]      # what the separate list avoids


# ------------------------------------------------------------------------------------------- take-off
def test_tonnage_keeps_the_nominal_line_apart():
    import peb_checks as PC
    cfg = {"peb_secondary": [LEGACY, NEW], "peb_connection_mass_kg": 1000.0, "plan_area_m2": 1000.0,
           "secondary_members": [{"kind": "strut", "id": "eave", "mass_kg": 500.0}]}
    r = PC.tonnage(cfg, {"ele": []}, {}, {}, peb=None)
    assert "secondary" not in r["kg"] and "secondary" not in r["kg_per_m2"]
    assert r["total_kg"] == pytest.approx(1500.0) and r["kg_per_m2"]["total"] == pytest.approx(1.5)
    bo = r["secondary_by_others"]
    assert bo["kg"] == pytest.approx(4000.0) and bo["kg_per_m2"] == pytest.approx(4.0)
    assert bo["label"] == "secondary – by others (nominal)" and [x["id"] for x in bo["items"]] == ["purlin", "girt"]
    assert "not in this total" in r["basis"]
    assert "secondary_by_others" not in PC.tonnage({"plan_area_m2": 10.0}, {"ele": []}, {}, {})


def test_bom_lists_by_others_outside_the_total(tmp_path, monkeypatch):
    import peb_build as PB
    import peb_outputs as PO
    monkeypatch.setattr(PB, "active", lambda: False)
    cfg = {"peb_secondary": [NEW]}
    ton = {"kg": {"primary": 100.0}, "total_kg": 100.0, "plan_area_m2": 10.0, "kg_per_m2": {"total": 10.0},
           "secondary_by_others": {"kg": 1600.0, "kg_per_m2": 160.0}}
    r = PO.write_bom(cfg, {"ele": []}, {}, str(tmp_path), tonnage=ton)
    assert r["total_kg"] == 0.0 and r["secondary_by_others_kg"] == 1600.0
    rows = list(csv.reader(open(tmp_path / "bom.csv")))
    tot = next(x for x in rows if x and x[0] == "TOTAL")
    assert float(tot[6]) == 0.0
    assert any(x and x[0] == "girt" and "design by others" in x[3] for x in rows)
    assert any(x and x[0] == "secondary - by others (nominal)" and float(x[6]) == 1600.0 for x in rows)


def test_report_lists_the_by_others_scope_and_the_restraint_assumption():
    import peb_report as PR
    cfg = {"peb_secondary": [NEW], "flange_braces": {"rafter": {"purlins_mm": [1500.0], "fly_braces_mm": [3000.0]},
                                                     "column": {"girts_mm": [1800.0], "fly_braces_mm": [3600.0]}}}
    pkg = {"secondary_by_others": [DP.peb_secondary_record(cfg, NEW)]}
    peb = {"tonnage": {"kg": {"primary": 9000.0, "connections": 1000.0}, "total_kg": 10000.0, "plan_area_m2": 1000.0,
                       "kg_per_m2": {"primary": 9.0, "connections": 1.0, "total": 10.0}, "basis": "designed steel",
                       "secondary_by_others": {"label": "secondary – by others (nominal)", "kg": 1600.0,
                                               "kg_per_m2": 1.6}}}
    h = PR._common(cfg, pkg, ".", peb, [])
    assert "Purlins and girts: design by others" in h and "manufacturer" in h and "load-span tables" in h
    assert "Restraint assumption:" in h and "to be confirmed by the purlin / girt designer" in h
    assert "TOTAL (designed steel)" in h and "secondary – by others (nominal)" in h
    assert "IS 801" not in h
    # a package made before 2026-12 (the purlins inside the 'secondary' group): shown apart, total without them
    old = {"tonnage": {"kg": {"primary": 9000.0, "secondary": 1600.0}, "total_kg": 10600.0, "plan_area_m2": 1000.0,
                       "kg_per_m2": {"primary": 9.0, "secondary": 1.6, "total": 10.6}}}
    h2 = PR._common({}, {}, ".", old, [])
    assert "<td>TOTAL (designed steel)</td><td>9000</td><td>9.00</td>" in h2 and "by others (nominal)" in h2


def test_dt5_reads_by_others():
    import peb_report as PR
    import report_public as PUB
    for rows in (PR.OWNER_RULINGS, PR.TRUSS_RULINGS):
        t = dict(rows)["D-T5"]
        assert "positioned at the declared spacing with the declared section" in t
        assert "by others (manufacturer load-span tables)" in t and "restrain the frame" in t
        assert "self-weight is included" in t and "CFS" not in t and "IS 801" not in t
    assert "by others" in PUB.ruling_meaning("D-T5") and "IS 801" not in PUB.ruling_meaning("D-T5")


def test_codes_table_has_no_is801_row():
    import report_india as RI
    assert "IS 801" not in RI._codes_table({"peb_secondary": [NEW]}, {"peb": {"x": 1}})


def test_premium_note_separates_the_by_others_line():
    import report_first_wave as FW
    h = FW.premium_note({"apply_is18168": True}, {"peb": {"tonnage": {
        "kg_per_m2": {"total": 30.0, "primary": 25.0, "bracing": 2.0, "connections": 3.0},
        "secondary_by_others": {"kg_per_m2": 4.0}}}})
    assert "30.0 kg/m² of designed steel" in h and "designed by others, add about 4.0 kg/m²" in h
    assert "IS 811" not in h


# ------------------------------------------------------------------------------------------- levers / study
def test_purlin_switches_are_accepted_and_have_no_effect():
    import peb_levers as PL
    cfg = {"peb_rules": {"purlins": "thin_G350", "purlin_free_flange": "sheeting_braced"}}
    assert PL.rules(cfg)["purlins"] == "thin_G350"           # still accepted: old cfgs / studies do not fail
    assert PL.is_default(cfg)
    d = {k: (st, basis) for k, v, st, basis in PL.describe(cfg)}
    assert d["purlins"][0] == d["purlin_free_flange"][0] == "no effect" and "by others" in d["purlins"][1]
    assert {k for k, v, st, b in PL.describe({})}.isdisjoint({"purlins", "purlin_free_flange"})
    assert "purlin_free_flange" not in PL.MARKET_PRACTICE["rules"]


def test_study_kg_m2_excludes_the_by_others_line():
    import peb_lever_study as L
    assert "secondary" not in L.GROUPS
    k = L.kgm2({"primary": 900.0, "connections": 100.0}, 100.0, 300.0)
    assert k["total"] == 10.0 and k[L.BY_OTHERS] == 3.0
    old = L.kgm2({"primary": 900.0, "connections": 100.0, "secondary": 300.0}, 100.0)   # a pre-2026-12 gold
    assert old["total"] == 10.0 and old[L.BY_OTHERS] == 3.0


# ------------------------------------------------------------------------------------------- the auto-sizer
def test_autosizer_never_runs_the_cfs_engine(tmp_path, monkeypatch):
    """Whatever the old secondary arguments say, the sizer neither starts the CFS engine nor executes the job's
    secondary/ script: subprocess and the child runner are made to fail on anything CFS-like, and the first full run
    is stubbed (no analysis)."""
    import peb_autosize as A
    job = tmp_path / "JOB"
    (job / "secondary").mkdir(parents=True)
    shutil.copy(os.path.join(HERE, "fixtures", "peb_levers_mini", "cfg.py"), job / "cfg.py")
    (job / "secondary" / "secondary_is801.py").write_text("raise SystemExit('the CFS script was executed')\n")
    calls = []

    def no_cfs(args, *a, **k):
        calls.append(args)
        raise AssertionError("child process started: %r" % (args,))
    monkeypatch.setattr(subprocess, "run", no_cfs)
    monkeypatch.setattr(subprocess, "Popen", no_cfs)
    monkeypatch.setattr(A, "run_child", no_cfs)
    monkeypatch.setattr(A, "full_run", lambda *a, **k: {"ok_run": False, "exception": "stub: no analysis"})
    spec = {"job": "JOB", "members": {"COL_T": {"group": "column"}, "RAF_T": {"group": "rafter"},
                                      "RAF_P": {"group": "rafter"}},
            "links": [["COL_T.D1", "RAF_T.D0"], ["RAF_T.D1", "RAF_P.D"]],
            "fab": {"D_min": 200.0, "D_max": 800.0, "bf_min": 120.0, "bf_max": 300.0, "tw_min": 4.0},
            "knee_column": "COL_T", "splice_faces": {"apex": ["RAF_P", 1.0]}, "base_consts": ["COL_T"],
            "frame_line": 1, "base": "pinned", "seismic": {"zone": "II", "I": 1.0, "R_consts": {}, "route": "OMRF"},
            "secondary": {"script": "secondary/secondary_is801.py",
                          "consts": {"purlin": "PURLIN", "girt": "GIRT", "fy": "FY"}, "span_mm": 7500.0}}
    r = A.autosize(str(job), spec, {"purlins": "thin_G350", "purlin_free_flange": "sheeting_braced"},
                   str(tmp_path / "work"), name="v", cfs_root=str(tmp_path / "no_cfs"), resize_secondary=True,
                   secondary_cache={}, free_flange=True, extra_pv=0.15, log_fn=lambda *a: None)
    assert calls == []
    assert r["secondary"]["design"].startswith("by others") and r["best"] is None
    assert not (tmp_path / "work" / "v" / "run" / "_secondary_worker.py").exists()

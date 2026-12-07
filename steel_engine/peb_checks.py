"""peb_checks.py -- PEB (2026-10): the checks that belong to the stepped tapered-member model (docs/PEB_TAPERED_SCOPE.md).

  * splice_records   bolted end-plate rafter splices and the apex joint (cfg['connections']['rafter_splice']):
                     moment by IS 800 10.3.5 / 10.4.7 (end plate + prying, india_connections.end_plate_moment_capacity),
                     shear by HSFG slip 10.4.3 at ultimate (gamma_mf 1.25), 12.4.1 HSFG gate, 12.4.2 CJP gate for the
                     flange / web-to-end-plate welds (owner ruling D-T6: the connection welds).  Design moment:
                     apex = 1.2 Mp of the face section (owner ruling D-T7); rafter splice = the factored moment at the
                     splice, x 1.80 with the IS 18168 6.5 location rule (>= 3 db from the column face) where IS 18168
                     applies (SMRF, route B of D-T2).
  * flange_brace_records   IS 800 8.3.2: each inner-flange restraint resists max(2.5 % of the maximum compression
                     flange force / number of restraints, 1 % of it); the fly-brace angle is a single angle loaded
                     through one leg (7.5.1.2) at the declared inclination (cfg['flange_braces']['members']).
  * frame_stability  IS 800 4.6.2(b): elastic buckling load factor of the stepped model by a rational analysis --
                     lambda_cr = AF / (AF - 1) with AF the second-order / first-order sway ratio of each frame under the
                     factored gravity set with a small lateral perturbation; B-2.1 (lambda_cr > 5).
  * tonnage          steel take-off of the analysis model by group (primary / bracing / crane / canopy), plus the
                     connection plates -> kg and kg/m2 of plan area (the designed steel); the purlins and girts
                     (cfg['peb_secondary'], design by others since 2026-12) are a separate nominal line
                     'secondary - by others (nominal)', outside the designed total.
Units N, mm, MPa.
"""
from __future__ import annotations

import math

import sections as S

SRC = "steel_engine/peb_checks.py"


def _row(name, value, limit, *, clause, cite, dc=None, ok=None, gate=False, **extra):
    if dc is None and value is not None and limit not in (None, 0):
        dc = abs(float(value)) / float(limit)
    if ok is None and dc is not None:
        ok = dc <= 1.0
    r = {"name": name, "value": value, "limit": limit, "dc": dc, "ok": ok, "clause": clause, "cite": cite,
         "source": SRC}
    if gate:
        r["gate"] = True
    if ok is None:
        r["found"] = False
    r.update(extra)
    return r


def _fy_plate(sec, cfg):
    import india_is800 as I8
    p = S.props(sec)
    g = (cfg or {}).get("steel_grade")
    m = I8.material_for_section(p, g)
    # engine checks fix C (2026-11): no grade declared -> the IS 2062 Table 3 E250 band of the section's governing
    # thickness (was 250 MPa whatever the thickness)
    return m.get("fy_MPa") or I8.fy_is2062("E250", I8.governing_thickness_mm(p) or 1.0)


def _stiffener_fy(sp, cfg, what, t_key="t_mm", fy_key="fy_MPa", grade_key="grade"):
    """fy of a declared stiffener / doubler plate (engine checks fix C, 2026-11): the declared fy capped at the
    IS 2062:2025 Table 3 band of its grade for its thickness, or the band value when no fy is declared
    (india_connections.plate_fy_band; grade: its own, else cfg['plate_grade'], else E250)."""
    import india_connections as C
    sp = sp or {}
    return C.plate_fy_band(sp.get(t_key), sp.get(grade_key) or (cfg or {}).get("plate_grade"), fy_MPa=sp.get(fy_key),
                           job_grade=(cfg or {}).get("steel_grade"), what=what)[0]


def column_web_strip_fy(pcol, fy_col, t_dbl, cfg):
    """Review finding 5 (2026-11-06): the fy of a column web strip with a web doubler, thickness-weighted -- the web at
    the column fy, the doubler at its own IS 2062:2025 band (cfg['plate_grade'], else E250: _stiffener_fy)."""
    t_dbl = float(t_dbl or 0.0)
    tw = float(pcol["tw"])
    if t_dbl <= 0.0:
        return fy_col
    fy_d = float(_stiffener_fy({"t_mm": t_dbl}, cfg, "column web doubler"))
    return (tw * float(fy_col) + t_dbl * fy_d) / (tw + t_dbl)


def _mp(sec, cfg):
    p = S.props(sec)
    return p["Zx"] * _fy_plate(sec, cfg)


def _spec(cfg, kind, secs):
    """The declared cfg['connections']['rafter_splice'] spec of a joint: a key naming one of its sections first (e.g.
    the gable-line apex), then the joint kind ('apex' / 'rafter_splice' / 'canopy_root'), then 'default'."""
    sp = ((cfg or {}).get("connections") or {}).get("rafter_splice") or {}
    for k in list(secs) + [kind] + ["default"]:
        if k in sp and isinstance(sp[k], dict):
            return dict(sp[k]), k
    return None, None


def end_plate_geometry_limits(ep, sec, spec=None, cfg=None):
    """The IS 800 10.4.7 strip geometry an extended end plate's declared rows, plate width and gauge allow (the rule
    the PEB golds' bolted_end_plate helper and peb_autosize.ep_dict apply):
      be <= the row pitch (the closest two rows on the same side of a flange) and <= b/2;
      le <= the side edge distance (b - g)/2 (10.4.7: the end distance bounds le);
      lv >= the bolt centre to the weld toe, the larger of (row 1 distance from the flange centre - tf/2 - weld) and
            (g/2 - tw/2 - weld);
      web_fy <= the web strip fy: the member web at the member's IS 2062 band and a web doubler (web_t_mm - tw) at
            its own band (E250 unless declared), thickness-weighted.
    b = spec['plate_b_mm'] (else the flange width + 2 x 25, as peb_outputs draws it); g = spec['gauge_mm'] (else 120
    for M30 and above, 110 below); weld = ep['weld_mm'] / spec['end_plate_weld_mm'] (else 8, as the helper).
    Returns the limits and the inputs used."""
    import india_connections as C
    spec = spec or {}
    p = S.props(sec)
    hf = float(ep.get("hf_mm") or (float(p["d"]) - float(p["tf"])))
    hs = [float(r["h_mm"]) for r in (ep.get("rows") or [])]
    out = sorted(h for h in hs if h > hf)
    inn = sorted((h for h in hs if h < hf), reverse=True)
    gaps = [b_ - a_ for grp in (out, sorted(inn)) for a_, b_ in zip(grp, grp[1:]) if b_ - a_ > 1e-6]
    b_plate = float(spec.get("plate_b_mm") or ep.get("plate_b_mm") or (float(p["bf"]) + 50.0))
    d_b = float(ep.get("d_mm") or 0.0)
    g = float(spec.get("gauge_mm") or ep.get("gauge_mm") or (120.0 if d_b >= 30 else 110.0))
    weld = float(ep.get("weld_mm") or spec.get("end_plate_weld_mm") or 8.0)
    ext = min([h - hf for h in out] + [hf - h for h in inn]) if (out or inn) else None
    lims = {"plate_b_mm": b_plate, "gauge_mm": g, "weld_mm": weld,
            "be_mm": min([b_plate / 2.0] + ([min(gaps)] if gaps else [])),
            "le_mm": max((b_plate - g) / 2.0, 0.0),
            "lv_mm": max(((ext - float(p["tf"]) / 2.0 - weld) if ext is not None else 0.0),
                         g / 2.0 - float(p["tw"]) / 2.0 - weld)}
    if ep.get("web_t_mm") and ep.get("web_fy_MPa"):
        tw = float(p["tw"])
        dbl = max(float(ep["web_t_mm"]) - tw, 0.0)
        fy_m = float(_fy_plate(sec, cfg))
        fy_d = (float(C.plate_fy_band(dbl, spec.get("doubler_grade") or "E250", what="end-plate web doubler")[0])
                if dbl > 0.0 else fy_m)
        lims["web_fy_MPa"] = (tw * fy_m + dbl * fy_d) / (tw + dbl)
    return lims


def checked_end_plate(ep, sec, spec=None, cfg=None, what="end plate"):
    """A declared end plate checked against the strip geometry its rows, plate width and gauge allow
    (end_plate_geometry_limits; engine fix 2026-12, the warehouse1 review: a typed be 120 over a 90 mm row pitch, lv
    42 carried a knee at D/C 0.95 that is 1.29 on its own geometry).  be or le larger, or lv smaller, than
    the geometry gives are replaced by the derived value (the check is then made on the joint as detailed).  A web
    strip fy above the thickness-weighted IS 2062 band of the member web and its doubler is reported, not replaced:
    the doubler grade is often undeclared (E250 assumed) and the PEB golds take the member fy for the whole strip.
    Returns (ep used, notes); each note names the joint and the typed and derived values.  A typed value on the safe
    side is kept."""
    if not ep or not ep.get("rows"):
        return ep, []
    lims = end_plate_geometry_limits(ep, sec, spec, cfg)
    used, changed = dict(ep), []
    for k, worse in (("be_mm", min), ("le_mm", min), ("lv_mm", max)):
        if ep.get(k) is None:
            continue
        typed, lim = float(ep[k]), float(lims[k])
        v = worse(typed, lim)
        if abs(v - typed) > 0.05:
            used[k] = round(v, 1)
            changed.append("%s %g -> %.1f" % (k, typed, v))
    notes = []
    if changed:
        notes.append("%s (%s): declared end-plate strip geometry more favourable than its rows, plate width %.0f mm "
                     "and gauge %.0f mm allow -- checked with the derived values (%s; IS 800 10.4.7: be <= the row "
                     "pitch and b/2, le <= the edge distance (b - g)/2, lv = bolt centre to the weld toe)"
                     % (what, sec, lims["plate_b_mm"], lims["gauge_mm"], ", ".join(changed)))
    if lims.get("web_fy_MPa") is not None and ep.get("web_fy_MPa") is not None \
            and float(ep["web_fy_MPa"]) > float(lims["web_fy_MPa"]) + 0.5:
        dbl = float(ep.get("web_t_mm") or 0.0) - float(S.props(sec)["tw"])
        what_web = ("the member web and a %.1f mm doubler at %s are %.1f MPa thickness-weighted"
                    % (dbl, (spec or {}).get("doubler_grade") or "E250 (grade not declared)", float(lims["web_fy_MPa"]))
                    if dbl > 0.05 else "the member web is %.1f MPa for its thickness" % float(lims["web_fy_MPa"]))
        notes.append("%s (%s): web strip fy %g MPa declared; %s (IS 2062 Table 3) -- informative, the declared value "
                     "is used; EOR to confirm the web / doubler grade" % (what, sec, float(ep["web_fy_MPa"]), what_web))
    return (used if changed else ep), notes


def end_plate_section(ep, secs, default=None):
    """The section of a joint an end plate is built on: the one whose d - tf is the plate's declared hf_mm (else
    default, the smaller section)."""
    hf = ep.get("hf_mm")
    if hf:
        for s_ in secs:
            if s_:
                p = S.props(s_)
                if abs(float(p["d"]) - float(p["tf"]) - float(hf)) < 0.5:
                    return s_
    return default


def column_flange_strip(ep, pcol, gauge=None):
    """The column flange as the other T-stub flange of an end plate's bolts: the strip the end plate's rows give,
    bounded by the column flange itself -- be <= bf_c/2, le <= (bf_c - g)/2 (engine fix 2026-12)."""
    e = dict(ep)
    g = float(gauge or (120.0 if float(ep.get("d_mm") or 0.0) >= 30 else 110.0))
    bf = float(pcol["bf"])
    if e.get("be_mm") is not None:
        e["be_mm"] = min(float(e["be_mm"]), bf / 2.0)
    if e.get("le_mm") is not None:
        e["le_mm"] = min(float(e["le_mm"]), max((bf - g) / 2.0, 0.0))
    return e


def end_plate_layout(ep, sec, symmetric=False, tol_mm=30.0):
    """Bolt rows of a declared end plate: ep['rows'] are the tension rows for one sign of moment, lever arms h from the
    compression-flange centre.  symmetric=True: the same pattern mirrored about mid-depth for the other sign (rows that
    coincide within tol_mm are one row).  Returns {'rows_mm' (all bolt rows, from the bottom flange centre), 'n_bolts'
    (tension / flange bolts, both signs), 'reverse_rows' (lever arms for the opposite sign)}."""
    p = S.props(sec)
    hf = float(p["d"]) - float(p["tf"])
    rows = [(float(r["h_mm"]), int(r.get("n_pairs") or 1)) for r in (ep.get("rows") or [])]
    pos = list(rows)
    if symmetric:
        for h, n in rows:
            hm = hf - h
            if not any(abs(hm - q) <= tol_mm for q, _n in pos):
                pos.append((hm, n))
    rev = [{"h_mm": hf - q, "n_pairs": n} for q, n in pos if hf - q > 0.0]
    return {"rows_mm": sorted(q for q, _n in pos), "n_bolts": sum(2 * n for _q, n in pos), "reverse_rows": rev,
            "hf_mm": hf}


def end_plate_capacity(ep, cfg=None, rows=None):
    """india_connections.end_plate_moment_capacity of a declared end plate (optionally with other rows)."""
    import india_connections as C
    e = dict(ep)
    if rows is not None:
        e["rows"] = rows
    e.setdefault("plate_grade", (cfg or {}).get("plate_grade"))
    e.setdefault("job_steel_grade", (cfg or {}).get("steel_grade"))
    return C.end_plate_moment_capacity(**e)


def _signed_node_moments(reg, envt, nd):
    """Per element end framing into nd: {combo: M} with that end's own sign convention (consistent across combos)."""
    out = []
    for t, (kind, sec, n1, n2) in reg.items():
        if kind != "beam" or nd not in (n1, n2):
            continue
        end = "i" if nd == n1 else "j"
        ms = {}
        for lab, r in (envt[t].get("records") or {}).items():
            r = list(r) + [0.0] * 13
            ms[lab] = r[4] if end == "i" else r[5]
        if ms:
            out.append(ms)
    return out


def reverse_demand(reg, envt, nd):
    """The largest moment of the sign opposite to the governing one at node nd (N-mm, >= 0) and its combination."""
    best, lab_b = 0.0, None
    for ms in _signed_node_moments(reg, envt, nd):
        lab_g = max(ms, key=lambda l: abs(ms[l]))
        sg = 1.0 if ms[lab_g] >= 0 else -1.0
        for l, m in ms.items():
            if m * sg < 0 and abs(m) > best:
                best, lab_b = abs(m), l
    return best, lab_b


def _node_forces(reg, envt, nd):
    """{combo: (M, V, N)} at node nd: the largest |M| of the elements framing in at that end (concurrent V, N)."""
    out = {}
    for t, (kind, sec, n1, n2) in reg.items():
        if kind != "beam" or nd not in (n1, n2):
            continue
        end = "i" if nd == n1 else "j"
        for lab, r in (envt[t].get("records") or {}).items():
            r = list(r) + [0.0] * 13
            M = r[4] if end == "i" else r[5]
            V, N = r[9] or r[3], r[0]
            cur = out.get(lab)
            if cur is None or abs(M) > abs(cur[0]):
                out[lab] = (M, V, N)
    return out


def splice_records(cfg, peb, reg, envt, s12_cfg=None, system=None):
    """Connection records (pkg['connections'] format) for every PEB rafter splice and apex joint."""
    import india_connections as C
    import india_is800_s12 as S12
    import peb_levers as _PL                     # PEB-LEVERS: joint_demand switch
    recs = []
    is18 = _is18_smf(cfg, s12_cfg, system)
    for nd, spl in sorted((peb.get("splices") or {}).items()):
        kind = spl.get("kind")
        if kind not in ("apex", "rafter_splice", "canopy_root"):
            continue
        secs = [spl.get("sec_left"), spl.get("sec_right")]
        sec_min = min(secs, key=lambda s_: _mp(s_, cfg))
        Mp = _mp(sec_min, cfg)
        f = _node_forces(reg, envt, nd)
        if f:
            lab_m = max(f, key=lambda l: abs(f[l][0]))
            M_an = abs(f[lab_m][0])
            V_an = max(abs(v[1]) for v in f.values())
            N_an = max(abs(v[2]) for v in f.values())
        else:
            lab_m, M_an, V_an, N_an = None, 0.0, 0.0, 0.0
        rows, notes = [], []
        if kind == "canopy_root":
            Mdem = M_an
            basis = ("cantilever canopy beam root: the factored root moment (%s); not part of the moment frame"
                     % lab_m)
            clause_m = "IS 800:2007 10.3.5 / 10.4.7 (end plate in bending, bolt tension with prying)"
        elif spl.get("gravity"):
            Mdem = M_an
            basis = ("gravity (post-and-beam) frame line: the factored moment at the joint (%s); not part of the "
                     "moment frame, D-T7 does not apply" % lab_m)
            clause_m = "IS 800:2007 10.3.5 / 10.4.7 (end plate in bending, bolt tension with prying)"
        elif kind == "apex":
            Mdem = max(1.2 * Mp, (1.8 if is18 else 1.0) * M_an)
            basis = ("owner ruling D-T7: apex joint for 1.2 Mp of the section at the joint face (%s, Mp %.1f kN-m); "
                     "analysis %.1f kN-m (%s)%s" % (sec_min, Mp / 1e6, M_an / 1e6, lab_m,
                                                  "; IS 18168 6.5: >= 1.80 x the analysis moment" if is18 else ""))
            clause_m = "IS 800:2007 12.10.2.1 / 12.11.2.1 (by owner ruling D-T7) + 10.3.5 / 10.4.7" + \
                ("; IS 18168:2023 6.5" if is18 else "")
            # PEB-LEVERS: joint_demand 'deliverable' (OMF route A only; peb_levers.joint_demand)
            _Md, _bas, _on = _PL.joint_demand(cfg, Mp, M_an, is18=is18, system=system)
            if _on:
                Mdem = max(_Md, M_an)
                basis = _bas + " (apex, %s, %s)" % (sec_min, lab_m)
                clause_m = "IS 800:2007 12.10.2.1 (deliverable moment) + 10.3.5 / 10.4.7"
            # PEB-LEVERS: end
        elif is18:
            Mdem = 1.8 * M_an
            basis = "IS 18168:2023 6.5: design strength >= 1.80 x the required strength (%.1f kN-m, %s)" % (M_an / 1e6, lab_m)
            clause_m = "IS 18168:2023 6.5 + IS 800:2007 10.3.5 / 10.4.7"
        else:
            Mdem = M_an
            basis = "factored moment at the splice (%s)" % lab_m
            clause_m = "IS 800:2007 10.3.5 / 10.4.7 (end plate in bending, bolt tension with prying)"
        sp, key = _spec(cfg, kind, secs)
        if not sp:
            rows.append(_row("end-plate %s" % kind, Mdem, None, clause=clause_m, cite=basis, ok=None,
                             reason="cfg['connections']['rafter_splice'] not declared for %s / %s" % (kind, secs)))
        else:
            jn = {"apex": "apex joint", "canopy_root": "canopy beam root"}.get(kind, "rafter splice")
            # engine fix 2026-12: the strip geometry its rows, plate width and gauge allow (checked_end_plate)
            ep0 = dict(sp.get("end_plate") or {})
            ep, geo_notes = checked_end_plate(ep0, end_plate_section(ep0, secs, sec_min), sp, cfg, jn)
            notes.extend(geo_notes)
            ep.setdefault("plate_grade", sp.get("plate_grade") or cfg.get("plate_grade"))
            ep.setdefault("job_steel_grade", cfg.get("steel_grade"))
            r = C.end_plate_moment_capacity(**ep)
            cap = r.get("capacity_Nmm")
            rows.append(_row("end-plate moment (%s)" % jn, Mdem, cap,
                             clause=clause_m, cite=basis + "; capacity: " + str(r.get("cite")) +
                             "".join("; " + n_ for n_ in geo_notes),
                             governing_mode=r.get("governing"),
                             Te_per_bolt_N=r.get("Te_per_bolt_N"), Q_per_bolt_N=r.get("Q_per_bolt_N")))
            # moment reversal (wind uplift / seismic): the opposite sign with the bolts actually declared
            sym = bool(sp.get("symmetric"))
            lay = end_plate_layout(sp.get("end_plate") or {}, sec_min, symmetric=sym)
            M_rev, lab_rev = reverse_demand(reg, envt, nd)
            if kind == "apex" and not spl.get("gravity"):
                Mdem_r = max(1.2 * Mp, (1.8 if is18 else 1.0) * M_rev)
                basis_r = "D-T7: 1.2 Mp in either sign; analysis reverse %.1f kN-m (%s)%s" % (
                    M_rev / 1e6, lab_rev, " x 1.80 (IS 18168 6.5)" if is18 else "")
                # PEB-LEVERS: joint_demand 'deliverable' in the reverse sign (the reverse analysis moment)
                _Mr, _br, _on = _PL.joint_demand(cfg, Mp, M_rev, is18=is18, system=system)
                if _on:
                    Mdem_r, basis_r = max(_Mr, M_rev), _br + " (reverse sign, %s)" % lab_rev
                # PEB-LEVERS: end
            elif is18 and kind == "rafter_splice":
                Mdem_r = 1.8 * M_rev
                basis_r = "IS 18168 6.5: 1.80 x the reverse required strength %.1f kN-m (%s)" % (M_rev / 1e6, lab_rev)
            else:
                Mdem_r = M_rev
                basis_r = "reverse factored moment %.1f kN-m (%s)" % (M_rev / 1e6, lab_rev)
            if sym:
                cap_r = cap
                cite_r = "symmetric bolt pattern (declared): the same rows at the other flange, %d bolts" % lay["n_bolts"]
            else:
                rr = end_plate_capacity(ep, cfg, rows=lay["reverse_rows"]) if lay["reverse_rows"] else {}
                cap_r = rr.get("capacity_Nmm") or 0.0
                cite_r = ("one-sided bolt pattern: the declared rows measured from the other flange (%s mm)"
                          % [round(x["h_mm"]) for x in lay["reverse_rows"]])
            rows.append(_row("end-plate moment, reverse sign (%s)" % jn, Mdem_r, cap_r if cap_r else None,
                             clause=clause_m, cite=basis_r + "; " + cite_r,
                             **({} if cap_r else ({"dc": 99.0, "ok": False,
                                                   "reason": "no bolt row on the tension side for the reverse sign"}
                                                  if Mdem_r > 0 else {"dc": 0.0, "ok": True}))))
            if sp.get("column_section"):
                # a joint bolted to a column flange (the canopy-beam root): the column flange is the other T-stub
                # flange the bolts pull on (IS 800 10.4.7 / 8.2.1.2), the same rows, both signs
                csec_ = sp["column_section"]
                pcol = S.props(csec_)
                t_cf = float(sp.get("column_flange_t_mm") or pcol["tf"])
                g_cf = sp.get("gauge_mm")
                lv_cf = float((float(g_cf) / 2.0 - pcol["tw"] / 2.0 - 8.0) if g_cf else ep.get("lv_mm"))
                grade_c = (sp.get("column_flange_grade") or (cfg.get("grade_by_section") or {}).get(csec_)
                           or cfg.get("steel_grade"))
                cf = dict(column_flange_strip(ep, pcol, g_cf), t_plate_mm=t_cf, fy_plate_MPa=_fy_plate(csec_, cfg),
                          lv_mm=lv_cf,
                          plate_grade=grade_c, web_t_mm=float(pcol["tw"]) + float(sp.get("column_web_doubler_mm") or 0.0),
                          web_fy_MPa=column_web_strip_fy(pcol, _fy_plate(csec_, cfg), sp.get("column_web_doubler_mm"),
                                                         cfg), hf_mm=lay["hf_mm"])
                caps_cf = [(end_plate_capacity(cf, cfg) or {}).get("capacity_Nmm")]
                if not sym and lay["reverse_rows"]:
                    caps_cf.append((end_plate_capacity(cf, cfg, rows=lay["reverse_rows"]) or {}).get("capacity_Nmm"))
                caps_cf = [c_ for c_ in caps_cf if c_]
                rows.append(_row("column flange at the end-plate bolt rows (T-stub flange, both signs)",
                                 max(Mdem, Mdem_r), min(caps_cf) if caps_cf else None,
                                 clause="IS 800:2007 10.4.7 (prying) / 8.2.1.2 (column flange strip)",
                                 cite="column %s flange %.0f mm (%s), lv %.1f mm, the end-plate rows and %d M%d %s"
                                      % (csec_, t_cf, grade_c, lv_cf, lay["n_bolts"], int(ep.get("d_mm") or 0),
                                         ep.get("grade"))))
            notes.append("bolts: %d M%d %s tension / flange bolts (%s) + %d shear bolts" % (
                lay["n_bolts"], int(ep.get("d_mm") or 0), ep.get("grade"), "symmetric" if sym else "one-sided",
                int((sp.get("shear_bolts") or {}).get("n_bolts") or 0)))
            sb = sp.get("shear_bolts") or {}
            if sb:
                one = C.hsfg_slip_capacity(sb.get("d_mm"), sb.get("grade", "8.8"), mu_f=sb.get("mu_f"),
                                           surface=sb.get("surface"), n_e=sb.get("n_e", 1))
                Vcap = (one.get("Vdsf_N") or 0.0) * int(sb.get("n_bolts") or 0) or None
                Vdem = V_an * (1.8 if (is18 and kind == "rafter_splice") else 1.0)
                rows.append(_row("bolt slip in shear (%d M%d %s HSFG, ultimate)" % (int(sb.get("n_bolts") or 0),
                                                                                   int(sb.get("d_mm") or 0),
                                                                                   sb.get("grade", "8.8")),
                                 Vdem, Vcap, clause="IS 800:2007 10.4.3 (gamma_mf 1.25)", cite=one.get("cite")))
            else:
                rows.append(_row("bolt shear", V_an, None, clause="IS 800:2007 10.4.3", cite="shear bolts", ok=None,
                                 reason="rafter_splice shear_bolts not declared"))
            g1 = C.hsfg_gate(sp.get("bolt_type") or ep.get("bolt_type"))
            rows.append(dict(_row("12.4.1 bolt type", None, None, clause=g1["clause"], cite=g1["cite"], ok=g1["ok"],
                                  gate=True)))
            g2 = C.cjp_weld_gate(sp.get("weld_type"), location="splice_end_plate")  # not a column splice
            if "splice" in str(g2.get("clause")):
                g2 = C.cjp_weld_gate(sp.get("weld_type"), location="beam_column")
            rows.append(dict(_row("12.4.2 flange / web to end-plate welds (owner ruling D-T6: connection welds)", None,
                                  None, clause=g2["clause"], cite=g2["cite"], ok=g2["ok"], gate=True)))
        if is18 and kind == "rafter_splice":
            db = max(S.props(s_)["d"] for s_ in secs)
            d_face = spl.get("col_face_dist_mm")
            if d_face is None:
                d_face = float(spl.get("dist_from_eave_mm") or 0.0) - float(spl.get("col_half_depth_mm") or 0.0)
            rows.append(_row("IS 18168 6.5 splice location (>= 3 db from the column face)", 3.0 * db, d_face,
                             clause="IS 18168:2023 6.5", cite="splice at %.0f mm plan from the column face, db %.0f mm"
                                                              % (d_face, db), dc=3.0 * db / d_face if d_face > 0 else 99.0,
                             sense=">="))
        strength = [r_ for r_ in rows if isinstance(r_.get("dc"), (int, float)) and not r_.get("gate")]
        gov = max(strength, key=lambda r_: r_["dc"]) if strength else None
        if any(r_.get("ok") is None for r_ in rows):
            DC = None
        else:
            DC = gov["dc"] if gov else None
        recs.append({"id": "conn-peb-splice-%d" % nd, "type": "PEB %s (bolted extended end plate, HSFG)" % (
                        {"apex": "apex joint", "canopy_root": "canopy beam root"}.get(kind, "rafter splice")),
                     "section": "/".join(secs), "node": nd, "chain": spl.get("chain"),
                     "demand": {"M_design_Nmm": round(Mdem, 1), "M_analysis_Nmm": round(M_an, 1),
                                "V_N": round(V_an, 1), "N_N": round(N_an, 1), "combo": lab_m, "basis": basis},
                     "inputs": {"V_N": round(V_an, 1), "spec_key": key},
                     "design_basis": "PEB stepped model (peb_checks.splice_records); declared geometry in "
                                     "cfg['connections']['rafter_splice']",
                     "checks": rows, "DC": DC, "governing_check": gov.get("name") if gov else None,
                     "clause": gov.get("clause") if gov else None, "limit_state": "IS 800:2007 10 / 12.4",
                     "cited": gov.get("clause") if gov else None, "notes": notes})
    return recs


# ------------------------------------------------------------------------------------------- flange braces
def flange_brace_records(cfg, peb, reg, envt):
    """IS 800 8.3.2 restraint force and the fly-brace angle check, per member chain (rafters and columns)."""
    import india_is800 as I8
    fb = (cfg or {}).get("flange_braces") or {}
    mem = fb.get("members") or {}
    out = []
    if not fb:
        return out
    for kind in ("rafter", "column"):
        spec = mem.get(kind) or mem.get("default")
        lst = (fb.get(kind) or {}).get("fly_braces_mm") or []
        if not lst:
            continue
        # maximum compression flange force over the chains of this kind: M / (d - tf) + N / 2
        Ff, where = 0.0, None
        for t, e in (peb.get("elements") or {}).items():
            m = (peb.get("members") or {}).get(e["member"]) or {}
            if m.get("kind") != kind or t not in envt:
                continue
            for end, sec_e in (("i", e["sec_i"]), ("j", e["sec_j"])):
                p = S.props(sec_e)
                for lab, r in (envt[t].get("records") or {}).items():
                    r = list(r) + [0.0] * 13
                    M = abs(r[4] if end == "i" else r[5])
                    F = M / (p["d"] - p["tf"]) + max(-r[0], 0.0) * (p["bf"] * p["tf"]) / p["A"]
                    if F > Ff:
                        Ff, where = F, (t, end, sec_e, lab)
        n_r = max(len(lst), 1)
        F_point = max(0.025 * Ff / n_r, 0.01 * Ff)
        rows = [_row("restraint force per point: max(2.5 %% Ff,max / n, 1 %% Ff,max)", F_point, None,
                     clause="IS 800:2007 8.3.2", cite="2.5 percent of the maximum force in the compression flange "
                                                      "divided equally between the %d restraint points; each point "
                                                      ">= 1 percent (Ff,max = %.1f kN at element %s %s)"
                                                      % (n_r, Ff / 1e3, where[0] if where else "-",
                                                         where[1] if where else ""),
                     ok=True, gate=True, Ff_max_N=Ff)]
        if not spec:
            rows.append(_row("fly-brace member", F_point, None, clause="IS 800:2007 7.5.1.2", cite="fly brace", ok=None,
                             reason="cfg['flange_braces']['members']['%s'] not declared" % kind))
        else:
            sec = spec["section"]
            ang = math.radians(float(spec.get("angle_deg", 45.0)))
            Lb = float(spec["L_mm"])
            P = F_point / math.cos(ang)
            # fix C: the angle's own IS 2062 band (its leg thickness), the declared fy capped at it
            fy = float(_stiffener_fy(dict(spec, t_mm=S.props(sec).get("tw")), cfg, "fly brace %s" % sec))
            r7 = I8.single_angle_7_5_1_2(sec, fy, Lb, n_bolts=int(spec.get("n_bolts", 1)),
                                         fixity=spec.get("fixity", "hinged"))
            rows.append(_row("fly brace %s (single angle, one leg, %d bolt(s)) in compression" % (
                sec, int(spec.get("n_bolts", 1))), P, r7.get("Pd_N"), clause="IS 800:2007 7.5.1.2 / 7.1.2",
                cite="axial = restraint force / cos %.0f deg; L = %.0f mm; %s" % (math.degrees(ang), Lb, r7.get("cite")),
                lambda_e=r7.get("lambda")))
            klr = r7.get("KL_over_r") or 0.0
            rows.append(_row("fly brace slenderness KL/r", klr, 180.0, clause="IS 800:2007 Table 3 (i)",
                             cite="compression member KL/r <= 180"))
            bolt = spec.get("bolt")
            if bolt:
                import india_connections as C
                one = C.bolt_capacity_is800(bolt["d_mm"], bolt.get("grade", "4.6"), nn=1, ns=0,
                                            t_mm=bolt.get("t_mm"), fu_plate_MPa=bolt.get("fu_plate_MPa", 410.0),
                                            e_mm=bolt.get("e_mm"), p_mm=bolt.get("p_mm", 60.0),
                                            d0_mm=bolt.get("d0_mm"))
                Vd = min(v for v in (one.get("Vdsb_N"), one.get("Vdpb_N")) if v) if one.get("found", True) else None
                rows.append(_row("fly-brace bolt (M%d %s) shear / bearing" % (bolt["d_mm"], bolt.get("grade", "4.6")),
                                 P, Vd, clause="IS 800:2007 10.3.3 / 10.3.4", cite=one.get("cite")))
        strength = [r_ for r_ in rows if isinstance(r_.get("dc"), (int, float)) and not r_.get("gate")]
        gov = max(strength, key=lambda r_: r_["dc"]) if strength else None
        DC = None if any(r_.get("ok") is None for r_ in rows) else (gov["dc"] if gov else None)
        out.append({"id": "conn-peb-flange-brace-%s" % kind, "type": "PEB flange (fly) braces on the %ss" % kind,
                    "section": (spec or {}).get("section"), "demand": {"F_point_N": round(F_point, 1),
                                                                       "Ff_max_N": round(Ff, 1), "n_points": n_r},
                    "inputs": {"positions_mm": lst}, "checks": rows, "DC": DC,
                    "governing_check": gov.get("name") if gov else None, "clause": gov.get("clause") if gov else None,
                    "design_basis": "IS 800:2007 8.3.2 restraint force; 7.5.1.2 single angle",
                    "limit_state": "IS 800:2007 8.3.2 / 7.5", "cited": "IS 800:2007 8.3.2", "notes": []})
    return out


# ------------------------------------------------------------------------------------------- IS 18168 6.2
IS18168_6_2_CITE = ("IS 18168:2023 6.2: Lb/ry shall not exceed 25 for a distance of 2 db from the end of the beam to "
                    "column connection; Lb/ry for the remaining portion of the beam shall not exceed 0.10 E/(Ry fy)")


def is18168_6_2_records(cfg, system=None, s12_cfg=None):
    """First wave item 6: IS 18168:2023 6.2 lateral bracing of the SMRF rafters (route B).  A PEB rafter is braced at
    both flanges where a fly brace meets the inner flange (the purlin holds the outer flange there), so Lb is the
    fly-brace spacing along the slope; ry is the smaller of the sections in the bay; db is the rafter depth at the
    knee.  Bays overlapping 2 db from a knee (eave column face) use Lb/ry <= 25, the others 0.10 E / (Ry fy).
    One record: the governing rafter line's rows."""
    if not _is18_smf(cfg, s12_cfg, system):
        return []
    import peb_build as PB
    import india_is800_s12 as S12
    reg = PB._REG
    fb = (cfg or {}).get("flange_braces") or {}
    rb = fb.get("rafter") or {}
    fly_decl = rb.get("fly_braces_mm") or []
    E_ = 2.0e5
    best = None
    for key, ln in (reg.get("rafter_lines") or {}).items():
        els = [(t, e) for t, e in reg["elements"].items()
               if (reg["members"].get(e["member"]) or {}).get("kind") == "rafter"
               and (reg["members"][e["member"]].get("plane"), reg["members"][e["member"]].get("line")) == key
               and not PB.is_gravity(t)]
        if not els:
            continue
        lo, hi, sf = ln["lo"], ln["hi"], float(ln.get("slope_factor") or 1.0)
        pts = set([lo, hi, ln["ridge"]])
        for d in fly_decl:
            for a in (lo + float(d), hi - float(d)):
                if lo - 1 <= a <= hi + 1:
                    pts.add(a)
        pts |= {a for a, nd in zip(ln["a_mm"], ln["nodes"]) if nd in ln["supports"]}
        pts = sorted(pts)

        def secs_in(p0, p1):
            out_ = []
            for t, e in els:
                a0, a1 = sorted(e["pos_mm"])
                if a1 > p0 + 1e-6 and a0 < p1 - 1e-6:
                    out_ += [e["sec_i"], e["sec_j"]]
            return out_
        # rafter depth at each knee (the eave ends of the line)
        def depth_at(a):
            cand = []
            for t, e in els:
                a0, a1 = e["pos_mm"]
                if abs(a0 - a) < 1.0:
                    cand.append(e["sec_i"])
                if abs(a1 - a) < 1.0:
                    cand.append(e["sec_j"])
            return max([S.props(s_)["d"] for s_ in cand] or [0.0])
        db_lo, db_hi = depth_at(lo), depth_at(hi)

        def col_half_depth(a):
            # the beam end is the column face: half the column depth at its top (knee) at plan position a
            nd = next((n_ for a_, n_ in zip(ln["a_mm"], ln["nodes"]) if abs(a_ - a) < 1.0), None)
            best_ = 0.0
            for t_, e_ in reg["elements"].items():
                mm_ = reg["members"].get(e_["member"]) or {}
                if mm_.get("kind") != "column" or nd is None:
                    continue
                if mm_.get("node_end") == nd and abs(e_["s_mm"][1] - mm_.get("L_mm", e_["s_mm"][1])) < 1.0:
                    best_ = max(best_, 0.5 * S.props(e_["sec_j"])["d"])
            return best_
        face_lo, face_hi = lo + col_half_depth(lo), hi - col_half_depth(hi)
        rows = []
        for p0, p1 in zip(pts, pts[1:]):
            secs = secs_in(p0, p1)
            if not secs:
                continue
            ps = [S.props(s_) for s_ in secs]
            k_min = min(range(len(ps)), key=lambda i_: ps[i_]["ry"])
            ry_mm, sec_min = ps[k_min]["ry"], secs[k_min]
            fy = _fy_plate(sec_min, cfg)
            Ry, ry_note = S12._ry({"grade": ((cfg or {}).get("grade_by_section") or {}).get(sec_min)
                                   or (cfg or {}).get("steel_grade")}, ps[k_min])
            q0, q1 = max(p0, face_lo) if p0 <= lo + 1.0 else p0, min(p1, face_hi) if p1 >= hi - 1.0 else p1
            Lb = (q1 - q0) * sf                       # the end bays start at the column face (beam end)
            near = (p0 < face_lo + 2.0 * db_lo / sf - 1e-6 and db_lo > 0) or \
                   (p1 > face_hi - 2.0 * db_hi / sf + 1e-6 and db_hi > 0)
            lim = 25.0 if near else 0.10 * E_ / (Ry * fy)
            val = Lb / ry_mm
            rows.append(_row("rafter bay %.2f-%.2f m from the eave line (%s): Lb/ry, Lb = %.0f mm, ry = %.1f mm (%s)"
                             % ((p0 - lo) / 1000.0, (p1 - lo) / 1000.0,
                                "within 2 db of the knee" if near else "remaining portion", Lb, ry_mm, sec_min),
                             val, lim, clause="IS 18168:2023 6.2", cite=IS18168_6_2_CITE + (
                                 "" if near else "; Ry = %.2f (%s), fy = %.0f MPa" % (Ry, ry_note, fy)),
                             Lb_mm=round(Lb, 1), ry_mm=round(ry_mm, 2), zone="2db" if near else "remaining"))
        if rows:
            dc = max(r_["dc"] for r_ in rows)
            if best is None or dc > best[0]:
                best = (dc, key, rows)
    if not best:
        return []
    dc, key, rows = best
    gov = max(rows, key=lambda r_: r_["dc"])
    return [{"id": "peb-is18168-6.2-rafter-bracing", "type": "IS 18168 6.2 lateral bracing of the SMRF rafters",
             "section": "-", "demand": {}, "inputs": {"fly_braces_mm": fly_decl, "rafter_line": list(key)},
             "checks": rows, "DC": dc, "governing_check": gov["name"], "clause": "IS 18168:2023 6.2",
             "limit_state": "IS 18168:2023 6.2", "cited": "IS 18168:2023 6.2", "notes": [],
             "design_basis": "fly braces brace both flanges (purlin on the outer flange); governing rafter line shown"}]


# ------------------------------------------------------------------------------------------- frame stability
def frame_stability(cfg, fD=1.5, fL=1.5, ratio=0.005):
    """IS 800 4.6.2(b) rational elastic buckling load factor of the stepped model in each plan direction: on the
    P-Delta model, (A) a lateral perturbation H alone (no axial force: first-order sway d1), (B) the factored
    gravity set fD DL + fL LL (nodal) alone, (C) gravity + H; AF = (dC - dB) / dA at the eave (column-top) nodes and
    lambda_cr = AF / (AF - 1) (sway mode; every tapered column / rafter is 8 segments, so member P-delta is in)."""
    import openseespy.opensees as ops
    import engine3d as E
    out = {"method": "IS 800:2007 4.6.2(b) rational analysis: lambda_cr = AF / (AF - 1), AF = second-order / "
                     "first-order sway of the stepped P-Delta model under %.1fDL + %.1fLL with a %.1f %% lateral "
                     "perturbation (three solutions: H alone, gravity alone, gravity + H)" % (fD, fL, 100 * ratio),
           "cite": "IS 800:2007 4.6.1 / 4.6.2(b); Annex B-2.1"}

    def _solve(d, grav, lat):
        info = E.build(cfg, "PDelta")
        NF = info["NF"]
        ops.timeSeries("Linear", 1)
        ops.pattern("Plain", 1, 1)
        if grav:
            E._apply_nodal_gravity(cfg, info, fD, fL)
        if lat:
            for k in range(1, NF + 1):
                W = E.floor_w(cfg, k) * (fD + fL) / 2.0
                v = [0.0] * 6
                v[0 if d == "X" else 1] = ratio * W
                ops.load(E.mtag(k), *v)
        ops.constraints("Transformation"); ops.numberer("RCM"); ops.system("UmfPack")
        ops.test("NormDispIncr", 1e-9, 200); ops.algorithm("Newton")
        ops.integrator("LoadControl", 0.1); ops.analysis("Static")
        if ops.analyze(10) != 0:
            return None
        tops = [E.ntag(i, j, NF) for (i, j) in info["present"][NF]]
        return {n: ops.nodeDisp(n, 1 if d == "X" else 2) for n in tops}

    for d in ("X", "Y"):
        A, B, C = _solve(d, False, True), _solve(d, True, False), _solve(d, True, True)
        if A is None or B is None or C is None:
            out[d] = {"found": False, "note": "analysis did not converge"}
            continue
        best = None
        for n, d1 in A.items():
            if abs(d1) < 1e-6:
                continue
            af = (C[n] - B[n]) / d1
            if best is None or af > best[0]:
                best = (af, n, d1, C[n] - B[n])
        if best is None:
            out[d] = {"found": False, "note": "no sway"}
            continue
        af = best[0]
        lam = af / (af - 1.0) if af > 1.0 + 1e-9 else None
        out[d] = {"found": True, "AF": round(af, 4), "lambda_cr": round(lam, 2) if lam else None,
                  "node": best[1], "d_first_mm": round(best[2], 4), "d_second_mm": round(best[3], 4)}
    rows = []
    for d in ("X", "Y"):
        r = out.get(d) or {}
        if r.get("found"):
            lam = r["lambda_cr"] if r["lambda_cr"] is not None else 1e9
            rows.append(_row("elastic buckling load factor lambda_cr (%s sway): required 5 / provided" % d, 5.0, lam,
                             clause="IS 800:2007 4.6.2(b); Annex B-2.1",
                             cite="lambda_cr = %.2f > 5: the change in member stiffness due to axial force may be "
                                  "neglected (B-2.1); every combination is solved second-order (P-Delta, 4.4.3) in any "
                                  "case" % lam, lambda_cr=lam))
    out["checks"] = rows
    return out


# ------------------------------------------------------------------------------------------- tonnage
def element_mass_kg(sec, L_mm):
    try:
        A = float(E_Ipack(sec)[0])
    except Exception:
        A = float(S.props(sec)["A"])
    return A * L_mm * 7.85e-6


def E_Ipack(sec):
    import engine3d as E
    return E.Ipack(sec)


SECONDARY_BY_OTHERS_LABEL = "secondary – by others (nominal)"


def tonnage(cfg, info, length, role_of, peb=None):
    """Steel take-off of the analysis model: {group: kg} + plan area + kg/m2.  Groups: primary (frame columns and
    rafters incl. the gable frames), bracing (braces, eave struts and the declared roof-bracing struts), crane
    (gantry girders: cfg['peb_mass_groups']['crane'] element tags / sections; brackets: a secondary_members record
    with 'group': 'crane'), canopy
    (cfg['peb_mass_groups']['canopy'], and by default the peb_build canopy members), connections.
    2026-12 (owner decision, D-T5 rewritten): the purlins and girts (cfg['peb_secondary'] records) are designed by
    others; their nominal mass from the declared sections is reported apart, res['secondary_by_others'] = {label, kg,
    kg_per_m2, items, basis}, and is NOT in res['kg'], res['total_kg'] or res['kg_per_m2'] (the designed steel)."""
    mg = (cfg or {}).get("peb_mass_groups") or {}
    out = {"primary": 0.0, "bracing": 0.0, "crane": 0.0, "canopy": 0.0, "connections": 0.0}
    by_el = {}
    for (t, kind, sec, n1, n2) in info["ele"]:
        L = length.get(t, 0.0)
        kg = element_mass_kg(sec, L)
        if kind == "brace" and str(sec).upper().startswith("ROD"):
            import peb_levers as _PL                   # PEB-LEVERS: a tension rod is a half-area bar in the model
            kg *= 2.0 if _PL.is_rod(sec) else 1.0
        grp = None
        for g, sel in mg.items():
            if g == "secondary":
                continue
            tags = set(sel.get("tags") or []) if isinstance(sel, dict) else set()
            secs = set(sel.get("sections") or []) if isinstance(sel, dict) else set()
            if t in tags or sec in secs:
                grp = g
                break
        if grp is None and peb:
            try:
                import peb_build as _PB
                if (_PB.member_of(t) or {}).get("kind") == "canopy":
                    grp = "canopy"                 # PEB canopy cantilevers (peb_build.beam kind 'canopy')
            except Exception:
                pass
        if grp is None and t in (info.get("truss") or {}):
            grp = "primary"                        # MSME (2026-10): truss chords, webs and knee braces (truss_design)
        if grp is None:
            if kind == "brace":
                grp = "bracing"
            elif kind == "beam" and not (peb and t in (peb.get("elements") or {})):
                grp = "bracing"                    # eave struts, collectors
            else:
                grp = "primary"
        out[grp] = out.get(grp, 0.0) + kg
        by_el[t] = (grp, kg)
    for s_ in (cfg.get("secondary_members") or []):
        if s_.get("kind") == "strut" and s_.get("mass_kg") is not None:
            g_ = s_.get("group") or "bracing"     # e.g. 'crane' for the crane brackets of a crane shed
            out[g_] = out.get(g_, 0.0) + float(s_["mass_kg"])
    bo_items = [{"id": r.get("id"), "kind": r.get("kind"), "section": r.get("section"),
                 "kg": round(float(r.get("mass_kg") or 0.0), 1)} for r in (cfg.get("peb_secondary") or [])]
    bo_kg = sum(x["kg"] for x in bo_items)
    out["connections"] += float((cfg.get("peb_connection_mass_kg") or 0.0))
    import roof_geometry as RG
    area = sum(RG.plane_area_mm2(pl) for pl in RG.planes(cfg)) / 1e6 if RG.has_planes(cfg) else None
    area = float(cfg.get("plan_area_m2") or area or 0.0)
    tot = sum(v for k, v in out.items())
    res = {"kg": {k: round(v, 1) for k, v in out.items()}, "total_kg": round(tot, 1), "plan_area_m2": round(area, 1)}
    if area:
        res["kg_per_m2"] = {k: round(v / area, 2) for k, v in out.items()}
        res["kg_per_m2"]["total"] = round(tot / area, 2)
    res["basis"] = ("designed steel: analysis-model members by group (element mass = A L 7850 kg/m3; stepped segments "
                    "at their own depth) + declared struts + connection plates (cfg['peb_connection_mass_kg']); the "
                    "purlins and girts (design by others) are listed apart and are not in this total")
    if bo_items:
        res["secondary_by_others"] = {
            "label": SECONDARY_BY_OTHERS_LABEL, "kg": round(bo_kg, 1),
            "kg_per_m2": round(bo_kg / area, 2) if area else None, "items": bo_items,
            "basis": "nominal mass of the declared purlin / girt sections and layout (cfg['peb_secondary']); design by "
                     "others (manufacturer load-span tables); excluded from the designed total"}
    res["by_element"] = {str(t): {"group": g, "kg": round(kg, 2)} for t, (g, kg) in by_el.items()}
    return res


# ------------------------------------------------------------------------------------------- knee joints
def _is18_smf(cfg, s12_cfg, system):
    """IS 18168 route applies to the moment frame of this job (SMRF): (applies, Ry function)."""
    import india_is800_s12 as S12
    for sysn in [(cfg or {}).get("system_y"), (cfg or {}).get("system_x"), system]:
        if not sysn:
            continue
        try:
            if S12.normalize_system(sysn) == "SMF" and S12.is18168_status(sysn, s12_cfg or cfg or {})["applies"]:
                return True
        except Exception:
            continue
    return False


def knee_records(cfg, peb, joints, reg, envt, system=None, s12_cfg=None):
    """PEB knee (rafter end plate on the column flange) -- the column side of the joint under the factored knee
    moment (IS 800 general design; the SMRF 12.11.2.3 panel check at 1.2 Mp stays in india_is800_s12):
      * panel shear: Vp = M / (d_b - t_fb) - V_col <= web shear (8.4, with 8.4.2.2(a) buckling, panel d_c x tw_c)
        + diagonal stiffener pair A_st fy / gamma_m0 cos(theta), theta = atan(d_b / d_c) (cfg['connections']
        ['knee_panel'] = {'diagonal_stiffener': {'b_mm', 't_mm', 'n', 'fy_MPa'}, 'doubler_t_mm'});
      * compression / tension stiffeners at the rafter flange levels: F = M / (d_b - t_fb) <= (A_st + tw_c (t_fb +
        5 (t_fc + s))) fy / gamma_m0 (8.7.4 web bearing length with the declared horizontal stiffener pair,
        'flange_stiffener': {'b_mm', 't_mm', 'n', 'fy_MPa'}).
    One record per knee section pair (worst knee)."""
    import india_is800 as I8
    import peb_build as PB
    spec = ((cfg or {}).get("connections") or {}).get("knee_panel") or {}
    worst = {}
    for j in joints or []:
        nd = j.get("node")
        cols = [c for c in (j.get("columns") or []) if c.get("position") == "below"]
        beams = j.get("beams") or []
        if not cols or not beams:
            continue
        tc = int(str(cols[0]["member_id"]).lstrip("e"))
        tb = int(str(beams[0]["member_id"]).lstrip("e"))
        if not PB.element(tc) or not PB.element(tb):
            continue
        csec = cols[0].get("face_section") or reg[tc][1]
        bsec = beams[0].get("face_section") or reg[tb][1]
        pc, pb = S.props(csec), S.props(bsec)
        Mk, Vc, lab_k = 0.0, 0.0, None
        endb = "i" if reg[tb][2] == nd else "j"
        for lab, r in (envt[tb].get("records") or {}).items():
            r = list(r) + [0.0] * 13
            M = abs(r[4] if endb == "i" else r[5])
            if M > Mk:
                Mk, lab_k = M, lab
                rc = list((envt[tc].get("records") or {}).get(lab) or []) + [0.0] * 13
                Vc = abs(rc[9] or rc[3])
        key = (csec, bsec)
        if key in worst and worst[key][0] >= Mk:
            continue
        worst[key] = (Mk, Vc, lab_k, nd, csec, bsec, pc, pb)
    out = []
    is18 = _is18_smf(cfg, s12_cfg, system)
    bc = (((cfg or {}).get("connections") or {}).get("beam_column") or {})
    for key, (Mk, Vc, lab_k, nd, csec, bsec, pc, pb) in worst.items():
        fyc = _fy_plate(csec, cfg)
        lever = pb["d"] - pb["tf"]
        kspec = bc.get(bsec) or bc.get("default") or {}
        # engine fix 2026-12: the strip geometry its rows, plate width and gauge allow (checked_end_plate)
        kep, geo_notes = checked_end_plate(kspec.get("end_plate") or {}, bsec, kspec, cfg, "knee end plate")
        # the connection demand at the knee: owner ruling D-T7, 1.2 Mp of the face section in either sign (IS 800
        # 12.10.2.1 / 12.11.2.1); under IS 18168 (route B, SMRF) 8.4: 1.1 Ry fy Zpb
        Mp_f = _mp(bsec, cfg)
        if is18:
            import india_is800_s12 as S12
            ry, ry_note = S12._ry({"grade": ((cfg or {}).get("grade_by_section") or {}).get(bsec)
                                   or (cfg or {}).get("steel_grade")}, pb)
            fac, dem_basis = 1.1 * ry, "IS 18168:2023 8.4: 1.1 Ry fy Zpb (%s) = %.0f kN-m" % (ry_note, 1.1 * ry * Mp_f / 1e6)
            dem_clause = "IS 18168:2023 8.4 (route B, owner ruling D-T2); owner ruling D-T7"
        else:
            fac, dem_basis = 1.2, "owner ruling D-T7: 1.2 Mp(%s) = %.0f kN-m" % (bsec, 1.2 * Mp_f / 1e6)
            dem_clause = "IS 800:2007 12.10.2.1 / 12.11.2.1 (owner ruling D-T7)"
        Mconn = fac * Mp_f if kep.get("rows") else 0.0
        # PEB-LEVERS: joint_demand 'deliverable' (OMF route A only): min(1.2 Mp, f x the largest knee moment Mk over
        # every strength combination, 12.2.3 rows included), used for both signs (peb_levers.joint_demand)
        import peb_levers as _PL
        _Mc, _bas, _on = _PL.joint_demand(cfg, Mp_f, Mk, is18=is18, system=system, fac_default=fac)
        if _on and kep.get("rows"):
            Mconn, dem_basis = _Mc, _bas
            dem_clause = "IS 800:2007 12.10.2.1 (deliverable moment, PEB-LEVERS)"
        # PEB-LEVERS: end
        F = Mk / lever
        Vp = F - Vc
        # the panel is a web field bounded by the stiffeners at both rafter flange levels: c = d_b (8.4.2.2, Kv)
        sh = I8.shear_capacity(csec, fyc, axis="z", welded=True, stiffener_spacing_mm=pb["d"])
        Vweb = sh.get("Vd_N") or 0.0
        ds = spec.get("diagonal_stiffener") or {}
        theta = math.atan2(pb["d"], pc["d"])
        A_d = float(ds.get("n", 2)) * float(ds.get("b_mm", 0.0)) * float(ds.get("t_mm", 0.0))
        fy_d = float(_stiffener_fy(ds, cfg, "knee diagonal stiffener"))           # fix C: IS 2062 band of t
        V_d = A_d * fy_d / 1.10 * math.cos(theta)
        dbl = float(spec.get("doubler_t_mm") or 0.0)
        fy_dbl = float(_stiffener_fy(spec, cfg, "knee web doubler", t_key="doubler_t_mm", fy_key="doubler_fy_MPa",
                                     grade_key="doubler_grade"))
        V_dbl = (pc["d"] - 2 * pc["tf"]) * dbl * fy_dbl / (math.sqrt(3.0) * 1.10)
        rows = [_row("knee panel shear (column web, stiffened field + diagonal stiffener%s)" % (" + doubler" if dbl else ""),
                     Vp, Vweb + V_d + V_dbl, clause="IS 800:2007 8.4 / 8.4.2.2(a); 8.7 (stiffeners)",
                     cite="Vp = M/(d_b - t_fb) - V_col = %.0f kN (M %.1f kN-m, %s; the factored knee moment: IS 800 "
                          "12.10 sets no panel demand for an OMF; the SMF panel at 1.2 Mp is IS 800 12.11.2.3 in "
                          "Section 12); web Vd %.0f kN + diagonal stiffener %.0f mm2 x %.0f / 1.10 x cos %.0f deg = "
                          "%.0f kN" % (Vp / 1e3, Mk / 1e6, lab_k, Vweb / 1e3, A_d, fy_d, math.degrees(theta),
                                       V_d / 1e3))]
        # column web stiffeners at the rafter flange levels: they carry the flange force of the connection moment
        # (the stiffeners are part of the joint that develops Mconn), not only the analysis moment
        fs_ = spec.get("flange_stiffener") or {}
        A_f = float(fs_.get("n", 2)) * float(fs_.get("b_mm", 0.0)) * float(fs_.get("t_mm", 0.0))
        fy_f = float(_stiffener_fy(fs_, cfg, "knee flange stiffener"))            # fix C: IS 2062 band of t
        t_cfl = float(kspec.get("column_flange_t_mm") or pc["tf"])
        tw_c = float(pc["tw"]) + dbl
        b_web = pb["tf"] + 5.0 * (t_cfl + float(spec.get("weld_mm", 6.0)))
        # fix C: the doubler's share at the doubler plate's own fy (was the column fy for the whole thickness)
        cap_f = (A_f * fy_f + (float(pc["tw"]) * fyc + dbl * fy_dbl) * b_web) / 1.10
        M_st = max(Mk, Mconn)
        F_st = M_st / lever
        rows.append(_row("column stiffeners at the rafter flange levels (flange force)", F_st, cap_f,
                         clause="IS 800:2007 8.7.4 / 8.7.1" + ("; " + dem_clause if Mconn > Mk else ""),
                         cite="F = M/(d_b - t_fb) = %.0f kN (M %.1f kN-m: %s); stiffener pair %.0f mm2 x %.0f + the "
                              "column web over the bearing length b = t_fb + 5 (t_fc + s) = %.0f with thickness t = "
                              "%.1f%s, x %.0f%s (/1.10)"
                              % (F_st / 1e3, M_st / 1e6, dem_basis if Mconn > Mk else "the factored knee moment, %s"
                                 % lab_k, A_f, fy_f, b_web, tw_c, " (incl. the doubler)" if dbl else "", fyc,
                                 " (doubler %.0f mm x %.0f)" % (dbl, fy_dbl) if dbl else "")))
        if not ds:
            rows.append(_row("diagonal stiffener declared", None, None, clause="IS 800:2007 8.7", cite="knee panel",
                             ok=None, reason="cfg['connections']['knee_panel'] not declared"))
        if kep.get("rows"):
            # the end plate in both signs at the connection demand (the primary sign under IS 800 alone is also the
            # 12.10.2.1 / 12.11.2.1 row of capacity_design)
            sym = bool(kspec.get("symmetric"))
            lay = end_plate_layout(kep, bsec, symmetric=sym)
            cap_p = (end_plate_capacity(kep, cfg) or {}).get("capacity_Nmm")
            if sym:
                cap_r = cap_p
            else:
                cap_r = (end_plate_capacity(kep, cfg, rows=lay["reverse_rows"]) or {}).get("capacity_Nmm") \
                    if lay["reverse_rows"] else None
            cap_ep = min(c_ for c_ in (cap_p, cap_r) if c_) if (cap_p and cap_r) else None
            rows.append(_row("knee end plate, both signs (%s)" % ("IS 18168 8.4: 1.1 Ry Mp" if is18 else
                                                                  # PEB-LEVERS: the deliverable-moment label
                                                                  "12.10.2.1: deliverable moment" if _on else
                                                                  "D-T7: 1.2 Mp of the face section"),
                             Mconn, cap_ep, clause=dem_clause + "; IS 800:2007 10.3.5 / 10.4.7",
                             cite="%s bolt pattern, %d M%d %s flange bolts; %s%s" % (
                                 "symmetric" if sym else "one-sided", lay["n_bolts"], int(kep.get("d_mm") or 0),
                                 kep.get("grade"), dem_basis, "".join("; " + n_ for n_ in geo_notes)),
                             **({} if cap_ep else {"dc": 99.0, "ok": False,
                                                   "reason": "no bolt row on the tension side for the reverse sign"})))
            # the column flange is the other plate the bolts pull on: the same rows and bolts, IS 800 10.4.7 / 8.2.1.2
            # with the column flange as the T-stub flange (t = the declared knee-zone flange plate, else the
            # column's own flange); lv from the declared gauge to the column web weld toe; the rows inside the rafter
            # flanges are fed through the column web (strip be x (tw + doubler) in tension, IS 800 6.2)
            t_cf = t_cfl
            g_cf = kspec.get("gauge_mm")
            lv_cf_g = ((float(g_cf) / 2.0 - pc["tw"] / 2.0 - float(kspec.get("column_weld_mm", 8.0)))
                       if g_cf else float(kep.get("lv_mm")))
            lv_cf = float(kspec.get("column_flange_lv_mm") or lv_cf_g)
            if lv_cf < lv_cf_g - 0.05:
                # engine fix 2026-12: a typed column-flange lv shorter than the gauge gives is not taken
                geo_notes.append("knee column flange (%s): declared lv %g mm is less than the gauge gives (g/2 - tw/2 - "
                                 "weld = %.1f mm) -- checked with %.1f mm" % (csec, lv_cf, lv_cf_g, lv_cf_g))
                lv_cf = lv_cf_g
            grade_c = (kspec.get("column_flange_grade") or ((cfg or {}).get("grade_by_section") or {}).get(csec)
                       or (cfg or {}).get("steel_grade"))
            # review finding 5 (2026-11-06): the web strip (column web + doubler) at the thickness-weighted fy of the
            # two plates -- the doubler at its own IS 2062 fy (fix C), not the column's
            cf = dict(column_flange_strip(kep, pc, g_cf), t_plate_mm=t_cf, fy_plate_MPa=_fy_plate(csec, cfg),
                      lv_mm=lv_cf, plate_grade=grade_c,
                      web_t_mm=tw_c, web_fy_MPa=(float(pc["tw"]) * fyc + dbl * fy_dbl) / tw_c, hf_mm=lay["hf_mm"])
            caps_cf = [(end_plate_capacity(cf, cfg) or {}).get("capacity_Nmm")]
            if not sym and lay["reverse_rows"]:
                caps_cf.append((end_plate_capacity(cf, cfg, rows=lay["reverse_rows"]) or {}).get("capacity_Nmm"))
            caps_cf = [c_ for c_ in caps_cf if c_]
            cap_cf = min(caps_cf) if caps_cf else None
            rows.append(_row("column flange at the end-plate bolt rows (T-stub flange and column web, both signs)",
                             Mconn, cap_cf,
                             clause="IS 800:2007 10.4.7 (prying) / 8.2.1.2 (column flange strip) / 6.2 (web strip); "
                                    + dem_clause,
                             cite="column %s flange %s mm (%s), lv %.1f mm, be %.0f mm, column web thickness with "
                                  "its doubler %.1f; the end-plate rows and %d M%d %s; %s" % (
                                      csec, ("%.0f knee-zone plate" % t_cf) if kspec.get("column_flange_t_mm") else
                                      "%.0f" % t_cf, grade_c, lv_cf, float(cf.get("be_mm") or 0.0), tw_c,
                                      lay["n_bolts"], int(kep.get("d_mm") or 0), kep.get("grade"), dem_basis)))
        strength = [r_ for r_ in rows if isinstance(r_.get("dc"), (int, float)) and not r_.get("gate")]
        gov = max(strength, key=lambda r_: r_["dc"]) if strength else None
        DC = None if any(r_.get("ok") is None for r_ in rows) else (gov["dc"] if gov else None)
        out.append({"id": "conn-peb-knee-%s-%s" % (csec, bsec), "type": "PEB knee: column panel and stiffeners",
                    "section": "%s / %s" % (csec, bsec), "node": nd,
                    "demand": {"M_knee_Nmm": round(Mk, 1), "V_col_N": round(Vc, 1), "combo": lab_k,
                               "V_panel_N": round(Vp, 1), "F_flange_N": round(F, 1)},
                    "inputs": {"V_N": round(Vp, 1)}, "checks": rows, "DC": DC,
                    "governing_check": gov.get("name") if gov else None, "clause": gov.get("clause") if gov else None,
                    "design_basis": "factored knee moment (IS 800 Table 4 combinations); declared stiffeners",
                    "limit_state": "IS 800:2007 8.4 / 8.7", "cited": "IS 800:2007 8.4 / 8.7",
                    "notes": list(geo_notes)})
    return out

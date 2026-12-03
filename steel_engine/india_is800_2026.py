"""Fourth-revision member resistance. Dimensions in mm, forces in N, stresses in MPa."""
import math
import re

import india_is800 as legacy
from is800_edition import MEMBER_CLAUSE, corrugated_web


def material(p, grade, process=None):
    """Design with the lower applicable minimum from the product and design standards."""
    if p.get("section_type") == "CHS":
        return legacy.material_for_section(p, grade, process=process)
    t = legacy.governing_thickness_mm(p)
    cite = "IS 800:2026 9.2 and Table 1"
    token = re.sub(r"[\s-]", "", str(grade or "").upper())
    seismic = re.fullmatch(r"(?:IS15962)?(E(?:250|300|350|450))S", token)
    fire = re.fullmatch(r"(?:IS15103)?FRFE(410|490)", token)
    if re.fullmatch(r"(?:IS11587)?WRFE(?:480A|480B|500)", token):
        return dict(found=False, grade=grade, cite=cite, note=(
            "IS 11587 weather-resistant steel: confirm the product standard and mill certificate. "
            "The ultimate-strength entries in IS 800:2026 Table 1 differ from the grade designations."))
    if not t or not math.isfinite(t) or t <= 0:
        return dict(found=False, cite=cite, note="Positive product thickness required.")
    if fire:
        bands = (300, 280, 260, 240) if fire[1] == "410" else (350, 330, 310, 290)
        # The printed bands meet at 25 mm. Use the lower strength at that boundary.
        fy = bands[0 if t < 12 else 1 if t < 25 else 2 if t <= 40 else 3]
        return dict(found=True, grade=grade, fy_MPa=fy, fu_MPa=float(fire[1]), t_mm=t, cite=cite)
    key, quality = legacy.parse_is2062_grade(grade)
    if seismic:
        key = seismic[1]
    grades = ("E250", "E275", "E300", "E350", "E410", "E450")
    if key not in grades or (not seismic and (not re.fullmatch(
            r"(?:IS2062)?E\d{3}(?:BR|B0|BO|C|A|B)?", token) or
            (key == "E450" and quality not in (None, "A", "BR")))):
        return dict(found=False, cite=cite, note="Material row outside implemented grades.", grade=grade)
    fu, bands = legacy.IS2062_TABLE3[key]
    fy = bands[0 if t < 20 else 1 if t <= 40 else 2]
    if not seismic:
        product = legacy.is2062_properties(grade, t)
        if not product["found"]:
            return product
        fy = min(fy, product["fy_MPa"])
        cite += " and IS 2062 (Part 1):2025 Table 3, lower minimum"
    return dict(found=True, grade=grade, fy_MPa=fy, fu_MPa=fu, t_mm=t, cite=cite)


def section_class(p, fy, *, loading="bending", axial_only=False, P_N=0, Mz_Nmm=None, My_Nmm=0, welded=False):
    """Classify compressed plate elements; stresses are concurrent within a combination."""
    cite = "IS 800:2026 10.8 and Table 2"
    if corrugated_web(p):
        return dict(found=False, section_class=None, cite="IS 800:2026 Annex G", note="Corrugated-web plate girder requires Annex G.")
    if not fy or fy <= 0:
        return dict(found=False, section_class=None, cite=cite, note="Positive fy required.")
    eps = math.sqrt(250.0 / fy)
    st = p.get("section_type")
    axial = axial_only or loading == "axial"
    el = []

    def element(name, ratio, limits, scale=eps, **detail):
        bounds = tuple(None if x is None else x * scale for x in limits)
        el.append(dict(element=name, ratio=ratio, limits=bounds, **{"class": legacy._cls(ratio, bounds)}, **detail))

    if st == "CHS":
        element("circular wall", p["d"] / p["tw"], (None, None, 87) if axial or P_N > 0 else (48, 68, 87), eps**2)
    elif st in ("angle", "double_angle"):
        b, d, t = ((p["bf"], p["d"], p["tw"]) if st == "angle" else
                   (p["leg_outstanding_mm"], p["leg_connected_mm"], p["t_mm"]))
        for name, width in (("leg b", b), ("leg d", d)):
            element(name, width/t, (None, None, 14.5) if axial else (8.7, 9.7, 14.5))
        if axial:
            element("combined angle legs", (b+d)/t, (None, None, 22.3))
    elif st in ("I", "channel", "box"):
        h, b, tw, tf = p["d"], p["bf"], p["tw"], p["tf"]
        depth = h - 2*tf
        if st == "box":
            element("internal flange", (b-2*tw)/tf, (27, 33, 37))
        else:
            outstand = b/2 if st == "I" else b
            # Uniform compression bounds both the supported and free-edge stress-gradient cases.
            element("compression flange outstand", outstand/tf, (8.7, 9.7, 13.6))
        row = "neutral axis at mid-depth"
        limits = (70, 80, 117)
        ratios = {}
        if axial or (My_Nmm and not Mz_Nmm):
            row, limits = "axial compression", (27, 33, 37)
        elif P_N or My_Nmm:
            # For a box the more compressed web governs. Using the outside coordinate for
            # minor-axis stress bounds every fibre in a web for a symmetric I or channel.
            # A channel's minor-axis centroid is offset, so use its full width.
            base_stress = P_N/p["A"] + abs(My_Nmm or 0)*(b if st == "channel" else b/2)/p["Iy"]
            flex_stress = abs(Mz_Nmm or 0)*depth/(2*p["Ix"])
            hi, lo = base_stress+flex_stress, base_stress-flex_stress
            if Mz_Nmm is None or flex_stress == 0:
                row, limits = "uniform compression envelope", (27, min(33, 182/5.53), 37)
            elif hi <= 0:
                # No compressed web; make the finite stored width its own (non-governing) bound.
                row, limits = "web in tension", (depth/tw/eps+1,)*3
            else:
                r1 = min(1.0, hi/(2*flex_stress))
                r2 = lo/hi
                lp = 122/(5.5*r1-1) if r1 > 0.5 else 35/r1
                lc = 182/(6.53*r1-1) if r1 > 0.5 else 40/r1
                ls = 37/(0.608+0.343*r2+0.049*r2*r2) if r2 > -1 else 59*(1-r2)
                row, limits, ratios = "stress gradient", (lp, lc, ls), dict(r1=r1, r2=r2)
        element("web", depth/tw, limits, web_row=row, **ratios)
    else:
        return dict(found=False, section_class=None, cite=cite, note="Section type outside Table 2 implementation.")
    worst = max(el, key=lambda e: legacy._ORDER[e["class"]])
    result = dict(found=True, section_class=worst["class"], governing_element=worst["element"],
                  eps=eps, elements=el, cite=cite)
    if el[-1].get("web_row"):
        web = el[-1]
        result.update(web_row=web["web_row"], web_class=web["class"], web_limits=web["limits"],
                      web_d_tw=web["ratio"], P_N=P_N)
        result.update({k: web[k] for k in ("r1", "r2") if k in web})
    return result


def buckling_curve(p, fy, axis, process=None, welded=False):
    """Table 10 curve by product, yield strength and principal axis."""
    high = fy > 420
    major = axis == "z"
    st = p.get("section_type")
    if st == "I":
        tf = p["tf"]
        if welded or p.get("welded"):
            return ("b" if major else "c") if tf <= 40 else ("c" if major else "d")
        depth_ratio = p["d"]/p["bf"]
        if depth_ratio > 1.2 and tf <= 40:
            return ("a0" if major else "a") if high else ("a" if major else "b")
        if depth_ratio > 1.2 or tf <= 100:
            return ("a" if major else "b") if high else ("b" if major else "c")
        return "c" if high else "d"
    if st == "CHS":
        pr = str(process or p.get("process") or "").upper()
        if pr in ("HFS", "HOT", "HOT FINISHED", "HOT ROLLED", "HOT_ROLLED"):
            return "a0" if high else "a"
        if pr in ("ERW", "HFIW", "CDS", "HFW", "COLD", "COLD FORMED", "COLD_FORMED"):
            return "c"
    if st == "angle":
        if welded:
            return "c" if p["tw"] <= 40 else None
        return "a" if high else "b"
    if st == "channel":
        return "c"
    if st == "box":
        # Unknown weld size: use the poorer row where thick welds could govern.
        return "c" if p["bf"]/p["tf"] < 30 and p["d"]/p["tw"] < 30 else "b"
    return None


def effective_compression_section(p, fy):
    """10.8.2(d): deduct the width beyond the uniform-compression Class 3 limits.

    Flange outstand deductions are at the free tips. Deduct internal plate strips
    at midwidth and keep the two supported edges. The section remains symmetric.
    """
    st = p.get("section_type")
    if st not in ("I", "box"):
        return None
    h, b, tw, tf = (p[k] for k in ("d", "bf", "tw", "tf"))
    eps = math.sqrt(250/fy)
    depth = h-2*tf
    web_gap = max(depth-37*eps*tw, 0)
    flange_gap = max(b-2*13.6*eps*tf, 0) if st == "I" else max(b-2*tw-37*eps*tf, 0)
    web_count = 1 if st == "I" else 2
    area = p["A"] - web_count*tw*web_gap - 2*tf*flange_gap
    iz = p["Ix"] - web_count*tw*web_gap**3/12 - 2*flange_gap*(tf**3/12+tf*((h-tf)/2)**2)
    if st == "I":
        iy = p["Iy"] - web_gap*tw**3/12 - 2*tf*(b**3-(b-flange_gap)**3)/12
    else:
        iy = p["Iy"] - 2*web_gap*(tw**3/12+tw*((b-tw)/2)**2) - 2*tf*flange_gap**3/12
    if min(area, iy, iz) <= 0:
        return None
    # Gross area in the denominator provides a lower-bound radius for global buckling.
    return dict(A=area, Ix=iz, Iy=iy, rx=min(p["rx"], math.sqrt(iz/p["A"])),
                ry=min(p["ry"], math.sqrt(iy/p["A"])), A_gross_mm2=p["A"],
                A_eff_mm2=area, web_deducted_mm=web_gap, flange_deducted_mm=flange_gap,
                cite="IS 800:2026 10.8.2(d), 14.3.2 and Table 2")


def _compression_axis(area, fy, length, radius, curve):
    alpha = 0.13 if curve == "a0" else legacy.IMPERFECTION_ALPHA[curve]
    slender = length/radius
    lam = slender/math.pi * math.sqrt(fy/legacy.E_DEFAULT_MPA)
    phi = (1+alpha*(lam-0.2)+lam**2)/2
    # Published 14.1.2.1 uses a plus under the radical, unlike Table 8.
    chi = min(1.0, 1/(phi+math.sqrt(phi**2+lam**2)))
    fcd = chi*fy/legacy.GAMMA_M0_DEFAULT
    return dict(found=True, Pd_N=area*fcd, buckling_class=curve, alpha=alpha, chi=chi,
                fcd_MPa=fcd, r_mm=radius, KL_over_r=slender, **{"lambda": lam})


def _angle_compression(p, fy, length, connection, welded):
    cite = "IS 800:2026 14.5.1, Tables 7, 10 and 12"
    closed = dict(found=False, Pd_N=None, Pdz_N=None, Pdy_N=None, cite=cite)
    curve = buckling_curve(p, fy, "y", welded=welded)
    if not curve or not connection:
        return dict(closed, note="Declare concentric or one-leg load transfer and end restraint.")
    radius_v = p.get("rv") or p.get("r_min")
    if not radius_v or radius_v <= 0:
        return dict(closed, note="Minor principal radius of the angle is required.")
    cap = _compression_axis(p["A"], fy, length, radius_v, curve)
    if not connection.get("concentric"):
        n = connection.get("n_bolts")
        fixity = connection.get("fixity")
        if (not isinstance(n, int) or n < 1) and not connection.get("fully_welded"):
            return dict(closed, note="Declare positive end bolt count or fully welded ends.")
        axis = connection.get("gusset_parallel_axis")
        if axis not in ("y", "z") and p["bf"] != p["d"]:
            return dict(closed, note="Declare gusset_parallel_axis for the connected leg of an unequal angle.")
        if fixity not in ("fixed", "hinged"):
            return dict(closed, note="Declare a fixed or hinged end gusset.")
        multiple = bool(connection.get("fully_welded") or n >= 2)
        coeff = {(True, "fixed"): (.798, .563, -2.072), (True, "hinged"): (.401, .420, -1.040),
                 (False, "fixed"): (.418, .547, -1.400), (False, "hinged"): (.374, .415, -2.072)}
        k1, k2, k3 = coeff[multiple, fixity]
        raa = p["ry"] if axis == "y" else p["rx"]
        laa = connection.get("l_aa_mm") or connection.get("l_mm") or length
        if laa <= 0 or raa <= 0:
            return dict(closed, note="Positive restraint length and radius required.")
        a = _compression_axis(p["A"], fy, laa, raa, "b")
        lam_phi = (p["bf"]+p["d"])/(2*p["tw"]*math.pi)*math.sqrt(fy/legacy.E_DEFAULT_MPA)
        kf = k1 + k2*a["lambda"] + k3*lam_phi
        if kf <= 0:
            return dict(closed, note="Table 12 gives a nonpositive Kf; use detailed analysis.")
        cap = dict(cap, Pd_N=min(cap["Pd_N"], kf*a["Pd_N"]), Kf=kf, lambda_aa=a["lambda"],
                   lambda_phi=lam_phi, fcd_aa_MPa=a["fcd_MPa"])
    return dict(found=True, axes={"v": cap}, Pd_N=cap["Pd_N"], Pdz_N=cap["Pd_N"], Pdy_N=cap["Pd_N"],
                KL_over_r_max=cap["KL_over_r"], cite=cite, note=COMPRESSION_BASIS)


COMPRESSION_BASIS = "Published 14.1.2.1 (+ under the radical); its lower resistance governs over Table 8."


def compression_capacity(p, fy, *, KLz_mm, KLy_mm, process=None, welded=False, angle_connection=None,
                         torsional_buckling=None):
    """Flexural buckling resistance about both axes of a doubly symmetric section."""
    cite = "IS 800:2026 14.1.2.1, Tables 2, 7 and 10"
    sc = section_class(p, fy, loading="axial", welded=welded)
    result = dict(found=False, Pd_N=None, Pdz_N=None, Pdy_N=None, cite=cite, section_class_axial=sc["section_class"])
    if not sc["found"]:
        return dict(result, note=sc["note"], cite=sc["cite"])
    if not KLz_mm or not KLy_mm or min(KLz_mm, KLy_mm) <= 0:
        return dict(result, note="Positive effective length required on each axis.")
    gross = p
    if sc["section_class"] == "slender":
        eff = effective_compression_section(p, fy)
        if eff is None:
            return dict(result, note="Effective properties required for the Class 4 compression section (10.8.2(d)).")
        p = dict(p, **eff)
        result["effective_section"] = eff
    if p.get("section_type") == "angle":
        return _angle_compression(p, fy, max(KLz_mm, KLy_mm), angle_connection, welded)
    if p.get("section_type") not in ("I", "CHS", "box"):
        return dict(result, note="Torsional/flexural-torsional or built-up strut resistance requires a separate check.")
    axes = {}
    for ax, length, radius in (("z", KLz_mm, p["rx"]), ("y", KLy_mm, p["ry"])):
        curve = buckling_curve(p, fy, ax, process, welded)
        if curve is None:
            return dict(result, note="Table 10 requires the manufacturing process and section type.")
        axes[ax] = _compression_axis(p["A"], fy, length, radius, curve)
    result.update(found=True, Pd_N=min(x["Pd_N"] for x in axes.values()), Pdz_N=axes["z"]["Pd_N"],
                  Pdy_N=axes["y"]["Pd_N"], axes=axes, KL_over_r_max=max(x["KL_over_r"] for x in axes.values()),
                  note=COMPRESSION_BASIS, modes=["flexural"])
    if torsional_buckling is not None:
        # 14.1.2.2 needs the elastic torsional/flexural-torsional eigenvalue and the
        # location of actual restraints. They cannot be inferred from a section label.
        fc = torsional_buckling.get("fcrTF_MPa") if isinstance(torsional_buckling, dict) else None
        offset = torsional_buckling.get("dy_mm") if isinstance(torsional_buckling, dict) else None
        if not fc or not math.isfinite(fc) or fc <= 0 or offset is None or not math.isfinite(offset) or not gross.get("J"):
            return dict(result, found=False, Pd_N=None, note="14.1.2.2 requires fcrTF_MPa, restraint offset dy_mm and It.")
        ly = axes["y"]["lambda"]
        ltf = math.sqrt(fy/fc)
        ip2 = (gross["Ix"]+gross["Iy"])/gross["A"]
        alpha = axes["y"]["alpha"]*math.sqrt(gross["A"]*fy*(ip2+offset**2)/(6.25*legacy.G_DEFAULT_MPA*gross["J"]))
        phi = (1+(ltf/ly)**2*alpha*(ly-0.2)+ltf**2)/2
        den = phi+math.sqrt(phi**2+ltf**2)
        chi = min(1.0, 1/den)
        ptf = p["A"]*fy*chi/legacy.GAMMA_M0_DEFAULT
        result.update(Pd_N=min(result["Pd_N"], ptf), Ptf_N=ptf, modes=["flexural", "torsional-flexural"],
                      torsional=dict(chi=chi, lambda_TF=ltf, alpha_TF=alpha, fcrTF_MPa=fc,
                                     cite="IS 800:2026 14.1.2.2"))
    return result


def supported_moment(p, fy, sc, axis="z", support="simple"):
    zp, ze = (p["Zx"], p["Sx"]) if axis == "z" else (p["Zy"], p["Sy"])
    cite = "IS 800:2026 15.2.1.2"
    if sc == "slender":
        eff = effective_compression_section(p, fy)
        if eff is None:
            return dict(found=False, Md_Nmm=None, cite=cite, note="Effective bending section unavailable.")
        # A subset of the section in 10.8.2(d): apply the uniform-compression limiting
        # widths on both faces, including the tension face. This keeps the centroid
        # at mid-depth. Use the elastic modulus of that smaller section for either sign.
        modulus = 2*eff["Ix"]/p["d"] if axis == "z" else 2*eff["Iy"]/p["bf"]
        return dict(found=True, Md_Nmm=modulus*fy/legacy.GAMMA_M0_DEFAULT,
                    beta_b=modulus/zp, Ze_eff_mm3=modulus, A_eff_mm2=eff["A_eff_mm2"],
                    cite="IS 800:2026 10.8.2(d), 15.2.1–15.2.2 (uniform-compression effective widths)")
    if sc not in ("plastic", "compact", "semi-compact"):
        return dict(found=False, Md_Nmm=None, cite=cite, note="Effective section required for Class 4.")
    modulus = ze if sc == "semi-compact" else zp
    # Unknown support gets the lower limit. Continuous/fixed ends can use the 1.5 limit.
    cap = 1.5 if str(support).lower() in ("continuous", "fixed", "fixed-fixed") else 1.2
    return dict(found=True, Md_Nmm=min(modulus, cap*ze)*fy/legacy.GAMMA_M0_DEFAULT,
                beta_b=modulus/zp, cap_factor=cap, cite=cite)


def ltb_moment_capacity(p, LLT_mm, fy, *, section_class, support="simple", welded=False, fm=1.0, c1=1.0):
    """Major-axis LTB for a symmetric I beam. fm and c1 apply to its unbraced segment."""
    if corrugated_web(p):
        return dict(found=False, Md_Nmm=None, cite="IS 800:2026 Annex G", note="Corrugated-web plate girder requires Annex G.")
    base = supported_moment(p, fy, section_class, support=support)
    if not base["found"]:
        return base
    cite = "IS 800:2026 15.2.2, Tables 13–14 and Annex E"
    st = p.get("section_type")
    if st in ("CHS", "box"):
        return dict(base, chi_LT=1.0, lambda_LT=None, cite=cite)
    if st != "I" or LLT_mm is None or LLT_mm <= 0:
        return dict(found=False, Md_Nmm=None, cite=cite, note="Symmetric I and positive compression-flange length required.")
    if not (p.get("Iy") and p.get("J") and p.get("Cw") is not None and p.get("Sy")):
        return dict(found=False, Md_Nmm=None, cite=cite, note="Minor-axis and torsion properties required.")
    mcr = legacy.elastic_critical_moment(p, LLT_mm, c1=c1)
    if not mcr["found"] or mcr["Mcr_Nmm"] <= 0 or not (math.isfinite(fm) and fm > 0):
        return dict(found=False, Md_Nmm=None, cite=cite, note="Positive critical moment and gradient factor required.")
    if welded or p.get("welded"):
        scale, cap = (0.21, 0.64) if p["tf"] <= 40 else (0.25, 0.76)
    elif p["d"]/p["bf"] > 1.2 and p["tf"] <= 40:
        scale, cap = 0.12, 0.34
    else:
        scale, cap = 0.16, 0.49
    alpha = min(cap, scale*math.sqrt(p["Sx"]/p["Sy"]))
    lam = math.sqrt(min(base["beta_b"]*p["Zx"], 1.2*p["Sx"])*fy/mcr["Mcr_Nmm"])
    lam_y = LLT_mm/p["ry"]/math.pi*math.sqrt(fy/legacy.E_DEFAULT_MPA)
    out = dict(base, lambda_LT=lam, lambda_y=lam_y, alpha_LT=alpha, Mcr_Nmm=mcr["Mcr_Nmm"], fm=fm, c1=c1, cite=cite)
    if lam < 0.4:
        return dict(out, chi_LT=1.0)
    phi = (1+fm*((lam/lam_y)**2*alpha*(lam_y-0.2)+lam**2))/2
    disc = phi**2-fm*lam**2
    if disc < -1e-12:
        return dict(out, found=False, Md_Nmm=None, note="15.2.2 has a negative radicand for this input.")
    chi = min(1.0, fm/(phi+math.sqrt(max(disc, 0))))
    return dict(out, phi_LT=phi, chi_LT=chi,
                Md_Nmm=min(base["Md_Nmm"], chi*base["beta_b"]*p["Zx"]*fy/legacy.GAMMA_M0_DEFAULT))


def tension_capacity(p, fy, fu, inputs):
    """13.2–13.4. A tensile result requires the connected section and failure path."""
    cite = "IS 800:2026 13.2–13.4"
    ti = inputs or {}
    block = ti.get("block") or {}
    required = ("Avg_mm2", "Avn_mm2", "Atg_mm2", "Atn_mm2")
    if not fu or not all(block.get(k, 0) > 0 for k in required):
        return dict(found=False, Td_N=None, cite=cite, note="Net section and block-shear path required.")
    if str(ti.get("member", "plate")) in ("plate", "rod"):
        an = ti.get("An_mm2")
        if not an or not 0 < an <= p["A"]:
            return dict(found=False, Td_N=None, cite=cite, note="Positive net area within gross area required.")
        rupture = 0.9*an*fu/legacy.GAMMA_M1_DEFAULT
    else:
        if not all(ti.get(k, 0) > 0 for k in ("w_mm", "t_mm", "bs_mm", "Lc_mm", "Anc_mm2", "Ago_mm2")):
            return dict(found=False, Td_N=None, cite=cite, note="Connected and outstanding leg geometry required.")
        beta = 1.4 - 0.076*(ti["w_mm"]/ti["t_mm"])*(fy/fu)*(ti["bs_mm"]/ti["Lc_mm"])
        beta = max(0.7, min(beta, 0.9*fu*legacy.GAMMA_M0_DEFAULT/(fy*legacy.GAMMA_M1_DEFAULT)))
        rupture = 0.9*ti["Anc_mm2"]*fu/legacy.GAMMA_M1_DEFAULT + beta*ti["Ago_mm2"]*fy/legacy.GAMMA_M0_DEFAULT
    shear = legacy.block_shear_6_4_1(**{k: block[k] for k in required}, fy_MPa=fy, fu_MPa=fu)["Tdb_N"]
    gross = p["A"]*fy/legacy.GAMMA_M0_DEFAULT
    return dict(found=True, Td_N=min(gross, rupture, shear), Tdg_N=gross, Tdn_N=rupture, Tdb_N=shear, cite=cite)


def interaction_factors(lz, ly, nz, ny, cmz, cmy, cmlt, *, plastic, hollow, susceptible):
    """Table 18, 16.3.2.2. Interpolate neither across the section classes nor the LTB regimes."""
    if plastic:
        kzz = cmz*(1+min(lz-0.2, 0.8)*nz)
        ky = min(ly-0.2, 0.8) if hollow else min(2*ly-0.6, 1.4)
        kyy = cmy*(1+ky*ny)
        kzy = 0.66*kyy
    else:
        kzz = cmz*(1+0.6*min(lz, 1.0)*nz)
        kyy = cmy*(1+0.6*min(ly, 1.0)*ny)
        kzy = kyy
    if susceptible:
        kyz = 1-(0.1 if plastic else 0.05)*min(ly, 1.0)*ny/(cmlt-0.25)
        if plastic and ly < 0.4:
            kyz = min(kyz, 0.6*ly)
    else:
        kyz = (0.6 if plastic else 0.8)*kzz
    return {"Kyy": kyy, "Kyz": kyz, "Kzy": kzy, "Kzz": kzz}


def moment_diagram(cf, axis):
    first, last = (float(cf.get(f"M{axis}_{end}_Nmm") or 0) for end in ("i", "j"))
    extrema = [first, last]
    for key in ("mid", "mid_hog"):
        val = cf.get(f"M{axis}_{key}_Nmm")
        if val is not None:
            extrema.append(float(val))
    free = cf.get(f"M{axis}_free_Nmm")
    if free:
        diagram = legacy.span_moment_diagram(first, last, free)
        extrema.extend(x for x in (diagram["M_mid"], diagram["M_ext"]) if x is not None)
    return min(extrema), max(extrema)


def _bending_record(p, member, cf, fy, tension, comp, lengths):
    """Evaluate both signs using their own compression-flange restraint and concurrent axial force."""
    force = float(cf.get("P_N") or 0)
    low, high = moment_diagram(cf, "z")
    minor = max(abs(v) for v in moment_diagram(cf, "y"))
    section_type = p["section_type"]
    unsupported = lambda reason: dict(found=False, ok=None, dc=None, reason=reason, combo=cf.get("combo"))
    if member.get("axial_only") and (minor or low or high):
        return unsupported("Moments present on a member declared axial-only.")
    if force > 0 and not comp["found"]:
        return unsupported(comp.get("note", comp["cite"]))
    if force < 0 and not tension["found"]:
        return unsupported(tension["note"])
    # Without bending a tension member does not require a compression classification.
    if low == high == minor == 0:
        dc = force/comp["Pd_N"] if force > 0 else -force/tension["Td_N"] if force < 0 else 0.0
        for axis, key in (("z", "Vy_N"), ("y", "Vz_N")):
            demand = abs(cf.get(key) or 0)
            if demand:
                if section_type not in ("I", "CHS", "box"):
                    return unsupported("15.4 shear resistance unavailable for this section.")
                shear = legacy.shear_capacity(p, fy, axis=axis, welded=member.get("welded"))
                if shear.get("shear_buckling") and not member.get("support_stiffeners"):
                    return unsupported("15.4.2 requires a support stiffener assessment.")
                dc = max(dc, demand/shear["Vd_N"])
        return dict(found=True, dc=dc, ok=dc <= 1, combo=cf.get("combo"), P_N=force, checks=[],
                    mode="compression" if force > 0 else "tension")
    if section_type not in ("I", "CHS", "box"):
        return unsupported("Section requires a separate 15.2/16.3 bending and stability check.")
    support = member.get("support", "simple")
    welded = bool(p.get("welded") or member.get("welded"))
    shear_z = legacy.shear_capacity(p, fy, axis="z", welded=welded)
    shear_y = legacy.shear_capacity(p, fy, axis="y", welded=welded)
    vratio = max(abs(cf.get("Vy_N") or 0)/shear_z["Vd_N"], abs(cf.get("Vz_N") or 0)/shear_y["Vd_N"])
    if shear_z.get("shear_buckling"):
        return unsupported("15.2.1.1 and 15.4.2 require a slender-web bending/shear assessment.")
    checks = []
    for sign, moment in (("sagging", max(high, 0)), ("hogging", max(-low, 0))):
        if not moment and (low or high or sign == "hogging"):
            continue
        sc = section_class(p, fy, P_N=force, Mz_Nmm=moment, My_Nmm=minor, welded=welded)
        cls = sc["section_class"]
        y_section = supported_moment(p, fy, cls, axis="y", support=support)
        z_section = supported_moment(p, fy, cls, support=support)
        if not y_section["found"] or not z_section["found"]:
            return unsupported("Class 4 effective bending properties required under 10.8.2(d).")
        mdy, mdz = y_section["Md_Nmm"], z_section["Md_Nmm"]
        length = lengths[0 if sign == "sagging" else 1]
        # Uniform moment with no favourable gradient is used over each unbraced segment.
        # With a known linear end-moment diagram over the complete segment use its Table 14 row.
        fm = c1 = 1.0
        if length == member["L_mm"] and all(cf.get(k) is None for k in ("Mz_mid_Nmm", "Mz_mid_hog_Nmm")) and not cf.get("Mz_free_Nmm"):
            first, last = float(cf.get("Mz_i_Nmm") or 0), float(cf.get("Mz_j_Nmm") or 0)
            if max(abs(first), abs(last)) > 0:
                psi = last/first if abs(first) >= abs(last) else first/last
                fm = 1.25-0.1*psi-0.15*psi**2
                c1 = legacy.c1_from_end_moments(psi)
        ltb = ltb_moment_capacity(p, length, fy, section_class=cls, welded=welded, support=support, fm=fm, c1=c1)
        if not ltb["found"] and moment:
            return unsupported(ltb.get("note", ltb["cite"]))
        ml = ltb.get("Md_Nmm") or mdz
        # 16.2 limits bending under high shear. Only the directly supported I major-axis case
        # has the flange-only plastic modulus needed to apply the reduction.
        if vratio > 0.6:
            if cls == "slender" or section_type != "I" or minor or abs(cf.get("Vz_N") or 0) > 0.6*shear_y["Vd_N"]:
                return unsupported("Combined high shear and biaxial or hollow-section bending requires 16.2 verification.")
            if cls != "semi-compact":
                mfd = p["bf"]*p["tf"]*(p["d"]-p["tf"])*fy/legacy.GAMMA_M0_DEFAULT
                mdz = min(mdz-(2*min(vratio, 1)-1)**2*(mdz-min(mfd, mdz)), 1.2*p["Sx"]*fy/legacy.GAMMA_M0_DEFAULT)
                ml = min(ml, mdz)
        area = z_section.get("A_eff_mm2", p["A"])
        nd = tension["Td_N"] if force < 0 else area*fy/legacy.GAMMA_M0_DEFAULT
        section_ratio = abs(force)/nd + moment/mdz + minor/mdy
        result = dict(section_dc=section_ratio, section_class=cls, table2=sc, moment_sign=sign, LLT_mm=length, Mdy_Nmm=mdy,
                      Mdz_LTB_Nmm=ml, chi_LT=ltb.get("chi_LT"), lambda_LT=ltb.get("lambda_LT"), fm=fm,
                      alpha_LT=ltb.get("alpha_LT"), cite="IS 800:2026 15.2.2, 16.2–16.3 and Tables 13–14, 18–19")
        if cls == "slender":
            result.update(A_eff_mm2=area, Zez_eff_mm3=z_section["Ze_eff_mm3"], Zey_eff_mm3=y_section["Ze_eff_mm3"])
        dc = max(section_ratio, moment/ml, vratio)
        if force > 0:
            ly, lz = comp["axes"]["y"]["lambda"], comp["axes"]["z"]["lambda"]
            ny, nz = force/comp["Pdy_N"], force/comp["Pdz_N"]
            # Table 19 uses the diagram within the relevant braced points. A constant
            # maximum moment (Cm=1) bounds it; its sway note sets Cmy and Cmz to 0.9.
            cm = 0.9 if member.get("sway") else 1.0
            factors = interaction_factors(lz, ly, nz, ny, cm, cm, 1.0, plastic=cls in ("plastic", "compact"),
                                          hollow=section_type in ("CHS", "box"),
                                          susceptible=section_type == "I" and (ltb.get("lambda_LT") or 0) >= 0.4)
            eq_y = ny + factors["Kyy"]*minor/mdy + factors["Kyz"]*moment/ml
            eq_z = nz + factors["Kzy"]*minor/mdy + factors["Kzz"]*moment/ml
            result.update(interaction_factors=factors, equation_y=eq_y, equation_z=eq_z)
            dc = max(dc, eq_y, eq_z, force/comp["Pd_N"])
        result.update(dc=dc, found=True)
        checks.append(result)
    dc = max(x["dc"] for x in checks)
    return dict(found=True, dc=dc, ok=dc<=1, combo=cf.get("combo"), P_N=force, checks=checks)


def member_check(member, combo_forces):
    import sections
    sec, grade = member["section"], member.get("grade")
    p = sections.props(sec, unit_system="N-mm", grade=grade, process=member.get("process"))
    mat = material(p, grade, member.get("process"))
    result = dict(id=member.get("id"), section=sec, role=member.get("role"), material=mat, flags=[],
                  is800_edition="2026", clause=MEMBER_CLAUSE, found=False, ok=None, dc=None)
    if corrugated_web(p) or corrugated_web(member):
        return dict(result, reason="Corrugated-web section requires Annex G. Flat-web checks are inapplicable.")
    if not mat.get("found"):
        return dict(result, reason=mat.get("note") or "Declared material product/grade required.")
    fy = min(mat["fy_MPa"], member.get("fy_MPa") or mat["fy_MPa"])
    fu = min(mat["fu_MPa"], member.get("fu_MPa") or mat["fu_MPa"])
    result["fy_MPa"] = fy
    length = member.get("L_mm")
    if not length or length <= 0 or not combo_forces:
        return dict(result, reason="Positive member length and at least one load combination required.")
    if member.get("buckling_section") and member["buckling_section"] != sec:
        return dict(result, reason="Nonprismatic member requires a 2026 stability evaluation over the physical member.")
    kz, ky = member.get("Kz", 1), member.get("Ky", 1)
    kz = 1 if kz is None else kz
    ky = 1 if ky is None else ky
    if "Kz" not in member or "Ky" not in member:
        result["flags"].append("Undeclared effective length factor taken as 1.0; verify end restraints under 14.2.")
    klz, kly = kz*(member.get("Lz_mm") or length), ky*(member.get("Ly_mm") or length)
    if min(klz, kly) <= 0:
        return dict(result, reason="Effective lengths must be positive.")
    lengths = tuple(member.get(k) if member.get(k) is not None else
                    length if member.get("LLT_default_to_L", True) else None for k in ("LLT_sag_mm", "LLT_hog_mm"))
    comp = compression_capacity(p, fy, KLz_mm=klz, KLy_mm=kly, process=member.get("process"),
                                welded=member.get("welded"), angle_connection=member.get("angle_connection"),
                                torsional_buckling=member.get("torsional_buckling"))
    if comp.get("found") and any((cf.get("P_N") or 0) > 0 for cf in combo_forces):
        result["flags"].append(comp["note"] + " Confirm this discrepancy for the project.")
        if p.get("section_type") == "I" and "torsional-flexural" not in comp.get("modes", []):
            result["flags"].append("Flexural column buckling evaluated. Check applicability of 14.1.2.2 to the declared restraints.")
    tension = tension_capacity(p, fy, fu, member.get("tension_inputs"))
    result.update(capacities=dict(compression=comp, tension=tension), axial_only=bool(member.get("axial_only")))
    per_combo = [_bending_record(p, member, cf, fy, tension, comp, lengths) for cf in combo_forces]
    result["per_combo"] = per_combo
    missing = next((r for r in per_combo if not r["found"]), None)
    if missing:
        evaluated = [r for r in per_combo if r["found"]]
        result["combinations_evaluated"] = len(evaluated)
        result["combinations_open"] = len(per_combo) - len(evaluated)
        if evaluated:
            peak = max(evaluated, key=lambda r: r["dc"])
            result["max_evaluated_dc"] = peak["dc"]
            result["max_evaluated_combo"] = peak["combo"]
        return dict(result, reason=missing["reason"], governing_combo=missing["combo"])
    worst = max(per_combo, key=lambda r: r["dc"])
    loads = [(cf.get("P_N") or 0, cf.get("combo") or "") for cf in combo_forces]
    axial = max(v for v, _ in loads)
    slenderness = []
    if axial > 0:
        klr = comp.get("KL_over_r_max") or max(klz/p["rx"], kly/p["ry"])
        lateral = legacy.table3_compression_only_lateral(loads, member, legacy.p_comp_tol(p["A"], fy))
        if lateral and member.get("lateral_compression_deformation_verified") is True:
            limit, row = 250, "(iii)"
        else:
            limit, row = 180, "(i)"
            if lateral:
                result["flags"].append("Table 3(iii) deformation condition unverified. Applied the 180 limit.")
        slenderness.append((klr, limit, row, legacy.table3_row_combo(loads, row, member)))
    elif min(v for v, _ in loads) < 0:
        klr = length/(p.get("r_min") or min(p["ry"], p["rx"]))
        slenderness.append((klr, 400, "(vi)", min(loads)[1]))
    if member.get("role") == "beam" and p.get("section_type") == "I" and not member.get("axial_only"):
        for cf in combo_forces:
            low, high = moment_diagram(cf, "z")
            for moment, unbraced in ((high, lengths[0]), (-low, lengths[1])):
                if moment > 0:
                    if unbraced is None or unbraced <= 0:
                        return dict(result, reason="Positive compression-flange length required for Table 3.")
                    slenderness.append((unbraced/p["ry"], 300, "(iv)", cf.get("combo")))
    slender_dc, t3 = 0.0, None
    if slenderness:
        klr, limit, row, combo = max(slenderness, key=lambda check: check[0]/check[1])
        slender_dc = klr/limit
        t3 = dict(value=klr, limit=limit, dc=slender_dc, ok=slender_dc<=1, clause="IS 800:2026 10.9 and Table 3",
                  cite="Table 3 "+row, governing_combo=combo)
    dc = max(worst["dc"], slender_dc)
    return dict(result, found=True, ok=dc<=1, dc=dc, value=dc, limit=1, table3_slenderness=t3,
                governing_combo=t3["governing_combo"] if slender_dc>worst["dc"] else worst["combo"],
                governing_check="IS 800 Table 3 slenderness" if slender_dc>worst["dc"] else MEMBER_CLAUSE,
                interaction_dc=worst["dc"], interaction_governing_combo=worst["combo"], interaction_cite=MEMBER_CLAUSE,
                cite=MEMBER_CLAUSE)

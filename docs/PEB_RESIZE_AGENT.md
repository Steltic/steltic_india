# PEB resize: agent instruction

Use this when a PEB job (welded and tapered portal frames) passes but is not economical. It takes the job to the least
steel that still passes every check, using the published PEB sizer. **Do not size the members or joints by hand.**

It is opt-in. After the first passing design, the pipeline's closing note offers the PEB optimiser. Run it only when the user accepts, and do not offer it again on the sizer's rebuilt design.

Tools:
- `steel_engine/peb_autosize.py`: the sizer.
- `scripts/peb_resize_2026.py`: the route rules.
- `scripts/peb_resize_job.py`: sizes any job folder on one route.
- `scripts/peb_make_job.py`: turns the sizer's best run into a complete job.

## 1. Make cfg.py sizer-ready

The sizer reads the job's design from its `cfg.py`. Work on a copy, and make each of these true:

| # | Rule | Why |
|---|---|---|
| 1 | Every welded or tapered member group is a top-level constant with a label literal, such as `COL_T = "TI350-1000X250X14X6"` or `RAF_P = "WI550X220X10X5"`. Where two groups meet at the knee or a splice, the depths must be equal. | The sizer changes these constants and nothing else. |
| 2 | Every catalogue member (brace, strut, roof brace, CHS column) is a top-level constant, and each role gets its own constant. **Start each one at the lightest section you expect to work** (the Table 3 KL/r limit is a good floor). | The catalogue pass steps a failing role up to the lightest section that passes. It never steps an oversized one down, so a heavy start stays heavy. |
| 3 | Every mass is computed from the constants (`S.props(SEC)["A"] * L * 7850e-9`), never typed in. This covers secondary members, joint plates and `peb_connection_mass_kg`. | Otherwise the takeoff does not move with the sizes. |
| 4 | The brief's declared systems and R values: `R_Y, R_X = 3.0, 4.0` (IS 1893 Table 9), with `system_y="OMRF"`, `system_x="OCBF"`, `R_x=R_X`, `R_y=R_Y` and `seis={"R": R_Y, ...}`. Never write `"NDF"` or `1.5` into cfg.py. | The route applies NDF and R 1.5 itself, and needs the declared system to start from. |
| 5 | **Do not set `is800_edition` in cfg.py.** | If it is set to "2026", the engine takes R from the 2026 system table while cfg.py runs and ignores the R constants. The seismic summary then disagrees with the route's R, and the preflight blocks every run. The route sets the edition to 2026 itself. |
| 6 | The seismic summary and storey forces come from `E.esm_from_model(cfg, Ta)`. No Ah, VB or R values are typed in. | The same reason as rule 5. |
| 7 | `LR = <roof imposed load>` and `Lr=LR`. If `cladding_brittle=True`, also `DADO_H = <dado height, m>`. | The spec reads them. |
| 8 | Joints are declared in the engine's usual places. The knee is `cfg["connections"]["beam_column"][<rafter section at the knee face>]`, with `knee_panel` alongside it. The apex and rafter splices are `cfg["connections"]["rafter_splice"]["apex" / "rafter_splice"]`. The bases are `column_base` entries. | The sizer reads and changes these at run time. |
| 9 | Build every extended end plate with the engine helper: `import peb_autosize as PA; ep = PA.ep_dict(SEC, t=…, d_bolt=…, n_out=…, n_in=…, pitch=…, b_plate=…, gauge=…, web_doubler=…)`. Never type in `be_mm`, `lv_mm`, `le_mm` or `web_fy_MPa`. | Typed-in values can describe a plate the geometry does not allow, for example an effective width wider than the bolt pitch. The engine now checks every declared end plate against its rows, plate width and gauge (`peb_checks.checked_end_plate`): a more favourable `be_mm`, `le_mm` or `lv_mm` is replaced by the derived value and the joint record says so, and a `web_fy_MPa` above the web and doubler grades is reported. The helper gives the derived values from the start, so the job's D/C and the sizer's agree. Declare a doubler's grade (`doubler_grade`) if it is not E250. |
| 10 | Every starting joint must pass with that geometry. Joint demand is 1.2 Mp of the member it connects (18.13.3, D-T7), so a heavy starting rafter needs a strong starting knee. | The sizer keeps the start's inner bolt rows and plate width. If no joint passes at the start, it stops ("joint knee: nothing in the catalogue passes"). Strengthen the starting joint (more inner rows, thicker plate) until it passes, then size; the sizer brings it back down. |

Check the copy before sizing:

```
python <repo>/scripts/peb_lever_infer.py <job copy> --json
```

This must print a `spec`. If it prints `error`, fix each reason it lists. Then run the job copy once as it stands, to
confirm it still designs and passes.

## 2. Size

Run this on its own, with no other heavy jobs at the same time, because the search is time-limited. It usually takes
4–8 full runs, about 15–40 minutes.

```
python <repo>/scripts/peb_resize_job.py <repo> <job copy> <work> --route ndf --height-mm <apex height> --span-mm <frame span> --width-mm <smaller plan dimension>
```

- `--route ndf` is IS 800:2026 18.3.5 with R 1.5. `ductile` uses the declared OMF/SMF/OCBF/SCBF systems, and `2007`
  is the IS 800:2007 comparison.
- The result is `<work>/<job>/ndf_row.json`, and the best run is in `<work>/<job>/ndf/best`.
- If it ends `passed: false`, report `last_blocking`. Do not patch around it.
- If it "passes" with the starting sizes unchanged and the log says `NOT feasible (joint …)`, the starting joint is
  infeasible. Apply rule 10 and run it again.

## 3. Rebuild the design and deliver

```
python <repo>/scripts/peb_make_job.py <repo> <work>/<job> ndf <out jobs root>
```

This rebuilds the best run with the full report and the openBIM handoff, and checks that member D/C is identical to
the sizer's best run. Its exit code is non-zero if that check fails. OpenSees may print
`ArpackSolver::Error … -9999` lines during the rebuild; they are harmless if the script ends with `REBUILT … True`.

The rebuilt folder is the design of record. Its `variant.json` holds the sized members, the catalogue picks, the joint
parameters and the 2026 route. Keep it with the job. Do not re-run the bare cfg.py and call that the 2026 design.

Then run the drawings and IFC delivery, and the coordination audit, on the rebuilt folder.

## 4. Accept only if

- Every member, connection, slenderness, drift and stability row is at D/C ≤ 1.0. Anything the sizer flags for
  re-detail is listed with its demand and capacity.
- Every base has at least 6 anchors (14.4.3), and every anchor centre is at least 1.125 d + 3 mm from the column steel.
- There are no waivers beyond the ones the route itself lists.
- The loads, R, route, geometry, purlin spacing and fly-brace layout are unchanged. The saving comes from sizing only.

## 5. Report

- kg/m² before and after: primary, bracing, connections and total.
- The final section of each group and its governing D/C.
- Knee, apex, splice and base details, before and after.
- The governing check.
- The waivers and re-detail items.
- The sizer's run history from `ndf_row.json`.

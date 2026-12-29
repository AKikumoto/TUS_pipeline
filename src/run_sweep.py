#!/usr/bin/env python3
"""
src/run_sweep.py
Batch runner — placement sweep: try each shortlisted vertex and measure it.

Why this exists
---------------
Step 4's surface metrics cannot say which placement will actually focus on the
target. Measured over eight EC placements, beam-in-ROI overlap ran 5.3-14.0 mm
with no monotonic relation to the intensity delivered; over 24 swept candidates
the top-scoring one was the best actually measured in 1 case out of 5. The
score is good enough to produce a shortlist and no better, so the shortlist has
to be run and judged on the result.

That is worth doing: across the eight EC targets this took placements with the
target inside the focal lobe from 5/8 to 8/8, median intensity at target from
0.56 to 0.94, and median centroid offset from 9.8 mm to 4.9 mm.

Algorithm (per subject and target)
----------------------------------
0. prepare_plantus_scene  — step 4a, only when the target has never been
                            placed; a sweep is meant to be usable straight
                            after step 3.
1. select_best_vtx        — shortlist of n candidates, >= 10 mm apart so they
                            are distinct approaches and not neighbours sharing
                            one path through the skull.
2. per candidate:
   run_plantus_placement  — step 4c, skipped when its trajectory already exists
   run_babelbrain.py      — step 5a + 5b only (--skip-thermal)
3. score every candidate on the outlier-resistant focal metrics and print them
   ranked by efficiency, with each entry's path length and direction.
4. --stratify N: when no candidate lands (inside the lobe at >= 0.8 of the
   brain peak), add N vertices sampled across the whole overlap range and
   solve those too. The standing fallback: three targets so far were reached
   only that way, because their overlap ranking ran inverse to delivery.
5. write VERTICES_EXPLORED.md beside the target, so the candidates that were
   not adopted survive the deletion of their BabelBrain output.

Thermal is not run here. run_prepall.py with steps sweep,babel runs it for the
first three rows of the table in the same run; for one candidate alone, run
run_babelbrain.py --vtx <vtx> afterwards.

Cost: about 5 minutes per candidate (placement ~30 s, domain ~55 s, acoustic
~135 s, scoring ~15 s). Eight targets at three candidates took 122 minutes.

Run with the mri conda environment Python.

Usage:
    python run_sweep.py \\
        --sub-list-dir SUB_LIST_UMD \\
        --sub-list  subjects.txt \\
        --target    alEC_PRCpref_left_Maass2015 pmEC_PHCpref_left_Maass2015 \\
        --side      "" \\
        --stim      config/stimulation/stimulation_EC_offline_Pan2025.yaml \\
        [--n-shortlist 3] [--sep-mm 10] [--additional-offset 0] [--stratify 7]

--stim is required because run_babelbrain.py takes it, but with --skip-thermal
its contents never affect the result. Any protocol for the target will do.
"""

import argparse
import contextlib
import os
import subprocess
import sys
import time
from pathlib import Path

_SRC_DIR = str(Path(__file__).resolve().parent)
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

import numpy as np

from configs import (
    load_station_config,
    read_pipeline_selection,
    load_transducer_config,
    mask_suffix,
    normalise_sub_id,
    parse_sub_list,
    resolve_data_dir,
    resolve_sub_dirs,
    setup_environment,
    stem_for,
    transducer_params,
)
from navigation import write_brainsight_for_vtx
from plantus import (
    find_plantus_target_folder,
    list_plantus_vertices,
    prepare_plantus_scene,
    run_plantus_placement,
    select_best_vtx,
    stratified_seeds,
)
from registration import find_roi_mask
from scoring import score_candidate, write_vertices_explored


@contextlib.contextmanager
def _suppress_wb_view():
    """PlanTUS opens a blocking Workbench window after every placement.

    See run_planTUS.py for the full note. Only wb_view is intercepted; the
    wb_command calls PlanTUS also makes through os.system must pass through,
    and they need Workbench on PATH -- setup_environment() puts it there. Miss
    that and PlanTUS fails on a missing *_coordinates.func.gii, which is the
    file wb_command was meant to have just written.
    """
    _real = os.system

    def _guard(cmd):
        return 0 if "wb_view" in cmd else _real(cmd)

    os.system = _guard
    try:
        yield
    finally:
        os.system = _real

def sweep_one(sub_id, cfg, data_dir, tp, target, side, stim, station_yaml,
              n_shortlist, sep_mm, additional_offset, top_pct, seed_vtx=(),
              stratify=0):
    sub_full, sub_bare = normalise_sub_id(sub_id)
    dirs = resolve_sub_dirs(data_dir, sub_id)
    m2m = dirs.m2m
    # Step 4a may never have run for this target: no surfaces, no metric maps,
    # no folder to shortlist from. Build it here rather than making the caller
    # run run_planTUS.py first for the side effect -- a sweep should be a usable
    # entry point for a target that has only been registered.
    #
    # Tested by globbing rather than by catching find_plantus_target_folder:
    # that function reports failure with sys.exit(), so it raises SystemExit,
    # which is a BaseException and slips straight through `except Exception`.
    # Widening the except would also swallow its "multiple folders match" exit,
    # where building another scene is precisely the wrong response.
    if not [p for p in (m2m / "PlanTUS").glob(f"*{target}{mask_suffix(side)}")
            if p.is_dir()]:
        print(f"  [scene] {target}{side} — step 4a has not run, building it "
              f"(~2-3 min)", flush=True)
        with _suppress_wb_view():
            prepare_plantus_scene(
                sub_id_full=sub_full, sub_id_bare=sub_bare, m2m_dir=m2m, mask_dir=dirs.tus,
                target_name=target, target_side=side, tp=tp, dry_run=False)
    folder = find_plantus_target_folder(m2m, sub_full, target, side)

    # A pad moves the exit plane away from the scalp, so a vertex only has to
    # reach min_distance - additional_offset from the ROI. run_planTUS.py already
    # did this; run_sweep did not, and every aMCC candidate was rejected -- the
    # scalp sits 38-42 mm from that ROI against a 50 mm floor.
    _min_dist = tp.get("min_distance")
    if _min_dist is not None and additional_offset:
        _min_dist = max(0.0, _min_dist - additional_offset)
        print(f"  distance floor {tp['min_distance']:.0f} -> {_min_dist:.0f} mm "
              f"(pad {additional_offset:.0f} mm)", flush=True)

    _, metrics, _ = select_best_vtx(
        folder, max_angle=tp["max_angle"], max_distance=tp.get("max_distance"),
        min_distance=_min_dist, top_pct=top_pct,
        n_shortlist=n_shortlist, shortlist_sep_mm=sep_mm, write_marker=False)
    shortlist = metrics["shortlist"]

    # Vertices carried over from an earlier sweep of the same target. The scalp
    # mesh is rebuilt from the same SimNIBS head model every time, so an index
    # found before still points at the same point on the scalp -- there is no
    # reason to rediscover it, and no guarantee the scorer would: the best
    # placement for sub-S01 LC right scored below seven worse ones and was only
    # found by sweeping every vertex whose beam meets the ROI.
    for _v in seed_vtx:
        if _v not in shortlist:
            shortlist = [_v] + shortlist
            print(f"  [seed] carrying vtx{_v} over from the previous sweep",
                  flush=True)
    print(f"\n{'=' * 66}\n{sub_full}  {target}{side}\n  shortlist {shortlist}",
          flush=True)

    def solve(vtx):
        """Place *vtx* if it has no trajectory yet, run 5a+5b, and score it."""
        label = stem_for(sub_full, target, side)
        traj = folder / f"{label}_vtx{vtx}_brainsight.txt"
        if not traj.is_file():
            print(f"  [place] vtx{vtx}", flush=True)
            with _suppress_wb_view():
                run_plantus_placement(
                    vertex_idx=vtx, sub_id_full=sub_full, sub_id_bare=sub_bare,
                    m2m_dir=m2m, target_name=target, target_side=side, tp=tp,
                    additional_offset=additional_offset, dry_run=False)
            write_brainsight_for_vtx(m2m, sub_full, target, side, vtx=vtx)

        print(f"  [acoustic] vtx{vtx}", flush=True)
        rc = subprocess.run(
            [sys.executable, f"{_SRC_DIR}/run_babelbrain.py",
             "--station", station_yaml, "--sub", sub_id, "--target", target,
             "--side", side, "--stim", stim, "--vtx", str(vtx), "--skip-thermal",
             "--sub-list-dir", str(cfg["sub_list_dir"]),
             # No pad here: it is in the placement's depth report, written by
             # the step-4 call above, and step 5 reads it there.
             # Safe here and only here: domain and acoustic outputs are named by
             # the geometry that determines them (vertex, PPW, transducer), so a
             # match really is the same computation. The thermal reuse trap does
             # not apply -- thermal is skipped.
             "--reuse-files"],
            check=False).returncode
        if rc != 0:
            print(f"  [warn] acoustic failed for vtx{vtx} (rc={rc})", flush=True)
            return None
        # `_target` sits between the label and the vertex: run_id comes from
        # read_trajectory_id_BB, which returns the trajectory's own ID column,
        # and that ends in _target. Globbing without it silently found nothing,
        # so 26 completed acoustic solves were discarded unscored.
        hits = sorted(m2m.glob(f"{label}_target_vtx{vtx}_*_DataForSim.h5"))
        hits = [h for h in hits if "Water" not in h.name]
        if not hits:
            print(f"  [warn] no acoustic output for vtx{vtx}", flush=True)
            return None
        return score_candidate(hits[-1], find_roi_mask(folder))

    results = []
    for vtx in shortlist:
        scored = solve(vtx)
        if scored is not None:
            results.append((vtx, scored))

    # The shortlist is the top of the overlap ranking, and on three targets that
    # top missed while mid-ranked vertices hit. When no candidate both lands in
    # the lobe and delivers most of the peak, sample the rest of the overlap
    # range instead of calling the target unreachable.
    landed = any(s["target_inside"] and s["I_at_target"] >= 0.8 for _, s in results)
    if stratify and not landed:
        seeds = stratified_seeds(
            folder, max_angle=tp["max_angle"], max_distance=tp.get("max_distance"),
            min_distance=_min_dist, n_levels=stratify, min_sep_mm=sep_mm,
            exclude=shortlist)
        print(f"  [stratify] no shortlisted candidate landed; adding {seeds}",
              flush=True)
        for vtx in seeds:
            scored = solve(vtx)
            if scored is not None:
                results.append((vtx, scored))

    # Entry geometry per vertex for the report, and the record that outlives
    # the BabelBrain output once everything but the winner is deleted
    geometry = {r["vtx"]: r for r in list_plantus_vertices(folder, print_table=False)}
    write_vertices_explored(folder, dirs.tus)
    return [(vtx, scored, geometry.get(vtx, {})) for vtx, scored in results]


def report(rows):
    def num(v, width, places=0):
        return f"{v:{width}.{places}f}" if isinstance(v, (int, float)) else "-" * width

    print(f"\n{'=' * 66}\nSweep results — ranked by efficiency\n"
          "Judge on efficiency, GM eff and I@target together; GM eff counts "
          "only the mask's gray matter. inside/OUTSIDE is one "
          "point and flips with a 2 mm miss when the lobe is small.\n")
    for (sub, target, side), res in rows.items():
        print(f"{sub}  {target}{side}")
        for vtx, m, g in sorted(res, key=lambda r: -r[1]["efficiency"]):
            print(f"   vtx{vtx:<7d} lobe {m['lobe_mm3']:6.0f} mm3   "
                  f"I@target {m['I_at_target']:5.2f}   "
                  f"{'inside' if m['target_inside'] else 'OUTSIDE':>7s}   "
                  f"offset {m['offset_mm']:5.1f} mm   "
                  f"cover {100*m['coverage']:4.0f}% of {100*m['ceiling']:3.0f}% max"
                  f"  (eff {100*m['efficiency']:4.0f}%, GM eff {100*m['gm_efficiency']:4.0f}%)   "
                  f"off-target {100*m['off_target']:4.0f}%   "
                  f"csf {100*m['csf_fraction']:4.0f}%   "
                  f"outlier {m['focal_peak_outlier']:4.2f}x")
            print(f"   {'':10s} entry: path {num(g.get('path_mm'), 5, 1)} mm   "
                  f"elev {num(g.get('elev_deg'), 4)}°   "
                  f"az {num(g.get('azim_deg'), 4)}°   {g.get('side') or '-'}")
        print()
    print("Thermal: run_prepall.py with steps sweep,babel runs the first three "
          "rows in the same run.")
    print("For one candidate alone:")
    print("  python run_babelbrain.py --sub-list-dir ... --sub ... --target ... "
          "--side ... --stim ... --vtx <vtx>")


def main():
    p = argparse.ArgumentParser(
        description=__doc__.split("\n\n")[1],
        formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    p.add_argument("--config", metavar="FILE", default=None,
                   help="An experiment's pipeline YAML: its sub_list_dir names the subject folder.")
    p.add_argument("--station", metavar="FILE", default=None,
                   help="Station YAML. Default: the one config/sites/THIS_STATION names.")
    p.add_argument("--sub-list-dir", metavar="DIR", default=None,
                   help="Subject folder, relative to the station's data_root or "
                        "absolute. Default: the --config pipeline YAML's sub_list_dir.")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--sub", metavar="SUB_ID")
    g.add_argument("--sub-list", metavar="FILE")
    p.add_argument("--target", required=True, nargs="+", metavar="LABEL")
    p.add_argument("--side", default="_L", choices=["_L", "_R", ""])
    p.add_argument("--stim", required=True, metavar="FILE",
                   help="Required by run_babelbrain.py; with --skip-thermal its "
                        "contents do not affect the result.")
    p.add_argument("--n-shortlist", type=int, default=3, metavar="N")
    p.add_argument("--sep-mm", type=float, default=10.0, metavar="MM",
                   help="Minimum separation between shortlisted vertices.")
    p.add_argument("--additional-offset", type=float, default=0.0, metavar="MM")
    p.add_argument("--seed-vtx", metavar="SPEC", action="append", default=[],
                   help="Vertices to include regardless of score, as "
                        "sub:target:side:vtx[,vtx...] — e.g. "
                        "sub-S01:rHipp_BN:_L:27429. Repeatable. Use to carry a "
                        "known-good placement across a re-run.")
    p.add_argument("--top-pct", type=float, default=0.5, metavar="F",
                   help="Candidate pool: keep vertices whose beam-ROI overlap "
                        "is at least this fraction of the best. Lower than the "
                        "0.8 select_best_vtx defaults to, because a sweep exists "
                        "to compare alternatives and a tight pool leaves none: "
                        "at 0.8, sub-S02 rHipp right admitted a single vertex.")
    p.add_argument("--stratify", type=int, default=0, metavar="N",
                   help="When no shortlisted candidate lands (inside the lobe at "
                        ">= 0.8 of the brain peak), add N vertices sampled across "
                        "the whole overlap range and solve them too. 0 disables. "
                        "7 has been enough on every target that needed it.")
    args = p.parse_args()

    stim = str(Path(args.stim).resolve())
    cfg = load_station_config(args.station)
    station_yaml = cfg["station_yaml"]
    setup_environment(cfg)          # Workbench on PATH — PlanTUS needs it
    sub_list_dir = args.sub_list_dir or (read_pipeline_selection(args.config)[0] if args.config else None)
    if sub_list_dir:
        cfg["sub_list_dir"] = str(Path(sub_list_dir).expanduser())
    data_dir = resolve_data_dir(cfg)
    tp = transducer_params(load_transducer_config(cfg, station_yaml))
    subjects = ([args.sub] if args.sub
                else parse_sub_list(Path(args.sub_list).resolve()))

    seeds = {}
    for spec in args.seed_vtx:
        _sub, _tgt, _side, _vtxs = spec.split(":")
        seeds[(_sub, _tgt, _side)] = tuple(int(v) for v in _vtxs.split(",") if v)

    t0 = time.time()
    rows, n, n_fail = {}, 0, 0
    for sub in subjects:
        for target in args.target:
            try:
                res = sweep_one(sub, cfg, data_dir, tp, target, args.side, stim,
                                station_yaml, args.n_shortlist, args.sep_mm,
                                args.additional_offset, args.top_pct,
                                seeds.get((sub, target, args.side), ()),
                                args.stratify)
            except Exception as e:
                print(f"  ERROR: sweep failed for {sub} {target}: {e}")
                n_fail += 1
                continue
            rows[(sub, target, args.side)] = res
            n += len(res)
            print(f"  [sweep] {n} candidates, {(time.time() - t0) / 60:.1f} min",
                  flush=True)
    report(rows)
    if n_fail:                       # run_prepall reads the exit code
        sys.exit(1)


if __name__ == "__main__":
    main()

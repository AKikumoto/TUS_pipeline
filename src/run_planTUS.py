#!/usr/bin/env python3
"""
src/run_planTUS.py
Batch runner — Step 4: PlanTUS automated placement (best-vertex selection).

Runs PlanTUS in fully automated mode: generates surfaces + metric maps,
selects the best scalp vertex (no GUI interaction required), runs acoustic
simulation placement, and exports BrainSight coordinates.

Run with the mri conda environment Python (SimNIBS 4.6+ must be pip-installed):
    python run_planTUS.py --sub-list-dir ... --sub ... --target ... --side ...

Algorithm (per subject)
-----------------------
1. prepare_plantus_scene  — build mesh surfaces, metric maps, scene file.
2. select_best_vtx        — automatically select optimal scalp vertex:
                              a. filter by avoidance mask + focal-depth bounds
                              b. pick vertex with highest beam-ROI intersection
                              c. tiebreak on normalised angle + distance
3. run_plantus_placement  — run acoustic simulation for selected vertex.
4. write_brainsight_for_vtx — export BrainSight-compatible coordinate file.

Use ``--skip-scene`` to re-run vertex selection + placement on an existing
scene (skips step 1, useful if prepare_plantus_scene has already been run).

Transducer parameters (focal depth, angle limits, etc.) are read from the
transducer YAML the site YAML names.

Usage — single subject:
    python run_planTUS.py \\
        --sub-list-dir SUB_LIST_PREP \\
        --sub    sub-S04 \\
        --target aMCC_NeuroSynthTopic112 \\
        --side   _R \\
        [--additional-offset 0.0] [--top-pct 0.9] [--dry-run]

Usage — batch:
    python run_planTUS.py \\
        --sub-list-dir SUB_LIST_PREP \\
        --sub-list  subjects.txt \\
        --target    aMCC_NeuroSynthTopic112 \\
        --side      _R

Outputs (per subject, inside m2m_{sub_id_bare}/PlanTUS/{target_roi_name}/):
    scene.scene
    vtx{N}/
        *_transducer.txt
        focus_position_matrix_*.txt
        *_depth_vtx{N}.txt
    {sub_id_full}_{target}[-{side}]_vtx{N}_brainsight.txt
"""

import argparse
import contextlib
import os
import sys
from pathlib import Path

@contextlib.contextmanager
def _suppress_wb_view(enabled: bool = True):
    """Stop PlanTUS opening a Workbench window for every placement.

    PlanTUS.prepare_acoustic_simulation ends with an unconditional
    ``os.system("wb_view ... scene.scene")`` (PlanTUS.py:1226). os.system
    blocks, so a batch run stops at every subject until someone closes the
    window -- which defeats the point of a batch run.

    Nothing downstream needs that window: the placement figure is re-rendered
    offscreen by capture_plantus_scene() with ``wb_command
    -scene-capture-image``, precisely because PlanTUS closes its own window
    without saving anything.

    Patched here rather than in utils.py, so the notebook path -- a separate
    process, where seeing the placement is the point -- is untouched. Only
    wb_view is intercepted; wb_command and the mris_convert / charm calls
    PlanTUS also makes through os.system pass straight through.
    """
    if not enabled:
        yield
        return
    _real = os.system

    def _guard(cmd):
        if "wb_view" in cmd:
            print("  [batch] wb_view display suppressed (--show-placement to keep it)")
            return 0
        return _real(cmd)

    os.system = _guard
    try:
        yield
    finally:
        os.system = _real


# ---------------------------------------------------------------------------
# Locate utils.py (same directory as this script)
# ---------------------------------------------------------------------------
_SRC_DIR = str(Path(__file__).resolve().parent)
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

from configs import (
    load_station_config,
    read_pipeline_selection,
    load_transducer_config,
    normalise_sub_id,
    parse_sub_list,
    resolve_data_dir,
    resolve_sub_dirs,
    setup_environment,
    transducer_params,
)
from navigation import write_brainsight_for_vtx
from plantus import (
    find_plantus_target_folder,
    prepare_plantus_scene,
    run_plantus_placement,
    select_best_vtx,
)


# ---------------------------------------------------------------------------
# Per-subject automated PlanTUS
# ---------------------------------------------------------------------------

def run_one(
    sub_id: str,
    data_dir: Path,
    station_yaml: Path,
    cfg: dict,
    tp: dict,
    target_name: str,
    target_side: str,
    additional_offset: float,
    top_pct: float,
    skip_scene: bool,
    dry_run: bool,
    show_placement: bool = False,
    max_distance: float | None = None,
) -> None:
    """Run automated PlanTUS for a single subject."""
    sub_id_full, sub_id_bare = normalise_sub_id(sub_id)
    dirs = resolve_sub_dirs(data_dir, sub_id)
    m2m_dir = dirs.m2m

    if not m2m_dir.exists():
        print(f"  ERROR: m2m directory not found: {m2m_dir}")
        return

    print(f"  Subject   : {sub_id_full}")
    print(f"  m2m_dir   : {m2m_dir}")
    print(f"  Target    : {target_name}{target_side}  offset={additional_offset} mm")

    # -- Step 4-1: prepare scene -----------------------------------------------
    if skip_scene:
        target_folder = find_plantus_target_folder(
            m2m_dir, sub_id_full, target_name, target_side
        )
        print(f"  [skip-scene] Using existing scene: {target_folder}")
    else:
        print("  prepare_plantus_scene ...")
        target_folder = prepare_plantus_scene(
            sub_id_full=sub_id_full,
            sub_id_bare=sub_id_bare,
            m2m_dir=m2m_dir,
            mask_dir=dirs.tus,
            target_name=target_name,
            target_side=target_side,
            tp=tp,
            dry_run=dry_run,
        )

    if dry_run:
        print("  [dry-run] Skipping vertex selection and placement.")
        return

    # -- Step 4-2: select best vertex ------------------------------------------
    print("  select_best_vtx ...")
    # A pad moves the exit plane away from the scalp, so a vertex only has to
    # reach `min_distance - additional_offset` from the ROI for the focus to
    # land inside the transducer's range once the pad is fitted.  Without this
    # the runner rejected every aMCC vertex: the scalp sits 38-42 mm from that
    # ROI against a 50 mm floor, and no candidate survived.
    _min_dist = tp.get("min_distance")
    if _min_dist is not None and additional_offset:
        _min_dist = max(0.0, _min_dist - additional_offset)
        print(f"    distance floor {tp['min_distance']:.0f} -> {_min_dist:.0f} mm "
              f"(pad {additional_offset:.0f} mm)")
    # A ceiling given on the command line replaces the transducer's, to explore a
    # window the ranking never reaches by itself. The candidate pool is cut on the
    # beam-ROI intersection, and a long chord down the ROI's axis always beats a
    # short one across it, so for a small deep nucleus no lateral vertex enters the
    # pool at all (measured for CeA on three subjects, 2026-12-18). The ceiling is a
    # search restriction, not a hardware limit: it is passed per run and nothing
    # records it in a config (PI, 2026-12-18).
    _max_dist = tp.get("max_distance")
    if max_distance is not None:
        _max_dist = max_distance
        print(f"    distance ceiling {tp['max_distance']:.0f} -> {_max_dist:.0f} mm "
              f"(vertex to ROI; with the {additional_offset:.0f} mm pad the focus "
              f"lands by about {_max_dist + additional_offset:.0f} mm)")
    best_vtx, metrics, angle_exceeded = select_best_vtx(
        target_folder=target_folder,
        max_angle=tp["max_angle"],
        max_distance=_max_dist,
        min_distance=_min_dist,
        top_pct=top_pct,
    )
    print(f"  Best vertex: {best_vtx}")
    print(f"    distance_mm    : {metrics['distance_mm']:.2f}")
    print(f"    angle_deg      : {metrics['angle_deg']:.1f}"
          + ("  [ANGLE WARNING]" if angle_exceeded else ""))
    print(f"    intersection_mm: {metrics['intersection_mm']:.2f}")
    print(f"    n_valid        : {metrics['n_valid']}")

    # -- Step 4-3: run placement -----------------------------------------------
    print(f"  run_plantus_placement (vertex {best_vtx}) ...")
    with _suppress_wb_view(not show_placement):
        run_plantus_placement(
            vertex_idx=best_vtx,
            sub_id_full=sub_id_full,
            sub_id_bare=sub_id_bare,
            m2m_dir=m2m_dir,
            target_name=target_name,
            target_side=target_side,
            tp=tp,
            additional_offset=additional_offset,
            dry_run=False,
        )

    # -- Step 4-4: export BrainSight coordinates --------------------------------
    print("  write_brainsight_for_vtx ...")
    bs_path = write_brainsight_for_vtx(
        m2m_dir=m2m_dir,
        sub_id_full=sub_id_full,
        target_name=target_name,
        target_side=target_side,
        coordinate_system=cfg.get("coordinate_system", "NIfTI:S:Scanner"),
    )
    print(f"  BrainSight file: {bs_path}")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Batch PlanTUS automated placement runner (Step 4).",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    p.add_argument(
        "--config", metavar="YAML", default=None,
        help="An experiment's pipeline YAML: its sub_list_dir names the subject folder.",
    )
    p.add_argument(
        "--station", metavar="YAML", default=None,
        help="Station YAML. Default: the one config/sites/THIS_STATION names.",
    )
    p.add_argument(
        "--sub-list-dir", metavar="DIR", default=None,
        help="Subject folder, relative to the station's data_root or absolute. "
             "Default: the --config pipeline YAML's sub_list_dir.",
    )
    grp = p.add_mutually_exclusive_group(required=True)
    grp.add_argument(
        "--sub", metavar="SUB_ID",
        help="Single subject ID (e.g. sub-S04 or S04).",
    )
    grp.add_argument(
        "--sub-list", metavar="FILE",
        help="Text file with one subject ID per line (# comments ignored).",
    )
    p.add_argument(
        "--target", required=True,
        help="PlanTUS target label (must match mask label from step 3).",
    )
    p.add_argument(
        "--side", default="",
        help="Side suffix: _R, _L, or '' for bilateral.",
    )
    p.add_argument(
        "--additional-offset", type=float, default=0.0,
        dest="additional_offset",
        help="Extra gel/pad thickness between exit plane and skin (mm).",
    )
    p.add_argument(
        "--top-pct", type=float, default=0.8,
        dest="top_pct",
        help=(
            "Fraction of max intersection defining top-candidate pool for "
            "vertex selection (0.8 = keep vertices with >= 80%% of best intersection)."
        ),
    )
    p.add_argument(
        "--max-distance", type=float, default=None,
        dest="max_distance",
        help=(
            "Ceiling in mm on the vertex-to-ROI distance for vertex selection, "
            "replacing the transducer's max_focal_depth_mm for this run. For "
            "exploring an approach the intersection ranking never reaches. Not a "
            "hardware limit and not read from any config; the focus lands by about "
            "this value plus the pad."
        ),
    )
    p.add_argument(
        "--skip-scene", action="store_true",
        dest="skip_scene",
        help="Skip prepare_plantus_scene; use existing scene in PlanTUS output dir.",
    )
    p.add_argument(
        "--show-placement", action="store_true",
        help="Let PlanTUS open its Workbench window after each placement. Off "
             "by default: os.system blocks, so a batch run would stop at every "
             "subject. The placement figure is written either way.",
    )
    p.add_argument(
        "--dry-run", action="store_true",
        help="Validate inputs and build scene only; skip vertex selection and placement.",
    )
    p.add_argument(
        "--overwrite-scene", action="store_true", dest="overwrite_scene",
        help="Re-run prepare_plantus_scene even if scene already exists.",
    )
    return p.parse_args()


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    args = parse_args()

    cfg  = load_station_config(args.station)
    station_yaml = Path(cfg["station_yaml"])
    tcfg = load_transducer_config(cfg, station_yaml)
    tp   = transducer_params(tcfg)

    setup_environment(cfg)

    sub_list_dir = args.sub_list_dir or (read_pipeline_selection(args.config)[0] if args.config else None)
    if sub_list_dir:
        cfg["sub_list_dir"] = str(Path(sub_list_dir).expanduser())
    data_dir = resolve_data_dir(cfg)
    subjects = [args.sub] if args.sub else parse_sub_list(args.sub_list)

    print(f"Site:       {cfg.get('site', '?')} / {cfg.get('station', '?')}")
    print(f"Transducer: {tcfg.get('name', '?')}")
    print(f"Data dir:   {data_dir}")
    print(f"Target:     {args.target}{args.side}")
    print(f"Subjects:   {len(subjects)}")
    if args.dry_run:
        print("Mode:       DRY RUN")
    print()

    skip_scene = args.skip_scene and not getattr(args, "overwrite_scene", False)

    n_ok = n_fail = 0
    for sub_id in subjects:
        print(f"--- {sub_id} ---")
        try:
            run_one(
                sub_id=sub_id,
                data_dir=data_dir,
                station_yaml=station_yaml,
                cfg=cfg,
                tp=tp,
                target_name=args.target,
                target_side=args.side,
                additional_offset=args.additional_offset,
                top_pct=args.top_pct,
                max_distance=args.max_distance,
                skip_scene=skip_scene,
                dry_run=args.dry_run,
                show_placement=args.show_placement,
            )
            n_ok += 1
        except Exception as e:
            print(f"  ERROR: PlanTUS failed for {sub_id}: {e}")
            n_fail += 1
        print()

    print("=" * 50)
    print(f"Summary: {n_ok} completed  {n_fail} failed")
    if n_fail:                       # run_prepall reads the exit code
        sys.exit(1)


if __name__ == "__main__":
    main()

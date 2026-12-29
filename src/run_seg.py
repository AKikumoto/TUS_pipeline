#!/usr/bin/env python3
"""
src/run_seg.py
Batch runner — Step 1: SimNIBS charm segmentation.

Runs `charm` (CharActerization of head anatomy from MR images) for one or more
subjects.  All paths are resolved from this machine's station YAML.

Algorithm
---------
For each subject:
1. (Optional) fix qform/sform mismatch with ``fslorient -copysform2qform``.
2. Run ``charm <sub_id_full> <t1_path>`` in the subject directory.
3. Add the cortical atlases (a2009s, DK40, HCP_MMP1) with ``subject_atlas``,
   about 15 s. TUS does not read them; a cortical TI target does. A failure
   here is a warning, not an error.

A subject whose head model exists is skipped; if an atlas is missing, only the
atlases are made.

This script runs in the standard Python environment (no SimNIBS Python required
for the script itself; SimNIBS ``charm`` binary must be in PATH).

Usage — single subject:
    python run_seg.py \\
        --sub-list-dir SUB_LIST_PREP \\
        --sub   sub-S04 \\
        [--fix-qform] [--overwrite] [--dry-run]

Usage — batch:
    python run_seg.py \\
        --sub-list-dir SUB_LIST_PREP \\
        --sub-list  subjects.txt \\
        [--fix-qform] [--overwrite] [--dry-run]

Outputs (per subject):
    {data_dir}/derivatives/SimNIBS/{sub_id_full}/m2m_{sub_id_bare}/
        final_tissues.nii.gz
        final_tissues_LUT.txt
        T1.nii.gz
        {sub_id_bare}.msh
        segmentation/{lh,rh}.{sub_id_bare}_{atlas}.annot
"""

import argparse
import subprocess
import sys
from pathlib import Path

# ---------------------------------------------------------------------------
# Locate utils.py (same directory as this script)
# ---------------------------------------------------------------------------
_SRC_DIR = str(Path(__file__).resolve().parent)
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

from configs import load_station_config, read_pipeline_selection, normalise_sub_id, parse_sub_list, resolve_data_dir
from steps import process_subject


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Batch charm segmentation runner (Step 1).",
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
        "--fix-qform", action="store_true",
        help="Run fslorient -copysform2qform before charm (recommended).",
    )
    p.add_argument(
        "--overwrite", action="store_true",
        help="Re-run charm even if m2m output directory already exists.",
    )
    p.add_argument(
        "--dry-run", action="store_true",
        help="Print commands without executing.",
    )
    return p.parse_args()


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    args = parse_args()

    cfg = load_station_config(args.station)
    sub_list_dir = args.sub_list_dir or (read_pipeline_selection(args.config)[0] if args.config else None)
    if sub_list_dir:
        cfg["sub_list_dir"] = str(Path(sub_list_dir).expanduser())
    data_dir = resolve_data_dir(cfg)

    print(f"Site:     {cfg.get('site', '?')} / {cfg.get('station', '?')}")
    print(f"Data dir: {data_dir}")
    if args.dry_run:
        print("Mode:     DRY RUN")
    print()

    # Build subject list
    subjects = [args.sub] if args.sub else parse_sub_list(args.sub_list)
    print(f"Subjects: {len(subjects)}")
    print()

    n_ok = n_skip = n_fail = 0
    for sub_id in subjects:
        print(f"--- {sub_id} ---")
        try:
            ok = process_subject(
                sub_id,
                data_dir,
                cfg,
                fix_qform=args.fix_qform,
                overwrite=args.overwrite,
                dry_run=args.dry_run,
            )
            if ok:
                n_ok += 1
            else:
                n_skip += 1
        except subprocess.CalledProcessError as e:
            print(f"  ERROR: charm failed for {sub_id}: {e}")
            n_fail += 1
        print()

    print("=" * 50)
    print(f"Summary: {n_ok} completed  {n_skip} skipped  {n_fail} failed")
    if n_fail:                       # run_prepall reads the exit code
        sys.exit(1)


if __name__ == "__main__":
    main()

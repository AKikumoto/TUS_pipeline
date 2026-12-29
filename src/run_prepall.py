#!/usr/bin/env python3
"""
src/run_prepall.py
Master pipeline orchestrator — Steps 1, 3, 4 and 5 end-to-end.

Runs the full TUS preparation pipeline for one or more subjects:
  [seg]      Step 1: SimNIBS charm segmentation
  [reg]      Step 3: ANTs inverse registration (MNI → native)
  [com]      Step 4a: Centre-of-Mass targeting + BrainSight export (identity rotation)
  [plantus]  Step 4b: PlanTUS automated placement (best vertex, real transducer matrix)
  [sweep]    Step 4-5: placement sweep, acoustic only (run_sweep.py), for choosing a vertex
  [babel]    Step 5:  BabelBrain domain, acoustic and thermal simulation

Note: ``com`` and ``plantus`` are independent and can both be run as a cross-check.
``sweep`` builds its own PlanTUS scene, so it does not need ``plantus``.
With ``sweep`` and ``babel`` in one run, babel runs once for each of the first
three rows of the VERTICES_EXPLORED.md the sweep has just written, in the
table's own order, and takes no ``vtx``.  Alone and without ``vtx``, babel
takes the newest vtx folder, which after a sweep is the last candidate solved,
not a chosen one: give ``vtx`` then.

Each step is modular: individual steps can be activated or deactivated via
``--steps`` (or the ``steps`` key in the pipeline YAML).  Subjects run
sequentially.  For each subject, ``seg`` runs once; the other steps then run
in order for each target in turn.  A failed step skips the steps after it for
that target, and a failed ``seg`` skips the subject.  Each step's start and
end are timestamped, for a log read later.  The exit code is 1 when any step
failed.

Internal design
---------------
It runs from top to bottom without functions, in the numbered sections below.
Each step is a subprocess, run with the current Python interpreter
(``sys.executable``):
  seg     → src/run_seg.py
  reg     → src/run_reg.py
  com     → src/run_com.py
  plantus → src/run_planTUS.py
  sweep   → src/run_sweep.py      (no dry run of its own: --dry-run prints its command)
  babel   → src/run_babelbrain.py

Every step requires the mri conda environment (antspy, nilearn, SimNIBS 4.6+
pip-installed).  Activate it before running this script.

On a machine whose station YAML says ``scheduler: slurm`` this script does no
work itself: it submits the same command line as one job, through the station's
``job_script``, and prints the job id.  ``SLURM_JOB_ID`` is set inside that job,
so there the work runs.  The job's options are the station's ``sbatch: gpu``
when the run asks for sweep or babel, which call BabelBrain, and ``sbatch: cpu``
otherwise.  ``--no-submit`` runs it here anyway, and ``--dry-run`` prints the
sbatch line without submitting it.

The tus-prepare skill (.claude/skills/tus-prepare/SKILL.md) runs this script
with --steps seg,reg,sweep,babel under nohup (on a cluster, letting it submit):
one run from the head model to the thermal result of the sweep's first three
candidates.  A thermal run on its own is run_babelbrain.py --vtx, or this
script with --steps babel --vtx, one placement at a time.

Usage — pipeline YAML (recommended for multi-subject batch):
    python run_prepall.py --config pipeline.yaml [--steps seg,reg,plantus,babel] [--dry-run]

Usage — inline CLI (single subject or quick run):
    python run_prepall.py \\
        --sub-list-dir SUB_LIST_PREP \\
        --mask       masks/standardized/aMCC_NeuroSynthTopic112_mask_MNI.nii.gz \\
        --mask-label aMCC_NeuroSynthTopic112 \\
        --subjects   sub-01 sub-02 sub-03 \\
        --steps      seg,reg,plantus,babel \\
        [--target-side _R] [--additional-offset 0.0] \\
        [--stim config/stimulation/stimulation_hippocampus_offline_Pan2025.yaml] \\
        [--vtx 10202] [--reuse-files] [--skip-thermal] \\
        [--ants-type SyN] [--intensity-norm histogram_match] \\
        [--fix-qform] [--dry-run]

    Several targets: list the files after one --mask and the labels after
    one --mask-label, in the same order:
        --mask a.nii.gz b.nii.gz --mask-label A B
    A repeated --mask or --mask-label keeps only its last list.

Pipeline YAML format
--------------------
Paths are absolute (~ allowed) or relative to this package's folder (the one
holding src/), wherever the YAML is, so one YAML serves every machine; except
sub_list_dir, which is relative to the station's data_root.  The YAML names
no machine: the station YAML is the one this machine's config/sites/THIS_STATION
names, or the one passed with --station.  A template is in
config/template_pipeline.yaml.

    sub_list_dir:   SUB_LIST_PREP                    # required
    segmentation:   SimNIBS                          # the four method choices,
    targeting:      PlanTUS                          # checked against what this
    acoustic_sim:   BabelBrain                       # version runs
    thermal_sim:    BabelBrain
    mask:           masks/standardized/aMCC_NeuroSynthTopic112_mask_MNI.nii.gz
    mask_label:     aMCC_NeuroSynthTopic112
    target_name:    aMCC_NeuroSynthTopic112   # optional, defaults to mask_label
    target_side:    _R
    additional_offset: 0.0
    registration_type: SyN                   # SyN | SyNCC | Affine
    intensity_norm:    histogram_match        # histogram_match | imath_normalize | none
    z_threshold:       0.0
    fix_qform:         true
    top_pct:           0.9
    steps:             [seg, reg, com, plantus, babel]   # default: seg, reg, plantus
    stim:              config/stimulation/...yaml        # required for sweep and babel
    stratify:          7                                 # sweep: see run_sweep.py
    vtx:               10202                             # babel: default newest
    reuse_files:       false                             # babel
    skip_thermal:      false                             # babel
    subjects:
      - sub_id: sub-01
      - sub_id: sub-02
        target_side: _L
        additional_offset: 2.0
      - sub_id: sub-03
        skip: true

Several targets: a ``targets`` list in place of mask, mask_label and
target_name.  ``vtx`` then cannot be given, since it names one placement.

    targets:
      - mask:       ../masks/standardized/alEC_Maass2015_mask_MNI.nii.gz
        mask_label: alEC_Maass2015
      - mask:       ../masks/standardized/pmEC_Maass2015_mask_MNI.nii.gz
        mask_label: pmEC_Maass2015
        target_name: pmEC_Maass2015          # optional, defaults to mask_label
        additional_offset: 20.0              # optional; replaces the subject's
                                             # pad for this target
"""

import argparse
import os
import re
import shlex
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

_SRC_DIR = Path(__file__).resolve().parent
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))
import yaml
from configs import (STATION_KEY_MESSAGE, load_station_config, load_subject_list,
                     mask_suffix, resolve_data_dir, resolve_sub_dirs,
                     validate_pipeline_config)

# Flush each line, so in a log file these lines stay in order with the
# runners' own output.
sys.stdout.reconfigure(line_buffering=True)


# ---------------------------------------------------------------------------
# 1. Command line
# ---------------------------------------------------------------------------

p = argparse.ArgumentParser(
    description="TUS preparation pipeline orchestrator (Steps 1, 3, 4, 5).",
    formatter_class=argparse.RawDescriptionHelpFormatter,
    epilog=(
        "Run with --config for multi-subject batch (recommended).\n"
        "Run with --sub-list-dir/--mask/--subjects for quick single-target runs.\n"
    ),
)

# Config file vs inline
p.add_argument(
    "--config", metavar="YAML",
    help="Pipeline YAML (subject folder, mask, subjects, steps, options). "
         "CLI args override YAML values.",
)

# Core settings (can also be in YAML)
p.add_argument("--station",    metavar="YAML",
               help="Station YAML. Default: the one config/sites/THIS_STATION names.")
p.add_argument("--sub-list-dir", metavar="DIR", dest="sub_list_dir",
               help="Subject folder, relative to the station's data_root or "
                    "absolute. Replaces the pipeline YAML's.")
p.add_argument("--mask",       nargs="+", metavar="FILE",
               help="MNI-space mask NIfTI; several for several targets.")
p.add_argument("--mask-label", nargs="+", metavar="LABEL", dest="mask_label",
               help="Mask label (used in output filenames); one per --mask, "
                    "in the same order.")
p.add_argument("--target-name", metavar="LABEL", dest="target_name",
               help="PlanTUS target label (defaults to --mask-label). "
                    "One target only.")
p.add_argument("--target-side", default=None, dest="target_side",
               metavar="_R|_L|''",
               help="Side suffix for PlanTUS target.")
p.add_argument("--stim", metavar="YAML", default=None,
               help="Stimulation protocol YAML. Required for the sweep and babel steps.")
p.add_argument("--vtx", type=int, default=None, metavar="N",
               help="Placement for the babel step. Default: the newest.")
p.add_argument("--reuse-files", action="store_true", default=None,
               help="babel: skip a stage whose output already exists.")
p.add_argument("--skip-thermal", action="store_true", default=None,
               help="babel: stop after the acoustic stage.")
p.add_argument("--additional-offset", type=float, default=None,
               dest="additional_offset",
               help="Gel/pad offset in mm for PlanTUS.")

# Subject list
grp = p.add_mutually_exclusive_group()
grp.add_argument("--subjects",    nargs="+", metavar="SUB_ID",
                 help="Inline subject IDs.")
grp.add_argument("--subject-list", metavar="FILE", dest="subject_list",
                 help="Text or YAML subject list file.")

# Step control
p.add_argument(
    "--steps", metavar="seg,reg,plantus", default=None,
    help="Comma-separated steps to run (default: seg,reg,plantus). "
         "Valid: seg, reg, com, plantus, sweep, babel. "
         "com and plantus are independent and can both be run; "
         "babel after sweep runs the sweep's first three candidates.",
)

# Seg options
p.add_argument("--fix-qform", action="store_true", dest="fix_qform",
               help="Run fslorient -copysform2qform before charm (seg step).")

# Reg options
p.add_argument("--ants-type", default=None,
               choices=["Affine", "SyN", "SyNCC"], dest="ants_type",
               help="ANTs registration type (reg step).")
p.add_argument("--intensity-norm", default=None,
               choices=["histogram_match", "imath_normalize", "none"],
               dest="intensity_norm",
               help="MNI template intensity normalisation (reg step).")
p.add_argument("--z-threshold", type=float, default=None, dest="z_threshold",
               help="Voxel threshold for CoM (reg step).")
p.add_argument("--no-gm-cut", action="store_false", default=None, dest="gm_cut",
               help="Keep the whole native mask, not only its gray matter (reg "
                    "step), for a target with none, such as LC. In a pipeline "
                    "YAML: gm_cut: false, on its own or in a target's entry.")

# PlanTUS options
p.add_argument("--top-pct", type=float, default=None, dest="top_pct",
               help="Top-candidate fraction for best-vertex selection (plantus step).")
p.add_argument("--max-distance", type=float, default=None, dest="max_distance",
               help="Ceiling in mm on the vertex-to-ROI distance for this run "
                    "(plantus step), replacing the transducer's "
                    "max_focal_depth_mm. For exploring an approach the "
                    "intersection ranking never reaches. Passed per run only: "
                    "no pipeline YAML key sets it.")

# Global
p.add_argument("--no-submit", action="store_true", dest="no_submit",
               help="Run here even where the station has a scheduler.")
p.add_argument("--dry-run", action="store_true",
               help="Validate and print commands without executing.")

args = p.parse_args()

if not args.config and not args.sub_list_dir:
    sys.exit("ERROR: provide --config or --sub-list-dir (with --mask, --subjects/--subject-list).")


# ---------------------------------------------------------------------------
# 2. The pipeline YAML and the command line, merged into one config.
#    The command line wins where both give a value.
# ---------------------------------------------------------------------------

cfg: dict[str, Any] = {}

if args.config:
    config_path = Path(args.config).expanduser().resolve()
    with open(config_path) as fh:
        raw = yaml.safe_load(fh) or {}
    if "site" in raw or "station" in raw:
        sys.exit(STATION_KEY_MESSAGE)
    cfg.update(raw)
    if "targets" in raw and {"mask", "mask_label", "target_name"} & raw.keys():
        sys.exit("ERROR: the pipeline YAML has both 'targets' and "
                 "mask/mask_label/target_name; use one or the other.")
    # Resolve relative paths in YAML against this package's folder
    _base = _SRC_DIR.parent
    # (~ is expanded first, so ~/... counts as absolute)
    for key in ("mask", "stim"):
        if key in cfg and cfg[key]:
            _p = Path(str(cfg[key])).expanduser()
            cfg[key] = str(_p if _p.is_absolute() else (_base / _p).resolve())
    for t in cfg.get("targets") or []:
        if t.get("mask"):
            _p = Path(str(t["mask"])).expanduser()
            t["mask"] = str(_p if _p.is_absolute() else (_base / _p).resolve())

# CLI overrides
if args.sub_list_dir:
    cfg["sub_list_dir"] = args.sub_list_dir
if args.mask:
    cfg["mask"] = [str(Path(m).expanduser().resolve()) for m in args.mask]
if args.mask_label:
    cfg["mask_label"] = args.mask_label
if args.target_name:
    cfg["target_name"] = args.target_name
if args.target_side:
    cfg["target_side"] = args.target_side
if args.additional_offset is not None:
    cfg["additional_offset"] = args.additional_offset
if args.stim:
    cfg["stim"] = str(Path(args.stim).expanduser().resolve())
if args.vtx is not None:
    cfg["vtx"] = args.vtx
if args.reuse_files:
    cfg["reuse_files"] = True
if args.skip_thermal:
    cfg["skip_thermal"] = True
if args.ants_type:
    cfg["registration_type"] = args.ants_type
if args.intensity_norm:
    cfg["intensity_norm"] = args.intensity_norm
if args.z_threshold is not None:
    cfg["z_threshold"] = args.z_threshold
if args.gm_cut is False:
    cfg["gm_cut"] = False
if args.top_pct is not None:
    cfg["top_pct"] = args.top_pct
if args.fix_qform:
    cfg["fix_qform"] = True

# Targets, each {mask, mask_label, target_name}: the YAML 'targets' list, or
# mask and mask_label (YAML or CLI, one or several, paired by order). The
# CLI replaces a YAML list.
if args.mask or args.mask_label or "targets" not in cfg:
    masks  = cfg.get("mask") or []
    labels = cfg.get("mask_label") or []
    masks  = masks  if isinstance(masks, list)  else [masks]
    labels = labels if isinstance(labels, list) else [labels]
    if masks and labels and len(masks) != len(labels):
        sys.exit(f"ERROR: {len(masks)} mask(s) but {len(labels)} mask label(s); "
                 "give one label per mask, in the same order.")
    cfg["targets"] = [{"mask": masks[i] if masks else None, "mask_label": label}
                      for i, label in enumerate(labels)]
for t in cfg["targets"]:
    t.setdefault("mask", None)
    t.setdefault("target_name", t.get("mask_label"))
if cfg.get("target_name"):
    if len(cfg["targets"]) != 1:
        sys.exit("ERROR: target_name applies to one target; with several, "
                 "give it per entry of a 'targets' list.")
    cfg["targets"][0]["target_name"] = cfg["target_name"]

# Steps: CLI flag takes precedence over YAML
if args.steps:
    cfg["steps"] = [s.strip() for s in args.steps.split(",")]
elif "steps" not in cfg:
    cfg["steps"] = ["seg", "reg", "plantus"]      # babel is opt-in: it is the
                                                  # expensive stage and needs a
                                                  # stimulation YAML

# Subject list: CLI takes precedence over YAML subjects
if args.subjects:
    cfg["subjects"] = [
        {
            "sub_id":            s,
            "target_side":       cfg.get("target_side", ""),
            "additional_offset": float(cfg.get("additional_offset", 0.0)),
        }
        for s in args.subjects
    ]
elif args.subject_list:
    cfg["subjects"] = load_subject_list(
        Path(args.subject_list).expanduser().resolve(),
        default_target_side=cfg.get("target_side", ""),
        default_offset=float(cfg.get("additional_offset", 0.0)),
    )
elif "subjects" in cfg:
    # YAML subjects: apply defaults and filter skips
    resolved = []
    for entry in cfg["subjects"]:
        if isinstance(entry, str):
            entry = {"sub_id": entry}
        if entry.get("skip"):
            continue
        resolved.append({
            "sub_id":            entry["sub_id"],
            "target_side":       entry.get("target_side",       cfg.get("target_side", "")),
            "additional_offset": float(entry.get("additional_offset", cfg.get("additional_offset", 0.0))),
        })
    cfg["subjects"] = resolved

# Defaults for optional fields
cfg.setdefault("target_side",      "")
cfg.setdefault("additional_offset", 0.0)
cfg.setdefault("registration_type", "SyN")
cfg.setdefault("intensity_norm",    "histogram_match")
cfg.setdefault("z_threshold",       0.0)
cfg.setdefault("fix_qform",         False)
cfg.setdefault("top_pct",           0.9)


# ---------------------------------------------------------------------------
# 3. Stop on what would fail or mislead later
# ---------------------------------------------------------------------------

errors = validate_pipeline_config(cfg)
if errors:
    for e in errors:
        print(f"ERROR: {e}")
    sys.exit(1)

# The step runners, in this same directory
runners = {
    "seg":     _SRC_DIR / "run_seg.py",
    "reg":     _SRC_DIR / "run_reg.py",
    "com":     _SRC_DIR / "run_com.py",
    "plantus": _SRC_DIR / "run_planTUS.py",
    "sweep":   _SRC_DIR / "run_sweep.py",
    "babel":   _SRC_DIR / "run_babelbrain.py",
}
for step, path in runners.items():
    if step in cfg["steps"] and not path.exists():
        sys.exit(f"ERROR: runner not found: {path}")


# ---------------------------------------------------------------------------
# 3b. A station with a scheduler: submit this same command line as one job and
#     stop. Inside the job SLURM_JOB_ID is set, so there the run goes on to
#     section 4. Every value is the station's; nothing here names a machine.
# ---------------------------------------------------------------------------

station_cfg = load_station_config(args.station)
station_yaml = station_cfg["station_yaml"]

if station_cfg.get("scheduler") == "slurm" and not os.environ.get("SLURM_JOB_ID") \
        and not args.no_submit:
    package = _SRC_DIR.parent
    # The job script records the commit of the clone it was submitted from, and
    # runs from that folder. A relative path on the command line therefore means
    # the same thing in the job only if the submission is made from there too.
    if Path.cwd() != package:
        sys.exit(f"ERROR: submit from the package folder: {package}")

    # sweep and babel both call BabelBrain, so they need this machine's GPU
    which = "gpu" if {"sweep", "babel"} & set(cfg["steps"]) else "cpu"
    options = (station_cfg.get("sbatch") or {}).get(which)
    if not options or not station_cfg.get("job_script"):
        sys.exit(f"ERROR: {Path(station_yaml).name} says scheduler: slurm but has no "
                 f"'job_script' or no 'sbatch: {which}' entry.")

    # The log goes beside the data, as a local run's does, never in the package
    sub_dir = Path(cfg["sub_list_dir"]).expanduser()
    if not sub_dir.is_absolute():
        sub_dir = Path(station_cfg["data_root"]).expanduser() / sub_dir
    log_dir = sub_dir / "code" / "tus-pipeline" / "logs"

    job_name = f"tus_{'-'.join(cfg['steps'])}"
    submit = ["sbatch", "--parsable", f"--job-name={job_name}",
              f"--output={log_dir}/%x_%j.out", *shlex.split(options),
              str(package / station_cfg["job_script"]), *sys.argv[1:]]
    print("\n  " + " ".join(shlex.quote(a) for a in submit))

    if args.dry_run:
        print(f"  Dry run: the line above was not submitted "
              f"({Path(station_yaml).name}, sbatch: {which}).\n")
        sys.exit(0)
    log_dir.mkdir(parents=True, exist_ok=True)   # Slurm makes the file, not the folder
    job_id = subprocess.run(submit, check=True, capture_output=True,
                            text=True).stdout.strip()
    print(f"  Submitted job {job_id}: {log_dir}/{job_name}_{job_id}.out\n")
    sys.exit(0)


# ---------------------------------------------------------------------------
# 4. Each step, for every subject and target. seg runs once per subject; the
#    others run per target. A failed step skips the steps after it.
# ---------------------------------------------------------------------------

steps        = cfg["steps"]
target_steps = [s for s in steps if s != "seg"]
targets      = cfg["targets"] if target_steps else []
subjects     = cfg["subjects"]
n_total      = len(subjects)
dry_run      = args.dry_run

print("\n" + "=" * 60)
print("  run_prepall — TUS preparation pipeline")
print(f"  Station     : {Path(station_yaml).name}")
print(f"  Subject dir : {cfg['sub_list_dir']}")
print(f"  Steps       : {' -> '.join(steps)}")
print(f"  Subjects    : {n_total}")
for t in targets:
    mask_name = f"  ({Path(t['mask']).name})" if t.get("mask") else ""
    print(f"  Target      : {t['mask_label']}{mask_name}")
print(f"  Dry-run     : {dry_run}")
print(f"  Started     : {datetime.now():%Y-%m-%d %H:%M:%S}")
print("=" * 60 + "\n")
t_run = time.time()

results: dict[str, dict[str, str]] = {}  # "sub_id target" -> {step: "ok"/"fail"}

for idx, sub in enumerate(subjects, start=1):
    sub_id = sub["sub_id"]
    t_side = sub["target_side"]
    print(f"\n[{idx}/{n_total}] {sub_id}")

    seg_result: dict[str, str] = {}
    if "seg" in steps:
        print(f"\n  -- Step: seg --  {datetime.now():%Y-%m-%d %H:%M:%S}")
        t_step = time.time()
        cmd = [sys.executable, str(runners["seg"]), "--station", station_yaml, "--sub", sub_id]
        if cfg.get("fix_qform", False):
            cmd.append("--fix-qform")
        if cfg.get("sub_list_dir"):
            cmd += ["--sub-list-dir", cfg["sub_list_dir"]]
        if dry_run:
            cmd.append("--dry-run")
        print(f"  [seg] {' '.join(cmd)}")
        rc = subprocess.run(cmd).returncode
        seg_result["seg"] = "ok" if rc == 0 else f"fail(rc={rc})"
        status = "OK" if rc == 0 else f"FAILED (rc={rc})"
        print(f"  [seg] {status}  {datetime.now():%H:%M:%S}, "
              f"{(time.time() - t_step) / 60:.1f} min")
    if not targets:
        results[sub_id] = seg_result

    for target in targets:
        label = target["mask_label"]
        # A target's own pad replaces the subject's for that target
        offset = float(target.get("additional_offset", sub["additional_offset"]))
        row_results = results[f"{sub_id} {label}{t_side}"] = dict(seg_result)
        failed = seg_result.get("seg", "ok") != "ok"

        for step in target_steps:
            if failed:               # a later step would run on a broken input
                row_results[step] = "skipped"
                print(f"\n  -- Step: {step} [{label}] -- skipped: an earlier step failed")
                continue
            print(f"\n  -- Step: {step} [{label}] --  {datetime.now():%Y-%m-%d %H:%M:%S}")
            t_step = time.time()
            cmd = [sys.executable, str(runners[step]),
                   "--station", station_yaml, "--sub", sub_id]

            if step == "reg":
                cmd += [
                    "--mask",           target["mask"],
                    "--mask-label",     label,
                    "--ants-type",      cfg.get("registration_type", "SyN"),
                    "--intensity-norm", cfg.get("intensity_norm", "histogram_match"),
                    "--z-threshold",    str(float(cfg.get("z_threshold", 0.0))),
                ]
                if not bool(target.get("gm_cut", cfg.get("gm_cut", True))):
                    cmd.append("--no-gm-cut")

            elif step == "com":
                cmd += [
                    "--mask-label", label,
                    "--side",       t_side,
                    "--threshold",  str(float(cfg.get("z_threshold", 0.0))),
                ]

            elif step == "plantus":
                cmd += [
                    "--target",            target["target_name"],
                    "--side",              t_side,
                    "--additional-offset", str(offset),
                    "--top-pct",           str(float(cfg.get("top_pct", 0.9))),
                ]
                if args.max_distance is not None:
                    cmd += ["--max-distance", str(args.max_distance)]

            elif step == "sweep":
                # No --top-pct: the sweep's own 0.5 is deliberate (run_sweep.py, --top-pct).
                cmd += [
                    "--target",            target["target_name"],
                    "--side",              t_side,
                    "--stim",              cfg["stim"],
                    "--additional-offset", str(offset),
                ]
                if cfg.get("stratify"):
                    cmd += ["--stratify", str(int(cfg["stratify"]))]

            elif step == "babel":
                # No pad here: run_babelbrain reads it from the placement's depth
                # report, written by the plantus step.
                cmd += [
                    "--target", target["target_name"],
                    "--side",   t_side,
                    "--stim",   cfg["stim"],
                ]
                if cfg.get("vtx") is not None:
                    cmd += ["--vtx", str(cfg["vtx"])]
                if bool(cfg.get("reuse_files", False)):
                    cmd.append("--reuse-files")
                if bool(cfg.get("skip_thermal", False)):
                    cmd.append("--skip-thermal")

            if cfg.get("sub_list_dir"):
                cmd += ["--sub-list-dir", cfg["sub_list_dir"]]

            # babel after a sweep in this run: the first three rows of the table the
            # sweep has just written, in the table's own order, one run each
            vtx_runs = [[]]
            if step == "babel" and "sweep" in steps and not dry_run:
                m2m = resolve_sub_dirs(resolve_data_dir({**station_cfg, **cfg}), sub_id).m2m
                tables = sorted((m2m / "PlanTUS").glob(
                    f"*{target['target_name']}{mask_suffix(t_side)}/VERTICES_EXPLORED.md"))
                rows = re.findall(r"^\| (\d+) \|", tables[0].read_text(), flags=re.M) if tables else []
                vtx_runs = [["--vtx", v] for v in rows[:3]]
                print(f"  [babel] the sweep's first {len(vtx_runs)}: {' '.join(rows[:3])}")

            if step == "sweep":
                print(f"  [sweep] {' '.join(cmd)}")
                if dry_run:          # run_sweep has no dry run of its own
                    print("  [sweep] dry run: command printed, not run")
                    rc = 0
                else:
                    rc = subprocess.run(cmd).returncode
            else:
                if dry_run:
                    cmd.append("--dry-run")
                rc = 1 if not vtx_runs else 0     # no row in the table is a failure
                for extra in vtx_runs:
                    print(f"  [{step}] {' '.join(cmd + extra)}")
                    rc = subprocess.run(cmd + extra).returncode or rc

            row_results[step] = "ok" if rc == 0 else f"fail(rc={rc})"
            failed = rc != 0
            status = "OK" if rc == 0 else f"FAILED (rc={rc})"
            print(f"  [{step}] {status}  {datetime.now():%H:%M:%S}, "
                  f"{(time.time() - t_step) / 60:.1f} min")


# ---------------------------------------------------------------------------
# 5. Summary. The exit code is 1 when any step failed.
# ---------------------------------------------------------------------------

print("\n" + "=" * 60)
print("  SUMMARY")
print("=" * 60)
width = max([20] + [len(k) for k in results])
header = f"  {'Subject / target':<{width}}" + "".join(f"  {s:<10}" for s in steps)
print(header)
print("  " + "-" * (width - 2 + 12 * len(steps)))
all_ok = True
for sub_id, step_results in results.items():
    row = f"  {sub_id:<{width}}" + "".join(
        f"  {step_results.get(s, '-'):<10}" for s in steps
    )
    print(row)
    if any("fail" in v for v in step_results.values()):
        all_ok = False
print("=" * 60)
print("  All steps completed." if all_ok else "  Some steps FAILED -- check output above.")
print(f"  Finished {datetime.now():%Y-%m-%d %H:%M:%S}, {(time.time() - t_run) / 60:.1f} min")
print()
if not all_ok:
    sys.exit(1)

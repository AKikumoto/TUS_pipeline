"""
src/configs.py
Station, site and transducer configuration, subject IDs, paths and output names.

Split from utils.py on 2026-12-20; the function bodies are unchanged.
"""

import math
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, NamedTuple
import yaml


# --- Constants ---

#: Keys required in every station YAML. Used in: all steps.
REQUIRED_CONFIG_KEYS: list[str] = ["data_root", "fsl_bin"]

#: The one-line file that names this machine's station YAML, beside the station
#: files. Each machine has its own; it is not in git. Used in: load_station_config.
THIS_STATION: Path = Path(__file__).resolve().parent.parent / "config" / "sites" / "THIS_STATION"

#: What a pipeline YAML that still names a machine is told. Used in:
#: read_pipeline_selection, run_prepall.py.
STATION_KEY_MESSAGE: str = (
    "ERROR: the pipeline YAML has a 'site' or 'station' key. A pipeline YAML no "
    "longer names a machine: delete the key. This machine's station YAML is "
    "named in config/sites/THIS_STATION, or passed with --station.")

#: The method choices a pipeline YAML may name, and the values that run today.
#: Used in: validate_pipeline_config.
METHOD_CHOICES: dict[str, tuple[str, ...]] = {
    "segmentation": ("SimNIBS",),
    "targeting": ("PlanTUS", "CoM"),
    "acoustic_sim": ("BabelBrain",),
    "thermal_sim": ("BabelBrain",),
}

#: Path keys whose values should have ~ expanded. Used in: all steps.
_PATH_KEYS: tuple[str, ...] = (
    "data_root",
    "sub_list_dir",
    "simnibs_python",
    "simnibs_site_packages",
    "fsl_bin",
    "workbench_bin",
    "freesurfer_home",
    "atlases_dir",
)


# --- Config helpers ---

def load_station_config(yaml_path: str | Path | None = None) -> dict:
    """Load and validate one machine's config, the site's own facts included.

    Used in: all steps.

    A station YAML holds what is one machine's (paths, GPU, scheduler) and names
    its site in ``site:``. The site's own facts, the lab's equipment
    (transducer, neuronavigation, coordinate system), are in
    ``site_<site>.yaml`` beside it, written once however many machines the site
    has. Both are read and merged here, the station winning where both give a
    key, so every caller gets one dict. Neither names a subject folder or a
    method: those are an experiment's, in its pipeline YAML.

    Parameters
    ----------
    yaml_path:
        Path to a station YAML (e.g. ``config/sites/station_RIKEN_AK.yaml``).
        None, the default, takes the one this machine's ``THIS_STATION`` file
        names: one line, a station file's name in ``config/sites/``.

    Returns
    -------
    dict
        The merged config with all path values ``~``-expanded, and the station
        YAML's own path as ``station_yaml``.

    Raises
    ------
    SystemExit
        If either file does not exist or required keys are missing.
    """
    if yaml_path is None:
        if not THIS_STATION.exists():
            sys.exit(f"ERROR: this machine has no {THIS_STATION}. Write one line in "
                     "it, the name of this machine's station YAML in that folder "
                     "(e.g. station_UMD_AK.yaml), or pass --station.")
        yaml_path = THIS_STATION.parent / THIS_STATION.read_text().strip()
    yaml_path = Path(yaml_path).expanduser().resolve()
    if not yaml_path.exists():
        sys.exit(f"ERROR: station config not found: {yaml_path}")

    with open(yaml_path) as f:
        station = yaml.safe_load(f) or {}

    # The site layer, named by the station's own site: key. A station file that
    # names no site, or a site with no file, is read on its own: the required-key
    # check below is what then reports whatever is missing.
    cfg: dict = {}
    site_name = station.get("site")
    if site_name:
        site_yaml = yaml_path.parent / f"site_{site_name}.yaml"
        if site_yaml.exists():
            with open(site_yaml) as f:
                cfg.update(yaml.safe_load(f) or {})
        else:
            print(f"NOTE: site config not found, reading the station alone: {site_yaml}")
    cfg.update(station)

    missing = [k for k in REQUIRED_CONFIG_KEYS if k not in cfg]
    if missing:
        sys.exit(f"ERROR: station config missing required keys: {missing}")

    for key in _PATH_KEYS:
        if key in cfg and isinstance(cfg[key], str):
            cfg[key] = str(Path(cfg[key]).expanduser())

    # Auto-load the transducer YAML the site names
    tx_name = cfg.get("transducer")
    if tx_name:
        tx_yaml = yaml_path.parent.parent / "transducers" / f"{tx_name}.yaml"
        if tx_yaml.exists():
            with open(tx_yaml) as _tf:
                cfg["transducer_cfg"] = yaml.safe_load(_tf)
        else:
            print(f"NOTE: transducer config not found: {tx_yaml}")

    cfg["station_yaml"] = str(yaml_path)
    return cfg


def load_transducer_config(cfg: dict, station_yaml_path: str | Path) -> dict:
    """Load the transducer YAML named by ``cfg['transducer']``.

    Expected at ``config/transducers/{transducer_name}.yaml`` relative to the
    directory holding the station YAML; ``sys.exit`` when the key or the file is
    missing.

    Used in: step 04, run_planTUS.py, run_sweep.py.

    Parameters
    ----------
    cfg, station_yaml_path:
        Loaded config (:func:`load_station_config`) and the station YAML path
        that locates ``config/transducers/``.
    """
    station_yaml_path = Path(station_yaml_path).expanduser().resolve()
    transducer_name = cfg.get("transducer")
    if not transducer_name:
        sys.exit("ERROR: the site YAML names no transducer")

    t_path = station_yaml_path.parent.parent / "transducers" / f"{transducer_name}.yaml"
    if not t_path.exists():
        sys.exit(f"ERROR: transducer config not found: {t_path}")

    with open(t_path) as f:
        return yaml.safe_load(f)


def resolve_data_dir(cfg: dict) -> Path:
    """Return the absolute path to the subject-list data directory.

    Used in: steps 01, 04.

    ``sub_list_dir`` in the config may be an absolute path or relative to
    ``data_root``. No station or site YAML gives it: the caller sets it from the
    pipeline YAML or from ``--sub-list-dir``.

    Raises
    ------
    SystemExit
        If no subject folder was given, or the resolved directory does not exist.
    """
    data_root = Path(cfg["data_root"]).expanduser()
    if not cfg.get("sub_list_dir"):
        sys.exit("ERROR: no subject folder. Give sub_list_dir in the pipeline "
                 "YAML, or --sub-list-dir.")
    sub_list_dir = cfg["sub_list_dir"]
    d = Path(sub_list_dir)
    if not d.is_absolute():
        d = data_root / sub_list_dir
    if not d.exists():
        sys.exit(f"ERROR: data directory not found: {d}")
    return d


# --- Subject ID helpers ---

def normalise_sub_id(sub_id: str) -> tuple[str, str]:
    """Return ``(sub_id_full, sub_id_bare)``.

    Used in: all steps.

    Examples
    --------
    >>> normalise_sub_id("S04")
    ('sub-S04', 'S04')
    >>> normalise_sub_id("sub-S04")
    ('sub-S04', 'S04')
    """
    if sub_id.startswith("sub-"):
        return sub_id, sub_id[4:]
    return f"sub-{sub_id}", sub_id


# --- File helpers ---

class SubjectDirs(NamedTuple):
    """The four places a subject's files are in."""
    anat: Path   # the T1
    m2m: Path    # the head model, m2m_<ID>/
    tus: Path    # native masks, transforms, figures, ADOPTED.tsv
    nav: Path    # what neuronavigation needs


def resolve_sub_dirs(data_dir: Path, sub_id: str) -> SubjectDirs:
    """Return where one subject's files are.

    Used in: every step. The only place a subject's folders are named.
    """
    sub_full, sub_bare = normalise_sub_id(sub_id)
    data_dir, der = Path(data_dir), Path(data_dir) / "derivatives"
    anat = data_dir / sub_full / "anat"
    if not anat.exists():
        sys.exit(f"ERROR: subject directory not found: {anat}")
    return SubjectDirs(anat=anat,
                       m2m=der / "SimNIBS" / sub_full / f"m2m_{sub_bare}",
                       tus=der / "tus-pipeline" / sub_full,
                       nav=der / "navigation" / sub_full / "tus")


def find_t1(sub_dir: Path, sub_id_bare: str) -> Path:
    """Find a T1w NIfTI file in *sub_dir*.

    Used in: step 01, step 03 (run_reg.py).

    Search order:
    1. Strict BIDS: ``sub-{id}_T1w.nii.gz`` / ``.nii``
    2. Loose glob (suffix):  ``sub-{id}_T1w*.nii.gz`` / ``*.nii``
       (matches e.g. ``sub-S03_T1w_7T.nii``)
    3. Full BIDS glob (entities before T1w):  ``sub-{id}*_T1w.nii.gz`` / ``*.nii``
       (matches e.g. ``sub-S07_ses-01_acq-memprageRMS_desc-preproc_T1w.nii.gz``)
       If multiple files match, the first (sorted) is used with a warning.

    Raises
    ------
    SystemExit
        If no T1w file is found.
    """
    stem = f"sub-{sub_id_bare}_T1w"
    # 1. Strict BIDS match
    for suffix in (".nii.gz", ".nii"):
        candidate = sub_dir / (stem + suffix)
        if candidate.exists():
            return candidate
    # 2. Loose glob fallback — T1w followed by extra suffix (e.g. sub-S03_T1w_7T.nii)
    for pattern in (f"{stem}*.nii.gz", f"{stem}*.nii"):
        matches = sorted(sub_dir.glob(pattern))
        if matches:
            if len(matches) > 1:
                print(
                    f"WARNING: multiple T1w files found in {sub_dir}; "
                    f"using {matches[0].name}"
                )
            return matches[0]
    # 3. Full BIDS glob — BIDS entities before T1w (e.g. sub-S07_ses-01_acq-..._T1w.nii.gz)
    for pattern in (f"sub-{sub_id_bare}*_T1w.nii.gz", f"sub-{sub_id_bare}*_T1w.nii"):
        matches = sorted(sub_dir.glob(pattern))
        if matches:
            if len(matches) > 1:
                print(
                    f"WARNING: multiple T1w files found in {sub_dir}; "
                    f"using {matches[0].name}"
                )
            return matches[0]
    sys.exit(
        f"ERROR: T1w file not found in {sub_dir}\n"
        f"  Expected: {stem}.nii.gz, {stem}.nii, {stem}_*.nii[.gz], "
        f"or sub-{sub_id_bare}*_T1w.nii[.gz]"
    )


def output_exists_simnibs(m2m_dir: Path) -> bool:
    """Return True if SimNIBS charm output ``final_tissues.nii.gz`` exists.

    Used in: steps 01, test 01.
    """
    return (Path(m2m_dir) / "final_tissues.nii.gz").exists()


def parse_sub_list(path: str | Path) -> list[str]:
    """Read subject IDs from a plain-text file (one ID per line).

    Used in: steps 01, test 01, and :func:`load_subject_list`.

    Blank lines are ignored, and ``#`` starts a comment anywhere in a line.
    """
    lines = Path(path).expanduser().read_text().splitlines()
    return [s for s in (l.split("#")[0].strip() for l in lines) if s]


# --- Step 04 — PlanTUS target planning ---

# PlanTUS lives in PlanTUS/, beside src/
_PLANTUS_ROOT = Path(__file__).resolve().parent.parent / "PlanTUS"


def setup_environment(cfg: dict) -> None:
    """Extend PATH and set environment variables from the station config.

    Used in: step 04.
    """
    path_additions = []
    for key in ("fsl_bin", "workbench_bin"):
        v = cfg.get(key)
        if v:
            path_additions.append(str(Path(v).expanduser()))
    workbench_bin = cfg.get("workbench_bin")
    if workbench_bin:
        # One BSWIFT II node has no /usr/lib64/libGLU.so.1: the GPU node bswift2-compute-1-7,
        # where every GPU step runs. wb_command links against it, so each call from a GPU job
        # died with "libGLU.so.1: cannot open shared object file". That is how all 35 sweeps of
        # 2026-12-18 failed (jobs 5710391-5710425), each one at a candidate's place step, with
        # the acoustic stage of an already-placed vertex running fine just above it. The other
        # nodes have the library, which is why plantus on the main partition never showed it.
        # Workbench ships its own copy in libs_linux64_software_opengl/, a sibling of
        # bin_linux64/, and putting that folder on LD_LIBRARY_PATH resolves every library the
        # binary needs (checked in job 5710427, on that node). The folder holds libGL and
        # libGLU only, Mesa's software builds, and nothing else in the pipeline loads either:
        # charm is CLI, BabelBrain goes through CUDA. It exists only in a linux64 install, so
        # this is a no-op on a Mac.
        gl_libs = Path(workbench_bin).expanduser().parent / "libs_linux64_software_opengl"
        if gl_libs.is_dir():
            old_ld = os.environ.get("LD_LIBRARY_PATH", "")
            os.environ["LD_LIBRARY_PATH"] = f"{gl_libs}:{old_ld}" if old_ld else str(gl_libs)
            print(f"  GL libs     : {gl_libs} (on LD_LIBRARY_PATH)")
    fsl_bin = cfg.get("fsl_bin")
    if fsl_bin:
        # FSL writes nothing without FSLOUTPUTTYPE, and PlanTUS.py calls fslmaths to find the
        # air cavities. A shell that sources fsl.sh has both of these, which is why it never
        # showed on the Mac; a batch job has neither, and every FSL call then fails with its
        # volume never written, which PlanTUS reports much later as an empty
        # final_tissues_air.stl (BSWIFT job 5710239, 2026-12-17). setdefault, so a machine with
        # FSL configured keeps its own values. FSLDIR is the folder holding fsl_bin.
        os.environ.setdefault("FSLDIR", str(Path(fsl_bin).expanduser().parent))
        os.environ.setdefault("FSLOUTPUTTYPE", "NIFTI_GZ")
    freesurfer_home = cfg.get("freesurfer_home")
    if freesurfer_home:
        fsh = str(Path(freesurfer_home).expanduser())
        os.environ["FREESURFER_HOME"] = fsh
        path_additions.append(os.path.join(fsh, "bin"))
    simnibs_sp = cfg.get("simnibs_site_packages")
    if simnibs_sp:
        p = str(Path(simnibs_sp).expanduser())
        if p not in sys.path:
            sys.path.append(p)  # append (not insert) to avoid clobbering already-loaded packages
    if path_additions:
        os.environ["PATH"] = ":".join(path_additions) + ":" + os.environ.get("PATH", "")
    print("wb_command  :", subprocess.getoutput("which wb_command"))
    print("mris_convert:", subprocess.getoutput("which mris_convert"))
    print("fslmaths    :", subprocess.getoutput("which fslmaths"))


def transducer_params(tcfg: dict) -> dict:
    """Extract PlanTUS-relevant parameters from a transducer config dict.

    Used in: step 04.

    Returns a flat dict with keys:
      ``min_distance``, ``max_distance``, ``transducer_diameter``, ``max_angle``,
      ``plane_offset``, ``focal_distance_list``, ``flhm_list``,
      ``scene_template_path``, ``placement_template_path``, ``transducer_model_path``.

    Raises
    ------
    SystemExit
        If calibration data is missing.
    """
    cal = tcfg.get("calibration", {})
    focal_distance_list = cal.get("tpo_settings_mm") or cal.get("flhm_center_mm")
    flhm_list = cal.get("axial_flhm_mm")
    if not focal_distance_list or not flhm_list:
        sys.exit("ERROR: transducer config missing calibration.tpo_settings_mm / axial_flhm_mm")

    scene_tpl_name = tcfg.get("scene_template", "TUSTransducerPlacementPlanning_TEMPLATE.scene")
    scene_tpl_path = _PLANTUS_ROOT / "resources" / "scene_templates" / scene_tpl_name
    model_name = tcfg.get("transducer_model", "")
    model_path = (
        str(_PLANTUS_ROOT / "resources" / "transducer_models" / model_name)
        if model_name else ""
    )
    return {
        "min_distance"          : tcfg.get("min_focal_depth_mm"),
        "max_distance"          : tcfg.get("max_focal_depth_mm"),
        "transducer_diameter"   : tcfg["transducer_diameter_mm"],
        "max_angle"             : tcfg.get("max_angle_deg", 10),
        "plane_offset"          : tcfg["plane_offset_mm"],
        "focal_distance_list"   : focal_distance_list,
        "flhm_list"             : flhm_list,
        "scene_template_path"   : str(scene_tpl_path),
        "transducer_model_path" : model_path,
        "placement_template_path": str(
            _PLANTUS_ROOT / "resources" / "scene_templates"
            / "TUSTransducerPlacement_TEMPLATE.scene"
        ),
    }


# --- Naming ---
# One place that builds every downstream name, so the pieces cannot drift apart
# again. What they looked like before:
#
#   sub-S01_T1w_rHipp_L_OR_rHipp_R_BN_L_target_vtx27429_DPX_500_500kHz_6PPW_DataForSim.h5
#
# `_T1w_` said nothing (there is only native space), `_target_` was filler, the
# mask label carried step 02's boolean construction, and the side was glued on
# with the same underscore the label already used, so nothing could tell where
# the label ended and the side began.
#
#   sub-S01_rHipp_BN-L_vtx27429_DPX500-500kHz-6ppw_DataForSim.h5
#
# Side is separated by a hyphen for exactly that reason. Vertex numbers are NOT
# zero-padded: PlanTUS writes its own vtx folders as "vtx" + str(n)
# (PlanTUS.py:984), and matching third-party output is worth more than sortable
# names -- the alternative is patching someone else's filenames.

def stem_for(sub_id_full: str, target_name: str, target_side: str = "") -> str:
    """`{sub}_{target}[-{L|R}]` — the stem every downstream name starts from."""
    side = target_side.lstrip("_")
    return f"{sub_id_full}_{target_name}" + (f"-{side}" if side else "")


def mask_suffix(target_side: str = "") -> str:
    """`_mask` / `_mask-L` / `_mask-R` — the native mask (and PlanTUS folder).

    PlanTUS names its own output folder and every file inside it after this
    stem, so this is what propagates into the scene files too.
    """
    side = target_side.lstrip("_")
    return "_mask" + (f"-{side}" if side else "")


def load_babelbrain_tx_yaml(bb_dir, tx_system):
    """Load BabelBrain's own ``default.yaml`` for *tx_system*.

    Resolves ``Babel_{TXSYSTEM}*/default.yaml`` under ``{bb_dir}/BabelBrain/``
    (underscores removed from *tx_system*) so ring diameters
    (``InDiameters``, ``OutDiameters``) come from the tool, not a copy.
    ``FileNotFoundError`` when nothing matches.

    Used in: step 05 (5b), run_babelbrain.py.

    Parameters
    ----------
    bb_dir, tx_system:
        Root of the BabelBrain clone (``babelbrain_dir`` in the site config,
        expanded) and the transducer identifier, e.g. ``'DPX_500'``.

    Returns
    -------
    dict
    """
    import yaml as _yaml
    from pathlib import Path as _Path

    bb_dir = _Path(bb_dir)
    pattern = f"BabelBrain/Babel_{tx_system.replace('_', '')}*/default.yaml"
    matches = sorted(bb_dir.glob(pattern))
    if not matches:
        raise FileNotFoundError(
            f"Cannot find BabelBrain transducer YAML for {tx_system} "
            f"(searched: {bb_dir / pattern})"
        )
    with open(matches[0]) as _tf:
        return _yaml.safe_load(_tf)
_BASELINE_TEMPERATURE_C = 37.0       # body temperature the BHTE starts from; the


def fig_dir_for(tus_dir, target: str | None = None,
                stim: str | None = None) -> Path:
    """Return (and create) the figure directory for a target and protocol.

    ::

        reports/registration/        step-3 QC, one set per subject
        reports/{target}/            acoustic: depends on target and vertex
        reports/{target}/{stim}/     thermal: also depends on the protocol

    The protocol directory drops the target token the stimulation YAML
    already carries (``aMCC_.../aMCC_offline_ErrorMonitoring`` becomes
    ``aMCC_.../offline_ErrorMonitoring``). Sides share a directory, since
    ``_L`` / ``_R`` are in every filename. Acoustic figures sit above the
    protocol level because the same acoustic run feeds every thermal
    protocol; a copy under each would drift.

    Used in: step 03, step 05, run_reg.py, run_babelbrain.py.
    """
    out = Path(tus_dir) / "reports"
    out = out / "registration" if target is None else out / target
    if stim:
        out = out / _strip_target_prefix(stim, target)
    out.mkdir(parents=True, exist_ok=True)
    return out


def _strip_target_prefix(stim: str, target: str | None) -> str:
    """Drop the leading target token from a stimulation label.

    Stimulation YAMLs are named after their target, so nesting the label under
    the target directory repeated it::

        aMCC_NeuroSynthTopic112/aMCC_offline_ErrorMonitoring/

    Only the *directory* name is shortened; the label itself is untouched and
    still appears in every filename. That is safe because this is the one place
    the path is built -- writers and readers both come through fig_dir_for(),
    so they cannot disagree about where a thermal figure lives.

    Falls back to the full label whenever the first token is not part of the
    target, so an unrelated protocol keeps its name.
    """
    if not target:
        return stim
    head, _, rest = stim.partition("_")
    if rest and head.lower() in target.lower():
        return rest
    return stim


def _map_voxels(idx, src_affine, dst_affine, dst_shape):
    """Nearest voxel on another grid for each source voxel: ``(dst_idx, inside)``.

    *idx* is ``(n, 3)`` integer indices on the source grid; the result is the
    rounded destination index of each, through RAS, and a mask of those that
    land inside *dst_shape*. Used by :func:`roi_overlap` and
    :func:`lobe_csf_fraction`, which move the ROI and the focal lobe between
    the simulation grid, the ROI mask and the charm segmentation.
    """
    import numpy as np                                            # noqa: PLC0415
    import nibabel as nib                                         # noqa: PLC0415

    ras = nib.affines.apply_affine(src_affine, np.asarray(idx, dtype=float))
    dst = np.rint(nib.affines.apply_affine(np.linalg.inv(dst_affine), ras)).astype(int)
    inside = np.all((dst >= 0) & (dst < np.array(dst_shape)[None, :]), axis=1)
    return dst, inside


def _sub_affine(acoustic_file):
    """Affine of the ``*_FullElasticSolution_Sub.nii.gz`` beside a step-5b h5, or None.

    The one grid-to-world mapping of the stored field: index order as
    ``p_amp`` is stored (distal-first), one voxel shorter than ``p_amp`` in
    each dimension but sharing its origin. The ``affine`` key inside the h5
    is the full domain's and does not map the stored arrays; used for the QC
    ROI overlay it put every ROI voxel outside the grid, so no figure showed
    an ROI contour until 2026-09-21. Used by :func:`roi_overlap`,
    :func:`lobe_csf_fraction` and :func:`_roi_on_sim_grid`.
    """
    import nibabel as nib                                         # noqa: PLC0415

    acoustic_file = Path(acoustic_file)
    sub = sorted(acoustic_file.parent.glob(
        acoustic_file.name.replace("_DataForSim.h5", "_FullElasticSolution_Sub.nii.gz")))
    return nib.load(str(sub[0])).affine if sub else None


def _adopted_number(v, fmt):
    """A number formatted for a table cell; empty for a missing value."""
    if v is None or v == "" or (isinstance(v, float) and math.isnan(v)):
        return ""
    return format(float(v), fmt)


# --- Pipeline config ---

def read_pipeline_selection(config_path):
    """The subject folder and placements one experiment's pipeline YAML names.

    Paths resolve as in ``run_prepall.py``: absolute (``~`` allowed) or
    relative to this package's folder. There is one ``(subject, target, side,
    stim)`` per subject entry, target and side; ``target_side: ''``, the
    default, names both sides. ``stim`` is the stimulation YAML's label
    (:func:`fig_dir_for`), or None when the YAML names none.

    Used in: :func:`resolve_selection`.

    Returns
    -------
    sub_list_dir : str or None
    keep : list of tuple
    """
    config_path = Path(config_path).expanduser().resolve()
    with open(config_path) as fh:
        cfg = yaml.safe_load(fh) or {}
    if "site" in cfg or "station" in cfg:
        sys.exit(STATION_KEY_MESSAGE)

    def _abs(p):
        p = Path(str(p)).expanduser()
        return p if p.is_absolute() else (Path(__file__).resolve().parent.parent / p).resolve()

    # The protocol's label and the target names, as in the output file names
    stim = _abs(cfg["stim"]).stem.removeprefix("stimulation_") if cfg.get("stim") else None
    if cfg.get("targets"):
        targets = [t.get("target_name") or t["mask_label"] for t in cfg["targets"]]
    else:
        label = cfg.get("target_name") or cfg.get("mask_label")
        targets = label if isinstance(label, list) else [label]

    # One entry per subject, target and side, skipping the subjects marked skip
    keep = []
    for entry in cfg.get("subjects", []):
        entry = {"sub_id": entry} if isinstance(entry, str) else entry
        if entry.get("skip"):
            continue
        side = str(entry.get("target_side", cfg.get("target_side", ""))).lstrip("_")
        sub_full = normalise_sub_id(entry["sub_id"])[0]
        keep += [(sub_full, t, s, stim) for t in targets for s in ([side] if side else ["L", "R"])]
    return cfg.get("sub_list_dir"), keep


def load_subject_list(
    path: Path,
    default_target_side: str,
    default_offset: float,
) -> list[dict[str, Any]]:
    """Load subject list from a plain-text or YAML file.

    Used in: run_prepall.py (``--subject-list``).

    Each entry becomes ``{sub_id, target_side, additional_offset}``. A YAML
    entry may give its own side and pad, and ``skip: true`` leaves it out; a
    plain-text file gives one ID per line, ``#`` starting a comment.
    """
    if path.suffix in (".yaml", ".yml"):
        with open(path) as fh:
            data = yaml.safe_load(fh) or {}
        raw = data.get("subjects", data) if isinstance(data, dict) else data
        subjects = []
        for entry in raw:
            if isinstance(entry, str):
                entry = {"sub_id": entry}
            if entry.get("skip"):
                continue
            subjects.append({
                "sub_id":            entry["sub_id"],
                "target_side":       entry.get("target_side", default_target_side),
                "additional_offset": float(entry.get("additional_offset", default_offset)),
            })
        return subjects
    else:
        return [{"sub_id":            s,
                 "target_side":       default_target_side,
                 "additional_offset": default_offset}
                for s in parse_sub_list(path)]


def resolve_selection(config=None, station=None, sub=None, sub_list=None, sub_list_dir=None):
    """What :func:`reports.collect_adopted_rows` needs, from a pipeline YAML or the flags.

    Used in: run_status.py, run_place.py. Both read the same placements of the
    same subjects; one reports them and the other places the adopted ones, so
    this is the selection they share rather than two copies of it
    (PI, 2026-12-23).

    *config* is an experiment's pipeline YAML, which names the subject folder,
    the subjects and the placements; without it, *sub_list_dir* and one of
    *sub* (a list of IDs) or *sub_list* (a file) are required. *station* is a
    station YAML, by default this machine's (:func:`load_station_config`), and
    *sub_list_dir* overrides the YAML's subject folder.

    Adds BabelBrain's folder to ``sys.path``, which its transducer YAML needs.

    Returns
    -------
    tuple
        ``(data_dir, subjects, tx_cfg, bb_yaml, keep)``; *keep* is the
        placements the pipeline YAML names, or None without one.
    """
    keep, yaml_sub_dir = None, None
    if config:
        yaml_sub_dir, keep = read_pipeline_selection(config)
        subjects = sorted({k[0] for k in keep})
    else:
        subjects = list(sub) if sub else parse_sub_list(Path(sub_list).resolve())
    cfg = load_station_config(station)
    if sub_list_dir or yaml_sub_dir:
        cfg["sub_list_dir"] = str(Path(sub_list_dir or yaml_sub_dir).expanduser())
    data_dir = resolve_data_dir(cfg)

    # BabelBrain's transducer YAML, which the standoff check reads
    bb_dir = Path(cfg["babelbrain_dir"]).expanduser().resolve()
    if str(bb_dir) not in sys.path:
        sys.path.insert(0, str(bb_dir))
    tx_cfg = cfg["transducer_cfg"]
    return data_dir, subjects, tx_cfg, load_babelbrain_tx_yaml(bb_dir, tx_cfg["babelbrain_id"]), keep


def validate_pipeline_config(cfg: dict) -> list[str]:
    """Everything wrong with a resolved pipeline config, as messages.

    Used in: run_prepall.py. An empty list means the run may start.
    """
    errors = []
    if not cfg.get("sub_list_dir"):
        errors.append("'sub_list_dir' (the subject folder) is required.")
    for key, allowed in METHOD_CHOICES.items():
        if key in cfg and cfg[key] not in allowed:
            errors.append(f"'{key}: {cfg[key]}' cannot be run yet; "
                          f"this version runs: {', '.join(allowed)}.")
    steps   = set(cfg.get("steps", []))
    targets = cfg.get("targets", [])
    if {"reg", "com", "plantus", "sweep", "babel"} & steps:
        if not targets:
            errors.append("A target ('mask_label', or a 'targets' list) is "
                          "required for reg/com/plantus/sweep/babel steps.")
        for t in targets:
            if not t.get("mask_label"):
                errors.append(f"A target has no 'mask_label': {t}")
    if {"reg", "plantus"} & steps:
        for t in targets:
            if not t.get("mask"):
                errors.append("'mask' (MNI-space mask path) is required for "
                              f"reg/plantus steps: {t.get('mask_label')}")
            elif not Path(t["mask"]).exists():
                errors.append(f"mask not found: {t['mask']}")
    if "babel" in steps and cfg.get("vtx") is not None and len(targets) > 1:
        errors.append("'vtx' names one placement, so it takes one target.")
    if {"sweep", "babel"} <= steps and cfg.get("vtx") is not None:
        errors.append("with sweep, babel runs the first three rows of "
                      "VERTICES_EXPLORED.md; give no 'vtx'.")
    if not cfg.get("subjects"):
        errors.append("No subjects specified.")
    unknown_steps = set(cfg.get("steps", [])) - {"seg", "reg", "com", "plantus", "sweep", "babel"}
    if unknown_steps:
        errors.append(f"Unknown step(s): {unknown_steps}. "
                      f"Valid: seg, reg, com, plantus, sweep, babel.")
    if {"sweep", "babel"} & steps and not cfg.get("stim"):
        errors.append("'stim' (stimulation protocol YAML) is required for the "
                      "sweep and babel steps.")
    return errors

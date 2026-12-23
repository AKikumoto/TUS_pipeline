"""
src/steps.py
Step 01: SimNIBS segmentation (charm) and the atlases it adds.

Split from utils.py on 2026-12-20; the function bodies are unchanged.
"""

import subprocess
from pathlib import Path

from configs import find_t1, normalise_sub_id, output_exists_simnibs, resolve_sub_dir


#: Cortical atlases step 1 adds to every head model. Used in: step 01.
SUBJECT_ATLASES: tuple[str, ...] = ("a2009s", "DK40", "HCP_MMP1")


# --- Step 01 — SimNIBS segmentation (charm) ---

def run_fix_qform(t1_path: Path, fsl_bin: str, dry_run: bool) -> None:
    """Run ``fslorient -copysform2qform`` to align qform to sform.

    Used in: step 01.
    """
    fslorient = str(Path(fsl_bin) / "fslorient")
    cmd = [fslorient, "-copysform2qform", str(t1_path)]
    print(f"  [fix-qform] {' '.join(cmd)}")
    if not dry_run:
        result = subprocess.run(cmd, check=True, capture_output=True, text=True)
        if result.stderr:
            print(result.stderr)


def run_charm(sub_id: str, t1_path: Path, sub_dir: Path, dry_run: bool) -> None:
    """Run SimNIBS ``charm`` from the subject directory.

    Used in: step 01.

    charm writes ``m2m_{sub_id}/`` into the current working directory.
    Uses Popen with line-by-line streaming to avoid pipe-buffer deadlock
    that occurs with subprocess.run() during long-running processes.
    """
    cmd = ["charm", sub_id, str(t1_path)]
    print(f"  [charm]     {' '.join(cmd)}")
    print(f"  [cwd]       {sub_dir}")
    if not dry_run:
        with subprocess.Popen(
            cmd, cwd=str(sub_dir),
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, bufsize=1
        ) as proc:
            for line in proc.stdout:
                print(line, end="", flush=True)
            proc.wait()
        if proc.returncode != 0:
            raise subprocess.CalledProcessError(proc.returncode, cmd)


def run_subject_atlas(sub_id: str, sub_dir: Path, dry_run: bool) -> None:
    """Add the cortical atlases to a head model, with SimNIBS ``subject_atlas``.

    Used in: step 01.

    Writes ``m2m_{sub_id}/segmentation/{lh,rh}.{sub_id}_{atlas}.annot`` for each
    of ``SUBJECT_ATLASES``, about 15 s in all. No TUS step reads them; they are
    made here so that one head model serves TUS and TI, whichever comes first.
    A failure is therefore printed, not raised, and the next run of step 1 tries
    again. The command line is SimNIBS 4.6's.
    """
    m2m_dir = sub_dir / f"m2m_{sub_id}"
    for atlas in SUBJECT_ATLASES:
        cmd = ["subject_atlas", "-a", atlas, "-o", str(m2m_dir / "segmentation"), str(m2m_dir)]
        print(f"  [atlas]     {' '.join(cmd)}")
        if dry_run:
            continue
        try:
            subprocess.run(cmd, check=True, text=True,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        except (subprocess.CalledProcessError, FileNotFoundError) as e:
            print(getattr(e, "output", None) or "")
            print(f"  WARNING: atlas {atlas} not made for {sub_id}: {e}. "
                  "TUS does not need it; a cortical TI target does")


def process_subject(
    sub_id: str,
    data_dir: Path,
    cfg: dict,
    fix_qform: bool,
    overwrite: bool,
    dry_run: bool,
) -> bool:
    """Orchestrate qform-fix + charm + cortical atlases for one subject.

    Used in: step 01.

    A head model that exists is kept; if an atlas is missing, the three are made.

    Returns
    -------
    bool
        True on success, False if skipped.
    """
    sub_id_full, sub_id_bare = normalise_sub_id(sub_id)
    sub_dir = resolve_sub_dir(data_dir, sub_id_bare, sub_id_full)
    if not sub_dir.exists():
        print(f"  WARNING: subject directory not found: {sub_dir} — skipping")
        return False
    if output_exists_simnibs(sub_dir, sub_id_bare) and not overwrite:
        seg_dir = sub_dir / f"m2m_{sub_id_bare}" / "segmentation"
        if all((seg_dir / f"{h}.{sub_id_bare}_{a}.annot").exists()
               for h in ("lh", "rh") for a in SUBJECT_ATLASES):
            print(f"  SKIP: output exists for {sub_id_full} (use --overwrite to rerun)")
            return False
        print(f"  Head model exists for {sub_id_full}: adding the cortical atlases only")
        run_subject_atlas(sub_id_bare, sub_dir, dry_run)
        return True
    t1_path = find_t1(sub_dir, sub_id_bare)
    print(f"  T1:  {t1_path}")
    if fix_qform:
        run_fix_qform(t1_path, cfg["fsl_bin"], dry_run)
    # The bare label on purpose: SimNIBS reads the subject id back out of the m2m folder
    # name, and a tool that prefixes it (TI-Toolbox makes sub-<id>/) would otherwise get
    # "sub-sub-<label>". Everything else here stays BIDS, with the prefix (PI, 2026-12-16).
    run_charm(sub_id_bare, t1_path, sub_dir, dry_run)
    run_subject_atlas(sub_id_bare, sub_dir, dry_run)
    return True

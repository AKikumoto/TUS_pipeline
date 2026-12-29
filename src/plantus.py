"""
src/plantus.py
PlanTUS target planning: vertices, depth reports and the Workbench scene.

Split from utils.py on 2026-12-20; the function bodies are unchanged.
"""

import math
import os
import re
import shutil
import subprocess
import tempfile
import sys
import threading
import traceback
from pathlib import Path

from configs import _PLANTUS_ROOT, mask_suffix
from registration import find_roi_mask


_PLANTUS_CODE = _PLANTUS_ROOT / "code"


def find_plantus_target_folder(
    m2m_dir: Path,
    sub_id_full: str,
    target_name: str,
    target_side: str,
) -> Path:
    """Return the PlanTUS output folder for a given target.

    Used in: step 04.

    Searches ``{m2m_dir}/PlanTUS/`` for any subdirectory whose name ends
    with ``{target_name}_mask[-{side}]``.  This tolerates
    variation in the prefix left by earlier naming schemes
    because the folder name is derived from the actual mask filename by
    ``prepare_plantus_scene``.

    Raises
    ------
    SystemExit
        If no matching folder is found or more than one match exists.
    """
    plantus_dir = m2m_dir / "PlanTUS"
    pattern = f"*{target_name}{mask_suffix(target_side)}"
    matches = [p for p in plantus_dir.glob(pattern) if p.is_dir()] if plantus_dir.exists() else []
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        sys.exit(
            f"ERROR: multiple PlanTUS target folders match '{pattern}' in {plantus_dir}:\n"
            + "\n".join(f"  {m}" for m in matches)
        )
    sys.exit(f"ERROR: PlanTUS target folder not found: {plantus_dir / pattern}")


def _fold_obliquity(a):
    """Fold a skin-skull angle into [0, 90] degrees; idempotent.

    PlanTUS computes it as ``arccos(skin_normal . skull_normal)``
    (``PlanTUS/code/PlanTUS.py:352-357``), so the raw range is 0-180. Above
    90 the surfaces are still parallel: the nearest skull vertex lies on the
    inner table of the closed skull shell (SimNIBS tags 1007+1008) and its
    normal points the other way. Obliquity on bone is what the metric is for,
    so 179 and 1 mean the same thing; unfolded, such a vertex (178 of 4 628
    safe vertices on sub-S02) normalises as the worst incidence when it is
    near-perfect. Details in ``simulation_metrics.md``.

    Used by: :func:`prepare_plantus_scene` (writing the metric),
    :func:`select_best_vtx`, :func:`list_plantus_vertices`, :func:`describe_vtx`.
    """
    import numpy as _np                                          # noqa: PLC0415

    return _np.minimum(a, 180.0 - _np.asarray(a, dtype=float))


def skull_path_mm(m2m_dir, coords, roi_cog, step_mm: float = 0.25):
    """Bone traversed by the straight line from each scalp vertex to the ROI.

    PlanTUS scores a placement from the scalp surface alone (aim angle,
    distance, skin-skull angle, beam-ROI intersection) and never looks inside
    the skull, so a vertex on the jaw scores like one on the parietal bone;
    two EC placements chosen that way delivered 0.002 and 0.021 of peak at
    the target. Reads charm's ``final_tissues.nii.gz`` (7 compact, 8 spongy
    bone), so nothing new is computed; ~1 s for a 35 000-vertex scalp.

    A veto, not a score: it separates the catastrophic paths (14 and 42 mm)
    from the rest but does not rank the 4-10 mm band, where delivered
    intensity varies threefold with no thickness difference
    (``simulation_metrics.md``).

    Used by: :func:`select_best_vtx` (``max_skull_mm``).

    Returns compact, spongy and total thickness in mm, one entry per vertex.
    """
    import nibabel as nib
    import numpy as np

    seg_path = Path(m2m_dir) / "final_tissues.nii.gz"
    if not seg_path.is_file():
        raise FileNotFoundError(
            f"SimNIBS segmentation not found: {seg_path}\n"
            "  Needed for the skull-thickness veto. Re-run step 1 (charm), or "
            "pass max_skull_mm=None to skip the check."
        )
    img = nib.load(str(seg_path))
    vol = np.squeeze(np.asanyarray(img.dataobj)).astype(np.uint8)
    inv = np.linalg.inv(img.affine)
    shape = np.array(vol.shape)

    coords = np.asarray(coords, dtype=float)
    roi_cog = np.asarray(roi_cog, dtype=float)
    vec = roi_cog[None, :] - coords
    length = np.linalg.norm(vec, axis=1)

    # One sample count for every ray, set by the longest, so the whole sweep is
    # a single array op. Shorter rays are then oversampled, which costs memory
    # but not correctness: each sample carries its own ray's step length.
    n = max(int(np.nanmax(length) / step_mm), 2)
    t = np.linspace(0.0, 1.0, n)
    pts = coords[:, None, :] + t[None, :, None] * vec[:, None, :]
    ijk = np.rint(nib.affines.apply_affine(inv, pts.reshape(-1, 3))).astype(int)
    inside = np.all((ijk >= 0) & (ijk < shape[None, :]), axis=1)

    lab = np.zeros(len(ijk), dtype=np.uint8)
    lab[inside] = vol[ijk[inside, 0], ijk[inside, 1], ijk[inside, 2]]
    lab = lab.reshape(len(coords), n)

    step = (length / n)[:, None]
    compact = ((lab == 7) * step).sum(axis=1)
    spongy = ((lab == 8) * step).sum(axis=1)
    return compact, spongy, compact + spongy


def brain_floor_z(m2m_dir) -> float:
    """Lowest z (RAS, mm) at which brain tissue exists.

    Used to reject scalp vertices below the cranial vault. PlanTUS's avoidance
    mask covers eyes, ears and superficial vessels but not the face, jaw or
    neck: it passed a vertex 91 mm below its own target, on which no transducer
    could physically be placed, and whose beam then crossed 42 mm of skull base.

    Below the inferior extent of brain there is no vault to couple through, so
    this is a geometric fact about the head rather than a tuned threshold.
    """
    import nibabel as nib
    import numpy as np

    img = nib.load(str(Path(m2m_dir) / "final_tissues.nii.gz"))
    vol = np.squeeze(np.asanyarray(img.dataobj)).astype(np.uint8)
    idx = np.array(np.nonzero(np.isin(vol, (1, 2, 3))))   # WM, GM, CSF
    return float(nib.affines.apply_affine(img.affine, idx.T)[:, 2].min())


def write_foci_file(target_folder: Path, coords, rows,
                    filename: str = "best_vtx_marker_skin.foci",
                    verbose: int = 1) -> Path | None:
    """Write a wb_view foci file marking *rows* as named, coloured spheres.

    Foci sit above the surface instead of being painted into it, so nothing
    swallows them (marks drawn as rings of vertices vanished where candidates
    were dense); they carry a name, so the identify window says
    "ADOPTED vtx4799" rather than "-2"; and they need none of the three
    overlay slots a tab has.

    Used by: :func:`select_best_vtx`.

    Parameters
    ----------
    target_folder, coords, filename:
        PlanTUS target folder (``skin.surf.gii`` in it is the projection
        target), ``(n_vertices, 3)`` scalp coordinates, output name inside
        the folder.
    rows:
        ``(name, (r, g, b), vertex_index)`` per focus, colours 0-255. Avoid the
        metric palettes underneath: red is invisible on the red end of the
        distance map. White and magenta are used.

    Returns
    -------
    Path or None
        The foci file, or None if it could not be written.
    """
    out = target_folder / filename
    wb = shutil.which("wb_command")
    if wb is None:
        if verbose > 0:
            print("[foci] wb_command not on PATH — no foci written. "
                  "Run setup_environment() first.")
        return None
    if not rows:
        return None

    # -foci-create groups by class and takes one text file per class, two lines
    # per focus: the name alone, then colour and coordinates.  The per-focus RGB
    # lands in the file's FociNameColorTable, which is what wb_view reads --
    # its coloring type defaults to FEATURE_COLORING_TYPE_NAME.  Class colours
    # are left unset and stay black; they are not used.
    with tempfile.TemporaryDirectory() as tmp:
        listing = Path(tmp) / "foci.txt"
        with open(listing, "w") as fh:
            for name, rgb, vtx in rows:
                x, y, z = coords[int(vtx)]
                fh.write(f"{name}\n{rgb[0]} {rgb[1]} {rgb[2]} "
                         f"{x:.3f} {y:.3f} {z:.3f}\n")
        out.unlink(missing_ok=True)          # -foci-create will not overwrite
        res = subprocess.run(
            [wb, "-logging", "OFF", "-foci-create", str(out),
             "-class", "placement", str(listing),
             str(target_folder / "skin.surf.gii")],
            capture_output=True, text=True)
    if res.returncode != 0 or not out.is_file():
        if verbose > 0:
            print(f"[foci] wb_command -foci-create failed: "
                  f"{res.stderr.strip()[:200]}")
        return None
    return out


_PLANTUS_MAPS = {
    "dist_thr": "distances_skin_thresholded.func.gii",
    "angle":    "angles_skin.func.gii",
    "avoid":    "avoidance_skin.func.gii",
    "inter":    "target_intersection_skin.func.gii",
    "skl":      "skin_skull_angles_skin.func.gii",
    "dist_raw": "skin_target_distances.npy",
    "coords":   "skin.surf.gii",
}


def _plantus_maps(target_folder, require=()):
    """Per-vertex PlanTUS maps of one target as a dict, ``None`` where a file is missing.

    One loader for :func:`select_best_vtx`, :func:`describe_vtx`,
    :func:`stratified_seeds` and :func:`list_plantus_vertices`, so the
    skin-skull angle is folded (:func:`_fold_obliquity`) in one place and the
    file names live in :data:`_PLANTUS_MAPS`. ``inter`` is returned as stored
    (PlanTUS leaves NaNs in it) and callers decide how to treat them;
    ``coords`` is float64. ``FileNotFoundError`` lists every missing file in
    *require*.
    """
    import numpy as np                                            # noqa: PLC0415
    import nibabel as nib                                         # noqa: PLC0415

    folder = Path(target_folder)
    paths = {k: folder / v for k, v in _PLANTUS_MAPS.items()}
    missing = [str(paths[k]) for k in require if not paths[k].exists()]
    if missing:
        raise FileNotFoundError(
            "Missing PlanTUS metric files (run prepare_plantus_scene first):\n"
            + "\n".join(f"  {m}" for m in missing)
        )
    out = {}
    for k, p in paths.items():
        if not p.is_file():
            out[k] = None
        elif p.suffix == ".npy":
            out[k] = np.load(p)
        else:
            out[k] = np.asarray(nib.load(str(p)).darrays[0].data)
    if out["skl"] is not None:
        out["skl"] = _fold_obliquity(out["skl"])
    if out["coords"] is not None:
        out["coords"] = out["coords"].astype(float)
    return out


def select_best_vtx(
    target_folder: Path,
    max_angle: float,
    max_distance: float | None = None,
    min_distance: float | None = None,
    top_pct: float = 0.8,
    weights: tuple[float, float, float, float] = (10.0, 1.0, 1.0, 1.0),
    mark_radius_mm: float = 4.0,
    mark_top_n: int = 10,
    write_marker: bool = True,
    adopted_vtx: int | None = None,
    max_skull_mm: float | None = 20.0,
    max_skl_deg: float | None = 30.0,
    exclude_below_brain: bool = True,
    n_shortlist: int = 3,
    shortlist_sep_mm: float = 10.0,
) -> tuple[int, dict, int]:
    """Select the best scalp vertex for TUS placement from PlanTUS metric maps.

    Two stages: keep the vertices that pass every hard constraint, then keep
    those whose beam-ROI intersection is at least ``top_pct`` of the best, and
    order that pool by a weighted sum of normalised aim angle, distance and
    skin-skull angle. The skin-skull term is what tracks transmission; within
    a pool the aim angle is often nearly constant, so without it the ranking is
    decided by noise.

    Hard constraints, never relaxed: avoidance mask > 0; vertex at or above the
    inferior extent of brain (cranial vault, not face or neck); bone traversed
    <= ``max_skull_mm``; skin-skull angle <= ``max_skl_deg``; PlanTUS
    thresholded distance > 0; ``min_distance`` <= dist <= ``max_distance``
    when given. The ranking predicts a shortlist, not the focus; run_sweep.py
    measures the shortlist.

    Writes ``best_vtx_marker_skin.func.gii`` (top ``mark_top_n`` candidates as
    discs of ``mark_radius_mm``, value = rank) and ``best_vtx_marker_skin.foci``
    (best three white, ``adopted_vtx`` magenta) unless ``write_marker`` is False.

    Used in: step 04 (:func:`run_plantus`, :func:`describe_vtx`), run_planTUS.py,
    run_sweep.py.

    Parameters
    ----------
    target_folder:
        PlanTUS output directory holding the ``*.func.gii`` metric maps.
    max_angle, max_distance, min_distance:
        Hard bounds; ``None`` skips a distance bound. Pass the pad-adjusted
        ``min_distance`` when a gel pad is planned.
    top_pct:
        Pool threshold as a fraction of the best intersection (0.8 default;
        run_sweep.py uses 0.5 so alternatives survive).
    weights:
        Tiebreak weights ``(intersection, aim, distance, skin_skull)``; the
        first dominates by design.
    mark_radius_mm, mark_top_n, write_marker, adopted_vtx:
        Marker file controls; see above. ``adopted_vtx`` defaults to the sole
        ``vtx*`` folder if exactly one exists, -1 suppresses it.
    max_skull_mm, max_skl_deg, exclude_below_brain:
        The path constraints PlanTUS's own maps cannot express.
    n_shortlist, shortlist_sep_mm:
        Size and minimum mutual separation of the ``shortlist`` returned in
        *metrics*.

    Returns
    -------
    best_vtx : int
    metrics : dict
        ``ranked`` (every pool vertex with its scores), ``shortlist``,
        ``n_valid``, ``n_top_candidates`` and the best vertex's own values.
    relax_level : int
        Always 0; kept for callers written when the angle bound could relax.

    Raises
    ------
    ValueError
        No vertex survives the hard constraints.
    FileNotFoundError
        A required metric file is missing (run :func:`prepare_plantus_scene`).
    """
    import warnings
    import numpy as np
    import nibabel as nib

    maps = _plantus_maps(target_folder, require=tuple(_PLANTUS_MAPS))
    dist_thr, angle, avoid, inter, skl, dist_raw, _coords = (
        maps[k] for k in ("dist_thr", "angle", "avoid", "inter", "skl", "dist_raw", "coords"))

    # -- Hard safety constraints (NEVER relaxed) --------------------------
    # avoidance mask : anatomical safety (eyes, ears, superficial vessels)
    # angle bound    : transducer incidence angle limit (hard)
    # distance bounds: transducer physical focal-depth limits (skipped if None)
    safe = (avoid > 0) & (dist_thr > 0) & (angle <= max_angle)
    # Incidence on the skull was scored but never bounded, so a vertex could
    # carry any angle into the shortlist as long as its overlap was large --
    # sub-S02 alEC right offered one at 64.1 deg, where a transducer is nearly
    # side-on to the bone. Measured placements: 2.5-6.5 deg for the ones that
    # focused on target, 21.5-24.5 for the ones that missed. 30 keeps every
    # measured failure inside the set rather than tuning the bound to them.
    if max_skl_deg is not None:
        safe = safe & (skl <= max_skl_deg)
    if min_distance is not None:
        safe = safe & (dist_raw >= min_distance)
    if max_distance is not None:
        safe = safe & (dist_raw <= max_distance)

    # Two constraints PlanTUS's own maps cannot express, both added after EC
    # placements were selected that delivered essentially nothing to target.
    # Kept as hard vetoes rather than score terms: a vertex under the jaw is not
    # a worse placement, it is not a placement.
    _skull_note = ""
    if max_skull_mm is not None or exclude_below_brain:
        _m2m = target_folder.parent.parent
        _roi = find_roi_mask(target_folder)
        _rimg = nib.load(str(_roi))
        _rdat = np.squeeze(np.asanyarray(_rimg.dataobj))
        _cog = nib.affines.apply_affine(
            _rimg.affine, np.array(np.nonzero(_rdat > 0.5)).mean(axis=1))

        if exclude_below_brain:
            _floor = brain_floor_z(_m2m)
            _below = _coords[:, 2] < _floor
            if _below.any():
                safe = safe & ~_below
                _skull_note += (f"    below cranial vault (z < {_floor:.1f} mm): "
                                f"{int(_below.sum())} vertices excluded\n")

        if max_skull_mm is not None:
            _, _, _bone = skull_path_mm(_m2m, _coords, _cog)
            _thick = _bone > max_skull_mm
            safe = safe & ~_thick
            _skull_note += (f"    skull path > {max_skull_mm:.0f} mm: "
                            f"{int(_thick.sum())} vertices excluded\n")
        if _skull_note:
            print("  [select_best_vtx] path constraints\n" + _skull_note.rstrip())

    if not safe.any():
        _dist_note = (
            f"   - No vertex within distance [{min_distance}, {max_distance}] mm of target.\n"
            if (min_distance is not None or max_distance is not None) else ""
        )
        raise ValueError(
            f"No vertices satisfy hard safety constraints in {target_folder.name}.\n"
            "  Possible causes:\n"
            "    - Avoidance mask excludes all scalp vertices.\n"
            f"    - No vertex with angle <= {max_angle}° exists (try increasing max_angle_deg in transducer YAML).\n"
            + _dist_note
            + "  Check target mask, transducer YAML distance/angle settings, and avoidance mask."
        )

    # -- Two-stage vertex selection --------------------------------------
    # Stage 1: pool = safe vertices with intersection >= top_pct * max_inter
    #
    # nanmax, and NaN treated as "no intersection". PlanTUS leaves a handful of
    # NaNs in the intersection map (1 of 33,837 for sub-S01 hippocampus, 8 of
    # 35,090 for sub-S02). With a plain .max() a single NaN inside the safe set
    # made inter_safe_max NaN, so `inter >= NaN` was False everywhere,
    # top_candidates came out empty, and _norm() then died on an empty array with
    # "zero-size array to reduction operation minimum". run_plantus catches
    # ValueError, so the whole automatic suggestion — and the marker overlay —
    # silently vanished for every hippocampus target while aMCC (no NaNs) worked.
    inter = np.nan_to_num(inter, nan=0.0)
    inter_safe_max = float(inter[safe].max())
    if inter_safe_max == 0:
        warnings.warn(
            f"[select_best_vtx] Beam-ROI intersection is 0 for all safe vertices "
            f"in {target_folder.name}.\n"
            "  Possible causes:\n"
            "    - Target mask did not register into native space correctly (check step 3).\n"
            "    - Target is too deep for this transducer's focal range.\n"
            "  Falling back to angle + distance minimisation only.",
            stacklevel=2,
        )
        print(
            f"[WARNING] [select_best_vtx] Intersection = 0 for all safe vertices.\n"
            "  Placement is based on angle + distance only — verify target registration."
        )
    top_candidates = safe & (inter >= inter_safe_max * top_pct)

    # Stage 2: tiebreak within pool — minimise normalised angle + distance
    # Normalise each to [0, 1] over the top_candidates pool only.
    if not top_candidates.any():
        # Reachable only if the pool logic above regresses; previously this fell
        # through to _norm() and surfaced as an opaque numpy reduction error.
        raise ValueError(
            f"No top candidates in {target_folder.name} despite "
            f"{int(safe.sum()):,} safe vertices (max intersection "
            f"{inter_safe_max:.2f} mm, top_pct={top_pct}).\n"
            "  This is a bug in the candidate-pool filter, not a data problem."
        )

    def _rank(arr: "np.ndarray", mask: "np.ndarray", high_is_good: bool = False):
        """Rank inside the pool, 0 = best, 1 = worst, ties averaged."""
        vals = arr[mask].astype(float)
        if high_is_good:
            vals = -vals
        order = np.argsort(vals, kind="stable")
        r = np.empty(len(vals), dtype=float)
        r[order] = np.arange(len(vals), dtype=float)
        # average the ranks of equal values so ties cannot be broken by the
        # order the vertices happen to sit in the array
        _u, _inv = np.unique(vals, return_inverse=True)
        _sum = np.bincount(_inv, weights=r)
        _cnt = np.bincount(_inv)
        r = (_sum / _cnt)[_inv]
        out = np.full(arr.shape, np.inf, dtype=float)
        out[mask] = r / max(len(vals) - 1, 1)
        return out

    # skl is 0 wherever PlanTUS masked the metric out, which would read as a
    # perfect incidence.  Those vertices are already excluded by `avoid > 0`
    # (verified: 0 exact zeros inside the safe set for both UMD subjects,
    # against ~30 % of all vertices overall), so no extra guard is needed here.
    #
    # Intersection is scored here as well as used for the cutoff. With the
    # cutoff alone at top_pct=0.5 a vertex only had to reach half the best
    # overlap to enter the pool, after which it competed on angles only: for
    # sub-S02 alEC right that selected 8.27 mm of beam-in-ROI over 16.44 mm,
    # on an aim-angle difference of one degree, and the placement failed.
    #
    # Ranks rather than min-max values, because the four metrics have no common
    # scale and a single outlier in any of them compresses the rest of that
    # term to near zero, silently handing the decision to whichever metric
    # happens to be evenly spread.
    inter_rank = _rank(inter,    top_candidates, high_is_good=True)
    angle_rank = _rank(angle,    top_candidates)
    dist_rank  = _rank(dist_raw, top_candidates)
    skl_rank   = _rank(skl,      top_candidates)
    _wi, _wa, _wd, _ws = weights
    # Score only inside the pool. _rank fills the outside with inf, and a zero
    # weight would turn that into NaN before np.where could discard it.
    score = np.full(angle.shape, np.inf, dtype=float)
    score[top_candidates] = (
        _wi * inter_rank[top_candidates]
        + _wa * angle_rank[top_candidates]
        + _wd * dist_rank[top_candidates]
        + _ws * skl_rank[top_candidates]
    )
    best_vtx = int(np.argmin(score))

    # Shortlist: the best vertex plus the next ones that sit at least
    # `shortlist_sep_mm` away, so the alternatives are genuinely different
    # approaches rather than neighbours of the winner sharing its path. The
    # surface metrics cannot say which of these will focus best -- for the eight
    # EC placements measured, beam-in-ROI ran 5.3-14.0 mm with no monotonic
    # relation to the intensity actually delivered -- so the shortlist exists to
    # be run through step 5 and judged on the result.
    _order = np.where(top_candidates)[0]
    _order = _order[np.argsort(score[_order], kind="stable")]
    _short = []
    for _v in _order:
        if all(np.linalg.norm(_coords[_v] - _coords[_q]) >= shortlist_sep_mm
               for _q in _short):
            _short.append(int(_v))
        if len(_short) >= n_shortlist:
            break
    if _short:
        print("  [select_best_vtx] shortlist (>= "
              f"{shortlist_sep_mm:.0f} mm apart):")
        for _i, _v in enumerate(_short):
            print(f"      {_i + 1}. vtx{_v:<6d} inter {inter[_v]:5.2f} mm  "
                  f"aim {angle[_v]:4.1f}°  dist {dist_raw[_v]:6.1f} mm  "
                  f"skl {skl[_v]:4.1f}°")

    angle_exceeded  = False   # angle is now a hard constraint; always satisfied
    relax_level     = 0
    effective_angle = float(angle[best_vtx])

    # -- Write the marker layer and the foci file -------------------------
    # Two objects, deliberately overlapping.  The surface layer is a *mask* of
    # the top `mark_top_n` candidates carrying their rank, and the foci file
    # marks the few that a decision actually turns on as spheres above the
    # scalp.  Best-3 appear in both; that redundancy is wanted.
    #
    # Painting all of them was the previous design and did not work.  This
    # target has 437 candidates in the pool, and 437 rank discs read as noise --
    # you cannot see a placement in them, only mottling.  Ten is enough to say
    # "the good region is here" and few enough to stay legible.
    from scipy.spatial import cKDTree as _cKDTree                # noqa: PLC0415

    _tree = _cKDTree(_coords)

    # Mask layer: rank as the value, so wb_view's hover tooltip -- which prints
    # one number from whichever layer is on top, in a format fixed inside the
    # binary -- says "this is the Nth best placement".  Painted worst-first so a
    # better rank overwrites, then each vertex re-stamped so no rank is buried.
    marker = np.full(len(dist_raw), np.nan, dtype=np.float32)
    _top = [int(v) for v in _order[:mark_top_n]]
    for _i, _v in reversed(list(enumerate(_top))):
        marker[_tree.query_ball_point(_coords[_v], mark_radius_mm)] = float(_i + 1)
    for _i, _v in enumerate(_top):
        marker[_v] = float(_i + 1)
    _disc = np.asarray(_top, dtype=int)

    # Foci: spheres, drawn above the surface rather than into it, so they cannot
    # be swallowed by a dense pool and need no overlay slot of their own.  Two
    # colours, both absent from the metric palettes underneath -- a red mark was
    # invisible against the red end of the distance map.
    # Rank of a vertex within the scored order, for the foci labels
    def _rank_of_vtx(vtx):
        hit = np.where(_order == int(vtx))[0]
        return int(hit[0]) + 1 if hit.size else "-"

    _foci_rows = [(f"BEST {_i + 1}   vtx{_v}   (rank {_rank_of_vtx(_v)})",
                   (255, 255, 255), _v) for _i, _v in enumerate(_short)]
    # Which vertex is "adopted" cannot be read from the vtx* folders: run_sweep
    # leaves one behind per candidate it solved, fifteen of them for
    # sub-S01 rHipp-R.  The only record of what was actually carried forward is
    # the thermal summary BabelBrain wrote in the m2m directory, whose name
    # carries the vertex and the protocol.  Insist the vertex be unique -- a
    # second one means a superseded placement was left on disk, and picking
    # either by mtime would be a guess.  Several protocols on one vertex are one.
    if adopted_vtx is None:
        _stem = target_folder.name.replace("_mask-", "-")
        _vtxs = {int(_m.group(1)) for _f in
                 target_folder.parent.parent.glob(
                     f"{_stem}_target_vtx*-ThermalField_*_Summary.csv")
                 if (_m := re.search(r"_target_vtx(\d+)_", _f.name))}
        if len(_vtxs) == 1:
            adopted_vtx = _vtxs.pop()
        elif len(_vtxs) > 1:
            warnings.warn(
                f"[select_best_vtx] {len(_vtxs)} thermal summaries in "
                f"{target_folder.parent.parent.name} for {_stem} "
                f"(vtx {sorted(_vtxs)}) — cannot tell which placement is in "
                f"use, so no ADOPTED focus is written.  Delete the superseded "
                f"summary to fix.", stacklevel=2)

    if adopted_vtx is not None and 0 <= adopted_vtx < len(marker):
        _foci_rows.append(
            (f"ADOPTED   vtx{adopted_vtx}   "
             f"(rank {_rank_of_vtx(adopted_vtx)} of {len(_order)})",
             (255, 0, 255), int(adopted_vtx)))
    else:
        adopted_vtx = None

    ranked = [{
        "rank":            i + 1,
        "vtx":             int(v),
        "score":           float(score[v]),
        "angle_deg":       float(angle[v]),
        "skin_skull_deg":  float(skl[v]),
        "distance_mm":     float(dist_raw[v]),
        "intersection_mm": float(inter[v]),
        "sep_mm":          float(np.linalg.norm(_coords[v] - _coords[best_vtx])),
    } for i, v in enumerate(_order)]
    _template = nib.load(str(target_folder / _PLANTUS_MAPS["inter"]))
    # Use a minimal darray meta (Name only) — the template meta carries
    # PaletteColorMapping with MODE_AUTO_SCALE_ABSOLUTE_PERCENTAGE which
    # collapses to 0-0 when 99%+ of vertices are zero, hiding all markers.
    _darray_meta = nib.gifti.GiftiMetaData()
    _darray_meta["Name"] = "best_vtx_marker"
    _out = nib.gifti.GiftiImage(
        meta=_template.meta,
        darrays=[
            nib.gifti.GiftiDataArray(
                data=marker,
                intent=_template.darrays[0].intent,
                datatype="NIFTI_TYPE_FLOAT32",
                meta=_darray_meta,
            )
        ],
    )
    if write_marker:
        _out.to_filename(str(target_folder / "best_vtx_marker_skin.func.gii"))
        write_foci_file(target_folder, _coords, _foci_rows)

    return best_vtx, {
        "vtx_idx":           best_vtx,
        "mark_vertices":     int(_disc.size),
        "ranked":            ranked,
        "skin_skull_deg":    float(skl[best_vtx]),
        "n_valid":           int(safe.sum()),
        "shortlist":         _short,
        "n_top_candidates":  int(top_candidates.sum()),
        "distance_mm":       float(dist_raw[best_vtx]),
        "angle_deg":         float(angle[best_vtx]),
        "intersection_mm":   float(inter[best_vtx]),
        "max_inter_mm":      float(inter_safe_max),
        "top_pct":           float(top_pct),
        "angle_exceeded":    angle_exceeded,
        "max_angle_deg":     float(max_angle),
    }, relax_level


def describe_vtx(target_folder, vtx, max_angle, max_distance=None,
                 min_distance=None, top_pct=0.8,
                 weights=(10.0, 1.0, 1.0, 1.0)) -> str:
    """Return a one-line description of *vtx*: the three criteria and its rank.

    Answers the question wb_view cannot.  Its hover tooltip prints one number —
    "Top Enabled Layer" — so the vertex index is all it reliably gives; this
    turns that index into the numbers behind it.  Offered at the placement
    prompt as ``?N``, because while wb_view is open the notebook is blocked on
    that prompt and no other cell can run.

    Scoring is delegated to :func:`select_best_vtx` with ``write_marker=False``,
    so the ranking shown can never drift from the ranking that produced the
    marker.

    Used in: step 04 (the ``?N`` query inside :func:`run_plantus`).
    """
    import numpy as np                                            # noqa: PLC0415

    target_folder = Path(target_folder)
    try:
        best, m, _ = select_best_vtx(
            target_folder, max_angle=max_angle, max_distance=max_distance,
            min_distance=min_distance, top_pct=top_pct, weights=weights,
            write_marker=False)
    except (ValueError, FileNotFoundError) as _e:
        return f"  vtx{vtx}: cannot score this target — {_e}"

    by_vtx = {r["vtx"]: r for r in m["ranked"]}
    n = len(m["ranked"])
    r = by_vtx.get(int(vtx))
    if r is not None:
        return (f"  vtx{r['vtx']}   aim {r['angle_deg']:.1f}°   "
                f"skl {r['skin_skull_deg']:.1f}°   "
                f"dist {r['distance_mm']:.1f} mm   "
                f"inter {r['intersection_mm']:.2f} mm\n"
                f"             rank {r['rank']} of {n}"
                + (f"   |   {r['sep_mm']:.1f} mm from the suggestion (vtx{best})"
                   if r["rank"] > 1 else "   ← the suggestion"))

    # Outside the pool: still report the raw criteria, and say why it is out.
    try:
        maps = _plantus_maps(target_folder)
        ang, skl, dist, crd = maps["angle"], maps["skl"], maps["dist_raw"], maps["coords"]
        inter = np.nan_to_num(maps["inter"], nan=0.0)
        v = int(vtx)
        return (f"  vtx{v}   aim {ang[v]:.1f}°   skl {skl[v]:.1f}°   "
                f"dist {dist[v]:.1f} mm   inter {inter[v]:.2f} mm\n"
                f"             NOT in the candidate pool (needs inter ≥ "
                f"{m['top_pct'] * m['max_inter_mm']:.2f} mm)   |   "
                f"{np.linalg.norm(crd[v] - crd[best]):.1f} mm from the "
                f"suggestion (vtx{best})")
    except Exception as _e:
        return f"  vtx{vtx}: could not read metrics — {type(_e).__name__}: {_e}"


def stratified_seeds(target_folder, max_angle, max_distance=None,
                     min_distance=None, n_levels=7, min_sep_mm=10.0,
                     exclude=(), include_contra=False) -> list[int]:
    """Candidate vertices sampled across the whole beam-ROI overlap range.

    The shortlist takes the top of the overlap ranking, and on some targets
    that top misses while mid-ranked vertices hit: a long chord through the
    ROI implies an oblique approach that costs more at the skull than it
    gains. This is the fallback. The pool (:func:`select_best_vtx` at
    ``top_pct=0.01``) is cut into *n_levels* quantile bins of overlap and each
    bin contributes the vertex furthest from every vertex already chosen, so
    the seeds are distinct approaches. Contralateral entries are dropped
    unless *include_contra*; they cross the whole brain.

    Used in: run_sweep.py (``--stratify``).

    Parameters
    ----------
    target_folder, max_angle, max_distance, min_distance:
        As for :func:`select_best_vtx`; give the pad-adjusted minimum.
    n_levels, min_sep_mm, exclude:
        Number of bins (at most one seed each); minimum distance from any
        vertex already chosen; vertices already solved, which anchor that
        separation test.

    Returns
    -------
    list of int
        Seed vertex indices in ascending overlap order.
    """
    import numpy as np                                            # noqa: PLC0415
    import nibabel as nib                                         # noqa: PLC0415
    from scipy import ndimage                                     # noqa: PLC0415

    target_folder = Path(target_folder)
    _, m, _ = select_best_vtx(
        target_folder, max_angle=max_angle, max_distance=max_distance,
        min_distance=min_distance, top_pct=0.01, write_marker=False)
    pool = m["ranked"]
    coords = _plantus_maps(target_folder)["coords"]

    # Drop entries on the far side of the midline from the ROI
    if not include_contra:
        roi = nib.load(str(find_roi_mask(target_folder)))
        roi_x = nib.affines.apply_affine(
            roi.affine, ndimage.center_of_mass(roi.get_fdata() > 0))[0]
        pool = [r for r in pool if coords[r["vtx"], 0] * roi_x >= 0]
    if not pool:
        return []

    inter = np.array([r["intersection_mm"] for r in pool])
    vtx = np.array([r["vtx"] for r in pool])
    edges = np.quantile(inter, np.linspace(0, 1, n_levels + 1))
    chosen = [int(v) for v in exclude]
    seeds = []

    # One seed per overlap bin: the vertex furthest from everything chosen so far
    for lo, hi in zip(edges[:-1], edges[1:]):
        sel = np.where((inter >= lo) & (inter <= hi))[0]
        if not sel.size:
            continue
        if chosen:
            gap = np.min([np.linalg.norm(coords[vtx[sel]] - coords[c], axis=1)
                          for c in chosen], axis=0)
        else:
            gap = np.full(sel.size, np.inf)
        if gap.max() < min_sep_mm:
            continue
        pick = int(vtx[sel[np.argmax(gap)]])
        chosen.append(pick)
        seeds.append(pick)
    return seeds


def write_depth_report(target_folder, vtx, additional_offset, subject_id,
                       skin_to_roi_cog_mm=None):
    """Write ``{roi}_depth_vtx{N}.txt`` from what PlanTUS left in ``vtx{N}/``.

    The report copies PlanTUS's own numbers and adds the pad and two derived
    values; nothing else is recomputed. Until 2026-09-21 the writer ran before
    the placement and took the skin distance from PlanTUS's distance map,
    which is measured to the ROI centre of gravity, whereas PlanTUS aims at
    the midpoint of the beam's chord through the ROI. For elongated ROIs the
    two differ by up to 10 mm (cHipp), so the TPO setting handed to the
    operator and the standoff simulated at step 5 were both off by that much.

    Fields (definitions in ``config/basics/simulation_metrics.md``, section 1):

    - ``plantus_focal_distance_mm``: PlanTUS's planned focal distance, read
      from the name of ``focus_*_vtx{N}_{fd}.nii.gz``: scalp vertex to chord
      midpoint plus the pad
    - ``plantus_entry_ras``, ``plantus_focus_ras``: scalp vertex and focus
      position, native RAS mm, as PlanTUS wrote them
    - ``additional_offset_mm_assumed``: the pad the placement was planned with
    - ``skin_to_ROI_cog_mm``: PlanTUS's distance map at this vertex (to the
      ROI centre of gravity); what the selection bounds use, not a focal depth
    - ``exit_plane_to_ROI_distance_mm``: = ``plantus_focal_distance_mm``, the
      TPO setting; kept under this name because step 5 reads it
    - ``skin_to_target_mm``: = ``plantus_focal_distance_mm`` - pad
    - ``focus_to_entry_plus_pad_mm``: |focus - entry| + pad from PlanTUS's
      matrices; a check on the file-name value, warned about beyond 0.2 mm

    Used in: step 04 (:func:`run_plantus_placement`), :func:`rewrite_depth_reports`.
    """
    import re                                                     # noqa: PLC0415
    import warnings                                               # noqa: PLC0415
    import numpy as np                                            # noqa: PLC0415

    target_folder = Path(target_folder)
    vtx = int(vtx)
    pad = float(additional_offset)
    vtx_dir = target_folder / f"vtx{vtx}"
    focus = sorted(p for p in vtx_dir.glob(f"focus_*_vtx{vtx}_*.nii.gz")
                   if not p.name.endswith("_small.nii.gz"))
    if not focus:
        raise FileNotFoundError(f"No PlanTUS focus file in {vtx_dir}; run the placement first.")
    fd = float(re.search(r"_vtx\d+_([\d.]+)\.nii\.gz$", focus[0].name).group(1))
    entry, target = get_vtx_coordinates(vtx_dir, target_folder, vtx)
    entry, target = np.asarray(entry, float), np.asarray(target, float)
    check = float(np.linalg.norm(target - entry)) + pad
    if abs(check - fd) > 0.2:
        warnings.warn(f"vtx{vtx}: |focus - entry| + pad = {check:.2f} mm but PlanTUS "
                      f"wrote {fd:.1f} mm", stacklevel=2)
    if skin_to_roi_cog_mm is None:
        dist_file = target_folder / "skin_target_distances.npy"
        skin_to_roi_cog_mm = (float(np.load(dist_file)[vtx]) if dist_file.is_file()
                              else float("nan"))
    roi_name = target_folder.name
    out = target_folder / f"{roi_name}_depth_vtx{vtx}.txt"
    out.write_text("\n".join([
        "# PlanTUS placement: values PlanTUS wrote, copied, not recomputed",
        f"subject_id: {subject_id}",
        f"ROI: {roi_name}",
        f"vertex_index: {vtx}",
        f"plantus_focal_distance_mm: {fd:.1f}",
        f"plantus_entry_ras: {entry[0]:.3f} {entry[1]:.3f} {entry[2]:.3f}",
        f"plantus_focus_ras: {target[0]:.3f} {target[1]:.3f} {target[2]:.3f}",
        "# planning inputs",
        f"additional_offset_mm_assumed: {pad:.4f}",
        f"skin_to_ROI_cog_mm: {skin_to_roi_cog_mm:.4f}",
        "# derived; definitions in config/basics/simulation_metrics.md section 1",
        f"exit_plane_to_ROI_distance_mm: {fd:.1f}",
        f"skin_to_target_mm: {fd - pad:.1f}",
        f"focus_to_entry_plus_pad_mm: {check:.2f}",
    ]) + "\n")
    print(f"Depth report: vtx{vtx}  TPO focal distance {fd:.1f} mm "
          f"(pad {pad:.0f} mm)  -> {out.name}")
    return out


def rewrite_depth_reports(target_folder, subject_id=None):
    """Rewrite every depth report in a target folder from its PlanTUS placement.

    The pad comes from the existing report (``additional_offset_mm_assumed``),
    everything else from ``vtx{N}/``. Returns the vertices rewritten. Written
    for the 2026-09-21 change of the report's distance from the ROI centre of
    gravity to PlanTUS's own focal distance; every placement made before that
    day carries the old value until this has run.

    Used in: bookkeeping (one-off regeneration), :func:`write_vertices_explored` callers.
    """
    target_folder = Path(target_folder)
    if subject_id is None:
        subject_id = target_folder.name.split("_")[0]
    done = []
    for vtx_dir in sorted(target_folder.glob("vtx*")):
        if not vtx_dir.is_dir() or not any(vtx_dir.glob("focus_*.nii.gz")):
            continue
        vtx = int(vtx_dir.name[3:])
        try:
            pad = float(read_depth_report(target_folder, vtx=vtx)
                        .get("additional_offset_mm_assumed", 0.0))
        except (FileNotFoundError, ValueError):
            pad = 0.0
        write_depth_report(target_folder, vtx, pad, subject_id)
        done.append(vtx)
    return done


def _tpo_depth_mm(report):
    """The TPO focal-depth setting from a depth report, old or new format."""
    return report.get("exit_plane_to_ROI_distance_mm", report.get("focal_distance_fd_mm"))


def _write_plantus_metric(PlanTUS, output_path, name, values):
    """Write one per-vertex map as ``{name}_skin.func.gii`` in *output_path*.

    The three PlanTUS calls every metric needs: write the array onto
    ``skin.surf.gii``, mask it with the avoidance map, and stamp the structure
    wb_view expects.

    Used by: :func:`prepare_plantus_scene`.
    """
    out = str(output_path)
    PlanTUS.create_metric_from_pseudo_nifti(name, values, out + "/skin.surf.gii")
    PlanTUS.mask_metric(out + f"/{name}_skin.func.gii", out + "/avoidance_skin.func.gii")
    PlanTUS.add_structure_information(out + f"/{name}_skin.func.gii", "CORTEX_LEFT")


def _chord_lengths_mm(intersections):
    """Beam length inside the ROI per scalp vertex, from PlanTUS ray-mesh hits.

    Two hits are one chord, four are two (a concave ROI), more than four is
    left NaN, fewer than two is a miss (0): PlanTUS's own convention, kept so
    the map matches what the GUI shows.

    Used by: :func:`prepare_plantus_scene`.
    """
    import numpy as np                                            # noqa: PLC0415

    values = []
    for ints in intersections:
        n = len(ints)
        if n == 2:
            values.append(np.linalg.norm(np.asarray(ints[1]) - np.asarray(ints[0])))
        elif n == 4:
            values.append(np.linalg.norm(np.asarray(ints[1]) - np.asarray(ints[0]))
                          + np.linalg.norm(np.asarray(ints[3]) - np.asarray(ints[2])))
        elif n > 4:
            values.append(np.nan)
        else:
            values.append(0)
    return np.asarray(values)


def _skin_skull_angles(PlanTUS, output_path):
    """Scalp-normal against nearest skull-normal angle per vertex, folded to [0, 90].

    The scalp-normal ray is cast at the skull shell (``skull.stl``) and the
    skull vertex nearest the first hit supplies the normal; a ray that misses
    gets 0, as in PlanTUS. Folding is :func:`_fold_obliquity`, applied here so
    the wb_view overlay shows the same obliquity the selection and the reports
    use.

    Used by: :func:`prepare_plantus_scene`.
    """
    import numpy as np                                            # noqa: PLC0415

    out = str(output_path)
    skin_coordinates, skin_normals = PlanTUS.compute_surface_metrics(out + "/skin.surf.gii")
    skull_coordinates, skull_normals = PlanTUS.compute_surface_metrics(out + "/skull.surf.gii")
    skin_skull_intersections = PlanTUS.compute_vector_mesh_intersections(
        skin_coordinates, skin_normals, out + "/skull.stl", 40
    )
    indices_closest = []
    for i in np.arange(len(skin_coordinates)):
        try:
            ic = skin_skull_intersections[i][0]
            indices_closest.append(int(np.argmin(np.linalg.norm(skull_coordinates - ic, axis=1))))
        except Exception:
            indices_closest.append(0)
    skin_skull_angle_list = []
    for i in np.arange(len(skin_coordinates)):
        try:
            a = math.degrees(PlanTUS.angle_between_vectors(skin_normals[i], skull_normals[indices_closest[i]]))
            skin_skull_angle_list.append(a)
        except Exception:
            skin_skull_angle_list.append(0)
    _skl_raw    = np.asarray(skin_skull_angle_list)
    _skl_folded = _fold_obliquity(_skl_raw)
    _n_folded   = int((_skl_raw > 90.0).sum())
    if _n_folded:
        print(f"Skin-skull angle: folded {_n_folded} of {_skl_raw.size} vertices "
              f"from >90° into [0, 90] (ray hit the inner table)")
    return _skl_folded


def _write_placeholder_markers(output_path):
    """Write empty marker and foci files so the scene can always open.

    The scene names ``best_vtx_marker_skin.func.gii`` and
    ``best_vtx_marker_skin.foci``, but both are only written later, by
    :func:`select_best_vtx` inside the placement step. When that selection
    fails the files never appear and wb_view refuses the scene with "file
    cannot be loaded", permanently, since nothing revisits it; four targets
    were left that way by the NaN bug in the intersection map. An all-NaN
    marker renders transparent and an empty FociFile draws nothing, so an
    unselected target looks as before, and the real files overwrite these.

    Used by: :func:`prepare_plantus_scene`.
    """
    import nibabel as nib                                         # noqa: PLC0415
    import numpy as np                                            # noqa: PLC0415

    _marker_path = output_path / "best_vtx_marker_skin.func.gii"
    if not _marker_path.is_file():
        _tmpl = nib.load(str(output_path / "target_intersection_skin.func.gii"))
        _meta = nib.gifti.GiftiMetaData()
        _meta["Name"] = "best_vtx_marker"
        nib.gifti.GiftiImage(
            meta=_tmpl.meta,
            darrays=[nib.gifti.GiftiDataArray(
                data=np.full(np.asarray(_tmpl.darrays[0].data).shape[0],
                             np.nan, dtype=np.float32),
                intent=_tmpl.darrays[0].intent,
                datatype="NIFTI_TYPE_FLOAT32",
                meta=_meta,
            )],
        ).to_filename(str(_marker_path))
        print("Placeholder marker written → best_vtx_marker_skin.func.gii "
              "(replaced once a vertex is selected)")

    _foci_path = output_path / "best_vtx_marker_skin.foci"
    if not _foci_path.is_file():
        _foci_path.write_text(
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<FociFile Version="2">\n'
            '   <MetaData/>\n'
            '   <FociClassColorTable>\n      <LabelTable>\n'
            '         <Label Key="0" Red="1" Green="1" Blue="1" Alpha="0"><![CDATA[???]]></Label>\n'
            '      </LabelTable>\n   </FociClassColorTable>\n'
            '   <FociNameColorTable>\n      <LabelTable>\n'
            '         <Label Key="0" Red="1" Green="1" Blue="1" Alpha="0"><![CDATA[???]]></Label>\n'
            '      </LabelTable>\n   </FociNameColorTable>\n'
            '</FociFile>\n', encoding="utf-8")
        print("Placeholder foci written → best_vtx_marker_skin.foci")


def _inject_marker_into_scene(scene_path):
    """Make the PlanTUS scene load and show the marker layer and the foci.

    Three edits to the scene XML PlanTUS wrote from its template: the marker
    METRIC and FOCI files are appended to ``dataFilesArray``; the foci display
    defaults are switched on (they load invisible otherwise); and overlay slot
    0 of the three metric tabs is retargeted from the thresholded-distance map
    to the marker, because every tab has exactly three overlay slots and all
    are taken, so a loaded marker was never drawn. Never raises: a failed
    injection is reported and the scene stays usable by hand.

    Used by: :func:`prepare_plantus_scene`.
    """
    # The template has 9 entries; we append Element Index="9" for the marker
    # METRIC file and bump the dataFilesArray Length from 9 to 10.
    try:
        scene_txt = scene_path.read_text(encoding="utf-8")
        _marker_entry = (
            '\n                                    <Element Index="9">'
            '\n                                        <Object Type="class" Class="SpecFileDataFile" Name="specFileDataFile" Version="1">'
            '\n                                            <Object Type="enumeratedType" Name="dataFileType">METRIC</Object>'
            '\n                                            <Object Type="enumeratedType" Name="structure">CORTEX_LEFT</Object>'
            '\n                                            <Object Type="pathName" Name="fileName">./best_vtx_marker_skin.func.gii</Object>'
            '\n                                            <Object Type="boolean" Name="selected">true</Object>'
            '\n                                        </Object>'
            '\n                                    </Element>'
            '\n                                    <Element Index="10">'
            '\n                                        <Object Type="class" Class="SpecFileDataFile" Name="specFileDataFile" Version="1">'
            '\n                                            <Object Type="enumeratedType" Name="dataFileType">FOCI</Object>'
            '\n                                            <Object Type="enumeratedType" Name="structure">ALL</Object>'
            '\n                                            <Object Type="pathName" Name="fileName">./best_vtx_marker_skin.foci</Object>'
            '\n                                            <Object Type="boolean" Name="selected">true</Object>'
            '\n                                        </Object>'
            '\n                                    </Element>'
            '\n                                </ObjectArray>'
        )
        # Bump only the dataFilesArray Length (not allCaretDataFiles_V2)
        scene_txt = scene_txt.replace(
            'Name="dataFilesArray" Length="9">',
            'Name="dataFilesArray" Length="11">',
        )
        # Replace the last </ObjectArray> that closes dataFilesArray
        # (identified by the Element Index="8" block ending just before it)
        _close_marker = (
            "                                    </Element>\n"
            "                                </ObjectArray>\n"
            "                            </Object>\n"
            "                            <Object Type=\"class\" Class=\"CaretDataFile\" Name=\"m_sceneAnnotationFile\""
        )
        _close_with_entry = (
            "                                    </Element>"
            + _marker_entry
            + "\n"
            "                            </Object>\n"
            "                            <Object Type=\"class\" Class=\"CaretDataFile\" Name=\"m_sceneAnnotationFile\""
        )
        if _close_marker in scene_txt:
            scene_txt = scene_txt.replace(_close_marker, _close_with_entry, 1)
        else:
            print("[warn] Could not inject marker into scene.scene (anchor not found); load manually.")

        # ── Turn the foci on ──────────────────────────────────────────────
        # Three defaults have to be overridden or the file loads and nothing is
        # drawn, which is exactly how this failed the first time it was tried:
        #
        #   m_displayStatus*   false          -> true    foci are off by default
        #   DRAW_AS_SQUARES                   -> SPHERES
        #   size 4 mm                         -> 5 mm    matches the sphere
        #                                                wb_view draws at the
        #                                                vertex you just clicked
        #                                                (m_identifcationMostRecent-
        #                                                SymbolSize, its typo)
        #
        # Confined to the DisplayPropertiesFoci block: m_displayStatusInTab and
        # friends are generic names that borders and fibre orientations use too,
        # and those are deliberately off.
        _i = scene_txt.find('Name="displayPropertiesFoci"')
        _j = scene_txt.find('Class="DisplayProperties', _i + 10)
        if _i != -1 and _j != -1:
            _blk = scene_txt[_i:_j]
            for _key in ("m_displayStatusInTab", "m_displayStatusInDisplayGroup"):
                _m = re.search(r'Name="%s"[^>]*>(.*?)</Object(?:Map|Array)>' % _key,
                               _blk, re.S)
                if _m:
                    _blk = (_blk[:_m.start(1)]
                            + _m.group(1).replace(">false<", ">true<")
                            + _blk[_m.end(1):])
            _blk = _blk.replace("DRAW_AS_SQUARES", "DRAW_AS_SPHERES")
            _blk = _blk.replace(">4<", ">5<")
            scene_txt = scene_txt[:_i] + _blk + scene_txt[_j:]
        else:
            print("[warn] displayPropertiesFoci not found in scene.scene; "
                  "enable Foci from the Features toolbox manually.")

        # ── Put the marker on a layer that is actually drawn ──────────────
        # Being in dataFilesArray only makes wb_view *load* the file.  Every
        # tab has exactly three overlay slots and all three are taken, so the
        # marker was loaded and never displayed.  Retarget slot 0 — the
        # thresholded-distance map, a binary feasibility mask — in the three
        # tabs that hold it.  Their slot 1 keeps the informative metric
        # (distances / intersection / angles), and the fourth surface tab is
        # left alone as a marker-free reference view.
        #
        # Growing the array to a fourth slot would mean synthesising a whole
        # Overlay element into all ten tabs; retargeting an existing one is far
        # less fragile.
        _n_over = 0
        for _tag, _val in (('pathName', './distances_skin_thresholded.func.gii'),
                           ('string',   'distances_skin_thresholded.func.gii')):
            _old = (f'<Object Type="{_tag}" Name="selectedMapFile'
                    f'{"NameWithPath" if _tag == "pathName" else ""}">{_val}</Object>')
            _new = _old.replace('distances_skin_thresholded', 'best_vtx_marker_skin')
            _n_over += scene_txt.count(_old)
            scene_txt = scene_txt.replace(_old, _new)

        scene_path.write_text(scene_txt, encoding="utf-8")
        if _n_over == 6:          # three overlays × two fields each
            print("Marker injected and shown on 3 overlay layers → scene.scene")
        else:
            print(f"[warn] Expected 6 overlay field replacements, made {_n_over}. "
                  f"The marker may not be visible; select "
                  f"best_vtx_marker_skin.func.gii as an overlay in wb_view.")
    except Exception as _e:
        print(f"[warn] Scene marker injection failed: {_e}; load best_vtx_marker_skin.func.gii manually.")


def prepare_plantus_scene(
    sub_id_full: str,
    sub_id_bare: str,
    m2m_dir: Path,
    mask_dir: Path,
    target_name: str,
    target_side: str,
    tp: dict,
    dry_run: bool = False,
) -> Path:
    """Prepare PlanTUS surfaces, metric maps and the Workbench scene for one target.

    Writes to ``m2m_dir/PlanTUS/<target_roi_name>/``, including
    ``skin_target_distances.npy`` for :func:`run_plantus_placement`.

    Used in: step 04a, run_planTUS.py, run_sweep.py.

    Parameters
    ----------
    sub_id_full, sub_id_bare, m2m_dir, mask_dir, target_name, target_side, tp:
        ``"sub-S04"`` / ``"S04"``, the ``m2m_{sub_id_bare}/`` directory, the
        folder that holds the native masks (step 3 wrote them there), the
        PlanTUS target label (e.g. ``"aMCC_NeuroSynthTopic112"``), the side
        suffix ``"_R"`` / ``"_L"`` / ``""``, and the :func:`transducer_params`
        dict. The other step-4 functions take these and refer here.
    dry_run:
        Validate paths and print without running.

    Returns
    -------
    Path
        The PlanTUS output directory.
    """
    import numpy as np

    if str(_PLANTUS_CODE) not in sys.path:
        sys.path.append(str(_PLANTUS_CODE))
    _saved_cwd = os.getcwd()
    os.chdir(str(_PLANTUS_CODE))
    import PlanTUS  # noqa: PLC0415

    t1_filepath  = m2m_dir / "T1.nii.gz"
    simnibs_mesh = m2m_dir / f"{sub_id_bare}.msh"

    if not t1_filepath.exists():
        sys.exit(f"ERROR: T1 not found: {t1_filepath}")
    if not simnibs_mesh.exists():
        sys.exit(f"ERROR: SimNIBS mesh not found: {simnibs_mesh}")

    mask_pattern = f"*_{target_name}{mask_suffix(target_side)}.nii.gz"
    matches      = sorted(Path(mask_dir).glob(mask_pattern))
    if not matches:
        sys.exit(
            f"ERROR: target mask not found in {mask_dir}\n"
            f"  Pattern: {mask_pattern}"
        )
    target_roi_filepath = str(matches[0])
    print("Target mask:", target_roi_filepath)

    target_roi_filename = os.path.basename(target_roi_filepath)
    target_roi_name     = target_roi_filename.replace(".nii.gz", "").replace(".nii", "")
    output_path         = m2m_dir / "PlanTUS" / target_roi_name
    os.makedirs(str(output_path), exist_ok=True)
    shutil.copy(target_roi_filepath, str(output_path) + "/")
    target_roi_filepath = str(output_path) + "/" + target_roi_filename

    if dry_run:
        print("[dry-run] Would prepare PlanTUS scene for:", sub_id_full, "|", target_roi_name)
        print("[dry-run] Output:", output_path)
        os.chdir(_saved_cwd)
        return output_path

    max_d     = tp["max_distance"]
    diam      = tp["transducer_diameter"]
    scene_tpl = tp["scene_template_path"]
    out       = str(output_path)
    skin_surf = out + "/skin.surf.gii"

    print("Converting SimNIBS mesh to surface files…")
    PlanTUS.convert_simnibs_mesh_to_surface(str(simnibs_mesh), [1005], "skin", out)
    PlanTUS.add_structure_information(skin_surf, "CORTEX_LEFT")
    PlanTUS.convert_simnibs_mesh_to_surface(str(simnibs_mesh), [1007, 1008], "skull", out)
    PlanTUS.add_structure_information(out + "/skull.surf.gii", "CORTEX_RIGHT")

    PlanTUS.create_avoidance_mask(str(simnibs_mesh), skin_surf, diam / 2)

    # Distance to the ROI centre, plus the copy thresholded at the transducer maximum
    target_center         = PlanTUS.roi_center_of_gravity(target_roi_filepath)
    skin_target_distances = PlanTUS.distance_between_surface_and_point(skin_surf, target_center)
    _write_plantus_metric(PlanTUS, output_path, "distances", skin_target_distances)
    PlanTUS.threshold_metric(out + "/distances_skin.func.gii", max_d)
    PlanTUS.mask_metric(out + "/distances_skin_thresholded.func.gii", out + "/avoidance_skin.func.gii")
    PlanTUS.add_structure_information(out + "/distances_skin_thresholded.func.gii", "CORTEX_LEFT")

    # Aim angle: scalp normal against the ray to the ROI centre
    _, skin_normals = PlanTUS.compute_surface_metrics(skin_surf)
    skin_target_vectors = PlanTUS.vectors_between_surface_and_point(skin_surf, target_center)
    skin_target_angles = np.abs(np.array([
        math.degrees(PlanTUS.angle_between_vectors(skin_target_vectors[i], skin_normals[i]))
        for i in np.arange(len(skin_target_vectors))
    ]))
    _write_plantus_metric(PlanTUS, output_path, "angles", skin_target_angles)

    # Beam-ROI intersection: chord of the scalp-normal ray through the ROI mesh
    PlanTUS.stl_from_nii(target_roi_filepath, 0.25)
    skin_coordinates, skin_normals = PlanTUS.compute_surface_metrics(skin_surf)
    skin_target_intersections = PlanTUS.compute_vector_mesh_intersections(
        skin_coordinates, skin_normals, out + "/" + target_roi_name + "_3Dmodel.stl", 200
    )
    _write_plantus_metric(PlanTUS, output_path, "target_intersection",
                          _chord_lengths_mm(skin_target_intersections))

    # Skin-skull angle, folded to [0, 90]
    _write_plantus_metric(PlanTUS, output_path, "skin_skull_angles",
                          _skin_skull_angles(PlanTUS, output_path))

    scene_variable_names = [
        "SKIN_SURFACE_FILENAME",  "SKIN_SURFACE_FILEPATH",
        "SKULL_SURFACE_FILENAME", "SKULL_SURFACE_FILEPATH",
        "DISTANCES_FILENAME",     "DISTANCES_FILEPATH",
        "INTERSECTION_FILENAME",  "INTERSECTION_FILEPATH",
        "ANGLES_FILENAME",        "ANGLES_FILEPATH",
        "ANGLES_SKIN_SKULL_FILENAME", "ANGLES_SKIN_SKULL_FILEPATH",
        "DISTANCES_MAX_FILENAME", "DISTANCES_MAX_FILEPATH",
        "T1_FILENAME",            "T1_FILEPATH",
        "MASK_FILENAME",          "MASK_FILEPATH",
    ]
    scene_variable_values = [
        "skin.surf.gii",  "./skin.surf.gii",
        "skull.surf.gii", "./skull.surf.gii",
        "distances_skin.func.gii",              "./distances_skin.func.gii",
        "target_intersection_skin.func.gii",    "./target_intersection_skin.func.gii",
        "angles_skin.func.gii",                 "./angles_skin.func.gii",
        "skin_skull_angles_skin.func.gii",      "./skin_skull_angles_skin.func.gii",
        "distances_skin_thresholded.func.gii",  "./distances_skin_thresholded.func.gii",
        "T1.nii.gz",         "../../T1.nii.gz",
        target_roi_filename, "./" + target_roi_filename,
    ]
    PlanTUS.create_scene(scene_tpl, out + "/scene.scene", scene_variable_names, scene_variable_values)
    print("Scene created:", out + "/scene.scene")
    print("Open in Workbench: wb_view", out + "/scene.scene")

    # The scene names the marker and foci files before select_best_vtx writes
    # them, and it must load and show them once it does.
    _write_placeholder_markers(output_path)
    _inject_marker_into_scene(output_path / "scene.scene")

    # Save distances array so step04b / run_plantus_placement can load it
    np.save(str(output_path / "skin_target_distances.npy"), skin_target_distances)
    print("Distances saved →", str(output_path / "skin_target_distances.npy"))

    os.chdir(_saved_cwd)
    return output_path


def list_plantus_vertices(target_folder, print_table: bool = True) -> list[dict]:
    """Every placement that exists for one PlanTUS target, with its metrics.

    Reads the same per-vertex maps :func:`select_best_vtx` ranks on. ``inter``
    is the axis clip at that one vertex and is knife-edge; ``inter_near_mm``
    is the best value within 5 mm and is what tells an edge vertex from a
    miss. ``angle_deg`` (aim, filtered on) and ``skin_skull_deg`` (obliquity
    at bone, what derating follows) are different angles and both are shown.

    Used in: step 04, step 05, run_sweep.py.

    Parameters
    ----------
    target_folder, print_table:
        Per-target PlanTUS directory; also print the table, newest placement
        marked.

    Returns
    -------
    list of dict
        One per vertex, sorted by index. Keys: ``vtx``, ``dist_mm``, ``fd_mm``,
        ``angle_deg``, ``skin_skull_deg``, ``inter_mm``, ``inter_near_mm``,
        ``entry``, ``side`` (``contra`` when entry and target lie on opposite
        sides of x = 0), ``path_mm``, ``elev_deg`` and ``azim_deg`` (entry
        relative to the aimed point: elevation above it; azimuth 0 = lateral,
        +90 = anterior, -90 = posterior), ``has_folder``, ``has_figure``,
        ``has_trajectory``. Vertices with a depth report but no folder are
        included with ``has_folder=False``.
    """
    import re as _re

    import numpy as _np

    folder = Path(target_folder)
    _maps  = _plantus_maps(folder)
    _dist, _ang, _sskul, _inter, _crd = (
        _maps[k] for k in ('dist_raw', 'angle', 'skl', 'inter', 'coords'))

    def _inter_near(v, radius=5.0):
        """Best axis-clip length within *radius* mm of vertex *v*.

        Distinguishes "this vertex sits at the edge of the intersecting patch"
        from "there is no intersecting scalp anywhere near it".
        """
        if _inter is None or _crd is None:
            return None
        _pos = _np.where(_np.nan_to_num(_inter) > 0)[0]
        if _pos.size == 0:
            return 0.0
        _near = _pos[_np.linalg.norm(_crd[_pos] - _crd[v], axis=1) <= radius]
        return round(float(_np.nan_to_num(_inter)[_near].max()), 2) if _near.size else 0.0

    vtx_dirs = {int(p.name.replace('vtx', '')): p
                for p in folder.glob('vtx*') if p.is_dir()}
    reports = {}
    for p in folder.glob('*_depth_vtx*.txt'):
        m = _re.search(r'vtx0*(\d+)\.txt$', p.name)
        if m:
            reports[int(m.group(1))] = p

    out = []
    for v in sorted(set(vtx_dirs) | set(reports)):
        vd = vtx_dirs.get(v)
        entry = side = path_mm = elev_deg = azim_deg = None
        if vd is not None:
            try:
                e, t = get_vtx_coordinates(vd, folder, v)
                e, t = _np.asarray(e, float), _np.asarray(t, float)
                entry   = tuple(round(float(c), 1) for c in e)
                side    = 'contra' if e[0] * t[0] < 0 else 'ipsi'
                path_mm = round(float(_np.linalg.norm(t - e)), 1)

                # Where the entry sits relative to the aimed point: elevation
                # above it, and azimuth in the axial plane with 0 = lateral,
                # +90 = anterior, -90 = posterior, lateral taken away from the
                # midline on the target's own side
                d = e - t
                lateral = d[0] if t[0] >= 0 else -d[0]
                elev_deg = round(float(_np.degrees(
                    _np.arctan2(d[2], _np.hypot(d[0], d[1])))), 1)
                azim_deg = round(float(_np.degrees(_np.arctan2(d[1], lateral))), 1)
            except Exception:
                pass
        traj = folder.glob(f'*_vtx{v}_brainsight.txt')
        out.append({
            'vtx':            v,
            'dist_mm':        None if _dist  is None else round(float(_dist[v]), 1),
            'fd_mm':          (_tpo_depth_mm(read_depth_report(folder, vtx=v))
                               if v in reports else None),
            'angle_deg':      None if _ang   is None else round(float(_ang[v]), 1),
            'skin_skull_deg': None if _sskul is None else round(float(_sskul[v]), 1),
            'inter_mm':       None if _inter is None
                              else round(float(_np.nan_to_num(_inter[v])), 2),
            'inter_near_mm':  _inter_near(v),
            'entry':          entry,
            'side':           side,
            'path_mm':        path_mm,
            'elev_deg':       elev_deg,
            'azim_deg':       azim_deg,
            'has_folder':     vd is not None,
            'has_figure':     bool(vd and (vd / f'vtx{v}_placement.png').is_file()),
            'has_trajectory': any(traj),
        })

    if print_table and out:
        newest = (max(vtx_dirs, key=lambda k: vtx_dirs[k].stat().st_mtime)
                  if vtx_dirs else None)
        print(f'{len(out)} placement(s) in {folder.name}:')
        print(f"  {'vtx':>7} {'dist':>6} {'fd':>6} {'aim°':>5} {'skl°':>5} "
              f"{'inter':>6} {'≤5mm':>6} {'elev°':>6} {'az°':>6} {'side':>6}  "
              f"{'traj':>4} {'fig':>4}  entry")
        for r in out:
            fmt = lambda v, w, p=1: (f'{v:{w}.{p}f}' if isinstance(v, float)
                                     else ' ' * (w - 1) + '-')
            print(f"  {r['vtx']:>7} {fmt(r['dist_mm'],6)} {fmt(r['fd_mm'],6)} "
                  f"{fmt(r['angle_deg'],5)} {fmt(r['skin_skull_deg'],5)} "
                  f"{fmt(r['inter_mm'],6,2)} "
                  f"{fmt(r['inter_near_mm'],6,2)} "
                  f"{fmt(r['elev_deg'],6)} {fmt(r['azim_deg'],6)} "
                  f"{(r['side'] or '-'):>6}  "
                  f"{('yes' if r['has_trajectory'] else '-'):>4} "
                  f"{('yes' if r['has_figure'] else '-'):>4}  "
                  f"{r['entry'] if r['entry'] else '(no folder)'}"
                  f"{'   <- newest' if r['vtx'] == newest else ''}")
        if any(r['inter_mm'] == 0 and (r['inter_near_mm'] or 0) > 0 for r in out):
            print('  note: inter is the axis clip at that one vertex and is '
                  'knife-edge; "≤5mm" is the best within 5 mm.')
            print('        inter 0.00 with ≤5mm > 0 means the vertex sits at the '
                  'edge of the intersecting patch, not that the beam misses —')
            print('        the −3 dB focal region is ~6-10 mm across laterally.')

    return out


def screenshot_wb_view(out_path, owner: str = 'wb_view') -> Path | None:
    """Screenshot the live ``wb_view`` window(s) to *out_path*.

    Unlike :func:`capture_plantus_scene`, which re-renders a saved scene, this
    captures what is on screen, including the clicked vertex marker and the
    metric overlay as configured at that moment, neither of which
    ``scene.scene`` stores.

    Needs macOS Screen Recording permission for the app running the kernel
    (VS Code / Terminal; System Settings > Privacy & Security, then restart
    the app). Without it ``screencapture`` exits 1 with "could not create
    image from window"; that case is detected and explained.

    Used by: :func:`run_plantus`, when a vertex is confirmed.

    Parameters
    ----------
    out_path, owner:
        PNG path (``_2``, ``_3`` ... appended for further windows); process
        name to match, as the window server reports it.

    Returns
    -------
    Path or None
        The first image written, or ``None`` if nothing usable was captured.
        Never raises: a missing screenshot must not interrupt placement.
    """
    out_path = Path(out_path)
    try:
        import Quartz
    except ImportError:
        print('[shot] Quartz (pyobjc) not available — no screenshot.')
        return None

    try:
        wins = Quartz.CGWindowListCopyWindowInfo(
            Quartz.kCGWindowListOptionOnScreenOnly
            | Quartz.kCGWindowListExcludeDesktopElements,
            Quartz.kCGNullWindowID) or []
    except Exception as exc:
        print(f'[shot] Could not list windows ({exc}) — no screenshot.')
        return None

    # Skip tiny windows: wb_view also owns menus/tooltips.
    hits = []
    for w in wins:
        if owner.lower() not in str(w.get('kCGWindowOwnerName', '')).lower():
            continue
        b = w.get('kCGWindowBounds') or {}
        if b.get('Width', 0) >= 300 and b.get('Height', 0) >= 300:
            hits.append(int(w['kCGWindowNumber']))
    if not hits:
        print(f'[shot] No on-screen "{owner}" window found — no screenshot.')
        return None

    out_path.parent.mkdir(parents=True, exist_ok=True)
    written, denied = [], False
    for i, wid in enumerate(hits, 1):
        p = out_path if i == 1 else out_path.with_name(
            f'{out_path.stem}_{i}{out_path.suffix}')
        try:
            res = subprocess.run(['screencapture', '-x', '-o', f'-l{wid}', str(p)],
                                 check=False, capture_output=True, text=True,
                                 timeout=60)
        except (OSError, subprocess.SubprocessError) as exc:
            print(f'[shot] screencapture failed ({exc}).')
            continue
        if p.is_file() and p.stat().st_size > 10_000:
            written.append(p)
        else:
            # Without Screen Recording permission screencapture exits 1 with
            # "could not create image from window" and writes nothing at all.
            if 'could not create image' in (res.stderr or ''):
                denied = True
            elif p.is_file():
                print(f'[shot] {p.name} is only {p.stat().st_size} bytes.')
            else:
                print(f'[shot] screencapture rc={res.returncode}: '
                      f'{(res.stderr or "").strip()[:80]}')

    if not written:
        if denied:
            print('[shot] Screen Recording permission is not granted, so no '
                  'screenshot was taken. Grant it to the app running this '
                  'kernel (VS Code / Terminal) in System Settings → Privacy & '
                  'Security → Screen Recording, then restart that app.')
            print('[shot] Placement continues regardless; the offscreen '
                  'placement render (vtx*_placement.png) is unaffected.')
        return None
    print(f'[shot] Saved {len(written)} wb_view screenshot(s): '
          f'{", ".join(p.name for p in written)}')
    return written[0]


def capture_plantus_scene(vtx_dir: Path, overwrite: bool = False) -> Path | None:
    """Render a PlanTUS placement scene to a PNG, without opening the GUI.

    PlanTUS shows the placement in ``wb_view`` and the window is then closed,
    leaving no image. This renders the same ``scene.scene`` offscreen with
    ``wb_command -scene-capture-image`` so the placement is kept as a figure
    beside its vertex. Limitation: the 3D view (head, transducer, focus cone)
    renders, but the three volume-slice panels stay black, because
    wb_command draws no volume layers without a real GL window; use the
    step-5 QC figures for T1 slices through the target.

    Used in: run_planTUS.py, :func:`run_plantus_placement`.

    Parameters
    ----------
    vtx_dir, overwrite:
        ``vtx{N}/`` directory holding ``scene.scene``; re-render even when the
        PNG exists.

    Returns
    -------
    Path or None
        The PNG, or ``None`` if the scene was missing or the render failed.
        Never raises: a missing figure must not lose a placement.
    """
    vtx_dir = Path(vtx_dir)
    scene = vtx_dir / 'scene.scene'
    if not scene.is_file():
        print(f'[capture] No scene.scene in {vtx_dir.name} — skipping figure.')
        return None

    out_png = vtx_dir / f'{vtx_dir.name}_placement.png'
    if out_png.is_file() and not overwrite:
        print(f'[capture] Figure already exists: {out_png.name}')
        return out_png

    _wb = shutil.which('wb_command')
    if _wb is None:
        print('[capture] wb_command not on PATH — no figure written. '
              'setup_environment(cfg) adds it from workbench_bin in the site '
              'YAML; run that cell first.')
        return None

    # cwd must be the scene's directory: the scene references T1 and the skin
    # surface by relative path (../../../T1.nii.gz, ../skin.surf.gii).
    cmd = [_wb, '-scene-capture-image', str(scene), '1', str(out_png)]
    try:
        res = subprocess.run(cmd, cwd=str(vtx_dir), capture_output=True,
                             text=True, timeout=300)
    except (OSError, subprocess.SubprocessError) as exc:
        print(f'[capture] Could not run wb_command ({exc}) — no figure written.')
        return None

    if out_png.is_file():
        print(f'[capture] Placement figure: {out_png.name}')
        return out_png
    print(f'[capture] wb_command produced no image (exit {res.returncode}).')
    if res.stderr.strip():
        print('          ' + res.stderr.strip().splitlines()[-1])
    return None


def run_plantus_placement(
    vertex_idx: int,
    sub_id_full: str,
    sub_id_bare: str,
    m2m_dir: Path,
    target_name: str,
    target_side: str,
    tp: dict,
    additional_offset: float,
    dry_run: bool = False,
) -> None:
    """Run PlanTUS's placement for one vertex, then write its depth report.

    ``PlanTUS.prepare_acoustic_simulation`` writes ``vtx{N}/`` (focus position,
    transducer matrices, scene); :func:`write_depth_report` then copies
    PlanTUS's focal distance into the report, so the report can never
    disagree with the placement.

    Used in: step 04b, step 04 (notebook).

    Parameters
    ----------
    vertex_idx:
        Vertex index selected in Workbench (from wb_view log output).
    sub_id_full, sub_id_bare, m2m_dir, target_name, target_side, tp, dry_run:
        As for :func:`prepare_plantus_scene`.
    additional_offset:
        Gel pad thickness between exit plane and skin, mm.
    """
    target_folder = find_plantus_target_folder(m2m_dir, sub_id_full, target_name, target_side)
    output_path   = str(target_folder)

    distances_file = str(target_folder / "skin_target_distances.npy")
    if not os.path.exists(distances_file):
        sys.exit(
            f"ERROR: distances file not found: {distances_file}\n"
            "  Run step04a_planTUS_prepscene.py first."
        )

    target_roi_name    = target_folder.name
    target_roi_filepath = output_path + "/" + target_roi_name + ".nii.gz"
    t1_filepath        = m2m_dir / "T1.nii.gz"

    if dry_run:
        print(f"[dry-run] Would run placement: vertex {vertex_idx} → {output_path}")
        return

    # Clear this vertex's previous placement before making a new one. PlanTUS names its
    # focus file after the focal distance it computed, so a re-run with a different pad
    # leaves two of them side by side, and write_depth_report, which reads the distance
    # back out of that name, takes whichever sorts first: for CeA on 2026-12-18 that was
    # the superseded 100.9 mm rather than the new 110.9 mm, in six of eight placements.
    # capture_plantus_scene skips a figure that already exists, so the picture went stale
    # the same way. Deleting is right because a vertex has one placement; two files for one
    # vertex is not history, it is an ambiguity (PI, 2026-12-18).
    vtx_dir = target_folder / f"vtx{vertex_idx}"
    stale = sorted(vtx_dir.glob(f"focus_*_vtx{vertex_idx}_*.nii.gz")) \
        + sorted(vtx_dir.glob(f"focus_*_vtx{vertex_idx}_*.surf.gii")) \
        + sorted(vtx_dir.glob(f"vtx{vertex_idx}_placement.png"))
    for p in stale:
        print(f"[placement] replacing {p.name}")
        p.unlink()

    if str(_PLANTUS_CODE) not in sys.path:
        sys.path.append(str(_PLANTUS_CODE))
    _saved_cwd = os.getcwd()
    os.chdir(str(_PLANTUS_CODE))
    import PlanTUS  # noqa: PLC0415

    PlanTUS.prepare_acoustic_simulation(
        vertex_idx, output_path, target_roi_filepath,
        str(t1_filepath),
        tp["max_distance"], tp["min_distance"],
        tp["transducer_diameter"], tp["max_angle"],
        tp["plane_offset"], additional_offset,
        tp["transducer_model_path"],
        tp["focal_distance_list"], tp["flhm_list"],
        tp["placement_template_path"],
    )
    os.chdir(_saved_cwd)

    write_depth_report(target_folder, vertex_idx, additional_offset, sub_id_full)

    # PlanTUS closes its wb_view without saving anything, so re-render the same
    # scene offscreen to keep a figure of the placement that was just approved.
    capture_plantus_scene(target_folder / f"vtx{vertex_idx}")


def run_plantus(
    sub_id_full: str,
    sub_id_bare: str,
    m2m_dir: Path,
    mask_dir: Path,
    target_name: str,
    target_side: str,
    tp: dict,
    additional_offset: float,
    dry_run: bool,
    use_pynput: bool = True,
    top_pct: float = 0.8,
    reuse_placement: bool = True,
    weights: tuple[float, float, float, float] = (10.0, 1.0, 1.0, 1.0),
    mark_radius_mm: float = 3.0,
) -> None:
    """Interactive PlanTUS placement for one target: scene, wb_view, placements.

    Builds the scene with :func:`prepare_plantus_scene`, prints the
    :func:`select_best_vtx` suggestion, opens ``wb_view``, and asks ``yes/no``
    for each clicked vertex; confirmed vertices go through
    :func:`run_plantus_placement`. ``?N`` at the prompt describes vertex N.

    With ``use_pynput`` a mouse listener gates the prompt so only a vertex
    clicked after the last prompt is offered (needs macOS Accessibility
    permission; falls back to log parsing when ``pynput`` is unavailable).
    PlanTUS opens a second, blocking wb_view during each placement; clicks in
    it are ignored and stale vertices are discarded.

    Used in: step 04 (notebook). Batch runs use run_planTUS.py instead.

    Parameters
    ----------
    sub_id_full, sub_id_bare, m2m_dir, mask_dir, target_name, target_side, tp, dry_run:
        As for :func:`prepare_plantus_scene`.
    additional_offset, use_pynput:
        Gel pad thickness in mm, passed to the depth report; gate prompts with
        the mouse listener.
    top_pct, weights, mark_radius_mm:
        Forwarded to :func:`select_best_vtx`.
    reuse_placement:
        When a ``vtx*`` folder already exists, report it and return without
        opening wb_view. This is what makes the notebook safe to "Run All".
    """
    # ── Reuse existing placement ──────────────────────────────────────────
    # Deliberately globs rather than calling find_plantus_target_folder, which
    # sys.exit()s when the folder does not exist yet — here a missing folder
    # simply means "nothing to reuse, go and place".
    if reuse_placement and not dry_run:
        _pdir = m2m_dir / 'PlanTUS'
        _matches = ([p for p in _pdir.glob(f'*{target_name}{mask_suffix(target_side)}')
                     if p.is_dir()] if _pdir.exists() else [])
        if len(_matches) == 1:
            _vtx = sorted(_matches[0].glob('vtx*'), key=lambda p: p.stat().st_mtime)
            if _vtx:
                print(f'[4b] Skipping placement — {len(_vtx)} existing vertex '
                      f'folder(s) in {_matches[0].name}:')
                for _v in _vtx:
                    print(f'       {_v.name}')
                print(f'[4b] Step 4c will use {_vtx[-1].name} (most recently '
                      f'modified) unless VTX pins another.')
                print('[4b] Set REUSE_PLACEMENT=False to place a new vertex instead.')
                return

    output_path = prepare_plantus_scene(
        sub_id_full, sub_id_bare, m2m_dir, mask_dir, target_name, target_side, tp, dry_run
    )
    if dry_run:
        return

    # ── Auto-select best vertex and display suggestion ────────────
    try:
        # Apply gel-pad adjustment to min_distance: a gel pad can add up to
        # 15 mm of coupling, so the effective lower distance limit is relaxed.
        _min_dist = tp.get("min_distance")
        if _min_dist is not None:
            _min_dist = max(0.0, _min_dist - 15.0)
        _best_vtx, _vtx_m, _relax = select_best_vtx(
            output_path,
            max_angle=tp["max_angle"],
            max_distance=tp.get("max_distance"),
            min_distance=_min_dist,
            top_pct=top_pct,
            weights=weights,
            mark_radius_mm=mark_radius_mm,
        )
        _angle_note = (
            f"  ⚠️  Angle {_vtx_m['angle_deg']:.1f}° exceeds nominal limit "
            f"({_vtx_m['max_angle_deg']:.1f}°) — verify placement\n"
        ) if _vtx_m["angle_exceeded"] else ""
        _wi, _wa, _wd, _ws = weights
        print(
            f"\n[auto vtx] Suggested best vertex: {_best_vtx}\n"
            f"  Ranked by       : inter×{_wi:g} + aim×{_wa:g} + dist×{_wd:g} + skin-skull×{_ws:g}"
            f"   (each ranked across the pool; lower is better)\n"
            f"  Valid vertices  : {_vtx_m['n_valid']} safe  |  "
            f"{_vtx_m['n_top_candidates']} top candidates "
            f"(>= {_vtx_m['top_pct']*100:.0f}% of max {_vtx_m['max_inter_mm']:.1f} mm)\n"
            f"  Distance        : {_vtx_m['distance_mm']:.1f} mm\n"
            f"  Aim angle       : {_vtx_m['angle_deg']:.1f}° (limit: {_vtx_m['max_angle_deg']:.1f}°)\n"
            f"  Skin-skull angle: {_vtx_m['skin_skull_deg']:.1f}°  "
            f"(obliquity on bone — tracks transmission)\n"
            f"  Intersection    : {_vtx_m['intersection_mm']:.1f} mm\n"
            + _angle_note
            + f"  Marker written  : best_vtx_marker_skin.func.gii  "
            f"({_vtx_m['mark_vertices']} vertices, r={mark_radius_mm:g} mm)\n"
            "                    (1.0 = suggested vertex, 0.5 = candidate pool;\n"
            "                     shown as the top overlay on 3 of the 4 surface tabs)\n"
            "[auto vtx] Launching wb_view — click a different vertex, "
            "or type the suggested index when prompted.\n"
        )
    except (ValueError, FileNotFoundError) as _e:
        # Degrading to manual selection is intended, but the reason must be
        # visible: a NaN in the intersection map used to land here as an opaque
        # numpy message, silently removing the suggestion and the marker overlay
        # for every hippocampus target.
        print(f"[auto vtx] Could not compute best vertex: {_e}")
        print("[auto vtx] No suggestion and no best_vtx_marker overlay — the "
              "scene will still open, but pick the vertex yourself.")
        traceback.print_exc()
    # Attempt to use pynput if requested. pynput gates each prompt behind a
    # real mouse click, so accidental log lines (e.g. from scene load) do not
    # trigger yes/no. However pynput requires macOS Accessibility permissions
    # for the host process; without them mouse events are silently dropped and
    # no prompt ever appears. Set use_pynput=False to bypass pynput and fire
    # on every logged vertex directly.
    _pynput_ok = False
    if use_pynput:
        try:
            from pynput import mouse as _mouse  # noqa: PLC0415
            _pynput_ok = True
        except ImportError:
            print("[run_plantus] pynput not importable; falling back to direct stderr parsing.")

    command         = f"wb_view -logging FINER {output_path}/scene.scene"
    pattern         = re.compile(r"Switched vertex to triangle nearest vertex\s+(\.\d+)")
    triangle_number = None

    # Qt5 HiDPI variables — suppress all automatic scaling so wb_view opens
    # at 1:1 pixel ratio on Retina/high-DPI displays.  Without these, Qt5 may
    # double-scale the window, causing panels to collapse or be unreachable.
    wb_env = {
        **os.environ,
        "QT_AUTO_SCREEN_SCALE_FACTOR": "0",  # disable auto DPI detection
        "QT_SCALE_FACTOR":             "1",  # force logical pixel = physical pixel
        "QT_ENABLE_HIGHDPI_SCALING":   "0",  # Qt 5.14+ explicit disable
        "QT_FONT_DPI":                 "96", # standard 96 DPI fonts
    }
    process = subprocess.Popen(
        command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        shell=True, cwd=str(output_path), text=True, env=wb_env,
    )

    # process_line gates whether a vertex log line triggers a prompt.
    # With pynput: starts False; mouse click sets it True.
    # Without pynput: always True (every logged vertex triggers prompt).
    process_line = not _pynput_ok
    # placement_busy is True while run_plantus_placement runs. PlanTUS shows the
    # result in a *second* wb_view via a blocking os.system() call, so for that
    # whole time this thread sits inside the placement and only the mouse
    # listener is live — clicks meant for the placement view would otherwise arm
    # the gate and fire a prompt from the first window.
    placement_busy = False

    if _pynput_ok:
        def on_click(x, y, button, pressed):
            nonlocal process_line
            if pressed and not placement_busy:
                process_line = True
        listener = _mouse.Listener(on_click=on_click)
        listener.start()

    def _flush_pending_log():
        """Drop log lines the first wb_view buffered during placement.

        A vertex clicked in the first window while the placement view was open
        stays in the pipe, so without this the next click would prompt for that
        stale vertex instead of the freshly clicked one.
        """
        dropped = 0
        try:
            _fd = process.stderr.fileno()
            _blocking = os.get_blocking(_fd)
        except (OSError, ValueError):
            return dropped
        try:
            os.set_blocking(_fd, False)
            while True:
                try:
                    if not process.stderr.readline():
                        break
                except (BlockingIOError, OSError, ValueError):
                    break
                dropped += 1
        finally:
            try:
                os.set_blocking(_fd, _blocking)
            except (OSError, ValueError):
                pass
        return dropped

    def read_output():
        nonlocal triangle_number, process_line, placement_busy
        while True:
            line = process.stderr.readline()
            if line == "" and process.poll() is not None:
                break
            if not process_line:
                continue
            match = pattern.search(line)
            if match:
                if _pynput_ok:
                    process_line = False  # reset; next prompt after next click
                triangle_number = int(match.group(1).replace(".", ""))
                print(f"Vertex selected: {triangle_number}")
                # ?N answers "what are this vertex's numbers?" without leaving
                # the prompt.  wb_view's hover tooltip gives an index and one
                # value; the notebook is blocked here while wb_view is open, so
                # this prompt is the only place the rest can be looked up.
                while True:
                    resp = input(
                        f"Generate placement for vertex {triangle_number}? "
                        f"(yes/no, or ?N to inspect vertex N): ").strip().lower()
                    if not resp.startswith("?"):
                        break
                    _q = resp[1:].strip() or str(triangle_number)
                    if _q.isdigit():
                        print(describe_vtx(
                            output_path, int(_q),
                            max_angle=tp["max_angle"],
                            max_distance=tp.get("max_distance"),
                            min_distance=_min_dist,
                            top_pct=top_pct, weights=weights))
                    else:
                        print(f"  '{_q}' is not a vertex index. Use ?12345, "
                              f"or ? on its own for the selected vertex.")
                if resp == "yes":
                    placement_busy = True
                    # Shoot before placement: this is the only moment the
                    # selection view exists with the clicked vertex on it, and
                    # placement opens a second window over the top of it.
                    try:
                        screenshot_wb_view(Path(output_path)
                                           / f'vtx{triangle_number}_selection.png')
                    except BaseException as _sexc:
                        print(f'[shot] Screenshot skipped: {_sexc}')
                    try:
                        run_plantus_placement(
                            vertex_idx=triangle_number,
                            sub_id_full=sub_id_full,
                            sub_id_bare=sub_id_bare,
                            m2m_dir=m2m_dir,
                            target_name=target_name,
                            target_side=target_side,
                            tp=tp,
                            additional_offset=additional_offset,
                        )
                    except BaseException as _exc:
                        if isinstance(_exc, KeyboardInterrupt):
                            raise
                        print("\n[ERROR] run_plantus_placement failed:")
                        traceback.print_exc()
                        print("[ERROR] See traceback above. wb_view remains open — select another vertex or close wb_view to exit.")
                    finally:
                        # Discard anything logged while the placement view was
                        # up, then require a fresh click before prompting again.
                        _dropped = _flush_pending_log()
                        process_line    = not _pynput_ok
                        placement_busy  = False
                        if _dropped:
                            print(f"[run_plantus] Ignored {_dropped} log line(s) "
                                  f"logged during placement.")
                        if _pynput_ok:
                            print("[run_plantus] Ready — click a vertex in the "
                                  "first wb_view window to select the next one.")
                else:
                    print("No action taken.")

    output_thread = threading.Thread(target=read_output)
    output_thread.start()
    process.wait()
    if _pynput_ok:
        listener.stop()
    output_thread.join()


def get_vtx_coordinates(
    vtx_dir: Path,
    target_folder: Path,
    vtx_id: int,
) -> tuple["np.ndarray", "np.ndarray"]:
    """Entry and target coordinates of one PlanTUS placement, in RAS mm.

    Entry is the ``skin.surf.gii`` vertex; target is the translation column
    of ``focus_position_matrix_*.txt``. SimNIBS writes both in RAS
    (NIfTI:Scanner), so unlike ANTs output (LPS) no flip is applied.

    Used by: :func:`list_plantus_vertices`, :func:`write_brainsight_for_vtx`.

    Parameters
    ----------
    vtx_dir, target_folder, vtx_id:
        ``vtx{N}/`` directory, the PlanTUS folder holding ``skin.surf.gii``,
        and the vertex index.

    Returns
    -------
    entry_ras, target_ras : np.ndarray, shape (3,)
    """
    import nibabel as nib
    import numpy as np

    scalp_path = target_folder / "skin.surf.gii"
    gii        = nib.load(str(scalp_path))
    entry_ras  = gii.darrays[0].data[vtx_id]

    focus_matrix_path = next(vtx_dir.glob("focus_position_matrix_*.txt"))
    M_focus           = np.loadtxt(focus_matrix_path)
    target_ras        = M_focus[:3, 3]

    return entry_ras, target_ras


def resolve_vtx(target_folder, vtx=None) -> int:
    """Which placement is in use: *vtx* when given, else the newest ``vtx*``.

    The single rule for the whole pipeline; trajectory, depth report and
    output names all follow it, so the three cannot disagree. The
    fixed-name canonical trajectory (``{label}_brainsight``) is deliberately
    not consulted: it is a copy of the most recent export and cannot say
    which placement wrote it.

    Used in: run_babelbrain.py, step 05, :func:`write_brainsight_for_vtx`.

    Raises
    ------
    FileNotFoundError
        No ``vtx*`` folder, or *vtx* names one that does not exist.
    """
    target_folder = Path(target_folder)
    dirs = sorted((d for d in target_folder.glob('vtx*') if d.is_dir()),
                  key=lambda p: p.stat().st_mtime)
    if not dirs:
        raise FileNotFoundError(
            f'No placement in {target_folder.name}.\n'
            f'  Run step 4b (PlanTUS placement) for this target first.')

    available = {int(d.name.replace('vtx', '')): d for d in dirs}
    if vtx is not None:
        if vtx not in available:
            raise FileNotFoundError(
                f'VTX={vtx} has no placement folder in {target_folder.name}.\n'
                f'  available: {", ".join(str(k) for k in sorted(available))}\n'
                f'  Run step 4b to place it, or set VTX to one of the above.')
        print(f'Using pinned vertex: vtx{vtx}')
        return int(vtx)

    newest = int(dirs[-1].name.replace('vtx', ''))
    if len(dirs) > 1:
        print(f'{len(dirs)} vertex folders ({", ".join(d.name for d in dirs)}) '
              f'— using the newest: vtx{newest}.  Set VTX to pin a different one.')
    else:
        print(f'Using vertex: vtx{newest}')
    return newest


def focal_depth_mm(plantus_target_folder, vtx, tx_cfg=None):
    """Focal depth the TPO is set to, in mm, read from the depth report.

    Returns ``(depth_mm, verdict)`` with verdict ``"ok"``,
    ``"below_calibrated"``, ``"above_calibrated"``, ``"above_hardware"`` or
    ``"below_hardware"``. The value is ``exit_plane_to_ROI_distance_mm``,
    which equals ``skin_to_ROI + pad``: ``plane_offset_mm`` lies inside the
    housing and must not be added (``simulation_metrics.md``; the
    re-derivation that once added it is recorded in
    ``bookkeeping/CLAUDE_TUSPreprocess.md``).

    Pass *tx_cfg* as the raw transducer YAML, ``cfg["transducer_cfg"]``, not
    ``transducer_params()``, which drops the calibrated bounds and would
    report a depth below the calibrated minimum as "ok".

    Used in: step 04.
    """
    rep = read_depth_report(plantus_target_folder, vtx=vtx)
    depth = float(rep["exit_plane_to_ROI_distance_mm"])
    if tx_cfg is None:
        return depth, None
    if depth > tx_cfg.get("max_focal_depth_mm", float("inf")):
        return depth, "above_hardware"
    if depth < tx_cfg.get("min_focal_depth_mm", 0):
        return depth, "below_hardware"
    if depth > tx_cfg.get("calibrated_max_focal_depth_mm", float("inf")):
        return depth, "above_calibrated"
    if depth < tx_cfg.get("calibrated_min_focal_depth_mm", 0):
        return depth, "below_calibrated"
    return depth, "ok"


def read_depth_report(plantus_target_folder, vtx=None):
    """Parse a PlanTUS depth report (``*_depth_vtx*.txt``) into a dict of floats.

    Used in: step 05, :func:`compute_z_steering_BB`, :func:`focal_depth_mm`.

    Parameters
    ----------
    plantus_target_folder, vtx:
        Per-target PlanTUS directory; vertex whose report to read. *vtx* is
        required once a target has more than one placement: taking the first
        report by name once read another vertex's depth and steered the focus
        11 mm off, so ``ValueError`` is raised rather than guessing.

    Raises
    ------
    FileNotFoundError
        No report, or none for *vtx*.
    ValueError
        Several reports and ``vtx`` is ``None``.
    """
    from pathlib import Path as _Path
    import re as _re

    folder = _Path(plantus_target_folder)
    matches = sorted(folder.glob('*_depth_vtx*.txt'))
    if not matches:
        raise FileNotFoundError(
            f'No PlanTUS depth report found in: {folder}'
        )

    by_vtx = {}
    for _p in matches:
        _m = _re.search(r'vtx0*(\d+)\.txt$', _p.name)
        if _m:
            by_vtx[int(_m.group(1))] = _p

    if vtx is not None:
        if int(vtx) not in by_vtx:
            raise FileNotFoundError(
                f'No depth report for vtx={vtx} in {folder}\n'
                f'  available: {", ".join(str(k) for k in sorted(by_vtx))}'
            )
        report_file = by_vtx[int(vtx)]
    elif len(matches) == 1:
        report_file = matches[0]
    else:
        raise ValueError(
            f'{len(by_vtx)} depth reports in {folder.name} '
            f'({", ".join(str(k) for k in sorted(by_vtx))}) — pass vtx= to say '
            f'which placement to use.\n'
            f'  It must match the vertex the trajectory was exported from, '
            f'otherwise ZSteering is computed from the wrong depth.'
        )

    result = {}
    with open(report_file) as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith('#'):
                continue
            if ':' not in line:
                continue
            key, _, val = line.partition(':')
            key = key.strip()
            val = val.strip()
            try:
                result[key] = float(val)
            except ValueError:
                result[key] = val
    return result

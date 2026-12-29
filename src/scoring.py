"""
src/scoring.py
Candidate scoring: ROI overlap, main lobe, CSF fraction and standoff.

Split from utils.py on 2026-12-20; the function bodies are unchanged.
"""

import re
from pathlib import Path

from configs import _map_voxels, _sub_affine
from plantus import read_depth_report


def standoff_check_BB(acoustic_file, plantus_target_folder, vtx, bb_tx_yaml, tol_mm=5.0,
                      strict=True):
    """Planned versus simulated exit-plane-to-skin distance for one solve.

    Planned is the gel pad in the placement's depth report. Simulated is what
    the field was computed with: ``NaturalOutPlaneDistance -
    TxMechanicalAdjustmentZ - DistanceFromSkin`` from the h5, where
    ``DistanceFromSkin`` is BabelBrain's own skin-to-target distance and so
    independent of PlanTUS's. The two differ by the PlanTUS-vs-BabelBrain skin
    distance, within 2.5 mm on every placement measured. A pad counted twice
    showed up here as 20 mm (2026-09-20) and nowhere else: the focus is steered
    onto the target whatever the standoff, so every targeting metric stayed
    normal. Raises ``RuntimeError`` beyond *tol_mm* unless *strict* is False,
    which :func:`collect_adopted_rows` uses to record the failure instead.

    Used in: step 05 (5b), run_babelbrain.py; the result feeds
    :func:`summarise_acoustic_BB`.

    Returns
    -------
    dict
        ``planned_mm``, ``simulated_mm``, ``diff_mm`` (simulated - planned)
        and ``tol_mm``.
    """
    report = read_depth_report(plantus_target_folder, vtx=vtx)
    planned = float(report.get('additional_offset_mm_assumed', 0.0))
    raw = _read_acoustic(acoustic_file).raw
    eff_sim = (float(bb_tx_yaml['NaturalOutPlaneDistance'])
               - float(raw['TxMechanicalAdjustmentZ'])) * 1e3
    simulated = eff_sim - float(raw['DistanceFromSkin']) * 1e3
    diff = simulated - planned
    print(f"[standoff] planned pad {planned:.1f} mm; simulated exit plane → skin "
          f"{simulated:.1f} mm ({diff:+.1f} mm)")
    if strict and abs(diff) > tol_mm:
        raise RuntimeError(
            f"The field was computed with a {simulated:.1f} mm standoff but the "
            f"placement plans a {planned:.1f} mm pad ({diff:+.1f} mm, tolerance "
            f"{tol_mm:.0f} mm). The effective depth handed to BabelBrain does not "
            "match the depth report; see compute_z_steering_BB.")
    return {'planned_mm': planned, 'simulated_mm': simulated,
            'diff_mm': diff, 'tol_mm': tol_mm}


def _read_acoustic(acoustic_file, skin_first=True):
    """One reader for the step-5b h5, with the z convention decided once.

    BabelBrain stores ``p_amp`` and ``MaterialMap`` distal-first (index 0 on
    the far side of the head) but ``TargetLocation`` and ``z_vec`` skin-first.
    ``skin_first=True`` flips the two arrays so every index shares the frame
    of ``z_vec``, which is what the plots need; ``False`` leaves them as
    stored, as the metric code does, and moves the target's z index into that
    frame instead. Mixing the two frames is what once put an ROI outside the
    lobe it plainly overlapped (see :func:`roi_overlap`).

    Returns a namespace: ``p``, ``mat``, ``ix``, ``iy``, ``iz`` (in the frame
    of the returned arrays), ``tgt_stored`` (``TargetLocation`` as stored),
    ``step_mm``, ``x_mm``, ``y_mm``, ``z_mm`` and ``raw`` (the h5 dict, for
    the occasional extra key). The water companion has the same keys.
    """
    import numpy as np                                            # noqa: PLC0415
    from types import SimpleNamespace                             # noqa: PLC0415
    from BabelViscoFDTD.H5pySimple import ReadFromH5py            # noqa: PLC0415

    raw = ReadFromH5py(str(acoustic_file))
    p = np.asarray(raw['p_amp'])
    mat = np.asarray(raw['MaterialMap'])
    tgt = tuple(int(v) for v in np.asarray(raw['TargetLocation']).ravel())
    if skin_first:
        p = np.ascontiguousarray(np.flip(p, axis=2))
        mat = np.ascontiguousarray(np.flip(mat, axis=2))
        iz = tgt[2]
    else:
        iz = p.shape[2] - 1 - tgt[2]
    return SimpleNamespace(
        p=p, mat=mat, ix=tgt[0], iy=tgt[1], iz=iz, tgt_stored=tgt,
        step_mm=float(np.asarray(raw['SpatialStep']).ravel()[0]) * 1e3,
        x_mm=np.asarray(raw['x_vec']) * 1e3,
        y_mm=np.asarray(raw['y_vec']) * 1e3,
        z_mm=np.asarray(raw['z_vec']) * 1e3,
        raw=raw,
    )


def _main_lobe(above):
    """Largest connected component of a boolean field: ``(mask, n_main, n_total)``.

    The focal lobe is the largest -3 dB component, following
    ``_BabelBaseTx.CalcVolumetricMetrics``, not the component holding the
    maximum: a small distal hotspot that marginally outpeaks the true lobe
    would otherwise be read as the focus. Shared by :func:`score_candidate`
    and :func:`_flhm_metrics` so the two cannot drift apart. ``n_main`` and
    ``n_total`` are voxel counts; both are 0 when nothing is above threshold.
    """
    import numpy as np                                            # noqa: PLC0415
    from scipy import ndimage                                     # noqa: PLC0415

    lab, n = ndimage.label(above)
    if n == 0:
        return np.zeros(above.shape, dtype=bool), 0, 0
    sizes = np.bincount(lab.ravel())
    sizes[0] = 0
    k = int(np.argmax(sizes))
    return lab == k, int(sizes[k]), int(above.sum())


def _roi_on_sim_grid(acoustic_file, roi_nii, shape):
    """ROI mask resampled onto the simulation grid, in the stored (distal-first) frame.

    Nearest-neighbour resampling through :func:`_sub_affine`, onto *shape*
    (that of ``p_amp``). Flip axis 2 for the skin-first frame the plots use.
    None when the Sub NIfTI is missing.
    """
    import numpy as np                                            # noqa: PLC0415
    import nibabel as nib                                         # noqa: PLC0415
    from nilearn.image import resample_img                        # noqa: PLC0415

    aff = _sub_affine(acoustic_file)
    if aff is None:
        return None
    rs = resample_img(nib.load(str(roi_nii)), target_affine=aff,
                      target_shape=tuple(shape), interpolation="nearest")
    return np.asarray(rs.get_fdata() > 0.5)


def roi_overlap(acoustic_file: Path, main_lobe, roi_nii) -> dict:
    """How much of the target the focal lobe covers, and how much spills out.

    ITRUSST (Murphy et al. 2025) gives no numeric tolerance for targeting
    error, only the criterion that intensity be high inside the structure and
    low around it. Centroid offset does not express that; these do:

        coverage    fraction of the ROI inside the -3 dB focal volume
        off_target  fraction of the focal volume outside the ROI
        ceiling     min(1, FLHM volume / ROI volume), the most coverage a lobe
                    this size can reach; coverage is read against it, not 1
        efficiency  coverage / ceiling (Szymkiewicz-Simpson overlap)
        gm_efficiency  efficiency with the ROI cut to its gray matter

    When the focus is smaller than the ROI, efficiency equals
    ``1 - off_target``; it is reported anyway because ceiling is what makes
    coverage readable. Grids are mapped through the ``*_Sub.nii.gz`` affine,
    sparsely over ROI and lobe voxels.

    A mask moved from a template takes in CSF: 66 % of sub-S09's aMCC-L
    mask lies in the interhemispheric fissure, and a lobe in that fluid read
    14 % efficiency with 0.5 mm3 on gray matter (2026-12-08). gm_efficiency
    counts only ROI voxels charm labels gray matter (``final_tissues.nii.gz``
    label 2, which takes in the caudate, amygdala and hippocampus too); NaN
    when that file is missing.

    Used in: :func:`score_candidate`.
    """
    import numpy as np                                          # noqa: PLC0415
    import nibabel as nib

    aff = _sub_affine(acoustic_file)
    if aff is None or roi_nii is None:
        return {k: float("nan") for k in
                ("coverage", "off_target", "ceiling", "efficiency", "gm_efficiency", "roi_mm3")}

    roi_img = nib.load(str(roi_nii))
    roi = np.squeeze(np.asanyarray(roi_img.dataobj)) > 0.5
    roi_idx = np.array(np.nonzero(roi)).T

    # No z flip here. The affine already speaks the array's own index order:
    # main_lobe is indexed the way p_amp is stored, and the target sits at
    # nz-1-TargetLocation[2] = 107 in it, which is exactly what
    # inv(affine) @ ROI-centroid returns. Flipping again sent every ROI voxel to
    # ~279 and put the whole target outside the lobe -- coverage read 0 % on a
    # placement whose target point is demonstrably inside.
    sim, ok = _map_voxels(roi_idx, roi_img.affine, aff, main_lobe.shape)
    in_lobe = np.zeros(len(roi_idx), dtype=bool)
    in_lobe[ok] = main_lobe[sim[ok, 0], sim[ok, 1], sim[ok, 2]]
    coverage = float(in_lobe.sum()) / max(len(roi_idx), 1)

    back, ok = _map_voxels(np.array(np.nonzero(main_lobe)).T, aff,
                           roi_img.affine, roi.shape)
    inside = np.zeros(len(back), dtype=bool)
    inside[ok] = roi[back[ok, 0], back[ok, 1], back[ok, 2]]
    off_target = 1.0 - float(inside.sum()) / max(len(back), 1)

    # Volumes in mm3 from each grid's own voxel size.
    roi_vox = float(np.abs(np.linalg.det(roi_img.affine[:3, :3])))
    lobe_vox = float(np.abs(np.linalg.det(aff[:3, :3])))
    roi_mm3 = len(roi_idx) * roi_vox
    lobe_mm3 = int(main_lobe.sum()) * lobe_vox
    ceiling = min(1.0, lobe_mm3 / roi_mm3) if roi_mm3 > 0 else float("nan")

    # The same overlap on the ROI's gray matter, read from the segmentation
    # lobe_csf_fraction reads.
    gm_efficiency = float("nan")
    tissues = Path(acoustic_file).parent / "final_tissues.nii.gz"
    if tissues.is_file():
        tis_img = nib.load(str(tissues))
        tis = np.squeeze(np.asanyarray(tis_img.dataobj))
        t, ok_t = _map_voxels(roi_idx, roi_img.affine, tis_img.affine, tis.shape)
        gm = np.zeros(len(roi_idx), dtype=bool)
        gm[ok_t] = tis[t[ok_t, 0], t[ok_t, 1], t[ok_t, 2]] == 2
        roi_gm_mm3 = int(gm.sum()) * roi_vox
        if roi_gm_mm3 > 0:
            gm_efficiency = (float((in_lobe & gm).sum()) / int(gm.sum())
                             / min(1.0, lobe_mm3 / roi_gm_mm3))
    return {"coverage": coverage, "off_target": off_target,
            "ceiling": ceiling,
            "efficiency": coverage / ceiling if ceiling else float("nan"),
            "gm_efficiency": gm_efficiency,
            "roi_mm3": roi_mm3}


def lobe_csf_fraction(acoustic_file: Path, main_lobe) -> float:
    """Fraction of the focal lobe lying in CSF, by SimNIBS's own tissue labels.

    A lobe on the caudate head can sit half in the frontal horn (42 % for
    sub-S03 dCa-R vtx21049, 2026-09-13). That volume is wasted rather than
    harmful, but it explains a low coverage that ``off_target`` alone does not,
    since ``off_target`` counts white matter and ventricle alike.

    The label is read from ``final_tissues.nii.gz`` (charm label 3 = CSF), the
    same segmentation :func:`skull_path_mm` reads, so one definition of CSF
    serves the whole pipeline. Lobe voxels are mapped to RAS through the
    ``*_Sub.nii.gz`` affine and then into the tissue grid, the way
    :func:`roi_overlap` maps the ROI. Returns NaN when either file is missing.
    """
    import numpy as np                                          # noqa: PLC0415
    import nibabel as nib

    acoustic_file = Path(acoustic_file)
    aff = _sub_affine(acoustic_file)
    tissues = acoustic_file.parent / "final_tissues.nii.gz"
    if aff is None or not tissues.is_file():
        return float("nan")

    # Lobe voxel indices -> RAS -> tissue grid indices, sparsely
    tis_img = nib.load(str(tissues))
    tis = np.squeeze(np.asanyarray(tis_img.dataobj))
    idx, ok = _map_voxels(np.array(np.nonzero(main_lobe)).T, aff,
                          tis_img.affine, tis.shape)
    if not ok.any():
        return float("nan")
    return float((tis[idx[ok, 0], idx[ok, 1], idx[ok, 2]] == 3).mean())


def score_candidate(acoustic_file: Path, roi_nii=None) -> dict:
    """Spike-resistant focal metrics for one acoustic solve.

    The threshold is taken from the 99.99th percentile of in-brain intensity
    rather than its maximum: a reflection at a bone/brain interface can leave a
    single voxel above the focus, and half of that is then above the whole real
    lobe. See summarise_acoustic_BB, which reports both.

    Besides the focal metrics the dict carries the ROI overlap figures from
    :func:`roi_overlap` and ``csf_fraction`` from :func:`lobe_csf_fraction`.
    """
    import numpy as np                                          # noqa: PLC0415
    from scipy import ndimage

    a = _read_acoustic(acoustic_file, skin_first=False)
    p, mat, step = a.p, a.mat, a.step_mm
    ix, iy, izf = a.ix, a.iy, a.iz

    inten = (p**2) * (mat == 4)
    brain = inten[mat == 4]
    ref = float(np.percentile(brain[brain > 0], 99.99))
    main, n_main, _ = _main_lobe(inten >= 0.5 * ref)
    centre = np.array(ndimage.center_of_mass(main))
    out = {
        "lobe_mm3": float(n_main) * step**3,
        "I_at_target": float(inten[ix, iy, izf] / ref),
        "target_inside": bool(main[ix, iy, izf]),
        "offset_mm": float(np.linalg.norm((centre - np.array([ix, iy, izf])) * step)),
        "focal_peak_outlier": float(brain.max() / ref),
    }
    out.update(roi_overlap(acoustic_file, main, roi_nii))
    out["csf_fraction"] = lobe_csf_fraction(acoustic_file, main)
    return out


def write_vertices_explored(plantus_target_folder, mask_dir, adopted_vtx=None,
                            extra_column=None, filename="VERTICES_EXPLORED.md"):
    """Record every vertex solved for one target, as a markdown table beside it.

    The sweep prints its scores and they scroll away, and only the adopted
    vertex keeps its BabelBrain output once the rest is cleared, so without
    this the reason a placement was chosen is lost with the fields it was
    chosen from. Every column comes from :func:`score_candidate` on the
    stored acoustic h5, never re-derived by hand: measuring the focal offset
    from the field maximum, where one interface-reflection voxel outranks
    the focus, is how two earlier drafts went wrong.

    Used in: run_sweep.py.

    Parameters
    ----------
    plantus_target_folder, mask_dir, adopted_vtx, filename:
        PlanTUS target folder (the record is written here, beside the vtx
        directories); the folder that holds the native masks; vertex carried
        forward, marked in the table; output name.
    extra_column:
        ``(heading, {vtx: value})`` for one further column, e.g. the share of
        the focus inside a containing structure; values formatted as
        percentages.

    Returns
    -------
    Path or None
        The record written, or None if no acoustic output was found.
    """
    import re                                                   # noqa: PLC0415

    folder = Path(plantus_target_folder)
    m = re.match(r"(sub-\S+?)_(.+)_mask-([LR])$", folder.name)
    if m is None:
        return None
    sub, target, side = m.groups()
    m2m = folder.parent.parent
    roi = Path(mask_dir) / f"{sub}_{target}_mask-{side}.nii.gz"

    # Score every vertex that reached the acoustic stage, skipping the water runs
    rows = []
    for h5 in sorted(m2m.glob(f"{sub}_{target}-{side}_target_vtx*_DataForSim.h5")):
        if "_Water_" in h5.name:
            continue
        vtx = int(re.search(r"_target_vtx(\d+)_", h5.name).group(1))
        rows.append((vtx, score_candidate(h5, roi)))
    if not rows:
        return None

    head, values = extra_column if extra_column else (None, {})
    rows.sort(key=(lambda r: -values.get(r[0], 0)) if head else
                  (lambda r: -r[1]["efficiency"]))

    cols = ["vtx", "lobe mm3", "I@target", "inside", "offset mm",
            "coverage", "ceiling", "efficiency", "GM eff", "off-target", "in CSF", "outlier"]
    if head:
        cols.append(head)
    lines = [f"# {sub} {target}-{side} — vertices explored", "",
             f"ROI {rows[0][1]['roi_mm3']:.0f} mm3 · {len(rows)} vertices carried through",
             "the acoustic stage."
             + (f"  Adopted: **vtx{adopted_vtx}**." if adopted_vtx else ""), "",
             "Produced by `score_candidate()` on each stored acoustic h5 — the same",
             "function run_sweep.py prints from, so these are the sweep's numbers.",
             "Only the adopted vertex keeps its BabelBrain output; any other row can be",
             "reproduced by re-running that vertex through step 5.", "",
             "| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    for vtx, r in rows:
        cells = [f"{vtx}" + (" **←adopted**" if vtx == adopted_vtx else ""),
                 f"{r['lobe_mm3']:.0f}", f"{r['I_at_target']:.2f}",
                 "yes" if r["target_inside"] else "**no**", f"{r['offset_mm']:.1f}",
                 f"{100 * r['coverage']:.0f}%", f"{100 * r['ceiling']:.0f}%",
                 f"{100 * r['efficiency']:.0f}%",
                 ("—" if r["gm_efficiency"] != r["gm_efficiency"]
                  else f"{100 * r['gm_efficiency']:.0f}%"),
                 f"{100 * r['off_target']:.0f}%",
                 ("—" if r["csf_fraction"] != r["csf_fraction"]
                  else f"{100 * r['csf_fraction']:.0f}%"),
                 f"{r['focal_peak_outlier']:.2f}"]
        if head:
            v = values.get(vtx)
            cells.append(f"{100 * v:.1f}%" if v is not None else "—")
        lines.append("| " + " | ".join(cells) + " |")
    lines += ["",
              "`lobe` is the largest connected component above half the 99.99th percentile",
              "of in-brain intensity; `offset` is its centroid to the aimed point.",
              "`ceiling` is the most coverage a lobe this size could reach and `efficiency`",
              "is coverage over ceiling — see roi_overlap() for why coverage alone is not",
              "readable.  `GM eff` is efficiency counted on the ROI's gray matter only,",
              "so CSF inside the mask does not count as target.  `in CSF` is the share of",
              "the lobe in CSF (ventricle or sulcus) by the charm segmentation, wasted",
              "rather than harmful.  `outlier` at 1.5 or above means",
              "a single interface-reflection voxel outranks the focus and the row stops",
              "meaning much.", ""]

    out = folder / filename
    out.write_text("\n".join(lines))
    return out


def _flhm_metrics(field, ix, iy, iz_f, stp, restrict=None, robust=False):
    """Return (centroid_str, volume_str, dist_mm, main_lobe_mask) of the -3 dB lobe.

    Reproduces BabelBrain's own metric exactly — verified against the GUI
    on sub-S01 vtx26749: GUI [1.1, 0.3, −0.7] mm, here [1.1, 0.3, −0.8].
    See ``_BabelBaseTx.CalcVolumetricMetrics`` and
    ``_BabelBaseTx.CalculateDistancesTarget``:

    - threshold at 0.5 of the maximum *intensity* (−3 dB), i.e.
      ``p >= p_max / √2``, taken relative to the maximum inside *restrict*;
    - **main lobe = the largest connected component** (:func:`_main_lobe`),
    - the sign convention is +z away from the transducer.

    ``robust`` swaps the maximum for the 99.99th percentile as the level the
    -3 dB threshold is taken from. A reflection at a bone/brain interface can
    put a single voxel well above the focus itself: for sub-S02 pmEC left
    only ONE brain voxel is within 90 % of the maximum and half its 27
    neighbours are cortical bone, against 586 voxels sitting in pure brain
    for the hippocampus placement. Half of that outlier is then above the
    whole real focus, so the largest component collapses to 0.3 mm3 and the
    field reads as having no focus at all, when a 922 mm3 lobe is plainly
    there. A percentile ignores a lone outlier by construction.

    *field* is pressure in the stored (distal-first) frame; ``ix, iy, iz_f``
    the target in that frame; *stp* the voxel size in mm.

    Used by: :func:`_acoustic_metrics`.
    """
    import numpy as np                                            # noqa: PLC0415
    from scipy import ndimage                                     # noqa: PLC0415

    _f = field if restrict is None else np.where(restrict, field, 0.0)
    _empty = np.zeros(field.shape, dtype=bool)
    if not np.isfinite(_f.max()) or _f.max() <= 0:
        return 'n/a', 'n/a', float('nan'), _empty
    _ref = (np.percentile(_f[_f > 0], 99.99) if robust and (_f > 0).any()
            else _f.max())
    _over = (_f >= _ref / np.sqrt(2))
    _main, _nvox, _ntot = _main_lobe(_over)
    if _ntot == 0:
        return 'n/a', 'n/a', float('nan'), _empty
    _cx, _cy, _cz = ndimage.center_of_mass(_main)
    _dx = (_cx - ix) * stp
    _dy = (_cy - iy) * stp
    # p_amp is stored distal-first, so depth decreases with index: negate to
    # get the GUI's "+z is deeper" sign.
    _dz = -(_cz - iz_f) * stp
    _dist = float(np.sqrt(_dx**2 + _dy**2 + _dz**2))
    _vol = f'{_nvox * stp**3:.1f} mm³  ({_nvox} vox)'
    if _ntot != _nvox:
        _vol += (f'   |  all −3 dB: {_ntot * stp**3:.1f} mm³ ({_ntot} vox)'
                 f'  → main lobe is {100*_nvox/_ntot:.1f}% of it')
    # A maximum outside the main lobe is the case that used to be misread.
    _pk = np.unravel_index(int(np.argmax(_f)), _f.shape)
    if not _main[_pk]:
        _vol += ('   ⚠ the maximum lies in a *different*, smaller lobe '
                 f'{abs((_pk[2] - _cz) * stp):.0f} mm away — a hotspot, '
                 'not the focus')
    return (f'[{_dx:.1f}, {_dy:.1f}, {_dz:.1f}] mm'
            f'  (dist={_dist:.1f} mm from target)',
            _vol, _dist, _main)


def _acoustic_metrics(acoustic_file):
    """Every number behind the acoustic summary, from one step-5b h5, as a dict.

    Works in the stored (distal-first) frame, as the GUI's metric code does:
    ``tgt`` carries the stored target index while the lobe arithmetic uses its
    z index in that frame. The -3 dB lobe is measured three times because the
    answers differ: whole domain (where the absolute pressure maximum sits;
    in bone for deep targets, which matters for safety, not targeting),
    brain only (where the therapeutic focus lands; thresholding against the
    brain maximum is what makes this meaningful) and brain only with the
    outlier-resistant threshold. ``off_brain_I`` uses the brain-restricted
    lobe: with the global lobe it degenerates to "all of brain" whenever the
    maximum is in bone. The axial extent is reported as a range because a
    centroid is only meaningful for one compact focus: for a long,
    low-f-number beam the axial profile is nearly flat over tens of mm
    (sub-S01 vtx26749: centroid 23.2 mm off, yet the target at 79 % of the
    brain peak and 24 mm inside the -3 dB span).

    Used by: :func:`summarise_acoustic_BB`.
    """
    import numpy as np                                            # noqa: PLC0415

    a = _read_acoustic(acoustic_file, skin_first=False)
    p, mat, stp = a.p, a.mat, a.step_mm
    nx, ny, nz = p.shape
    ix, iy, iz_f = a.ix, a.iy, a.iz
    tissue_labels = {0: 'Water/Air', 1: 'Skin', 2: 'Cortical bone',
                     3: 'Trabecular bone', 4: 'Brain'}
    p2 = p ** 2
    I_norm = p2 / p2.max()
    brain_mask = (mat == 4)
    m = {
        'shape': (nx, ny, nz), 'stp': stp, 'tgt': (ix, iy, a.tgt_stored[2]),
        'p_max': float(p.max()), 'n_vox': int(mat.size),
        'tissue_counts': {tissue_labels.get(t, str(t)): int((mat == t).sum())
                          for t in np.unique(mat)},
        'peak_brain_I': (float(I_norm[brain_mask].max()) if brain_mask.any()
                         else float('nan')),
    }
    m['flhm']    = _flhm_metrics(p, ix, iy, iz_f, stp)
    m['flhm_br'] = _flhm_metrics(p, ix, iy, iz_f, stp, restrict=brain_mask)
    m['flhm_rb'] = _flhm_metrics(p, ix, iy, iz_f, stp, restrict=brain_mask, robust=True)
    main_br = m['flhm_br'][3]

    # How far the maximum stands above the rest of the brain field. Near 1 the
    # peak is the focus; the five EC placements where the metric broke sit at
    # 1.9-2.8, the intact ones at 1.15-1.23.
    _pb = p2[brain_mask]
    m['outlier'] = (float(_pb.max() / np.percentile(_pb, 99.99))
                    if _pb.size and np.percentile(_pb, 99.99) > 0 else float('nan'))

    _off = brain_mask & ~main_br
    m['off_brain_I'] = float(I_norm[_off].max()) if _off.any() else float('nan')

    _depth = lambda _i: (nz - 1 - _i) * stp     # mm from the proximal face
    _Ib = np.where(brain_mask, p, 0.0) ** 2
    if main_br.any() and _Ib.max() > 0:
        m['tgt_I_rel'] = float(_Ib[ix, iy, iz_f] / _Ib.max())
        m['inside']    = bool(main_br[ix, iy, iz_f])
        _zs = np.where(main_br.any(axis=(0, 1)))[0]
        _lo, _hi = int(_zs.min()), int(_zs.max())
        _d_near, _d_far, _d_tgt = _depth(_hi), _depth(_lo), _depth(iz_f)
        # A lobe that runs into the brain boundary along the beam axis is cut
        # off by skull, not by the beam converging, so its true extent is
        # longer.  Test the target's own column: the plane-wide brain mask
        # stays True from off-axis brain and would never fire.
        _colb = brain_mask[ix, iy, :]
        _clip = (' — reaches the brain boundary, true extent is longer'
                 if (_lo == 0 or not _colb[_lo - 1]
                     or _hi == nz - 1 or not _colb[_hi + 1]) else '')
        m['axial_str'] = (f'{_d_near:.1f} – {_d_far:.1f} mm from skin '
                          f'({_d_far - _d_near:.1f} mm long); target at {_d_tgt:.1f} mm '
                          f'{"✓ inside" if m["inside"] else "⚠ OUTSIDE"}{_clip}')
        _xs, _ys, _ = np.where(main_br)
        _lat = (max(_xs.max() - _xs.min(), _ys.max() - _ys.min()) + 1) * stp
        m['lat_str'] = f'{_lat:.1f} mm  (widest lateral extent of the lobe)'
    else:
        m['tgt_I_rel'] = float('nan')
        m['inside']    = False
        m['axial_str'] = m['lat_str'] = 'n/a'

    # Peak focus voxel location & tissue, and its distance from the target
    px, py, pz = np.unravel_index(np.argmax(p2), p.shape)
    m['peak_vox'] = (int(px), int(py), int(pz))
    m['peak_tissue'] = tissue_labels.get(int(mat[px, py, pz]), 'Unknown')
    m['dist_to_tgt'] = float(np.sqrt(((px-ix)*stp)**2 + ((py-iy)*stp)**2 + ((pz-iz_f)*stp)**2))
    return m

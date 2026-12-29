"""
src/registration.py
MNI to native registration, and the masks and coordinates it yields.

Split from utils.py on 2026-12-20; the function bodies are unchanged.
"""

from pathlib import Path

from configs import _map_voxels


# --- Step 05 helpers — inverse registration (MNI → native) ---

def ants_to_nib(ants_img: "ants.ANTsImage") -> "nib.Nifti1Image":
    """Convert an ANTs image to a :class:`nibabel.Nifti1Image`.

    This preserves origin, spacing, and direction exactly as stored in the
    ANTs object.  Useful for passing images to nilearn/nibabel functions after
    ANTs registration.

    Used in: step 03, run_reg.py.

    Parameters
    ----------
    ants_img:
        Any ANTs image (3-D or 4-D).

    Returns
    -------
    nibabel.Nifti1Image
        NIfTI image with matching affine.
    """
    import ants as _ants
    import nibabel as _nib
    import numpy as _np

    spacing   = _np.array(ants_img.spacing)
    origin    = _np.array(ants_img.origin)
    direction = _np.array(ants_img.direction).reshape(3, 3)

    affine       = _np.eye(4)
    affine[:3, :3] = direction * spacing
    affine[:3, 3]  = origin

    # ANTs/ITK stores origin and direction in LPS; NIfTI expects RAS.
    # Flip x and y to convert LPS → RAS.
    lps_to_ras   = _np.diag([-1., -1., 1., 1.])
    affine        = lps_to_ras @ affine

    return _nib.Nifti1Image(ants_img.numpy(), affine=affine)


def register_mni_to_native(
    t1_native_path: str | Path,
    t1_mni_path: str | Path,
    output_dir: str | Path,
    sub_id: str,
    type_of_transform: str = "SyN",
) -> tuple["ants.ANTsImage", "ants.ANTsImage", dict]:
    """Register the MNI152 T1 template to a subject's T1 with ANTs.

    ``fwdtransforms`` maps moving to fixed, i.e. MNI to native. ``"SyN"`` and
    ``"SyNCC"`` run an affine initialisation first; ``"Affine"`` runs alone.

    Used in: step 03, run_reg.py.

    Parameters
    ----------
    t1_native_path, t1_mni_path, output_dir, sub_id:
        Native T1, template T1, where the transforms go, filename prefix.
    type_of_transform:
        ``"Affine"``, ``"SyN"`` or ``"SyNCC"``.

    Returns
    -------
    t1_native_ras : ants.ANTsImage
        The subject T1 reoriented to RAS (fixed image).
    t1_mni_hm : ants.ANTsImage
        The template after histogram matching (moving image).
    reg : dict
        ANTs output with ``fwdtransforms`` for :func:`apply_inverse_transform`.
    """
    import ants as _ants
    import numpy as _np
    from pathlib import Path as _Path

    output_dir = _Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    t1_native = _ants.image_read(str(t1_native_path))
    t1_mni    = _ants.image_read(str(t1_mni_path))

    # Reorient native T1 to RAS for registration
    t1_native_ras = _ants.reorient_image2(t1_native, orientation="RAS")

    # Intensity normalisation of MNI template to match native T1.
    # Default (Option A): histogram_match_image — confirmed working with aMCC (3T)
    # and amygdala (3T) masks (see src/z_dont_edit/TUS_aMCCmask.ipynb,
    # TUS_amygdala_mask.ipynb).
    t1_mni_hm = _ants.histogram_match_image(
        source_image=t1_mni,
        reference_image=t1_native_ras,
        number_of_histogram_bins=256,
        number_of_match_points=128,
        use_threshold_at_mean_intensity=True,
    )
    # Option B: iMath normalize — used in TUS_LCmask.ipynb (7T) as active option:
    # t1_mni_hm = _ants.iMath(t1_mni, "Normalize")
    # Option C: no normalisation — used in TUS_LCmask.ipynb early version (Cell 27):
    # t1_mni_hm = t1_mni

    if type_of_transform in ("SyN", "SyNCC"):
        # Step 1: affine initialisation
        reg_affine = _ants.registration(
            fixed=t1_native_ras,
            moving=t1_mni_hm,
            type_of_transform="Affine",
        )
        # Step 2: nonlinear refinement
        reg = _ants.registration(
            fixed=t1_native_ras,
            moving=t1_mni_hm,
            type_of_transform=type_of_transform,
            initial_transform=reg_affine["fwdtransforms"][0],
            outprefix=str(output_dir / f"{sub_id}_MNI2native_"),
        )
    else:
        reg = _ants.registration(
            fixed=t1_native_ras,
            moving=t1_mni_hm,
            type_of_transform=type_of_transform,
            outprefix=str(output_dir / f"{sub_id}_MNI2native_"),
        )

    print(f"Registration complete. Transforms: {reg['fwdtransforms']}")
    return t1_native_ras, t1_mni_hm, reg


def apply_inverse_transform(
    mask_mni_path: str | Path,
    reg: dict | None,
    t1_native_ras: "ants.ANTsImage",
    t1_native_orig: "ants.ANTsImage",
    output_path: str | Path,
    interpolator: str = "nearestNeighbor",
    mask_brain: bool = True,
    transform_list_override: list[str] | None = None,
) -> "ants.ANTsImage":
    """Warp an MNI mask into subject-native space and save it.

    Applies the MNI-to-native transforms (ANTs ``fwdtransforms`` from
    :func:`register_mni_to_native`, or an fmriprep ``.h5`` via
    *transform_list_override*), optionally confines the result to the brain,
    and resamples it onto the original native T1 grid.

    Used in: step 03, run_reg.py.

    Parameters
    ----------
    mask_mni_path, reg, t1_native_ras, t1_native_orig, output_path:
        MNI mask; registration dict (or ``None`` with an override); the RAS
        T1 used as fixed image; the original T1 whose grid the output takes;
        where to write.
    interpolator, mask_brain, transform_list_override:
        ``"nearestNeighbor"`` / ``"linear"`` / ``"gaussian"`` / ``"bspline"``;
        restrict the result to ``ants.get_mask`` of the T1; transform list
        used instead of ``reg["fwdtransforms"]``.

    Returns
    -------
    ants.ANTsImage
        Native-space mask on the original T1 grid.
    """
    import ants as _ants
    from pathlib import Path as _Path

    if transform_list_override is not None:
        xfm_list = transform_list_override
    elif reg is not None:
        xfm_list = reg["fwdtransforms"]
    else:
        raise ValueError(
            "Either reg or transform_list_override must be provided."
        )

    mask_mni = _ants.image_read(str(mask_mni_path))

    mask_native_ras = _ants.apply_transforms(
        fixed=t1_native_ras,
        moving=mask_mni,
        transformlist=xfm_list,
        interpolator=interpolator,
    )

    if mask_brain:
        brain_mask = _ants.get_mask(t1_native_ras)
        mask_native_ras = mask_native_ras * brain_mask

    # Resample to original T1 orientation/grid
    mask_native = _ants.resample_image_to_target(mask_native_ras, t1_native_orig)

    output_path = _Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    _ants.image_write(mask_native, str(output_path))
    print(f"Native mask saved: {output_path}")

    return mask_native


def cut_mask_to_gray_matter(mask_path, tissues_path, uncut_path):
    """Keep only a native mask's gray matter, in place; the mask as it was goes to *uncut_path*.

    A template mask moved onto a T1 takes in the CSF around the target, and
    the shortlist and efficiency then counted that CSF as target: sub-S09's
    aMCC-L mask was 66 % CSF, and a focus in the interhemispheric fissure
    scored like one on cortex. The standard masks stay as they are; the cut
    is made on the native mask, after the inverse registration and before
    the left/right split (PI, 2026-12-08). Gray matter is label 2 of charm's
    ``final_tissues.nii.gz``, which takes in the caudate, amygdala and
    hippocampus.

    Used in: step 03, run_reg.py.

    Raises
    ------
    ValueError
        If no voxel of the mask is gray matter; the mask is then left as it was.

    Returns
    -------
    tuple of int
        Voxels kept, and voxels of the mask before the cut.
    """
    import numpy as np                                            # noqa: PLC0415
    import nibabel as nib                                         # noqa: PLC0415

    img = nib.load(str(mask_path))
    dat = img.get_fdata()
    tis = nib.load(str(tissues_path))
    lab = np.squeeze(np.asanyarray(tis.dataobj))
    idx = np.array(np.nonzero(dat)).T
    dst, ok = _map_voxels(idx, img.affine, tis.affine, lab.shape)
    gm = np.zeros(len(idx), dtype=bool)
    gm[ok] = lab[dst[ok, 0], dst[ok, 1], dst[ok, 2]] == 2
    if not gm.any():
        raise ValueError(f"no voxel of {Path(mask_path).name} is gray matter")

    nib.save(nib.Nifti1Image(dat.astype("float32"), img.affine, img.header), str(uncut_path))
    cut = np.zeros_like(dat)
    keep = tuple(idx[gm].T)
    cut[keep] = dat[keep]
    nib.save(nib.Nifti1Image(cut.astype("float32"), img.affine, img.header), str(mask_path))
    return int(gm.sum()), len(idx)


def compute_com_native(
    mask_native: "ants.ANTsImage | str | Path",
    z_threshold: float = 0.0,
) -> tuple["np.ndarray", tuple[float, ...]]:
    """Centre of mass of a native-space mask, in RAS mm and in voxels.

    ANTs/ITK keeps ``origin`` and ``direction`` in LPS, so the raw
    voxel-to-mm result is LPS; x and y are negated before returning, giving
    the NIfTI:Scanner (RAS) coordinates BrainSight expects.

    Used in: step 03, run_reg.py, run_com.py.

    Parameters
    ----------
    mask_native, z_threshold:
        Binary or probabilistic mask (ANTs image or NIfTI path); voxels at or
        below the threshold are excluded (``0.0`` for binary masks).

    Returns
    -------
    com_mm : np.ndarray, shape (3,)
        RAS mm, ``(x, y, z)``.
    com_vox : tuple of float
        Voxel indices ``(i, j, k)``.
    """
    import ants as _ants
    import numpy as _np
    from scipy.ndimage import center_of_mass as _com
    from nibabel.affines import apply_affine as _apply_affine
    from pathlib import Path as _Path

    if isinstance(mask_native, (_Path, str)):
        mask_native = _ants.image_read(str(mask_native))

    data   = mask_native.numpy()
    binary = (data > z_threshold).astype(_np.uint8)
    if binary.sum() == 0:
        raise ValueError(
            f"No voxels above z_threshold={z_threshold}. "
            "Check the mask or lower the threshold."
        )

    com_vox = _com(binary)  # (i, j, k)

    # Build affine from ANTs metadata.
    # ANTs uses ITK/LPS internally; .origin and .direction are in LPS.
    # Convert to RAS (NIfTI:Scanner / BrainSight) by flipping x and y.
    spacing   = _np.array(mask_native.spacing)
    origin    = _np.array(mask_native.origin)
    direction = _np.array(mask_native.direction).reshape(3, 3)
    affine       = _np.eye(4)
    affine[:3, :3] = direction * spacing
    affine[:3, 3]  = origin

    com_mm_lps = _apply_affine(affine, com_vox)
    # LPS → RAS: flip x and y
    com_mm = com_mm_lps * _np.array([-1.0, -1.0, 1.0])
    print(f"CoM (native, mm): {com_mm}")
    print(f"CoM (voxel):      {com_vox}")
    return com_mm, com_vox


def compute_peak_native(
    func_native: "ants.ANTsImage | str | Path",
    mask_native: "ants.ANTsImage | str | Path",
    z_threshold: float = 0.0,
) -> tuple["np.ndarray", tuple[int, ...], float]:
    """Peak voxel of a functional map within a native-space mask.

    Same LPS-to-RAS handling as :func:`compute_com_native`.

    Used in: step 03 (``TARGET_MODE = 'peak_func'``), run_com.py.

    Parameters
    ----------
    func_native, mask_native:
        Functional map (e.g. a warped fMRI statistic) and the mask, on the
        same voxel grid; ANTs images or NIfTI paths.
    z_threshold:
        Mask voxels at or below it are excluded from the search (``0.0`` for
        binary masks).

    Returns
    -------
    peak_mm : np.ndarray, shape (3,)
        RAS mm, ``(x, y, z)``.
    peak_vox : tuple of int
        Voxel indices ``(i, j, k)``.
    peak_val : float
        Map value at the peak.
    """
    import ants as _ants
    import numpy as _np
    from nibabel.affines import apply_affine as _apply_affine
    from pathlib import Path as _Path

    if isinstance(func_native, (_Path, str)):
        func_native = _ants.image_read(str(func_native))
    if isinstance(mask_native, (_Path, str)):
        mask_native = _ants.image_read(str(mask_native))

    mask_np   = mask_native.numpy() > z_threshold
    func_np   = func_native.numpy()

    if not mask_np.any():
        raise ValueError(
            f"No voxels above z_threshold={z_threshold}. "
            "Check the mask or lower the threshold."
        )

    func_masked = _np.where(mask_np, func_np, -_np.inf)
    peak_vox    = tuple(int(v) for v in _np.unravel_index(_np.argmax(func_masked), func_masked.shape))
    peak_val    = float(func_np[peak_vox])

    # Build affine from ANTs metadata (same convention as compute_com_native)
    spacing   = _np.array(func_native.spacing)
    origin    = _np.array(func_native.origin)
    direction = _np.array(func_native.direction).reshape(3, 3)
    affine       = _np.eye(4)
    affine[:3, :3] = direction * spacing
    affine[:3, 3]  = origin

    peak_mm_lps = _apply_affine(affine, _np.array(peak_vox, dtype=float))
    # LPS → RAS: flip x and y
    peak_mm = peak_mm_lps * _np.array([-1.0, -1.0, 1.0])
    print(f"Peak value:        {peak_val:.3f}")
    print(f"Peak (native, mm): {peak_mm}")
    print(f"Peak (voxel):      {peak_vox}")
    return peak_mm, peak_vox, peak_val


def find_roi_mask(plantus_target_folder):
    """Return the path to the native-space ROI mask from Step 3, or None.

    Searches *plantus_target_folder* for ``*_mask*.nii*`` files and
    returns the first match as a string.

    Used in: step 05 notebook (Step 5b QC).

    Parameters
    ----------
    plantus_target_folder : Path or str
        PlanTUS output folder for the target ROI.

    Returns
    -------
    str or None
        Absolute path to the ROI NIfTI, or ``None`` if not found.
    """
    from pathlib import Path as _Path
    candidates = sorted(_Path(plantus_target_folder).glob('*_mask*.nii*'))
    return str(candidates[0]) if candidates else None

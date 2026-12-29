"""
src/plots.py
Quality-control figures for the acoustic and thermal simulations.

Split from utils.py on 2026-12-20; the function bodies are unchanged.
"""

import os
from pathlib import Path

from configs import _BASELINE_TEMPERATURE_C
from registration import ants_to_nib, compute_com_native
from scoring import _read_acoustic, _roi_on_sim_grid


def visualize_mask_native(
    mask_native: "ants.ANTsImage | str | Path",
    t1_native: "ants.ANTsImage | str | Path",
    target_label: str,
    output_path: str | Path,
    cut_coords: tuple[float, float, float] | None = None,
    z_threshold: float = 0.0,
    cmap: str = "winter",
) -> "plt.Figure":
    """Save a tri-planar ``plot_stat_map`` overlay of a mask on the native T1.

    Used in: step 03, run_reg.py.

    Parameters
    ----------
    mask_native, t1_native:
        Native-space mask and T1 background (ANTs images or paths).
    target_label, output_path:
        Figure title text; PNG path (300 dpi).
    cut_coords, z_threshold, cmap:
        ``(x, y, z)`` mm of the cut planes, or ``None`` for the mask's centre
        of mass; display threshold on the overlay; matplotlib colormap name.

    Returns
    -------
    matplotlib.figure.Figure
    """
    import ants as _ants
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as _plt
    from nilearn import plotting as _plotting, image as _image
    from pathlib import Path as _Path

    if isinstance(mask_native, (_Path, str)):
        mask_native = _ants.image_read(str(mask_native))
    if isinstance(t1_native, (_Path, str)):
        t1_native = _ants.image_read(str(t1_native))

    mask_nib = ants_to_nib(mask_native)
    t1_nib   = ants_to_nib(t1_native)

    if cut_coords is None:
        try:
            com_mm, _ = compute_com_native(mask_native, z_threshold)
            cut_coords = tuple(float(v) for v in com_mm)
        except ValueError:
            cut_coords = (0, 0, 0)

    fig = _plotting.plot_stat_map(
        stat_map_img=mask_nib,
        bg_img=t1_nib,
        threshold=z_threshold if z_threshold > 0 else 0.01,
        display_mode="ortho",
        cut_coords=cut_coords,
        cmap=cmap,
        draw_cross=False,
        colorbar=True,
        title=f"{target_label} in Native Space",
    )

    output_path = _Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(str(output_path), dpi=300)
    _plt.close("all")
    print(f"Figure saved: {output_path}")
    return fig
                                     # thermal QC reads it back from the h5, not from here
_THERMAL_DT_LIMIT_C = 2.0            # ITRUSST: temperature rise in brain < 2 °C (Brinker


# --- Step 05-BB — QC visualisation ---

def plot_acoustic_qc_BB(acoustic_file, fig_dir, ID, tx_system, frequency, ppw,
                        roi_nii=None):
    """Anatomical acoustic QC: sagittal and coronal intensity through the target.

    ``contourf`` at 0.1 steps in ``jet``, tissue boundaries dotted, target as
    ``+``, optional cyan ROI outline. Normalises to the whole-domain maximum,
    which sits in bone for deep targets, so a deep focus can look all blue;
    that is the normalisation, not a failed solve (compare
    :func:`save_acoustic_gui_BB`).

    Used in: step 05 (QC), run_babelbrain.py.

    Parameters
    ----------
    acoustic_file, fig_dir, ID:
        Step-5b h5, output directory, label for filename and title.
    tx_system, frequency, ppw:
        Naming only.
    roi_nii:
        Native ROI NIfTI from step 3, drawn as a contour when given.

    Returns
    -------
    str
        Path to the PNG.
    """
    import numpy as _np
    import matplotlib.pyplot as _plt
    from IPython.display import Image as _IPImage, display as _display

    acoustic_file = str(acoustic_file)
    fig_dir = Path(fig_dir)
    fig_dir.mkdir(parents=True, exist_ok=True)

    if not os.path.isfile(acoustic_file):
        print('[QC] Acoustic file not found — run Step 5b first.')
        return ''

    # Skin-first frame, so the field aligns with z_vec (see _read_acoustic).
    _a  = _read_acoustic(acoustic_file, skin_first=True)
    ac  = _a.raw
    p, mat, stp = _a.p, _a.mat, _a.step_mm
    x_mm, y_mm, z_mm = _a.x_mm, _a.y_mm, _a.z_mm
    ix, iy, iz = _a.ix, _a.iy, _a.iz
    x_tgt = x_mm[ix]
    y_tgt = y_mm[iy]
    z_tgt = z_mm[iz]

    # Normalised intensity (proportional to I_SPPA)
    I_norm = (p ** 2) / ((p ** 2).max())        # 0 → 1

    # Peak pressure voxel — slices are centred here so the focus is always visible.
    # Target crosshair (+) marks the intended target for spatial reference.
    _peak_idx = _np.unravel_index(_np.argmax(I_norm), I_norm.shape)
    px_v, py_v, pz_v = _peak_idx
    x_peak = x_mm[px_v]
    y_peak = y_mm[py_v]

    # Remap MaterialMap to match GUI boundary layer convention:
    #   0=water  1=skin  2=bone (cortical+trabecular)  3=brain
    # Then contour([0,1,2]) draws the three tissue-layer boundaries.
    mat_plot = mat.copy()
    mat_plot[mat_plot == 3] = 2
    mat_plot[mat_plot == 4] = 3

    # Z axis: depth from simulation start (transducer entry ≈ 0)
    # GUI convention: Z axis is re-centred on TargetLocation then offset by
    # DistanceSkinToTarget so the target cross appears at the true depth.
    # h5 stores DistanceSkinToTarget (metres); fall back to z_mm[iz]-z_mm[0].
    try:
        _dist_skin_to_tgt_mm = float(ac['DistanceSkinToTarget']) * 1e3
    except (KeyError, TypeError):
        _dist_skin_to_tgt_mm = z_mm[iz] - z_mm[0]

    z_plot    = z_mm - z_mm[iz] + _dist_skin_to_tgt_mm
    z_tgt_plt = _dist_skin_to_tgt_mm
    z_peak_plt = z_plot[pz_v]

    # Levels: start from 0.05 (half BabelBrain GUI minimum) to show weak brain signal
    _levels = _np.concatenate([[0.05], _np.arange(2, 22, 2) / 20])  # [0.05, 0.1, 0.2, ..., 1.0]

    # Meshgrids (rows=Z depth, cols=X or Y) — required by contourf
    _XX, _ZZX = _np.meshgrid(x_mm, z_plot)   # (nz, nx)
    _YY, _ZZY = _np.meshgrid(y_mm, z_plot)   # (nz, ny)

    # Air mask (optional field in h5)
    _has_air = 'AirMask' in ac

    # ── Optional: ROI mask on the simulation grid (Sub NIfTI affine) ─────
    roi_3d = None
    if roi_nii and os.path.isfile(str(roi_nii)):
        try:
            _grid = _roi_on_sim_grid(acoustic_file, roi_nii, p.shape)
            if _grid is None:
                print('[QC] ROI overlay skipped: no *_FullElasticSolution_Sub.nii.gz beside the h5')
            else:
                roi_3d = _np.flip(_grid, axis=2).astype(float)     # skin-first, like p
                print(f'[QC] ROI voxels in sim grid: {int(roi_3d.sum())}')
        except Exception as _e:
            print(f'[QC] ROI overlay skipped: {_e}')

    fig, (ax1, ax2) = _plt.subplots(1, 2, figsize=(14, 7))
    fig.set_facecolor('white')

    # ── Panel 1: Sagittal slice at target Y ─────────────────────────────
    # Slice through target so the + marker is in the slice plane.
    # Peak × is projected onto the same plane (X-Z at target Y).
    _field1 = I_norm[:, iy, :].T                 # (nz, nx) — target Y slice
    im1 = ax1.contourf(_XX, _ZZX, _field1, _levels, cmap=_plt.cm.jet)
    h1 = _plt.colorbar(im1, ax=ax1)
    h1.set_label(r'$I_{\mathrm{SPPA}}$ (normalized)')
    _mat1 = mat_plot[:, iy, :].T
    ax1.contour(_XX, _ZZX, _mat1, [0, 1, 2], colors='k', linestyles=':')
    if _has_air:
        _air1 = _np.flip(_np.array(ac['AirMask']), axis=2)[:, iy, :].T
        _air1 = _np.ma.masked_where(_air1 == 0, _air1)
        ax1.contourf(_XX, _ZZX, _air1, [0, 1], cmap=_plt.cm.gray_r)
    if roi_3d is not None:
        ax1.contour(_XX, _ZZX, roi_3d[:, iy, :].T, levels=[0.5],
                    colors=['#00CCFF'], linewidths=1.8, alpha=0.9)
    ax1.set_aspect('equal')
    ax1.set_xlabel('X (mm)')
    ax1.set_ylabel('Z (mm)')
    ax1.invert_yaxis()
    ax1.plot(x_tgt,  z_tgt_plt,  '+k', markersize=18, label='target')
    ax1.plot(x_peak, z_peak_plt, 'xr', markersize=14, markeredgewidth=2, label='peak (proj.)')
    ax1.legend(fontsize=8, loc='lower right')
    ax1.set_title(f'Sagittal  (Y = {y_tgt:.1f} mm, target)')

    # ── Panel 2: Coronal slice at target X ───────────────────────────────
    _field2 = I_norm[ix, :, :].T                 # (nz, ny) — target X slice
    ax2.contourf(_YY, _ZZY, _field2, _levels, cmap=_plt.cm.jet)
    h2 = _plt.colorbar(im1, ax=ax2)
    h2.set_label(r'$I_{\mathrm{SPPA}}$ (normalized)')
    _mat2 = mat_plot[ix, :, :].T
    ax2.contour(_YY, _ZZY, _mat2, [0, 1, 2], colors='k', linestyles=':')
    if _has_air:
        _air2 = _np.flip(_np.array(ac['AirMask']), axis=2)[ix, :, :].T
        _air2 = _np.ma.masked_where(_air2 == 0, _air2)
        ax2.contourf(_YY, _ZZY, _air2, [0, 1], cmap=_plt.cm.gray_r)
    if roi_3d is not None:
        ax2.contour(_YY, _ZZY, roi_3d[ix, :, :].T, levels=[0.5],
                    colors=['#00CCFF'], linewidths=1.8, alpha=0.9)
    ax2.set_aspect('equal')
    ax2.set_xlabel('Y (mm)')
    ax2.set_ylabel('Z (mm)')
    ax2.invert_yaxis()
    ax2.plot(y_tgt,  z_tgt_plt,  '+k', markersize=18, label='target')
    ax2.plot(y_peak, z_peak_plt, 'xr', markersize=14, markeredgewidth=2, label='peak (proj.)')
    ax2.legend(fontsize=8, loc='lower right')
    ax2.set_title(f'Coronal  (X = {x_tgt:.1f} mm, target)')

    fig.suptitle(
        f"Acoustic QC — {ID}\n"
        f"Tx={tx_system}  f={int(frequency/1e3)} kHz  PPW={ppw}  Δx={stp:.3f} mm  "
        f"+ target  x={x_tgt:.1f}  y={y_tgt:.1f}  Z={z_tgt_plt:.1f} mm   "
        f"× peak  x={x_peak:.1f}  y={y_peak:.1f}  Z={z_peak_plt:.1f} mm",
        fontsize=10,
    )
    _plt.tight_layout()

    out = fig_dir / f'{ID}_acoustic_qc.png'
    fig.savefig(str(out), dpi=150, facecolor='white')
    _plt.close('all')
    print(f'[QC] Acoustic figure saved → {out.name}')
    _display(_IPImage(filename=str(out)))
    return str(out)


def save_acoustic_ortho_BB(acoustic_file, t1_path, cut_coords, fig_dir,
                           roi_nii=None, title=None, suffix=None, dpi=200,
                           threshold=0.05, draw_cross=True, roi_color='cyan',
                           roi_label=None, fmt='png'):
    """Save the interactive viewer's orthogonal view as a static figure.

    The nilearn HTML viewer cannot export the view it shows, so this renders
    the same overlay (``*_FullElasticSolution_Sub_NORM.nii.gz``, same threshold
    and colour scale) at coordinates read off the viewer. Every default
    reproduces the viewer; the keyword arguments exist so a presentation
    figure can differ at the call site without moving the defaults, which is
    what keeps past figures reproducible.

    Used in: step 05 (QC), after :func:`view_acoustic_interactive_BB`.

    Parameters
    ----------
    acoustic_file, t1_path, cut_coords, fig_dir:
        Step-5b ``*DataForSim.h5`` (the NORM NIfTI sits beside it), native T1
        background, ``(x, y, z)`` in native RAS mm, output directory.
    roi_nii:
        Step-3 target mask, drawn as a contour so focus and target can be
        compared rather than eyeballed.
    title:
        ``None`` builds the automatic title, a string replaces it, ``False``
        draws none (the filename already carries it).
    suffix:
        ``None`` becomes ``ortho_x{x}y{y}z{z}`` so several positions coexist.
    threshold:
        Display threshold as a fraction of the field maximum. 0.05 matches the
        viewer; 0.2 drops the beam column for a presentation figure.
    draw_cross, roi_color, roi_label, dpi, fmt:
        Crosshair at the cut, contour colour (cyan matches the viewer but
        vanishes against ``jet``; white does not), contour caption, resolution,
        and ``'png'`` / ``'pdf'`` / ``'svg'`` (text and contours stay vector).

    Returns
    -------
    Path or None
        The file written, or ``None`` if the NORM NIfTI is missing.
    """
    import matplotlib.pyplot as _plt
    import nibabel as _nib
    from nilearn import plotting as _plotting

    acoustic_file = str(acoustic_file)
    norm_nii = acoustic_file.replace('_DataForSim.h5',
                                     '_FullElasticSolution_Sub_NORM.nii.gz')
    if not os.path.isfile(norm_nii):
        print(f'[ortho] Normalised NIfTI not found:\n  {norm_nii}')
        print('  Run Step 5b to generate it.')
        return None

    stem = Path(acoustic_file).name.replace('_DataForSim.h5', '')
    x, y, z = (float(c) for c in cut_coords)
    if suffix is None:
        suffix = f'ortho_x{x:.0f}y{y:.0f}z{z:.0f}'
    if title is None:
        title = f'{stem}  —  p/p_max   x={x:.0f} y={y:.0f} z={z:.0f}'
    elif title is False:
        title = None                      # nilearn draws no title for None

    fig = _plt.figure(figsize=(12, 4.2))
    # cmap/vmax mirror view_acoustic_interactive_BB, and so does `threshold` at
    # its default, so the static figure and the interactive viewer cannot
    # disagree unless a caller asks them to.
    disp = _plotting.plot_stat_map(
        _nib.load(norm_nii),
        bg_img=_nib.load(str(t1_path)),
        cut_coords=(x, y, z),
        display_mode='ortho',
        threshold=threshold,
        cmap='jet',
        vmax=1.0,
        colorbar=True,
        black_bg=True,
        draw_cross=draw_cross,
        title=title,
        figure=fig,
    )
    if roi_nii and os.path.isfile(str(roi_nii)):
        disp.add_contours(str(roi_nii), levels=[0.5], colors=roi_color,
                          linewidths=1.2)
        if roi_label:
            # Top-left, not bottom-left: nilearn puts the `x=…` cut label there
            # and the two overlap.
            fig.text(0.008, 0.97, f'{roi_color} outline: {roi_label}',
                     color=roi_color, fontsize=9, ha='left', va='top')

    fig_dir = Path(fig_dir)
    fig_dir.mkdir(parents=True, exist_ok=True)
    out = fig_dir / f'{stem}_{suffix}.{fmt}'
    fig.savefig(out, dpi=dpi, bbox_inches='tight', facecolor='black')
    _plt.close(fig)
    print(f'[ortho] Saved → {out.name}   (x={x:.0f} y={y:.0f} z={z:.0f})')
    return out


def save_acoustic_gui_BB(acoustic_file, fig_dir=None, distance_to_target=None,
                         show_water=False, title=None, suffix=None, dpi=200):
    """Reproduce the BabelBrain GUI's step-2 "Ac Sim" figure offline.

    A port of ``_BabelBaseTx.UpdateAcResults``: intensity ``p²/(2ρc)`` from the
    per-voxel material, zeroed outside brain, normalised to the brain maximum,
    filled contours at 0.1 steps in ``jet``, X-Z and Y-Z planes through the
    target. Beam-aligned (Z is depth from the skin), so it is not comparable
    panel for panel with :func:`save_acoustic_ortho_BB`, which is anatomical.

    Used in: step 05 (QC), run_babelbrain.py.

    Parameters
    ----------
    acoustic_file, fig_dir:
        Step-5b h5; output directory, or ``None`` to return the figure unsaved.
    distance_to_target:
        Skin-to-target mm for the Z labels; defaults to the value measured
        along the beam column. Shifts labels only.
    show_water:
        Plot the ``*Water_DataForSim.h5`` companion instead, the GUI's "Show
        water results".
    """
    import numpy as _np
    import matplotlib.pyplot as _plt

    acoustic_file = str(acoustic_file)
    if not os.path.isfile(acoustic_file):
        print('[gui-fig] DataForSim.h5 not found — run Step 5b first.')
        return None

    # The GUI flips p_amp and MaterialMap along z so index 0 is the skin side.
    Skull = _read_acoustic(acoustic_file, skin_first=True)
    src   = Skull
    if show_water:
        wf = acoustic_file.replace('_DataForSim.h5', '_Water_DataForSim.h5')
        if not os.path.isfile(wf):
            print(f'[gui-fig] water companion not found: {Path(wf).name}')
            return None
        src = _read_acoustic(wf, skin_first=True)

    p, mat, stp = src.p, Skull.mat, Skull.step_mm
    tgt = (Skull.ix, Skull.iy, Skull.iz)

    dens = _np.asarray(src.raw['Material'])[:, 0][src.mat]
    sos  = _np.asarray(src.raw['Material'])[:, 1][src.mat]

    # 1=skin 2=cortical 3=trabecular 4=brain  →  1=skin 2=bone 3=brain
    matp = mat.copy()
    matp[matp == 3] = 2
    matp[matp == 4] = 3

    I = p ** 2 / 2 / dens / sos
    I[matp < 3] = 0                       # brain only, as the GUI does
    I /= I.max()

    if distance_to_target is None:
        col = mat[tgt[0], tgt[1], :]
        distance_to_target = float((tgt[2] - int(_np.argmax(col != 0))) * stp)

    xv, yv = Skull.x_mm, Skull.y_mm              # already centred on the target
    zv = Skull.z_mm - Skull.z_mm[tgt[2]] + distance_to_target    # 0 = skin, +Z = deeper

    XX, ZZX = _np.meshgrid(xv, zv)
    YY, ZZY = _np.meshgrid(yv, zv)
    levels  = _np.arange(2, 22, 2) / 20

    fig, (ax1, ax2) = _plt.subplots(1, 2, figsize=(13, 9))
    for ax, (AA, ZZ, plane, mplane, lab) in zip(
            (ax1, ax2),
            ((XX, ZZX, I[:, tgt[1], :].T, matp[:, tgt[1], :].T, 'X'),
             (YY, ZZY, I[tgt[0], :, :].T, matp[tgt[0], :, :].T, 'Y'))):
        cf = ax.contourf(AA, ZZ, plane, levels, cmap=_plt.cm.jet)
        ax.contour(AA, ZZ, mplane, [0, 1, 2], colors='k', linestyles=':')
        h = fig.colorbar(cf, ax=ax)
        h.set_label(r'$I_{\mathrm{SPPA}}$ (normalized)')
        ax.set_aspect('equal')
        ax.set_xlabel(f'{lab} mm')
        ax.set_ylabel('Z mm')
        ax.invert_yaxis()
        ax.plot(0, distance_to_target, '+k', markersize=18)

    if title != '':
        fig.suptitle(title or (Path(acoustic_file).name.replace('_DataForSim.h5', '')
                               + ('   [water]' if show_water else '')),
                     fontsize=9)
    fig.tight_layout()

    if fig_dir is None:
        return fig
    fig_dir = Path(fig_dir)
    fig_dir.mkdir(parents=True, exist_ok=True)
    stem = Path(acoustic_file).name.replace('_DataForSim.h5', '')
    out  = fig_dir / (f'{stem}_'
                      f'{suffix or ("gui_field_water" if show_water else "gui_field")}.png')
    fig.savefig(out, dpi=dpi, bbox_inches='tight', facecolor='white')
    _plt.close(fig)
    print(f'[gui-fig] Saved → {out.name}   (skin→target {distance_to_target:.2f} mm)')
    try:                                                          # noqa: SIM105
        from IPython.display import Image as _IPImage, display as _display  # noqa: PLC0415
        _display(_IPImage(filename=str(out)))
    except Exception:
        pass          # not in a notebook; the PNG is on disk either way
    return out


def view_acoustic_interactive_BB(acoustic_file, t1_path, roi_nii=None, title=None,
                                  fig_dir=None):
    """Interactive nilearn viewer of normalised acoustic intensity on the native T1.

    Loads the ``*FullElasticSolution_Sub_NORM.nii.gz`` BabelBrain writes
    beside the h5; it carries ``affineSub`` (sub-volume origin in native RAS
    mm), so the overlay registers to the T1. Notebook only; it cannot export
    its own view, which is what :func:`save_acoustic_ortho_BB` is for.

    Used in: step 05 (QC), run_babelbrain.py.

    Parameters
    ----------
    acoustic_file, t1_path:
        Step-5b ``*DataForSim.h5`` (the NORM NIfTI must sit beside it) and the
        native T1.
    roi_nii, title, fig_dir:
        ROI mask for a second viewer showing its outline; title (defaults to
        the file stem); directory to save both viewers as HTML.

    Returns
    -------
    nilearn HTML view, auto-displayed in Jupyter.
    """
    import nibabel as _nib
    from nilearn import plotting as _plotting
    from IPython.display import display as _ipy_display

    acoustic_file = str(acoustic_file)
    norm_nii = acoustic_file.replace('_DataForSim.h5', '_FullElasticSolution_Sub_NORM.nii.gz')

    if not os.path.isfile(norm_nii):
        print(f'[view] Normalised NIfTI not found:\n  {norm_nii}')
        print('  Run Step 5b to generate it.')
        return None

    stat_img = _nib.load(norm_nii)
    t1_img   = _nib.load(str(t1_path))

    stem = Path(acoustic_file).name.replace('_DataForSim.h5', '')
    if title is None:
        title = f"{stem} — p/p_max  (0 = no pressure, 1 = peak)"

    view = _plotting.view_img(
        stat_img,
        bg_img=t1_img,
        threshold=0.05,
        cmap='jet',
        symmetric_cmap=False,
        vmax=1.0,
        width_view=900,
        title=title,
    )

    if fig_dir is not None:
        _fig_dir = Path(fig_dir)
        _fig_dir.mkdir(parents=True, exist_ok=True)
        _acoustic_html = _fig_dir / f"{stem}_acoustic_interactive.html"
        view.save_as_html(str(_acoustic_html))
        print(f'[view] Acoustic viewer saved → {_acoustic_html.name}')

    # If an ROI mask is provided, display a second viewer for the target outline
    if roi_nii is not None and os.path.isfile(str(roi_nii)):
        roi_stem = Path(str(roi_nii)).name.replace('.nii.gz', '').replace('.nii', '')
        roi_view = _plotting.view_img(
            str(roi_nii),
            bg_img=t1_img,
            cmap='autumn',
            symmetric_cmap=False,
            threshold=0.5,
            vmax=1.0,
            opacity=0.85,
            width_view=900,
            title=f"Target ROI — {roi_stem}",
        )
        if fig_dir is not None:
            _roi_html = _fig_dir / f"{roi_stem}_roi_interactive.html"
            roi_view.save_as_html(str(_roi_html))
            print(f'[view] ROI viewer saved → {_roi_html.name}')
        _ipy_display(view)
        return roi_view
    elif roi_nii is not None:
        print(f'[view] ROI NIfTI not found — skipping outline:\n  {roi_nii}')

    return view


def plot_thermal_qc_BB(allcomb_h5, field_target, m2m_dir, fig_dir, ID,
                       sub_id_full, target_name, target_side, tx_system, frequency,
                       acoustic_file=None, stim_label=None):
    """Thermal QC figures in the BabelBrain GUI's step-3 layout, one per protocol row.

    Left: ISPPA on the sagittal slice through the target (needs
    *acoustic_file*); middle: temperature at the end of sonication on the same
    slice, on one fixed colour range for every figure (baseline to baseline +
    ``_THERMAL_DT_LIMIT_C``, the ITRUSST 2 °C limit; hotter voxels saturate);
    right: maximum temperature and CEM43 per tissue and MI against the 1.9
    guideline. Axes are mm from the skin and lateral mm from the beam axis,
    with the skull boundary dashed and the target as ``+``.

    Used in: step 05 (QC), run_babelbrain.py.

    Parameters
    ----------
    allcomb_h5, field_target, m2m_dir:
        ``*_AllCombinations.h5`` from step 5c, its BabelBrain prefix, and the
        ``m2m_*`` directory; each falls back to a glob if the path is stale.
    fig_dir, ID, sub_id_full, target_name, target_side, tx_system, frequency:
        Output directory and naming.
    acoustic_file:
        Step-5b h5 for the ISPPA panel and physical axes; without it the panel
        is a placeholder and axes are voxels.
    stim_label:
        Protocol label in the figure directory and filename, and in the
        fallback glob, which otherwise could find another protocol's
        aggregate. The baseline temperature is read from the h5, where
        BabelBrain stores it per combination.

    Returns
    -------
    list[str]
        Paths to the PNGs, one per combination.
    """
    import glob as _glob
    import numpy as _np
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as _plt
    from IPython.display import Image as _IPImage, display as _display
    from BabelViscoFDTD.H5pySimple import ReadFromH5py

    fig_dir = Path(fig_dir)
    m2m_dir = Path(m2m_dir)
    fig_dir.mkdir(parents=True, exist_ok=True)

    # ── Resolve AllCombinations.h5 ────────────────────────────────────────
    _ac_path = str(allcomb_h5) if allcomb_h5 and os.path.isfile(str(allcomb_h5)) else ''
    if not _ac_path:
        _suffix = f'-ThermalField_{stim_label}_AllCombinations.h5' if stim_label else '_AllCombinations.h5'
        _cands = _glob.glob(str(m2m_dir / f'{field_target}*{_suffix}'))
        _ac_path = _cands[0] if _cands else ''
    if not _ac_path:
        print('[QC] AllCombinations.h5 not found — run Step 5c first.')
        return []

    th  = ReadFromH5py(_ac_path)

    # Thermal h5 stores data proximal-first (skin = z_index 0).
    # No flip needed — TargetLocation is also in proximal-first coordinates.
    mat = _np.array(th['MaterialMap'])                     # (nx, ny, nz) skin-first
    tgt = _np.array(th['TargetLocation']).astype(int)     # [ix, iy, iz] skin-first
    nx, ny, nz = mat.shape
    ix, iy, iz = tgt
    iz_f = iz    # TargetLocation already in proximal-first (skin=0) coords

    # Skull contour: remap material codes
    #   0=water/air  1=skin  2=cortical  3=trabecular  4=brain
    # → contour at 0.5 (water→skin) and 2.5 (skull→brain)
    mat_plot = mat.copy()
    mat_plot[mat_plot == 3] = 2     # merge trabecular into cortical
    mat_plot[mat_plot == 4] = 3     # brain → 3

    try:
        all_data = list(th['AllData'])
    except (KeyError, TypeError):
        all_data = [th]     # single combo: top-level dict acts as combo[0]

    # ── Load acoustic file for Isppa map + physical coordinates ──────────
    _have_ac = False
    if acoustic_file and os.path.isfile(str(acoustic_file)):
        _ac   = _read_acoustic(acoustic_file, skin_first=True)   # skin-first, like th
        p_ac  = _ac.p
        stp   = _ac.step_mm                                      # mm/vox
        x_mm, y_mm, z_mm = _ac.x_mm, _ac.y_mm, _ac.z_mm
        _have_ac = True
    else:
        # Fallback: estimate from thermal h5
        stp   = float(th.get('SpatialStep', 3.675e-4)) * 1e3
        x_mm  = _np.arange(nx) * stp
        y_mm  = _np.arange(ny) * stp
        z_mm  = _np.arange(nz) * stp
        p_ac  = None

    z_depth = z_mm - z_mm[0]           # 0 = skin surface (mm from skin)
    x_rel   = x_mm - x_mm[ix]          # 0 = target lateral centre (mm)

    # Display window (matches GUI panel size).  The depth range must reach the
    # target: a fixed 90 mm cap cropped the focus out of both maps for deep
    # targets — hippocampus sits ~104 mm from the skin, so the focal region and
    # the '+' marker fell off-plot even though the reported numbers were right.
    # Shallow targets keep the familiar 90 mm window.
    _x_half   = 25.0                                  # mm lateral half-width
    _z_target = float(z_depth[iz_f])                  # target depth from skin
    _z_max    = min(max(90.0, _z_target + 15.0),      # 15 mm past the target
                    z_depth[-1])                      # never beyond the domain

    # Meshgrid for contourf — shape (nz, nx): rows=depth, cols=lateral
    _XX, _ZZ = _np.meshgrid(x_rel, z_depth)

    # Font sizes (large enough to read)
    FS_LBL  = 13
    FS_TICK = 11
    FS_TITL = 14
    FS_CB   = 12

    SKULL_COLOR  = '#FFD700'    # yellow (GUI skull contour)
    SKULL_LEVEL  = [0.5, 2.5]  # skin outer + skull-brain boundaries

    saved = []
    for ci, cd in enumerate(all_data):
        ISPPA    = float(_np.array(cd['Isppa']))
        DC       = float(_np.array(cd['DutyCycle']))
        PRF      = float(_np.array(cd['PRF']))
        DUR      = float(_np.array(cd['DurationUS']))
        DUR_OFF  = float(_np.array(cd['DurationOff']))
        REPS     = float(_np.array(cd.get('Repetitions', 1))) if isinstance(cd, dict) else 1.0
        _bt = cd.get('BaselineTemperature') if isinstance(cd, dict) else None
        baseline_t = float(_np.array(_bt)) if _bt is not None else _BASELINE_TEMPERATURE_C

        def _cem(k, _cd=cd, _th=th):
            v = _cd.get(k) if isinstance(_cd, dict) else None
            if v is None:
                v = _th.get(k, 0.0)
            return float(_np.array(v))

        CEM_brain = _cem('CEMBrain')
        CEM_skin  = _cem('CEMSkin')
        CEM_skull = _cem('CEMSkull')

        # Mechanical index — computed by BabelBrain (independent of the thermal/CEM
        # metrics above); no silent 0.0 fallback, since that would read as "safe".
        _mi_raw = cd.get('MI') if isinstance(cd, dict) else None
        if _mi_raw is None:
            _mi_raw = th.get('MI')
        MI = float(_np.array(_mi_raw)) if _mi_raw is not None else float('nan')

        # Per-combo temperature map (try cd first, fall back to th)
        _raw_T = cd.get('TempEndFUS') if isinstance(cd, dict) else None
        if _raw_T is None:
            _raw_T = th.get('TempEndFUS')
        T_abs = _np.array(_raw_T)   # (nx,ny,nz) proximal-first (skin=z0) — no flip needed

        # Sagittal slice at y=iy → (nz, nx) for contourf
        T_sl  = T_abs[:, iy, :].T          # (nz, nx)
        mat_sl = mat_plot[:, iy, :].T      # (nz, nx)

        # Isppa slice: I_norm × ISPPA → W/cm²  (normalized to water peak)
        if p_ac is not None:
            _p_max2 = float(p_ac.max() ** 2)
            I_sl = ((p_ac[:, iy, :] ** 2) / _p_max2) * ISPPA  # (nx, nz)
            I_sl = I_sl.T                                        # (nz, nx)
        else:
            I_sl = None

        # Compute scalar safety metrics from spatial arrays
        t_brain_max = float(T_abs[mat == 4].max()) if (mat == 4).any() else _np.nan
        t_skin_max  = float(T_abs[mat == 1].max()) if (mat == 1).any() else _np.nan
        t_skull_max = (float(T_abs[(mat == 2) | (mat == 3)].max())
                       if ((mat == 2) | (mat == 3)).any() else _np.nan)
        t_target    = float(T_abs[ix, iy, iz_f])

        # Temperature colour range: the same on every figure so placements and
        # protocols compare by eye: baseline to baseline + the ITRUSST limit,
        # hotter voxels saturate. Until 2026-09-21 the range followed each
        # field's own maximum, so a 0.05 °C rise looked like a 1 °C one.
        T_vmin = baseline_t
        T_vmax = baseline_t + _THERMAL_DT_LIMIT_C

        # ── Figure: 2 map panels + right summary column ───────────────
        fig = _plt.figure(figsize=(15, 6.5), facecolor='white')
        gs  = _plt.GridSpec(1, 3, figure=fig, wspace=0.42,
                            left=0.07, right=0.97, top=0.88, bottom=0.12,
                            width_ratios=[4, 4, 3])

        def _map_ax(gs_pos, title):
            ax = fig.add_subplot(gs_pos)
            ax.set_facecolor('white')
            ax.set_xlabel('Lateral (mm)', fontsize=FS_LBL)
            ax.set_ylabel('Distance from skin (mm)', fontsize=FS_LBL)
            ax.tick_params(labelsize=FS_TICK)
            ax.set_xlim(-_x_half, _x_half)
            ax.set_ylim(_z_max, 0)                # y-axis: 0=skin at top
            ax.set_title(title, fontsize=FS_TITL, pad=8)
            return ax

        # ── Left: Isppa (W/cm²) ──────────────────────────────────────
        axL = _map_ax(gs[0], 'Isppa (W/cm²)')
        if I_sl is not None:
            _levels_i = _np.linspace(0, ISPPA, 30)
            im_i = axL.contourf(_XX, _ZZ, I_sl, levels=_levels_i,
                                 cmap='jet', vmin=0, vmax=ISPPA, extend='max')
            cb_i = _plt.colorbar(im_i, ax=axL, shrink=0.9, pad=0.02,
                                 ticks=_np.linspace(0, ISPPA, 6))
            cb_i.set_label('Isppa (W/cm²)', fontsize=FS_CB)
            cb_i.ax.tick_params(labelsize=FS_TICK)
        else:
            axL.text(0.5, 0.5, 'Isppa map unavailable\n(pass acoustic_file)',
                     ha='center', va='center', transform=axL.transAxes,
                     fontsize=11, color='grey')
        axL.contour(_XX, _ZZ, mat_sl, levels=SKULL_LEVEL,
                    colors=[SKULL_COLOR], linestyles='--', linewidths=1.8)
        axL.plot(0.0, z_depth[iz_f], '+k', markersize=20, markeredgewidth=2.5)

        # ── Right: Temperature (°C) ───────────────────────────────────
        axR = _map_ax(gs[1], 'Temperature (°C)')
        _levels_t = _np.linspace(T_vmin, T_vmax, 41)          # 0.05 °C steps
        im_t = axR.contourf(_XX, _ZZ, T_sl, levels=_levels_t,
                             cmap='jet', vmin=T_vmin, vmax=T_vmax, extend='max')
        cb_t = _plt.colorbar(im_t, ax=axR, shrink=0.9, pad=0.02,
                             ticks=_np.arange(T_vmin, T_vmax + 1e-6, 0.5))
        cb_t.set_label(f'Temperature (°C)   top = baseline + '
                       f'{_THERMAL_DT_LIMIT_C:g} °C (ITRUSST)', fontsize=FS_CB)
        cb_t.ax.tick_params(labelsize=FS_TICK)
        axR.contour(_XX, _ZZ, mat_sl, levels=SKULL_LEVEL,
                    colors=[SKULL_COLOR], linestyles='--', linewidths=1.8)
        axR.plot(0.0, z_depth[iz_f], '+k', markersize=20, markeredgewidth=2.5)

        # ── Summary column ────────────────────────────────────────────
        axS = fig.add_subplot(gs[2])
        axS.axis('off')

        def _nan_str(v, fmt='.3f'):
            return f'{v:{fmt}} °C' if _np.isfinite(v) else 'n/a'

        # MI (mechanical index) — independent safety axis from the thermal/CEM
        # metrics below; not affected by DC/PRF/Duration, only by pressure & frequency.
        FDA_MI_LIMIT = 1.9
        if _np.isfinite(MI):
            _mi_str   = f'{MI:.2f}  (FDA limit {FDA_MI_LIMIT})'
            _mi_color = '#cc0000' if MI > FDA_MI_LIMIT else '#008800'
        else:
            _mi_str   = 'n/a'
            _mi_color = '#444444'

        # The summary panel is narrow, so a right-aligned value collides with the
        # left-aligned label whenever the two together exceed the axis width
        # (e.g. 'Max T brain' + '37.260 °C   CEM43: 0.0004').  Declare the rows
        # first, measure them, then lay out: long values move onto their own line
        # and the line spacing is derived from the final line count so the block
        # always fits.  CEM43 is split into its own rows to keep values short.
        FS_ROW = 11
        _SEP   = ('sep', '', '', '')
        _rows = [
            ('row', 'Subject',         sub_id_full,                          '#000000'),
            ('row', 'Target',          f'{target_name}{target_side}',        '#000000'),
            ('row', 'Tx',              f'{tx_system}  {int(frequency/1e3)} kHz', '#000000'),
            ('row', 'ISPPA',           f'{ISPPA:.2f} W/cm²',                 '#000000'),
            ('row', 'DC / PRF',        f'{DC*100:.0f}%  /  {PRF:.1f} Hz',    '#000000'),
            ('row', 'On / Off',        f'{DUR:g} s / {DUR_OFF:g} s' + (f'  x {REPS:.0f}' if REPS > 1 else ''), '#000000'),
            _SEP,
            ('row', 'Max T brain',     _nan_str(t_brain_max),                '#000000'),
            ('row', 'Max T skin',      _nan_str(t_skin_max),                 '#000000'),
            ('row', 'Max T skull',     _nan_str(t_skull_max),                '#000000'),
            ('row', 'T at target',     _nan_str(t_target),                   '#000000'),
            _SEP,
            ('row', 'CEM43 brain',     f'{CEM_brain:.4f}',                   '#000000'),
            ('row', 'CEM43 skin',      f'{CEM_skin:.4f}',                    '#000000'),
            ('row', 'CEM43 skull',     f'{CEM_skull:.4f}',                   '#000000'),
            _SEP,
            ('row', 'MI (mechanical)', _mi_str,                              _mi_color),
        ]

        try:
            _rend = fig.canvas.get_renderer()
        except Exception:
            _rend = None

        def _w_axes(s):
            """Width of *s* at FS_ROW, in axes-fraction units."""
            t = axS.text(0.0, -1.0, s, transform=axS.transAxes, fontsize=FS_ROW)
            try:
                w = (t.get_window_extent(renderer=_rend)
                      .transformed(axS.transAxes.inverted()).width)
            except Exception:
                w = 0.055 * len(s)          # fallback: rough per-glyph advance
            t.remove()
            return w

        # Pass 1 — decide which rows must stack, and count the lines needed.
        _plan   = []
        _n_line = 0
        _n_sep  = 0
        for _kind, _lbl, _val, _col in _rows:
            if _kind == 'sep':
                _plan.append((_kind, _lbl, _val, _col, False))
                _n_sep += 1
                continue
            _stacked = (_w_axes(_lbl) + _w_axes(_val)) > 0.97
            _plan.append((_kind, _lbl, _val, _col, _stacked))
            _n_line += 2 if _stacked else 1

        # Pass 2 — spacing that always fits: header 1.3 lines, separators 0.5.
        _top = 0.97
        dy   = min(0.075, (_top - 0.02) / (1.3 + 0.5 * _n_sep + _n_line))

        ys = _top
        axS.text(0.5, ys, 'Safety summary', transform=axS.transAxes,
                 fontsize=FS_TITL - 1, ha='center', va='top', fontweight='bold')
        ys -= dy * 1.3

        for _kind, _lbl, _val, _col, _stacked in _plan:
            if _kind == 'sep':
                _sy = ys + dy * 0.25
                axS.plot([0.0, 1.0], [_sy, _sy], transform=axS.transAxes,
                         color='#aaaaaa', linewidth=0.8, clip_on=False)
                ys -= dy * 0.5
                continue
            axS.text(0.0, ys, _lbl, transform=axS.transAxes,
                     fontsize=FS_ROW, color='#444444', ha='left', va='top')
            if _stacked:
                ys -= dy
            axS.text(1.0, ys, _val, transform=axS.transAxes,
                     fontsize=FS_ROW, color=_col, ha='right', va='top')
            ys -= dy

        if ci + 1 < len(all_data):
            axS.text(0.5, ys, f'Combo {ci+1} / {len(all_data)}',
                     transform=axS.transAxes, fontsize=FS_ROW,
                     ha='center', va='top', color='#666666')

        fig.suptitle(
            f"Thermal QC  —  {ID}     "
            f"ISPPA={ISPPA:.1f} W/cm²   DC={DC*100:.0f}%   "
            f"On={DUR:g}s / Off={DUR_OFF:g}s" + (f" x{REPS:.0f}" if REPS > 1 else ""),
            fontsize=FS_TITL, y=0.97,
        )

        _stim_part = f'_{stim_label}' if stim_label else ''
        out = fig_dir / f'{ID}{_stim_part}_combo{ci+1:02d}_thermal_qc.png'
        fig.savefig(str(out), dpi=150, facecolor='white')
        _plt.close('all')
        print(f'[QC] Thermal figure (combo {ci+1}) saved → {out.name}')
        if _np.isfinite(MI):
            _mi_flag = 'EXCEEDS' if MI > FDA_MI_LIMIT else 'within'
            print(f'[Safety] MI = {MI:.2f}  ({_mi_flag} FDA diagnostic-ultrasound limit of {FDA_MI_LIMIT})')
        else:
            print('[Safety] MI not found in AllCombinations.h5 (older BabelBrain output?)')
        _display(_IPImage(filename=str(out)))
        saved.append(str(out))

    return saved

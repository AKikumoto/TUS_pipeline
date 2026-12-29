"""
src/babelbrain.py
BabelBrain simulations: domain, acoustic and thermal.

Split from utils.py on 2026-12-20; the function bodies are unchanged.
"""

import os

from configs import _BASELINE_TEMPERATURE_C
from plantus import read_depth_report


# --- Step 05-BB — BabelBrain simulations (domain · acoustic · thermal) ---

def _drain_queue_BB(p, Q, silence_timeout=900):
    """Drain *Q* while *p* is alive; returns ``(ok, payload)``.

    ``ok`` is False once a string message carries the
    ``'--Babel-Brain-Low-Error'`` sentinel or the child exits non-zero;
    ``payload`` is the last non-string object the child put on the queue
    (``None`` if none; the acoustic stage returns its result this way).
    *silence_timeout* raises ``RuntimeError`` when *p* is alive but silent
    for that many seconds (``None`` disables it): BabelBrain's nested
    processes are awaited with a bare ``queueResult.get()``, have no
    ``try/except`` and redirect only stdout, so a child that dies loses its
    traceback and the wait never ends. Without the guard such a death looks
    like a long computation; it once cost several multi-hour "hangs" that
    were immediate crashes.

    Used by: :func:`_spawn_bb`.
    """
    import time as _time

    bNoError = True
    payload = None
    last_output = _time.time()

    while p.is_alive():
        _time.sleep(0.1)
        got_output = False
        while not Q.empty():
            msg = Q.get()
            got_output = True
            if isinstance(msg, str):
                print(msg, end='', flush=True)
                if '--Babel-Brain-Low-Error' in msg:
                    bNoError = False
            else:
                payload = msg

        if got_output:
            last_output = _time.time()
        elif silence_timeout is not None and _time.time() - last_output > silence_timeout:
            p.terminate()
            p.join()
            raise RuntimeError(
                f'No output for {silence_timeout:.0f}s while the BabelBrain '
                f'subprocess was still alive. This usually means one of '
                f"BabelBrain's own nested processes died and the parent is "
                f'blocked on an empty queue, not that the solve is slow. '
                f'Reproduce the step in-process to see the real traceback.'
            )

    p.join()

    while not Q.empty():
        msg = Q.get()
        if isinstance(msg, str):
            print(msg, end='', flush=True)
            if '--Babel-Brain-Low-Error' in msg:
                bNoError = False
        else:
            payload = msg

    if p.exitcode not in (0, None):
        bNoError = False

    return bNoError, payload


def patch_babelvisco_BB(force=False):
    """Fix the BabelViscoFDTD ``intparams`` dtype bug on disk, before any BHTE run.

    ``RayleighAndBHTE`` builds ``intparams`` as ``uint32`` while passing the
    sentinel ``LocationMonitoring = -1``; numpy >= 2 raises ``OverflowError``
    where numpy 1 silently wrapped. The Metal shader declares the buffer
    signed, so ``int32`` is the correct type and this is an upstream bug fix.

    It has to be a file edit: BHTE runs in a nested ``spawn`` child that
    re-imports the module, so an in-memory patch never reaches it, and the
    child has no ``try/except``, which is why the bug presented as a hang on
    ``queueResult.get()`` rather than an error. Idempotent, and safe after a
    reinstall restores the buggy file. Details and the exact sites are in
    ``LIST_modifications.md``.

    Used in: step 05 (5c), run_babelbrain.py.

    Parameters
    ----------
    force : bool
        Unused; the rewrite is conditional on the file's current contents.
    """
    import importlib
    import re as _re
    from pathlib import Path as _Path

    mod = importlib.import_module('BabelViscoFDTD.tools.RayleighAndBHTE')
    src_path = _Path(mod.__file__)

    text = src_path.read_text()

    # Only the standalone `dtype=np.uint32,` lines are intparams constructions.
    # The MonitoringPoints arrays use the single-line
    # `np.zeros(MaterialMap.shape, dtype=np.uint32)` form and must not match.
    pattern = _re.compile(r'^([ \t]+)dtype=np\.uint32,$', _re.MULTILINE)
    n_sites = len(pattern.findall(text))

    if n_sites == 0:
        print('[BabelViscoFDTD] intparams dtype already int32 — no change needed.')
        return

    backup = src_path.with_suffix('.py.orig')
    if not backup.exists():
        backup.write_text(text)
        print(f'[BabelViscoFDTD] backed up original to {backup.name}')

    src_path.write_text(pattern.sub(r'\1dtype=np.int32,', text))

    # Drop any stale bytecode so the next import picks up the edit.
    for pyc in (src_path.parent / '__pycache__').glob(f'{src_path.stem}.*.pyc'):
        pyc.unlink()

    print(f'[BabelViscoFDTD] intparams dtype uint32 -> int32 at {n_sites} site(s) '
          f'in {src_path.name}')
    print('[BabelViscoFDTD] fix is on disk, so spawned child processes inherit it.')


def read_trajectory_id_BB(trajectory_file):
    """Target ID of a Brainsight trajectory file, as the BabelBrain GUI reads it.

    Replicates ``ReadTrajectoryBrainsight(fname, bGetID=True)[1]``: the ID is
    the ``Target name`` column of the first non-comment data row, not the
    filename stem, and it becomes ``Config['ID']``, the prefix of every
    step-5 output.

    Used in: run_sweep.py, run_babelbrain.py, step 05.

    Parameters
    ----------
    trajectory_file:
        Brainsight-format ``.txt`` from step 4c.

    Returns
    -------
    str

    Raises
    ------
    FileNotFoundError
        Names the step-4 stage that writes the file, because a missing
        trajectory can mean 4b never ran or 4c did not export.
    ValueError
        No data rows.
    """
    from glob import glob as _glob

    if not os.path.isfile(trajectory_file):
        _folder = os.path.dirname(str(trajectory_file))
        _vtx = sorted(_glob(os.path.join(_folder, 'vtx*'))) if _folder else []
        if _vtx:
            _hint = (f'Placement (Step 4b) is done — found '
                     f'{", ".join(os.path.basename(v) for v in _vtx)} — but the '
                     f'BrainSight export is missing. Run Step 4c for this target.')
        elif os.path.isdir(_folder):
            _hint = ('No vertex folder in the target directory: run Step 4b '
                     '(placement) and then Step 4c.')
        else:
            _hint = ('The PlanTUS target folder does not exist: run Step 4 for '
                     'this subject/target, and check TARGET_NAME / TARGET_SIDE.')
        raise FileNotFoundError(
            f'Trajectory not found:\n  {trajectory_file}\n{_hint}')

    with open(trajectory_file) as _fh:
        for _line in _fh:
            _line = _line.rstrip('\n')
            if _line.startswith('#') or not _line.strip():
                continue
            # First non-comment, non-empty line: tab-separated; first field is Target name
            return _line.split('\t')[0].strip()
    raise ValueError(f'No data rows found in trajectory file: {trajectory_file}')


_GEL_PAD_STANDARD_MM = [3, 5, 10]   # available gel pad thicknesses (mm)
                                     # et al. 2023); top of the thermal QC colour range


def compute_z_steering_BB(plantus_target_folder, tx_cfg, bb_tx_yaml, vtx=None):
    """ZSteering for BabelBrain, from the placement's own depth report.

    The effective depth is the report's ``exit_plane_to_ROI_distance_mm``: the
    TPO setting step 4 planned, gel pad included. The pad is defined once, when
    the placement is planned (``--additional-offset`` of run_planTUS.py and
    run_sweep.py, ``ADDITIONAL_OFFSET`` in the step-4 notebook) and recorded in
    the report as ``additional_offset_mm_assumed``; nothing downstream adds it
    again. Until 2026-09-20 this function took its own pad argument and added
    it on top of the report, so every padded placement (aMCC and CeA at 20 mm)
    was simulated with the transducer 20 mm too far from the skin.

    ``ZSteering = effective_depth - natural focus + correction`` and
    ``TxMechanicalAdjustmentZ = natural focus - effective_depth`` (metres):
    BabelBrain moves the transducer by the second and steers to ``target +
    ZSteering + TxMechanicalAdjustmentZ``, so the pair puts the exit plane at
    the effective depth and the focus on the target. When the depth falls
    below ``min_focal_depth_mm``, prints the smallest standard pad
    (:data:`_GEL_PAD_STANDARD_MM`) that would bring it into range; that pad is
    applied by re-planning step 4, not here.

    Used in: step 05 (5b), run_babelbrain.py.

    Parameters
    ----------
    plantus_target_folder, vtx:
        PlanTUS target directory and the vertex the trajectory came from;
        *vtx* is required once a target has more than one placement (see
        :func:`read_depth_report`).
    tx_cfg, bb_tx_yaml:
        ``cfg['transducer_cfg']``, used only for the focal-depth bounds
        (hardware and calibrated); BabelBrain's own ``default.yaml``
        (:func:`load_babelbrain_tx_yaml`), the sole source of the natural
        focus (``NaturalOutPlaneDistance``) and the ``Corrections``
        polynomial, applied as the GUI applies it. Nothing geometric is read
        from the site config, so the two cannot disagree.

    Returns
    -------
    tuple of (float, float)
        ``(z_steering, tx_mech_adj_z)`` in metres, both passed to
        :func:`run_acoustic_BB`.
    """
    # vtx must be the vertex the trajectory came from; read_depth_report raises
    # rather than guessing when several placements exist.
    report = read_depth_report(plantus_target_folder, vtx=vtx)
    skin_mm = report.get('skin_to_target_mm', report.get('skin_to_ROI_distance_mm'))
    pad_mm = float(report.get('additional_offset_mm_assumed', 0.0))
    roi_depth_mm = report.get('exit_plane_to_ROI_distance_mm',
                              (skin_mm if skin_mm is not None else 0.0) + pad_mm)

    min_mm      = tx_cfg.get('min_focal_depth_mm', 0)
    max_mm      = tx_cfg.get('max_focal_depth_mm', 999)
    cal_min_mm  = tx_cfg.get('calibrated_min_focal_depth_mm', min_mm)
    cal_max_mm  = tx_cfg.get('calibrated_max_focal_depth_mm', max_mm)

    import numpy as _np

    effective_depth_mm = roi_depth_mm            # pad already included at step 4
    effective_depth_m  = effective_depth_mm / 1e3

    # ── BabelBrain Corrections polynomial (matches GUI Babel_RingTx.py) ──
    _coeffs = bb_tx_yaml.get('Corrections', {}).get('Original')
    correction_m = (float(_np.polyval(_coeffs, effective_depth_m))
                    if _coeffs is not None else 0.0)
    nat_outplane_m = float(bb_tx_yaml['NaturalOutPlaneDistance'])

    # BabelBrain GUI formula (confirmed from GUI terminal log, 2026-04-09):
    #   CalculateFieldProcess parameters: ZSteering=-0.0875, TxMechanicalAdjustmentZ=0.0857
    # BabelIntegrationANNULAR_ARRAY.py line 371:
    #   center[0,2] = ZDim[FocalSpotLocation[2]] + ZSteering + TxMechanicalAdjustmentZ
    #              = 150.0 + (-87.5) + 85.7 = 148.2 mm  (inside the domain)
    # Both ZSteering and TxMechanicalAdjustmentZ are required.
    # See README_NOTE05_2.md §追加調査7 for full analysis.
    z_steering    = effective_depth_m - nat_outplane_m + correction_m
    tx_mech_adj_z = nat_outplane_m - effective_depth_m

    if skin_mm is not None:
        print(f"Skin → target (PlanTUS):       {skin_mm:.2f} mm")
    print(f"Gel pad (planned at step 4):   {pad_mm:.1f} mm")
    print(f"Effective depth (exit plane):  {effective_depth_mm:.2f} mm")
    print(f"Natural outplane distance:     {nat_outplane_m * 1e3:.1f} mm")
    if correction_m != 0.0:
        print(f"BabelBrain correction:         {correction_m * 1e3:+.2f} mm")
    print(f"ZSteering:                     {z_steering * 1e3:.2f} mm  ({z_steering:.4f} m)")
    print(f"TxMechanicalAdjustmentZ:       {tx_mech_adj_z * 1e3:.2f} mm  ({tx_mech_adj_z:.4f} m)")

    if not (min_mm <= effective_depth_mm <= max_mm):
        if effective_depth_mm < min_mm:
            deficit = min_mm - effective_depth_mm
            suggestion = next(
                (g for g in _GEL_PAD_STANDARD_MM if effective_depth_mm + g >= min_mm),
                None,
            )
            print(f"  ⚠ Effective depth {effective_depth_mm:.1f} mm below hardware "
                  f"minimum {min_mm} mm  (deficit: {deficit:.1f} mm)")
            if suggestion is not None:
                print(f"  → {suggestion} mm more pad would reach "
                      f"{effective_depth_mm + suggestion:.1f} mm: re-plan step 4 "
                      f"with --additional-offset {pad_mm + suggestion:g}")
        else:
            print(f"  ⚠ Effective depth {effective_depth_mm:.1f} mm above hardware "
                  f"maximum {max_mm} mm")
    elif effective_depth_mm < cal_min_mm:
        print(f"  ℹ Effective depth {effective_depth_mm:.1f} mm is within hardware range "
              f"({min_mm}–{max_mm} mm) but below calibrated minimum {cal_min_mm} mm")
    elif effective_depth_mm > cal_max_mm:
        print(f"  ℹ Effective depth {effective_depth_mm:.1f} mm is within hardware range "
              f"({min_mm}–{max_mm} mm) but above calibrated maximum {cal_max_mm} mm")
    else:
        print(f"  ✓ Effective depth within calibrated range ({cal_min_mm}–{cal_max_mm} mm)")

    return z_steering, tx_mech_adj_z


def patch_trimesh_compat_BB():
    """Restore the trimesh 3.x face-cleaning methods BabelBrain still calls.

    ``BabelDatasetPreps.DoIntersect`` calls ``remove_duplicate_faces`` and
    ``remove_degenerate_faces`` on a mesh that fails ``is_volume``; both were
    removed in trimesh 4, so that branch raised ``AttributeError`` and the
    sweep recorded the candidate as unscored. The shims follow the trimesh 4
    migration notes (``update_faces(unique_faces())`` and
    ``update_faces(nondegenerate_faces())``) and keep the 3.x contract of
    mutating in place.

    A monkeypatch suffices, unlike :func:`patch_babelvisco_BB`: the mesh code
    runs in a child this module starts, and :func:`_CalculateMaskProcess_wrapped`
    applies the shim first inside it. Idempotent. Logged in
    ``LIST_modifications.md``.

    Used in: step 05 (5a), through :func:`run_domain_BB`.
    """
    import trimesh as _trimesh

    def _remove_duplicate_faces(self):
        self.update_faces(self.unique_faces())

    def _remove_degenerate_faces(self, height=1e-8):
        self.update_faces(self.nondegenerate_faces(height=height))

    added = []
    for name, fn in (('remove_duplicate_faces', _remove_duplicate_faces),
                     ('remove_degenerate_faces', _remove_degenerate_faces)):
        if not hasattr(_trimesh.Trimesh, name):
            setattr(_trimesh.Trimesh, name, fn)
            added.append(name)

    if added:
        print(f'[trimesh {_trimesh.__version__}] restored for BabelBrain: '
              f'{", ".join(added)}')


def _CalculateMaskProcess_wrapped(Q, backend, device, **kargs):
    """Thin wrapper around BabelBrain CalculateMaskProcess.

    Runs in the spawned child, so it is the only place a monkeypatch reaches
    the code that actually builds the domain.  Applies the trimesh 4
    compatibility shim (:func:`patch_trimesh_compat_BB`) before handing over,
    and forwards any unhandled exception through the queue as a
    ``--Babel-Brain-Low-Error`` message, matching
    :func:`_CalculateFieldProcess_wrapped`.
    """
    import traceback as _tb
    try:
        patch_trimesh_compat_BB()
        from BabelBrain.CalculateMaskProcess import CalculateMaskProcess
        CalculateMaskProcess(Q, backend, device, **kargs)
    except Exception as _exc:
        Q.put(
            f'--Babel-Brain-Low-Error\n'
            f'[CalculateMaskProcess raised {type(_exc).__name__}]: {_exc}\n'
            f'{_tb.format_exc()}'
        )


def _spawn_bb(target, args, kwargs, label, silence_timeout=900):
    """Run one BabelBrain stage in a ``spawn`` child; return what it put on the queue.

    Every stage runs under an explicit ``spawn`` context: Metal is not
    fork-safe on macOS, and the thermal stage starts its own nested Process
    with the global start method, so a fork-context queue handed to a spawned
    grandchild would be a context mismatch. (The BabelViscoFDTD dtype fix
    reaches every level because :func:`patch_babelvisco_BB` edits the file on
    disk.) The child receives the queue as its first argument; strings it puts
    there are echoed, the last other object is returned (``None`` if none).
    ``RuntimeError`` when the child reports ``--Babel-Brain-Low-Error``, exits
    non-zero, or is silent for *silence_timeout* seconds
    (:func:`_drain_queue_BB`).

    Used by: :func:`run_domain_BB`, :func:`run_acoustic_BB`, :func:`run_thermal_BB`.
    """
    from multiprocessing import get_context                       # noqa: PLC0415

    ctx = get_context('spawn')
    Q = ctx.Queue()
    p = ctx.Process(target=target, args=(Q, *args), kwargs=kwargs)
    p.start()
    ok, payload = _drain_queue_BB(p, Q, silence_timeout)
    if not ok:
        raise RuntimeError(f'{label} reported an error (exitcode={p.exitcode}). '
                           'Check the output above for the full traceback.')
    return payload


def run_domain_BB(
    m2m_dir,
    t1w,
    trajectory_file,
    prefix,
    backend,
    device,
    frequency,
    ppw,
    domain_file,
    use_ct=False,
    ct_path='',
    ct_type=1,
    reuse_files=True,
    dry_run=False,
):
    """Run BabelBrain's domain step (``CalculateMaskProcess``) for one placement.

    Builds the tissue-mask NIfTI the acoustic solve reads, from the SimNIBS
    mesh and the Brainsight trajectory. Runs in a ``spawn`` child that applies
    :func:`patch_trimesh_compat_BB` first; ``RuntimeError`` when the child
    reports an error or exits non-zero.

    Used in: step 05 (5a), run_babelbrain.py.

    Parameters
    ----------
    m2m_dir, t1w, trajectory_file, prefix:
        SimNIBS directory, its ``T1.nii.gz``, the step-4 trajectory, and the
        output prefix every step-5 file starts with.
    backend, device, frequency, ppw:
        Computing backend, device name, centre frequency in Hz, points per
        wavelength (6 fast, 9 converged).
    domain_file:
        Expected ``{prefix}BabelViscoInput.nii.gz``; checked when *reuse_files*.
    use_ct, ct_path, ct_type:
        CT domain; ``ct_type`` 1 real CT, 2 ZTE, 3 PETRA.
    reuse_files, dry_run : bool

    Returns
    -------
    str
        Path to the domain file.
    """
    import os as _os
    import time as _time
    from pathlib import Path as _Path

    import numpy as _np
    from TranscranialModeling.BabelIntegrationBASE import GetSmallestSOS

    smallest_sos = GetSmallestSOS(frequency, bShear=True)
    spatial_step = round(smallest_sos / frequency / ppw * 1e3, 3)  # mm

    if reuse_files and _os.path.isfile(domain_file):
        print(f'[5a] Skipping — domain file already exists: {_Path(domain_file).name}')
        return domain_file

    if dry_run:
        print(f'[5a] DRY RUN — would generate: {_Path(domain_file).name}')
        return domain_file

    print('[5a] Domain generation started...')
    t0 = _time.time()

    # BabelBrain requires T1Conformal to be 1 mm isotropic.
    # If the charm T1 has sub-millimetre voxels, resample it once and cache.
    import nibabel as _nib
    _t1_img = _nib.load(t1w)
    _zooms  = _t1_img.header.get_zooms()[:3]
    if not _np.allclose(_zooms, _np.ones(3), rtol=1e-3):
        _t1_1mm = str(_Path(t1w).parent / 'T1_1mm.nii.gz')
        if not _os.path.isfile(_t1_1mm):
            import ants as _ants
            print(f'[5a] Resampling T1 to 1 mm isotropic for BabelBrain: {_Path(_t1_1mm).name}')
            _img_ants = _ants.image_read(t1w)
            _img_1mm  = _ants.resample_image(_img_ants, (1.0, 1.0, 1.0), use_voxels=False, interp_type=4)
            _ants.image_write(_img_1mm, _t1_1mm)
        t1w_conformal = _t1_1mm
    else:
        t1w_conformal = t1w

    kargs = {
        'SimbNIBSDir':             str(m2m_dir),
        'SimbNIBSType':            'charm',
        'CoregCT_MRI':             use_ct,
        'TrajectoryType':          'brainsight',
        'Mat4Trajectory':          trajectory_file,
        'T1Source_nii':            t1w,
        'T1Conformal_nii':         t1w_conformal,
        'SpatialStep':             spatial_step,
        'Location':                [0, 0, 0],
        'prefix':                  prefix,
        'bPlot':                   False,
        'bForceFullRecalculation': not reuse_files,
    }
    if use_ct:
        kargs['CT_or_ZTE_input'] = ct_path
        kargs['CTType']          = ct_type
        kargs['HUThreshold']     = 300.0

    _spawn_bb(_CalculateMaskProcess_wrapped, (backend, device), kargs,
              '[5a] CalculateMaskProcess')

    print(f'[5a] Done in {_time.time() - t0:.1f}s')
    print(f'     Output: {_Path(domain_file).name}')
    return domain_file


def _CalculateFieldProcess_wrapped(Q, field_targets, tx_system, **kargs):
    """Thin wrapper around BabelBrain CalculateFieldProcess.

    Catches any unhandled exception raised inside the subprocess and forwards
    it through the queue as a ``--Babel-Brain-Low-Error`` message so that
    ``run_acoustic_BB`` can display the full traceback in the notebook.
    Without this, subprocess crashes are silent (traceback goes to stderr of
    the child process and is never seen).
    """
    import traceback as _tb
    try:
        from BabelBrain.CalculateFieldProcess import CalculateFieldProcess
        CalculateFieldProcess(Q, field_targets, tx_system, **kargs)
    except Exception as _exc:
        Q.put(
            f'--Babel-Brain-Low-Error\n'
            f'[CalculateFieldProcess raised {type(_exc).__name__}]: {_exc}\n'
            f'{_tb.format_exc()}'
        )


def run_acoustic_BB(
    m2m_dir,
    field_target,
    tx_system,
    frequency,
    aperture,
    focal_length,
    in_diameters,
    out_diameters,
    backend,
    device,
    ppw,
    z_steering=0.0,
    tx_mech_adj_z=None,
    z_beyond=40e-3,
    use_ct=False,
    reuse_files=True,
    dry_run=False,
):
    """Run BabelBrain's acoustic step (``CalculateFieldProcess``) for one placement.

    Runs the skull solve and the water reference. For ANNULAR_ARRAY transducers
    BabelBrain does not ``put()`` the skull result path, so it is recovered by
    globbing after the child exits.

    Used in: step 05 (5b), run_babelbrain.py.

    Parameters
    ----------
    m2m_dir, field_target, tx_system, frequency:
        SimNIBS directory, BabelBrain job ID (``{ID}_{TX_SYSTEM}``), transducer
        identifier (e.g. ``'DPX_500'``), centre frequency in Hz.
    aperture, focal_length, in_diameters, out_diameters:
        Transducer geometry in metres, from the transducer YAML.
    backend, device, ppw:
        Computing backend, device name, points per wavelength.
    z_steering : float
        Electronic steering in metres relative to the natural focal distance,
        from :func:`compute_z_steering_BB`.
    tx_mech_adj_z : float or None
        Mechanical Z offset in metres, ``natural focus - effective depth`` from
        :func:`compute_z_steering_BB`. BabelBrain moves the transducer by it
        and steers to ``target + ZSteering + TxMechanicalAdjustmentZ``, so the
        pair places the exit plane at the effective depth and the focus on the
        target. ``None`` means 0.0.
    z_beyond : float
        Simulation depth beyond the focus in metres.
    use_ct, reuse_files, dry_run : bool
        CT domain from step 5a; skip when the skull h5 exists; validate only.

    Returns
    -------
    str
        Path to the skull ``DataForSim.h5``.

    Raises
    ------
    RuntimeError
        The child reported an error or no output file was found.
    """
    import os as _os
    import time as _time
    import numpy as _np
    from glob import glob as _glob
    from pathlib import Path as _Path

    _t1w_dir = str(m2m_dir)
    _basedir, _m2m_id = _os.path.split(_t1w_dir)
    _basedir += _os.sep

    existing = [
        f for f in _glob(_os.path.join(_t1w_dir, f'{field_target}*DataForSim.h5'))
        if '_Water_' not in f
    ]
    if reuse_files and existing:
        acoustic_file = existing[0]
        print(f'[5b] Skipping — acoustic file exists: {_Path(acoustic_file).name}')
        return acoustic_file

    if dry_run:
        print(f'[5b] DRY RUN — would generate acoustic simulation for {tx_system}')
        return ''

    print('[5b] Acoustic simulation started...')
    t0 = _time.time()

    if tx_mech_adj_z is None:
        tx_mech_adj_z = 0.0
        print(f'[5b] tx_mech_adj_z not provided; using 0.0 '
              f'(correct for ANNULAR_ARRAY / DPX / CTX transducers)')

    kargs = {
        'ID':                               _m2m_id,
        'deviceName':                       device,
        'COMPUTING_BACKEND':                backend,
        'basePPW':                          [ppw],
        'basedir':                          _basedir,
        'Frequencies':                      [frequency],
        'TxMechanicalAdjustmentX':          0.0,
        'TxMechanicalAdjustmentY':          0.0,
        'TxMechanicalAdjustmentZ':          tx_mech_adj_z,
        'bDoRefocusing':                    False,
        'bUseCT':                           use_ct,
        'bUseRayleighForWater':             True,
        'bSaveStress':                      False,
        'bSaveDisplacement':                False,
        'bForceHomogenousMedium':           False,
        'HomogenousMediumValues':           {},
        'bExtractAirRegions':               True,
        'OptimizedWeightsFile':             '',
        'ZSteering':                        z_steering,
        'ZIntoSkin':                        0.0,
        'Aperture':                         aperture,
        'FocalLength':                      focal_length,
        'InDiameters':                      _np.array(in_diameters),
        'OutDiameters':                     _np.array(out_diameters),
        'zLengthBeyonFocalPointWhenNarrow': z_beyond,
        'bPETRA':                           False,
    }

    field_out = _spawn_bb(_CalculateFieldProcess_wrapped, ([field_target], tx_system),
                          kargs, '[5b] CalculateFieldProcess')

    # ANNULAR_ARRAY transducers (CTX/DPX) never call queue.put() for the
    # skull file — only the water result goes to the queue (or nothing at all).
    # Derive acoustic_file from the output path pattern.
    if field_out is not None:
        acoustic_file = (
            field_out['FilesSkull'][0]
            if isinstance(field_out, dict) else field_out
        )
    else:
        skull_files = [
            f for f in _glob(_os.path.join(_t1w_dir, f'{field_target}*DataForSim.h5'))
            if '_Water_' not in f
        ]
        if not skull_files:
            raise RuntimeError(
                f'[5b] No DataForSim.h5 found after simulation in {_t1w_dir}'
            )
        acoustic_file = sorted(skull_files)[0]

    print(f'\n[5b] Done in {_time.time() - t0:.1f}s')
    print(f'     Skull output: {_Path(acoustic_file).name}')
    return acoustic_file


def run_thermal_BB(
    acoustic_file,
    thermal_profile,
    base_isppa,
    frequency,
    tx_system,
    backend,
    device,
    stim_label,
    reuse_files=True,
    dry_run=False,
):
    """Run BabelBrain's thermal step (``CalculateThermalProcess``), all protocol rows.

    Solves the BHTE for every DC/PRF/Duration combination in
    *thermal_profile*. Call :func:`patch_babelvisco_BB` first. BabelBrain
    names the aggregate ``{stem}-ThermalField_AllCombinations.h5``, which says
    nothing of the protocol, so a second protocol on the same placement
    overwrote the first. It is renamed to
    ``{stem}-ThermalField_{stim_label}_AllCombinations.h5``. The ``.mat`` that
    BabelBrain saves beside every ``.h5``, the aggregate's and each
    combination's, is deleted: nothing reads one (PI, 2026-12-22).
    ``RuntimeError`` when the child reports an error or the output is missing.

    Used in: step 05 (5c), run_babelbrain.py.

    Parameters
    ----------
    acoustic_file, base_isppa:
        Skull ``DataForSim.h5`` from step 5b; ``BaseIsppa`` from the YAML,
        in-situ W/cm2.
    thermal_profile:
        ``AllDC_PRF_Duration`` list from the stimulation YAML. Every dict needs
        all seven keys (``Duration``, ``DurationOff``, ``DC``, ``PRF``,
        ``Repetitions``, ``NumberGroupedSonications``,
        ``PauseBetweenGroupedSonications``); BabelBrain reads them without
        defaults.
    frequency, tx_system, backend, device:
        As for :func:`run_acoustic_BB`.
    stim_label : str
        The stimulation YAML's stem without ``stimulation_``, as in
        :func:`fig_dir_for`.
    reuse_files, dry_run : bool

    Returns
    -------
    str
        Path to ``*_{stim_label}_AllCombinations.h5``, or ``''`` on dry run or
        missing input.
    """
    import os as _os
    import time as _time
    from pathlib import Path as _Path

    import numpy as _np
    from BabelViscoFDTD.H5pySimple import ReadFromH5py as _ReadFromH5py

    from BabelBrain.Babel_Thermal.CalculateThermalProcess import CalculateThermalProcess
    from ThermalModeling.CalculateTemperatureEffects import GetThermalOutName

    if not _os.path.isfile(acoustic_file):
        print('[5c] Skipping — acoustic file not found. Run Step 5b first.')
        return ''

    def _bb_allcomb_path():
        """The aggregate's name as BabelBrain writes it."""
        base = GetThermalOutName(
            acoustic_file,
            thermal_profile[0]['Duration'],
            thermal_profile[0]['DurationOff'],
            thermal_profile[0]['DC'],
            base_isppa,
            thermal_profile[0]['PRF'],
            thermal_profile[0].get('Repetitions', 1),
        )
        return base.split('-Duration-')[0] + '_AllCombinations.h5'

    def _allcomb_path():
        return _bb_allcomb_path().replace('_AllCombinations.h5',
                                          f'_{stim_label}_AllCombinations.h5')

    def _stored_profile_matches(path):
        """True when the file on disk was produced by the protocol requested.

        Before the label was in the name, existence alone said nothing: asking
        for the Pan regime (DC 10 %, 80 s) where the worst-case Draft (DC 30 %,
        200 s) had already run returned the Draft's temperatures, silently.
        The label names a YAML file, whose contents can still change, so the
        parameters stored in the file are compared as well.
        """
        try:
            _stored = _ReadFromH5py(path)['AllData']
        except Exception as _e:                                  # noqa: BLE001
            print(f'[5c] Existing thermal file unreadable ({_e}) — recomputing.')
            return False
        if len(_stored) != len(thermal_profile):
            print(f'[5c] Existing thermal file has {len(_stored)} combination(s), '
                  f'{len(thermal_profile)} requested — recomputing.')
            return False
        _keys = (('DutyCycle', 'DC'), ('PRF', 'PRF'), ('DurationUS', 'Duration'),
                 ('DurationOff', 'DurationOff'), ('Repetitions', 'Repetitions'))
        for _i, (_have, _want) in enumerate(zip(_stored, thermal_profile)):
            for _hk, _wk in _keys:
                _a = float(_np.asarray(_have[_hk]).ravel()[0])
                _b = float(_want.get(_wk, 1))
                if abs(_a - _b) > 1e-6:
                    print(f'[5c] Existing thermal file was run at {_hk}={_a:g}, '
                          f'{_b:g} requested — recomputing.')
                    return False
            _a = float(_np.asarray(_have['Isppa']).ravel()[0])
            if abs(_a - float(base_isppa)) > 1e-6:
                print(f'[5c] Existing thermal file was run at Isppa={_a:g}, '
                      f'{base_isppa:g} requested — recomputing.')
                return False
        return True

    # Reuse check — the definitive marker of a successful run is _AllCombinations.h5.
    # Per-combo .h5 files may exist from a previously failed run; do not use them alone.
    if (reuse_files and _os.path.isfile(_allcomb_path())
            and _stored_profile_matches(_allcomb_path())):
        print(f'[5c] Skipping — thermal output already exists: {_Path(_allcomb_path()).name}')
        return _allcomb_path()

    if dry_run:
        print(f'[5c] DRY RUN — would run {len(thermal_profile)} thermal simulation(s)')
        return ''

    print(f'[5c] Thermal simulation started ({len(thermal_profile)} combination(s))...')
    t0 = _time.time()

    kargs = {
        'deviceName':                    device,
        'COMPUTING_BACKEND':             backend,
        'Isppa':                         base_isppa,
        'Frequency':                     frequency,
        'TxSystem':                      tx_system,
        'BaselineTemperature':           _BASELINE_TEMPERATURE_C,
        'LimitBHTEIterationsPerProcess': 100,
        'bForceHomogenousMedium':        False,
        'HomogenousMediumValues':        {},
        'bForceNoAbsorptionSkullScalp':  False,
        'sel_p':                         'p_amp',
    }

    _spawn_bb(CalculateThermalProcess,
              ([acoustic_file], thermal_profile, {'DistanceConeToFocus': 0.0}),
              kargs, '[5c] CalculateThermalProcess')

    # Wait up to 10 s for this run's output to appear.  On Dropbox-backed paths
    # the filesystem can take a moment to reflect a newly written file.  An
    # older file under BabelBrain's name is not this run's, so its time is
    # checked.  No glob fallback: the m2m folder holds every placement's and
    # every protocol's aggregate, and any of them would match.
    bb_h5 = _bb_allcomb_path()
    for _wait in range(20):
        if _os.path.isfile(bb_h5) and _os.path.getmtime(bb_h5) >= t0:
            break
        _time.sleep(0.5)
    else:
        raise RuntimeError(f'[5c] Thermal output not found: {bb_h5}')

    allcomb_h5 = _allcomb_path()
    if _os.path.isfile(bb_h5):
        _os.replace(bb_h5, allcomb_h5)

    # BabelBrain saves a .mat beside every .h5 it writes, the aggregate's and each
    # combination's. Nothing reads one: plots.py takes the aggregate .h5 and
    # reports.py the Summary.csv, and no MATLAB code of the lab's names them. They
    # are about three quarters of the thermal output, so they go (PI, 2026-12-22).
    from glob import glob as _glob
    for _m in [bb_h5[:-3] + '.mat',
               *_glob(bb_h5[:-len('_AllCombinations.h5')] + '-Duration-*.mat')]:
        if _os.path.isfile(_m):
            _os.remove(_m)

    print(f'[5c] Done in {_time.time() - t0:.1f}s')
    print(f'     Thermal output: {_Path(allcomb_h5).name}')
    return allcomb_h5

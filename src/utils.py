"""
src/utils.py
What the step notebooks and src/z_dont_edit/ still import, re-exported.

The code moved into nine modules on 2026-12-20 (configs, steps, registration, plantus,
babelbrain, scoring, navigation, reports, plots). The runner scripts in src/ import those
directly. This file exists so the notebooks and z_dont_edit keep working unchanged; it
defines nothing of its own. When the notebooks are pointed at the modules, delete it.

Still importing from here:
  step01_segmentation_simnibs.ipynb
  step03_inverse_registration.ipynb
  step04_planTUS.ipynb
  step05_babelbrain.ipynb
  z_dont_edit/step03_inverse_registration.py
  z_dont_edit/step04_CoM_run.py
"""

from babelbrain import (
    compute_z_steering_BB,
    patch_babelvisco_BB,
    read_trajectory_id_BB,
    run_acoustic_BB,
    run_domain_BB,
    run_thermal_BB,
)
from configs import (
    fig_dir_for,
    find_t1,
    load_babelbrain_tx_yaml,
    load_station_config,
    load_transducer_config,
    mask_suffix,
    normalise_sub_id,
    resolve_data_dir,
    resolve_sub_dirs,
    setup_environment,
    stem_for,
    transducer_params,
)
from navigation import merge_brainsight_files, write_brainsight_for_vtx
from plantus import (
    find_plantus_target_folder,
    list_plantus_vertices,
    read_depth_report,
    resolve_vtx,
    run_plantus,
)
from plots import (
    plot_acoustic_qc_BB,
    plot_thermal_qc_BB,
    save_acoustic_gui_BB,
    view_acoustic_interactive_BB,
    visualize_mask_native,
)
from registration import (
    ants_to_nib,
    apply_inverse_transform,
    compute_com_native,
    compute_peak_native,
    cut_mask_to_gray_matter,
    find_roi_mask,
    register_mni_to_native,
)
from reports import summarise_acoustic_BB, write_tpo_summary_BB
from scoring import standoff_check_BB
from steps import SUBJECT_ATLASES, run_subject_atlas

__all__ = [
    "SUBJECT_ATLASES",
    "ants_to_nib",
    "apply_inverse_transform",
    "compute_com_native",
    "compute_peak_native",
    "compute_z_steering_BB",
    "cut_mask_to_gray_matter",
    "fig_dir_for",
    "find_plantus_target_folder",
    "find_roi_mask",
    "find_t1",
    "list_plantus_vertices",
    "load_babelbrain_tx_yaml",
    "load_station_config",
    "load_transducer_config",
    "mask_suffix",
    "merge_brainsight_files",
    "normalise_sub_id",
    "patch_babelvisco_BB",
    "plot_acoustic_qc_BB",
    "plot_thermal_qc_BB",
    "read_depth_report",
    "read_trajectory_id_BB",
    "register_mni_to_native",
    "resolve_data_dir",
    "resolve_sub_dirs",
    "resolve_vtx",
    "run_acoustic_BB",
    "run_domain_BB",
    "run_plantus",
    "run_subject_atlas",
    "run_thermal_BB",
    "save_acoustic_gui_BB",
    "setup_environment",
    "standoff_check_BB",
    "stem_for",
    "summarise_acoustic_BB",
    "transducer_params",
    "view_acoustic_interactive_BB",
    "visualize_mask_native",
    "write_brainsight_for_vtx",
    "write_tpo_summary_BB",
]

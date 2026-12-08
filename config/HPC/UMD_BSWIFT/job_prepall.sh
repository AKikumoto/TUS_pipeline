#!/bin/bash
# TUS preparation on BSWIFT II: src/run_prepall.py in one Slurm job.
# Every argument is passed on to run_prepall.py, run from the package's root.
#
#   sbatch --output=<log folder>/%x_%j.out config/HPC/UMD_BSWIFT/job_prepall.sh \
#       --site config/sites/site_UMD_BSWIFT_AK.yaml --subjects sub-XX --steps seg,reg \
#       --mask masks/standardized/<label>_mask_MNI.nii.gz --mask-label <label>
#
# Runs seg and reg only: no FSL, Workbench or GPU here (2026-12-07). A job sets HOME
# before activating mri, or PyBIDS stops on the AFS home (BSWIFT2_details.md, mri).
#SBATCH --job-name=tus_prep
#SBATCH --partition=main
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=8
#SBATCH --mem=32G
#SBATCH --time=12:00:00

set -eo pipefail
export HOME=/data/homes/$USER
source /data/software-research/cfdlab/miniforge3/etc/profile.d/conda.sh
conda activate /data/software-research/cfdlab/miniforge3/envs/mri

echo "[job] $(date '+%F %T') node $(hostname), package commit $(git -C "$SLURM_SUBMIT_DIR" rev-parse --short HEAD 2>/dev/null)"
( while sleep 3600; do echo "[job] $(date '+%F %T') still running"; done ) &

cd "$SLURM_SUBMIT_DIR"
python src/run_prepall.py "$@"
echo "[job] $(date '+%F %T') done"

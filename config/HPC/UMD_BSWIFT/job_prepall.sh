#!/bin/bash
# TUS preparation on BSWIFT II: src/run_prepall.py in one Slurm job.
# Every argument is passed on to run_prepall.py, run from the package's root.
#
#   sbatch --output=<log folder>/%x_%j.out config/HPC/UMD_BSWIFT/job_prepall.sh \
#       --site config/sites/site_UMD_BSWIFT_AK.yaml --subjects sub-XX --steps seg,reg \
#       --mask masks/standardized/<label>_mask_MNI.nii.gz --mask-label <label>
#
# Runs seg, reg and plantus: FSL is a module and Workbench is installed, but there is no GPU
# granted yet, so sweep and babel stay on the Mac (2026-12-16). A job sets HOME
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

# A result must say what code made it, so a job runs only from the package clone named in
# the site file (package_dir). On 2026-12-16 four head models and 128 masks were made from an
# rsync'd copy, which is no clone, and this line recorded an empty commit instead of stopping.
COMMIT=$(git -C "$SLURM_SUBMIT_DIR" rev-parse --short HEAD 2>/dev/null || true)
if [ -z "$COMMIT" ]; then
    echo "[job] $SLURM_SUBMIT_DIR is not a git clone; submit from the site file's package_dir" >&2
    exit 1
fi
echo "[job] $(date '+%F %T') node $(hostname), package commit $COMMIT"
( while sleep 3600; do echo "[job] $(date '+%F %T') still running"; done ) &

cd "$SLURM_SUBMIT_DIR"
python src/run_prepall.py "$@"
echo "[job] $(date '+%F %T') done"

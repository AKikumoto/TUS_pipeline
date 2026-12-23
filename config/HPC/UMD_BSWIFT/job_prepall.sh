#!/bin/bash
# TUS preparation on BSWIFT II: src/run_prepall.py in one Slurm job.
# Every argument is passed on to run_prepall.py, run from the package's root.
#
#   sbatch --output=<log folder>/%x_%j.out config/HPC/UMD_BSWIFT/job_prepall.sh \
#       --site config/sites/station_UMD_BSWIFT.yaml --subjects sub-XX --steps seg,reg \
#       --mask masks/standardized/<label>_mask_MNI.nii.gz --mask-label <label>
#
# Runs seg, reg, plantus and sweep. The GPU was granted on 2026-12-16 and sweep ran here on
# 2026-12-18, in the restricted partition; babel has not run here yet (2026-12-20). The partition
# and the card are named on the sbatch line, not here: run_prepall.py takes them from the
# station YAML's sbatch: block. A job sets HOME before activating mri, or PyBIDS stops on the
# AFS home (BSWIFT2_details.md, mri).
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

# Every hang met on the first day of GPU work here was a file lock on NFS, and both /data/homes
# and /data/software-research are NFS4. These three caches sit there by default; on the node's
# own disk a CUDA kernel compiles in 0.6 s (PLAN_BSWIFT.md, "Three environment variables").
# They are set for every job, GPU or not: a cache belongs on local disk either way, and a job
# writes its own HDF5 alone. /tmp is node-local and volatile, which is what a cache should be.
export HDF5_USE_FILE_LOCKING=FALSE
export CUDA_CACHE_PATH=/tmp/$USER/nvcache
export CUPY_CACHE_DIR=/tmp/$USER/cupycache
mkdir -p "$CUDA_CACHE_PATH" "$CUPY_CACHE_DIR"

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

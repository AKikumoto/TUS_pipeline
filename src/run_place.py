#!/usr/bin/env python3
"""
src/run_place.py
One navigation folder per subject: what a session day needs to put the transducer on a head.

Writes ``derivatives/navigation/sub-<ID>/tus/`` for every subject named: a copy of the T1 the
placements were planned on, the Brainsight trajectory of each placement the
subject's ``ADOPTED.tsv`` names, and a ``README.md`` with the TPO depth, pad,
free-field ISPPA, MI, temperature rise and standoff of each. Copies, not links,
so the folder can be carried whole to the session computer (PI, 2026-12-08:
Brainsight only, one folder per subject).

Split out of run_status.py on 2026-12-23 (PI), so that each script has one job
and the two pipelines carry the same two names: ``run_status.py`` writes the
pages and the experiment's table, ``run_place.py`` writes the navigation folder,
in this package and in the TI one alike. Both read the same placements through
``configs.resolve_selection``; neither recomputes anything.

**Only the adopted candidate is placed.** The first three vertices of a sweep's
own order are run to the end (PI, 2026-12-23), so a thermal summary no longer
says which one is kept, and the subject's ``ADOPTED.tsv`` does. A target,
side and protocol with several candidates and no row there gets no trajectory,
and ``README.md`` names it as waiting for a choice; one with a single vertex is
placed as before. The pages and the table ``run_status.py`` writes still carry
every candidate: they are the comparison the choice is made from.

Usage:
    python run_place.py --config <project>/analysis/configs/pipeline_TUS.yaml
    python run_place.py --sub-list-dir SUB_LIST_UMD --sub sub-S03
    python run_place.py --sub-list-dir SUB_LIST_UMD --sub-list subjects.txt

The neuronavigation project itself is **not** built here. It is built last, on
the drive the session computer reads, after the subject folder has been copied
there: a Brainsight project records the absolute path of every file it reads, so
one built in the subject folder opens nowhere else (README_TUS.md).
"""

import argparse
import sys
from pathlib import Path

_SRC_DIR = str(Path(__file__).resolve().parent)
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

from configs import resolve_selection
from navigation import write_navigation_folders
from reports import collect_adopted_rows


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description=__doc__.split("\n\n")[1],
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--config", metavar="FILE", default=None,
                   help="An experiment's pipeline YAML: its subject folder, subjects, targets, sides and "
                        "protocol.")
    p.add_argument("--station", metavar="FILE", default=None,
                   help="Station YAML. Default: the one config/sites/THIS_STATION names.")
    p.add_argument("--sub-list-dir", metavar="DIR", default=None,
                   help="Subject folder, relative to the station's data_root or absolute. "
                        "Default: the pipeline YAML's; required without --config.")
    grp = p.add_mutually_exclusive_group()
    grp.add_argument("--sub", action="append", metavar="SUB_ID",
                     help="Subject ID; repeat for several. Without --config.")
    grp.add_argument("--sub-list", metavar="FILE",
                     help="Text file with one subject ID per line (# comments ignored).")
    args = p.parse_args()
    if not args.config and not (args.sub_list_dir and (args.sub or args.sub_list)):
        p.error("give --config, or --sub-list-dir with --sub or --sub-list")
    if args.config and (args.sub or args.sub_list):
        p.error("--sub and --sub-list are for a run without --config; "
                "a pipeline YAML names its own subjects")
    return args


def main() -> None:
    args = parse_args()

    data_dir, subjects, tx_cfg, bb_yaml, _keep = resolve_selection(
        args.config, args.station, args.sub, args.sub_list, args.sub_list_dir)

    rows = collect_adopted_rows(data_dir, subjects, tx_cfg, bb_yaml)
    print(f"Rows      : {len(rows)} placement(s) of {len(subjects)} subject(s)")
    folders = write_navigation_folders(rows, data_dir)
    for nav in folders:
        print(f"Navigation: {nav}")
    if not folders:
        print("Navigation: none written; no placement of these subjects has a thermal summary")


if __name__ == "__main__":
    main()

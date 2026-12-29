#!/usr/bin/env python3
"""
src/run_status.py
Adopted placements: one page per subject, target and protocol, and one table per experiment.

Every value is read from the pipeline's own outputs (depth report, Brainsight
export, acoustic h5, thermal h5, TPO summary), for each placement and protocol
that has a thermal summary: the TPO focal depth, the pad, the entry geometry,
the focus metrics, the derating and the free-field ISPPA, the temperature rise
and the standoff tripwire. Open them before an experiment day; rerun after any
thermal run.

Usage:
    python run_status.py --config <project>/analysis/configs/pipeline_TUS.yaml
    python run_status.py --sub-list-dir SUB_LIST_UMD --sub sub-S03 --sub sub-S01
    python run_status.py --sub-list-dir SUB_LIST_UMD --sub-list subjects.txt

Outputs:
    derivatives/tus-pipeline/{sub}/reports/{target}/{protocol}/{sub}_{target}_{stim}.md and .html
        One page per subject, target and protocol, for every protocol of the
        subjects named: both sides' rows, their QC figures, the sweep record
    The navigation folder is run_place.py's.
    With --config, in --out (default: the pipeline YAML's ../derivatives/tus/):
        ADOPTED_PLACEMENTS.md and .html   the placements the YAML names, by target,
                                          subjects side by side, linking each page
        ADOPTED_PLACEMENTS.csv            the same rows, every field

The HTML is rendered by Quarto, images embedded; without Quarto on PATH only
the markdown is written.
"""

import argparse
import sys
from pathlib import Path

_SRC_DIR = str(Path(__file__).resolve().parent)
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

from configs import resolve_selection
from reports import (
    collect_adopted_rows,
    render_markdown_html,
    write_adopted_experiment,
    write_adopted_pages,
)


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description=__doc__.split("\n\n")[1],
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--config", metavar="FILE", default=None,
                   help="An experiment's pipeline YAML: its subject folder, subjects, targets, sides and "
                        "protocol. Writes the experiment's table besides the pages.")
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
    p.add_argument("--out", metavar="DIR", default=None,
                   help="Folder of the experiment's table, with --config. "
                        "Default: the pipeline YAML's ../derivatives/tus/.")
    args = p.parse_args()
    if not args.config and not (args.sub_list_dir and (args.sub or args.sub_list)):
        p.error("give --config, or --sub-list-dir with --sub or --sub-list")
    if args.config and (args.sub or args.sub_list):
        p.error("--sub and --sub-list are for a run without --config; "
                "a pipeline YAML names its own subjects")
    return args


def main() -> None:
    args = parse_args()

    data_dir, subjects, tx_cfg, bb_yaml, keep = resolve_selection(
        args.config, args.station, args.sub, args.sub_list, args.sub_list_dir)

    # Every adopted placement of these subjects, one page per subject, target and protocol
    rows = collect_adopted_rows(data_dir, subjects, tx_cfg, bb_yaml)
    pages = write_adopted_pages(rows)
    n_html = sum(render_markdown_html(page) is not None for page in pages)
    print(f"Rows      : {len(rows)} adopted placements of {len(subjects)} subject(s)")
    print(f"Pages     : {len(pages)}, {n_html} as HTML" + ("" if n_html else " (Quarto not found)"))
    for page in pages:
        print(f"            {page}")
    # The experiment's table, from the placements its pipeline YAML names
    if args.config:
        out = Path(args.out) if args.out else Path(args.config).resolve().parent.parent / "derivatives" / "tus"
        md, csv_path = write_adopted_experiment(rows, keep, out, f"`{Path(args.config).name}`")
        render_markdown_html(md)
        print(f"Experiment: {md}")
        print(f"CSV       : {csv_path}")


if __name__ == "__main__":
    main()

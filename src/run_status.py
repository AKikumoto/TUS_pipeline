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
    python run_status.py --site config/sites/site_UMD_AK.yaml --sub sub-S03 --sub sub-S01
    python run_status.py --site config/sites/site_UMD_AK.yaml --sub-list subjects.txt

Outputs:
    {sub}/figures/{target}/{protocol}/{sub}_{target}_{stim}.md and .html
        One page per subject, target and protocol, for every protocol of the
        subjects named: both sides' rows, their QC figures, the sweep record
    {sub}/navigation/
        What neuronavigation needs, one folder per subject, copies: the T1, each
        adopted placement's Brainsight trajectory, and README.md with the TPO
        depth, pad, free-field ISPPA, MI, temperature rise and standoff.
        A PROTOCOLS.tsv in the subject folder (target, protocol, project,
        navigation) leaves out the pairs it marks no and names each project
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

from utils import (
    collect_adopted_rows,
    load_babelbrain_tx_yaml,
    load_site_config,
    parse_sub_list,
    read_pipeline_selection,
    render_markdown_html,
    resolve_data_dir,
    write_adopted_experiment,
    write_adopted_pages,
    write_navigation_folders,
)


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description=__doc__.split("\n\n")[1],
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--config", metavar="FILE", default=None,
                   help="An experiment's pipeline YAML: its site, subjects, targets, sides and "
                        "protocol. Writes the experiment's table besides the pages.")
    p.add_argument("--site", metavar="FILE", default=None,
                   help="Site config YAML. Required without --config; overrides the YAML's.")
    p.add_argument("--sub-list-dir", metavar="DIR", default=None,
                   help="Subject folder, relative to the site's data_root or absolute. "
                        "Default: the pipeline YAML's, else the site YAML's sub_list_dir.")
    grp = p.add_mutually_exclusive_group()
    grp.add_argument("--sub", action="append", metavar="SUB_ID",
                     help="Subject ID; repeat for several. Without --config.")
    grp.add_argument("--sub-list", metavar="FILE",
                     help="Text file with one subject ID per line (# comments ignored).")
    p.add_argument("--out", metavar="DIR", default=None,
                   help="Folder of the experiment's table, with --config. "
                        "Default: the pipeline YAML's ../derivatives/tus/.")
    args = p.parse_args()
    if not args.config and not (args.site and (args.sub or args.sub_list)):
        p.error("give --config, or --site with --sub or --sub-list")
    return args


def main() -> None:
    args = parse_args()

    # The site, subject folder and subjects: from the pipeline YAML, or from the flags
    keep, sub_list_dir = None, None
    if args.config:
        site_yaml, sub_list_dir, keep = read_pipeline_selection(args.config)
        subjects = sorted({k[0] for k in keep})
    else:
        subjects = args.sub if args.sub else parse_sub_list(Path(args.sub_list).resolve())
    if args.site:
        site_yaml = Path(args.site).expanduser().resolve()
    cfg = load_site_config(str(site_yaml))
    if args.sub_list_dir or sub_list_dir:
        cfg["sub_list_dir"] = str(Path(args.sub_list_dir or sub_list_dir).expanduser())
    data_dir = resolve_data_dir(cfg)

    # BabelBrain's transducer YAML, which the standoff check reads
    bb_dir = Path(cfg["babelbrain_dir"]).expanduser().resolve()
    if str(bb_dir) not in sys.path:
        sys.path.insert(0, str(bb_dir))
    tx_cfg = cfg["transducer_cfg"]
    bb_yaml = load_babelbrain_tx_yaml(bb_dir, tx_cfg["babelbrain_id"])

    # Every adopted placement of these subjects, one page per subject, target and protocol
    rows = collect_adopted_rows(data_dir, subjects, tx_cfg, bb_yaml)
    pages = write_adopted_pages(rows)
    n_html = sum(render_markdown_html(page) is not None for page in pages)
    print(f"Rows      : {len(rows)} adopted placements of {len(subjects)} subject(s)")
    print(f"Pages     : {len(pages)}, {n_html} as HTML" + ("" if n_html else " (Quarto not found)"))
    for page in pages:
        print(f"            {page}")
    for nav in write_navigation_folders(rows):
        print(f"Navigation: {nav}")

    # The experiment's table, from the placements its pipeline YAML names
    if args.config:
        out = Path(args.out) if args.out else Path(args.config).resolve().parent.parent / "derivatives" / "tus"
        md, csv_path = write_adopted_experiment(rows, keep, out, f"`{Path(args.config).name}`")
        render_markdown_html(md)
        print(f"Experiment: {md}")
        print(f"CSV       : {csv_path}")


if __name__ == "__main__":
    main()

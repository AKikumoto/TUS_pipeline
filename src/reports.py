"""
src/reports.py
Adopted-placement pages, acoustic summaries and their HTML.

Split from utils.py on 2026-12-20; the function bodies are unchanged.
"""

import math
import os
import re
import shutil
import subprocess
from pathlib import Path

from configs import _BASELINE_TEMPERATURE_C, _adopted_number, fig_dir_for, normalise_sub_id, resolve_sub_dirs
from plantus import find_plantus_target_folder, focal_depth_mm, list_plantus_vertices, read_depth_report
from registration import find_roi_mask
from scoring import _acoustic_metrics, _read_acoustic, score_candidate, standoff_check_BB


#: Columns of ``ADOPTED_PLACEMENTS.csv``, in order. Used in: run_status.py.
_ADOPTED_FIELDS = ["subject", "target", "side", "vtx", "adopted", "entry", "elev_deg", "azim_deg", "path_mm",
                   "aim_deg", "skin_skull_deg", "tpo_mm", "pad_mm", "skin_to_target_mm", "verdict",
                   "I_at_target", "inside", "offset_mm", "lobe_mm3", "coverage", "efficiency",
                   "gm_efficiency", "csf_fraction", "standoff_diff_mm", "standoff_ok", "stim", "protocol", "insitu_isppa",
                   "derating_dB", "freefield_isppa", "freefield_ispta", "dT_brain", "dT_skin",
                   "dT_skull", "cem43_brain", "MI", "acoustic_date", "thermal_date", "note"]

#: Legend under every adopted-placement table. Used in: run_status.py.
_ADOPTED_LEGEND = [
    "- TPO: focal depth dialled into the TPO (PlanTUS focal distance, pad included); "
    "verdict against the calibrated 60-120 mm range",
    "- standoff: simulated minus planned exit-plane-to-skin distance, mm; flagged beyond 5 mm",
    "- FF ISPPA: free-field ISPPA the TPO needs for the planned in-situ value, W/cm2",
    "- eff: share of the focal lobe on the target mask; GM eff: the same on the mask's gray "
    "matter only; CSF: share of the lobe in CSF",
    "- dT: peak temperature rise in skull, degrees C; MI: mechanical index",
    "- Every value is read from the pipeline's own outputs (depth report, Brainsight export, "
    "acoustic h5, thermal h5, TPO summary); definitions in `config/basics/simulation_metrics.md`",
    ""]


def collect_adopted_rows(data_dir, sub_ids, tx_cfg, bb_tx_yaml):
    """One row per candidate run to the end and protocol, read from saved outputs only.

    A row is a placement that has a ``*-ThermalField_{stim}_Summary.csv``.
    Until 2026-12-23 that was also what adopted meant; the first three
    candidates are now run to the end, so the subject's ``ADOPTED.tsv``
    (columns target, protocol, side, chosen, date) says which one is kept, and
    each row carries ``adopted``: ``yes`` for the vertex the file names,
    ``no`` for another candidate of a pair it names, empty where the pair has
    no row there. ``side`` is read with or without its underscore. This is
    the only reader of that file in the package. A
    placement run with several protocols has one row per protocol; ``stim``
    names the protocol's YAML, as in the file names. Every column is
    read from files the pipeline already wrote: the depth report (TPO setting,
    pad), the Brainsight export (entry geometry), the acoustic h5
    (:func:`score_candidate`, :func:`standoff_check_BB`), the thermal h5
    (protocol, temperatures, CEM43, MI) and the TPO summary (derating,
    free-field ISPPA). Nothing is recomputed from the settings.

    Placements whose files are incomplete (a thermal run in progress, a target
    folder that no longer resolves) are listed with what is available and a
    ``note``. The ``standoff`` column is the tripwire of
    :func:`standoff_check_BB`; anything beyond its tolerance is flagged. Each
    row also carries ``dirs`` (the subject's :class:`configs.SubjectDirs`) and
    ``plantus_folder``, which the pages and the navigation folder use
    and the CSV leaves out.

    Used in: run_status.py, run_place.py.

    Returns
    -------
    list of dict
        One dict per row, keyed as :data:`_ADOPTED_FIELDS`.
    """
    import csv                                                    # noqa: PLC0415
    from datetime import datetime                                 # noqa: PLC0415
    import numpy as np                                            # noqa: PLC0415
    from BabelViscoFDTD.H5pySimple import ReadFromH5py            # noqa: PLC0415

    data_dir = Path(data_dir)
    rows = []
    for sub in sub_ids:
        sub_full, sub_bare = normalise_sub_id(sub)
        dirs = resolve_sub_dirs(data_dir, sub)
        m2m = dirs.m2m

        # Which candidate the subject's ADOPTED.tsv names, per target, protocol and side
        chosen = {}
        adopted_path = dirs.tus / "ADOPTED.tsv"
        if adopted_path.is_file():
            for line in adopted_path.read_text(encoding="utf-8").splitlines():
                f = [c.strip() for c in line.split("\t")]
                if line.startswith("#") or len(f) < 4 or f[0] == "target":
                    continue
                chosen[(f[0], f[1], f[2].lstrip("_"))] = f[3]
        for csv_path in sorted(m2m.glob("*-ThermalField_*_Summary.csv")):
            m = re.match(rf"{re.escape(sub_full)}_(.+)-([LR])_target_vtx(\d+)_(.+)_DataForSim-ThermalField_(.+)_Summary\.csv$",
                         csv_path.name)
            if not m:
                continue
            target, s, vtx = m.group(1), m.group(2), int(m.group(3))
            row = {"subject": sub_full, "target": target, "side": s, "vtx": vtx,
                   "stim": m.group(5), "note": "", "dirs": dirs}
            pick = chosen.get((target, row["stim"], s))
            row["adopted"] = "" if pick is None else ("yes" if pick == str(vtx) else "no")
            h5 = m2m / (csv_path.name.split("-ThermalField_")[0] + ".h5")
            allcomb = m2m / csv_path.name.replace("_Summary.csv", "_AllCombinations.h5")
            try:
                folder = find_plantus_target_folder(m2m, sub_full, target, f"_{s}")
            except SystemExit:
                row["note"] = "PlanTUS folder not found"
                rows.append(row)
                continue
            row["plantus_folder"] = str(folder)
            geo = {r["vtx"]: r for r in list_plantus_vertices(folder, print_table=False)}.get(vtx, {})
            row.update(entry=geo.get("side"), elev_deg=geo.get("elev_deg"), azim_deg=geo.get("azim_deg"),
                       path_mm=geo.get("path_mm"), aim_deg=geo.get("angle_deg"),
                       skin_skull_deg=geo.get("skin_skull_deg"))
            try:
                rep = read_depth_report(folder, vtx=vtx)
                depth, verdict = focal_depth_mm(folder, vtx, tx_cfg)
                row.update(tpo_mm=depth, verdict=verdict,
                           pad_mm=float(rep.get("additional_offset_mm_assumed", 0.0)),
                           skin_to_target_mm=rep.get("skin_to_target_mm"))
            except (FileNotFoundError, ValueError) as e:
                row["note"] += f"depth report: {e}; "
            if h5.is_file():
                sc = score_candidate(h5, find_roi_mask(folder))
                row.update(I_at_target=sc["I_at_target"], inside=sc["target_inside"],
                           offset_mm=sc["offset_mm"], lobe_mm3=sc["lobe_mm3"],
                           coverage=sc["coverage"], efficiency=sc["efficiency"],
                           gm_efficiency=sc["gm_efficiency"], csf_fraction=sc["csf_fraction"])
                so = standoff_check_BB(h5, folder, vtx, bb_tx_yaml, strict=False)
                row.update(standoff_diff_mm=so["diff_mm"],
                           standoff_ok=abs(so["diff_mm"]) <= so["tol_mm"])
                row["acoustic_date"] = datetime.fromtimestamp(h5.stat().st_mtime).date().isoformat()
            else:
                row["note"] += "acoustic h5 missing; "
            srow = next(iter(csv.DictReader(open(csv_path))), {})
            row.update(insitu_isppa=srow.get("planned_insitu_isppa_w_cm2"),
                       derating_dB=srow.get("derating_dB"),
                       freefield_isppa=srow.get("required_freefield_isppa_w_cm2"),
                       freefield_ispta=srow.get("required_freefield_ispta_w_cm2"))
            if allcomb.is_file():
                th = ReadFromH5py(str(allcomb))
                combos = list(th["AllData"]) if "AllData" in th else [th]
                cd = combos[0]
                g = lambda k, d=cd: float(np.asarray(d[k]).ravel()[0])          # noqa: E731
                mat = np.array(th["MaterialMap"])
                T = np.array(cd.get("TempEndFUS", th.get("TempEndFUS")))
                base = g("BaselineTemperature") if "BaselineTemperature" in cd else _BASELINE_TEMPERATURE_C
                row.update(protocol=f"DC {g('DutyCycle'):.2f}, PRF {g('PRF'):.0f} Hz, "
                                    f"{g('DurationUS'):g} s on / {g('DurationOff'):g} s off x {g('Repetitions'):.0f}",
                           dT_brain=float(T[mat == 4].max()) - base,
                           dT_skin=float(T[mat == 1].max()) - base,
                           dT_skull=float(T[(mat == 2) | (mat == 3)].max()) - base,
                           cem43_brain=float(np.asarray(cd.get("CEMBrain", th.get("CEMBrain", np.nan))).ravel()[0]),
                           MI=g("MI") if "MI" in cd else float("nan"),
                           thermal_date=datetime.fromtimestamp(allcomb.stat().st_mtime).date().isoformat())
            else:
                row["note"] += "thermal h5 missing; "
            rows.append(row)
    return rows


def _adopted_cells(r):
    """The markdown cells of one adopted-placement row, keyed by column name."""
    so = r.get("standoff_diff_mm")
    eff, gm_eff, csf = r.get("efficiency"), r.get("gm_efficiency"), r.get("csf_fraction")
    return {
        "subject": r["subject"], "target": r["target"], "S": r["side"], "vtx": str(r["vtx"]),
        "entry": (f"{r.get('entry') or '?'} {_adopted_number(r.get('elev_deg'), '.0f')}/"
                  f"{_adopted_number(r.get('azim_deg'), '.0f')}" if r.get("entry") else ""),
        "TPO mm (pad)": (f"{_adopted_number(r.get('tpo_mm'), '.1f')} ({_adopted_number(r.get('pad_mm'), '.0f')})"
                         if r.get("tpo_mm") is not None else ""),
        "verdict": str(r.get("verdict") or ""),
        "I@target": _adopted_number(r.get("I_at_target"), ".2f"),
        "inside": "" if r.get("inside") is None else ("yes" if r["inside"] else "**no**"),
        "eff": _adopted_number(100 * eff, ".0f") + "%" if eff is not None else "",
        "GM eff": _adopted_number(100 * gm_eff, ".0f") + "%" if gm_eff is not None else "",
        "CSF": _adopted_number(100 * csf, ".0f") + "%" if csf is not None else "",
        "standoff": "" if so is None else (f"{so:+.1f}" + ("" if r.get("standoff_ok") else " **FAIL**")),
        "stim": r.get("stim", ""),
        "protocol": str(r.get("protocol") or ""),
        "derating dB": _adopted_number(r.get("derating_dB"), ".1f"),
        "FF ISPPA (in-situ)": (f"{_adopted_number(r.get('freefield_isppa'), '.0f')} "
                               f"({_adopted_number(r.get('insitu_isppa'), '.0f')})"
                               if r.get("freefield_isppa") not in (None, "") else ""),
        "dT skull": _adopted_number(r.get("dT_skull"), ".2f"), "MI": _adopted_number(r.get("MI"), ".2f"),
        "page": r.get("page", ""),
        "note": r.get("note", "").strip("; "),
    }


def _adopted_table(cols, rows):
    """A markdown table of adopted-placement rows, one line each."""
    out = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    return out + ["| " + " | ".join(_adopted_cells(r)[c] for c in cols) + " |" for r in rows]


def adopted_page_path(tus_dir, sub_full, target, stim):
    """The page of one subject, target and protocol, beside its thermal QC figures.

    Used in: run_status.py.
    """
    return fig_dir_for(tus_dir, target, stim) / f"{sub_full}_{target}_{stim}.md"


def write_adopted_pages(rows):
    """One markdown page per subject, target and protocol, with both sides' rows and QC figures.

    The page sits in ``reports/{target}/{protocol}/`` (:func:`fig_dir_for`),
    beside the thermal QC figures, so a target or protocol added later adds a
    page and leaves the others alone. Each side shows the figures step 5
    saved, where they exist (thermal QC, acoustic QC, 3-D placement,
    orthogonal acoustic view), and links the sweep record
    (``VERTICES_EXPLORED.md``). Paths are relative to the page, so
    :func:`render_markdown_html` can embed the images.

    Used in: run_status.py.

    Returns
    -------
    list of Path
        The pages written.
    """
    from datetime import date                                     # noqa: PLC0415

    cols = ["S", "vtx", "entry", "TPO mm (pad)", "verdict", "I@target", "inside", "eff", "GM eff", "CSF",
            "standoff", "derating dB", "FF ISPPA (in-situ)", "dT skull", "MI", "note"]
    pages = []
    for sub, target, stim in sorted({(r["subject"], r["target"], r["stim"]) for r in rows}):
        p_rows = sorted([r for r in rows if (r["subject"], r["target"], r["stim"]) == (sub, target, stim)],
                        key=lambda r: r["side"])
        page = adopted_page_path(p_rows[0]["dirs"].tus, sub, target, stim)
        md = ["---", f'title: "{sub} {target} {stim}"', f"date: {date.today().isoformat()}", "---", "",
              f"Protocol: {p_rows[0].get('protocol') or 'n/a'}. Written by `run_status.py`.", ""]
        md += _ADOPTED_LEGEND + _adopted_table(cols, p_rows) + [""]

        # One section per side: its saved figures, then its sweep record
        for r in p_rows:
            run_id = f"{sub}_{target}-{r['side']}_target_vtx{r['vtx']}"
            figs = (sorted(page.parent.glob(f"{run_id}_*thermal_qc.png"))
                    + sorted(page.parent.parent.glob(f"{run_id}_acoustic_qc.png"))
                    + sorted(page.parent.parent.glob(f"{run_id}_plantus_placement_3d.png"))
                    + sorted(page.parent.parent.glob(f"{run_id}_*_ortho_*.png")))
            md += [f"## {r['side']}, vtx {r['vtx']}", ""]
            md += [f"![{f.stem.removeprefix(run_id + '_')}]({os.path.relpath(f, page.parent)})\n" for f in figs]
            if r.get("plantus_folder"):
                sweep = os.path.relpath(Path(r["plantus_folder"]) / "VERTICES_EXPLORED.md", page.parent)
                md += [f"Sweep record: [VERTICES_EXPLORED.md]({sweep})", ""]
        page.write_text("\n".join(md), encoding="utf-8")
        pages.append(page)
    return pages


def write_adopted_experiment(rows, keep, out_dir, source):
    """One experiment's adopted placements: a CSV and a page by target that links each row's page.

    Keeps the rows *keep* names (:func:`read_pipeline_selection`; a None
    ``stim`` keeps every protocol) and lists the placements it names that have
    no thermal summary yet. Writes ``ADOPTED_PLACEMENTS.csv`` (every field) and
    ``ADOPTED_PLACEMENTS.md`` in *out_dir*: per target, subjects side by side,
    with the derating and free-field ranges and a link to each row's page
    (:func:`write_adopted_pages`), its HTML once rendered. *source* names the
    pipeline YAML in the page's text.

    Used in: run_status.py.

    Returns
    -------
    md_path, csv_path : Path
    """
    import csv                                                    # noqa: PLC0415
    from datetime import date                                     # noqa: PLC0415
    import numpy as np                                            # noqa: PLC0415

    # Keep the named rows; list the named placements with no row
    out_dir = Path(out_dir).resolve()
    named = set(keep)
    e_rows = [dict(r) for r in rows if {(r["subject"], r["target"], r["side"], r["stim"]),
                                        (r["subject"], r["target"], r["side"], None)} & named]
    found = {(r["subject"], r["target"], r["side"], s) for r in e_rows for s in (r["stim"], None)}
    missing = [k for k in keep if k not in found]

    # Link each row to its page, the HTML once it exists
    for r in e_rows:
        page = adopted_page_path(r["dirs"].tus, r["subject"], r["target"], r["stim"])
        page = page.with_suffix(".html") if page.with_suffix(".html").is_file() else page
        r["page"] = f"[{page.suffix[1:]}]({os.path.relpath(page.resolve(), out_dir)})"

    out_dir.mkdir(parents=True, exist_ok=True)
    csv_out = out_dir / "ADOPTED_PLACEMENTS.csv"
    with open(csv_out, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=_ADOPTED_FIELDS, extrasaction="ignore")
        w.writeheader()
        w.writerows({k: r.get(k, "") for k in _ADOPTED_FIELDS} for r in e_rows)

    # Per target: the table, then the ranges the TPO must cover
    cols = ["subject", "S", "vtx", "stim", "entry", "TPO mm (pad)", "verdict", "I@target", "eff", "GM eff", "CSF",
            "derating dB", "FF ISPPA (in-situ)", "dT skull", "MI", "page", "note"]
    md = ["---", 'title: "Adopted placements by target"', f"date: {date.today().isoformat()}", "---", "",
          f"The placements {source} names that have a thermal summary, subjects side by side. "
          "Written by `run_status.py`.", ""] + _ADOPTED_LEGEND
    for target in sorted({r["target"] for r in e_rows}):
        t_rows = sorted([r for r in e_rows if r["target"] == target],
                        key=lambda r: (r["subject"], r["side"], r["stim"]))
        protocols = sorted({r["protocol"] for r in t_rows if r.get("protocol")})
        md += [f"## {target}", "", f"protocol: {'; '.join(protocols) or 'n/a'}", ""]
        md += _adopted_table(cols, t_rows)
        der = [float(r["derating_dB"]) for r in t_rows if r.get("derating_dB") not in (None, "")]
        ff = [float(r["freefield_isppa"]) for r in t_rows if r.get("freefield_isppa") not in (None, "")]
        if der:
            md += ["", f"{len(t_rows)} rows; derating median {np.median(der):.1f} dB "
                       f"({min(der):.1f} to {max(der):.1f}); free-field ISPPA for the planned in-situ "
                       f"value {min(ff):.0f} to {max(ff):.0f} W/cm2"]
        md.append("")
    if missing:
        md += ["## No thermal summary yet", ""]
        md += [f"- {s} {t} {side} {stim or ''}".rstrip() for s, t, side, stim in missing] + [""]
    md_out = out_dir / "ADOPTED_PLACEMENTS.md"
    md_out.write_text("\n".join(md), encoding="utf-8")
    return md_out, csv_out


def render_markdown_html(md_path):
    """Render a markdown page with Quarto to one self-contained HTML beside it.

    The images are embedded, so the HTML can be moved or sent alone. Returns
    the HTML's path, or None when Quarto is not on PATH and the markdown stays.

    Used in: run_status.py.
    """
    quarto = shutil.which("quarto")
    if quarto is None:
        return None
    md_path = Path(md_path)
    subprocess.run([quarto, "render", md_path.name, "--to", "html", "-M", "embed-resources:true"],
                   cwd=md_path.parent, check=True, capture_output=True, text=True)
    return md_path.with_suffix(".html")


# Row colours of the acoustic summary
_GREEN  = '#4caf50'
_ORANGE = '#ff9800'
_RED    = '#f44336'
_WHITE  = '#ffffff'

# "How to read these rows", saved inside every summary HTML. Definitions
# travel inside the file, not as a link to one: the HTML gets moved (attached
# to mail, dropped in a report folder, opened on another machine) and an
# absolute file:// path into the repo breaks the moment it leaves this
# filesystem. Collapsed by default so the table stays the first thing seen.
_ACOUSTIC_SUMMARY_DEFS = [
    ('main lobe',
     'the <b>largest</b> connected component above &minus;3&nbsp;dB, '
     'matching BabelBrain. Not the component holding the maximum &mdash; '
     'that reads a small distal hotspot as the focus whenever one '
     'marginally outpeaks the true lobe.'),
    ('&asymp;GUI rows',
     'thresholded from the brain <b>maximum</b>, reproducing the '
     'BabelBrain GUI so the two can be compared.'),
    ('focal peak outlier',
     'brain maximum over the 99.99th percentile of in-brain intensity. '
     '<b>&ge;&nbsp;1.5 means a single voxel &mdash; typically a '
     'reflection at a bone/brain interface &mdash; outpeaks the focus, '
     'and the &asymp;GUI rows are meaningless.</b> Read the '
     'outlier-resistant rows instead; they threshold from the percentile. '
     'Measured 1.15&ndash;1.23 where the peak is the focus, '
     '1.9&ndash;2.8 where it is an artefact.'),
    ('FLHM centroid &rarr; target',
     'a <b>targeting error</b>: where the focus centre is, not how much '
     'of the structure is exposed. A large structure can be well covered '
     'with the centroid far off, and a small one poorly covered with it '
     'close.'),
    ('I at target',
     'intensity at the target voxel over the brain maximum. A '
     '<i>point</i> measure &mdash; a placement can reach 0.95 here while '
     'covering a quarter of what its geometry allows.'),
    ('&minus;3 dB lobe axial length',
     "the axial selectivity. Compare with the transducer's calibrated "
     'axial FLHM (DPX-500 at a 100&nbsp;mm setting: 55&nbsp;mm). Longer '
     'means the skull has smeared the focus.'),
    ('FLHM volume',
     'large is not good &mdash; it means the focus is not tight. A small '
     'volume with a low main-lobe percentage means a fragmented field.'),
]
_ACOUSTIC_SUMMARY_FOOTER = (
    '<details style="color:#9e9e9e;font:12px/1.5 sans-serif;'
    'margin-top:18px;max-width:820px">'
    '<summary style="cursor:pointer;color:#64b5f6">'
    'How to read these rows</summary>'
    '<dl>' + ''.join(
        f'<dt style="color:#e0e0e0;font-weight:600;margin-top:8px">{k}</dt>'
        f'<dd style="margin:2px 0 0 16px">{v}</dd>' for k, v in _ACOUSTIC_SUMMARY_DEFS)
    + '</dl>'
    '<p>Volumetric exposure &mdash; ROI coverage, its ceiling '
    '<code>min(1, FLHM/ROI)</code>, efficiency, its gray-matter-only form and off-target fraction '
    '&mdash; is reported by <code>run_sweep.py</code>, not here. '
    'Coverage is read against its ceiling, never against 100&nbsp;%: a '
    'single-element transducer cannot cover a structure larger than its '
    'focus.</p>'
    '<p>Full definitions: '
    '<code>scripts/TUS/config/basics/simulation_metrics.md</code></p>'
    '</details>'
)


def _traffic_light(v, green, orange, higher_is_better=True):
    """Row colour: green past the first bound, orange past the second, else red; white for NaN."""
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return _WHITE
    if higher_is_better:
        return _GREEN if v >= green else (_ORANGE if v >= orange else _RED)
    return _GREEN if v < green else (_ORANGE if v < orange else _RED)


def _html_table(title, rows):
    """Two-column dark HTML table of ``(label, value[, colour])`` rows, for the acoustic summary."""
    hdr = (
        f'<table style="border-collapse:collapse;font-family:monospace;font-size:13px;">'
        f'<tr><th colspan="2" style="background:#2a2a2a;color:#aaddff;'
        f'padding:6px 12px;text-align:left;">{title}</th></tr>'
    )
    body = ''
    for i, row in enumerate(rows):
        k, v = row[0], row[1]
        vc = row[2] if len(row) > 2 else _WHITE
        bg = '#1e1e1e' if i % 2 == 0 else '#2a2a2a'
        body += (f'<tr>'
                 f'<td style="padding:4px 12px;color:#ccc;background:{bg};">{k}</td>'
                 f'<td style="padding:4px 12px;color:{vc};background:{bg};">{v}</td>'
                 f'</tr>')
    return hdr + body + '</table>'


def summarise_acoustic_BB(acoustic_file, fig_dir=None, standoff=None):
    """Summarise a step-5b acoustic h5: geometry, tissues, peaks and focal lobe.

    Targeting is judged on where the -3 dB lobe sits and how large it is. Read
    the brain-only rows: the whole-domain maximum sits in bone for deep
    targets. The main lobe is the largest connected component above -3 dB,
    following ``_BabelBaseTx.CalcVolumetricMetrics``; taking the component
    containing the maximum instead reads a reflection hotspot as the focus.
    ``FLHM centroid -> target (brain only)`` reproduces the GUI's "Distance
    target to FLHM center".

    Colour thresholds: peak in brain green >= 0.50, orange 0.25-0.50;
    target I green >= 0.75, orange 0.50-0.75; off-target brain I green < 0.25,
    orange 0.25-0.50; centroid offset green < 5 mm, orange 5-10 mm; axial
    extent red when the target falls outside it. Reference: Brinker et al.
    (2023) Brain Stimulation 16(3):856-871; ISO/TS 63635:2022.

    Used in: step 05 (5b), run_babelbrain.py.

    Parameters
    ----------
    acoustic_file, fig_dir:
        ``*DataForSim.h5`` from step 5b (warns and returns if missing); when
        given, ``{stem}_acoustic_summary.html`` is written there.
    standoff:
        Result of :func:`standoff_check_BB`; adds the planned and simulated
        exit-plane-to-skin rows, red when they disagree.
    """
    from IPython.display import HTML as _HTML, display as _display

    acoustic_file = str(acoustic_file)
    if not os.path.isfile(acoustic_file):
        print('[5b] DataForSim.h5 not found — run Step 5b first.')
        return

    m = _acoustic_metrics(acoustic_file)
    nx, ny, nz = m['shape']
    stp = m['stp']
    ix, iy, iz = m['tgt']
    px, py, pz = m['peak_vox']
    peak_tissue = m['peak_tissue']
    _flhm_centroid_str, _flhm_vol_str, _dist_flhm, _ = m['flhm']
    _flhm_br_centroid_str, _flhm_br_vol_str, _dist_flhm_br, _ = m['flhm_br']
    _flhm_rb_centroid_str, _flhm_rb_vol_str, _dist_flhm_rb, _ = m['flhm_rb']
    _outlier, _inside = m['outlier'], m['inside']

    # rows: (label, value_str, colour)
    rows_grid = [
        ('Grid (vox)',           f'{nx} × {ny} × {nz}',                                          _WHITE),
        ('Spatial step',         f'{stp:.4f} mm',                                                 _WHITE),
        ('Domain size',          f'{nx*stp:.1f} × {ny*stp:.1f} × {nz*stp:.1f} mm',              _WHITE),
        ('Target voxel',         f'[{ix}, {iy}, {iz}]',                                          _WHITE),
        ('Target position',      f'[{ix*stp:.1f}, {iy*stp:.1f}, {iz*stp:.1f}] mm',              _WHITE),
        ('Peak p_amp',           f'{m["p_max"]:.4f} Pa',                                          _WHITE),
        ('Peak focus voxel',     f'[{px}, {py}, {pz}]',                                          _WHITE),
        ('Peak focus position',  f'[{px*stp:.1f}, {py*stp:.1f}, {pz*stp:.1f}] mm',              _WHITE),
        ('Peak focus tissue',
         f'⚠ {peak_tissue}' if peak_tissue != 'Brain' else f'✓ {peak_tissue}',
         _GREEN if peak_tissue == 'Brain' else _ORANGE),
        ('Peak→target dist',     f'{m["dist_to_tgt"]:.1f} mm   ← absolute pressure peak; bone if skull blocks', _WHITE),
        ('Peak I (norm)',         '1.000 (focus)',                                                 _WHITE),
        ('Peak I brain',
         f'{m["peak_brain_I"]:.4f}  (norm)  ← green ≥ 0.50 | orange 0.25–0.50 | red < 0.25',
         _traffic_light(m['peak_brain_I'], 0.50, 0.25)),
        ('Off-target brain I',
         (f'{m["off_brain_I"]:.4f}  (norm)  ← green < 0.25 | orange 0.25–0.50 | red ≥ 0.50'
          if not math.isnan(m['off_brain_I']) else 'n/a'),
         _traffic_light(m['off_brain_I'], 0.25, 0.50, higher_is_better=False)),
        # ── Where the focal lobe sits, and how big it is ──────────────────
        # The centroid says where; the extent says how selective.  Report both:
        # a lobe centred on the target is worthless if it is 90 mm long.
        ('Target I (norm to brain peak)',
         (f'{m["tgt_I_rel"]:.3f}   ← green ≥ 0.75 | orange 0.50–0.75 | red < 0.50'
          if not math.isnan(m['tgt_I_rel']) else 'n/a'),
         _traffic_light(m['tgt_I_rel'], 0.75, 0.50)),
        ('−3 dB lobe axial extent (brain)', m['axial_str'],
         _WHITE if _inside else _RED),
        ('−3 dB lobe lateral width (brain)', m['lat_str'], _WHITE),
        # ── FLHM centroid — matches the BabelBrain GUI exactly ────────────
        # Verified against the GUI on sub-S01 vtx26749: GUI [1.1, 0.3, −0.7],
        # here [1.1, 0.3, −0.8].  Same threshold (−3 dB), same main-lobe rule
        # (largest component), same sign convention.
        #
        # Whole-domain rows are anchored to the global pressure maximum.  When
        # "Peak focus tissue" above is bone, that maximum is in the skull, so
        # these two rows describe the skull hotspot — the GUI restricts to
        # brain, so it is the brain-only rows that correspond to it.
        ('FLHM centroid → target (whole domain)',
         _flhm_centroid_str,
         _traffic_light(_dist_flhm, 5, 10, higher_is_better=False)),
        ('FLHM volume (−3 dB I, whole domain)', _flhm_vol_str,                                   _WHITE),
        # Brain-only FLHM: thresholded against the brain maximum rather than
        # the global one.  This is the row that reproduces the GUI.
        ('FLHM centroid → target (brain only, ≈GUI)',
         _flhm_br_centroid_str,
         _traffic_light(_dist_flhm_br, 5, 10, higher_is_better=False)),
        ('FLHM volume (−3 dB I, brain only)', _flhm_br_vol_str,                                  _WHITE),
        # Same metric with the threshold taken from the 99.99th percentile
        # instead of the maximum.  Identical to the row above when the peak is
        # the focus; the two diverge exactly when a bone/brain reflection has
        # put a single voxel above it, which is when the GUI-matching row stops
        # meaning anything.  Both are shown because only the first is
        # comparable with BabelBrain.
        ('Focal peak outlier (peak / 99.99th pct in brain)',
         (f'{_outlier:.2f}×'
          + ('   ⚠ a lone voxel outpeaks the focus — read the robust rows, '
             'not the ≈GUI ones' if _outlier >= 1.5 else '   (peak is the focus)')),
         _RED if _outlier >= 1.5 else _GREEN),
        ('FLHM centroid → target (brain, outlier-resistant)',
         _flhm_rb_centroid_str,
         _traffic_light(_dist_flhm_rb, 5, 10, higher_is_better=False)),
        ('FLHM volume (−3 dB I, brain, outlier-resistant)', _flhm_rb_vol_str,   _WHITE),
    ]
    if standoff is not None:
        _d = standoff['diff_mm']
        rows_grid += [
            ('Exit plane → skin, planned (gel pad)',
             f'{standoff["planned_mm"]:.1f} mm', _WHITE),
            ('Exit plane → skin, simulated',
             f'{standoff["simulated_mm"]:.1f} mm   (planned {_d:+.1f} mm; more than '
             f'{standoff["tol_mm"]:.0f} mm apart means the field used another pad)',
             _GREEN if abs(_d) <= standoff['tol_mm'] else _RED),
        ]
    rows_tis = [(lbl, f'{cnt:,} vox  ({100*cnt/m["n_vox"]:.1f}%)', _WHITE)
                for lbl, cnt in m['tissue_counts'].items()]

    _ref = (
        '<p style="font-family:monospace;font-size:11px;color:#888;margin-top:6px;">'
        'Colour thresholds: Brinker et al. (2023) <i>Brain Stimulation</i> 16(3):856–871 '
        '(ITRUSST TUS safety consensus); ISO/TS 63635:2022.'
        '</p>'
    )
    _html_body = (
        f'<h4 style="color:#aaddff;font-family:monospace;">Acoustic simulation summary'
        f' — {Path(acoustic_file).name}</h4>'
        + _html_table('Grid & simulation geometry', rows_grid)
        + '<br>'
        + _html_table('Tissue composition (MaterialMap)', rows_tis)
        + _ref
    )

    _display(_HTML(_html_body))

    if fig_dir is not None:
        _fig_dir = Path(fig_dir)
        _fig_dir.mkdir(parents=True, exist_ok=True)
        _stem = Path(acoustic_file).name.replace('_DataForSim.h5', '')
        _html_path = _fig_dir / f'{_stem}_acoustic_summary.html'
        _full_html = (
            '<!doctype html><html><head>'
            '<meta charset="utf-8">'
            '<style>body{background:#121212;margin:16px;}</style>'
            '</head><body>'
            + _html_body
            + _ACOUSTIC_SUMMARY_FOOTER
            + '</body></html>'
        )
        _html_path.write_text(_full_html, encoding='utf-8')
        print(f'[QC] Acoustic summary saved → {_html_path.name}')


def write_tpo_summary_BB(acoustic_file, allcomb_h5, tx_cfg, sub_id_full,
                         target_name, target_side, out_dir=None, display=True):
    """Back-calculate the free-field ISPPA the TPO must deliver, per protocol row.

    The stimulation YAMLs set ``BaseIsppa`` as the in-situ ISPPA; the NeuroFUS
    TPO takes free-field (in-water) ISPPA. The two differ by the skull loss, so
    ``required_freefield_isppa = BaseIsppa / derating_ratio`` with
    ``derating_ratio = (max |p| in brain / max |p| in the water run) ** 2``,
    computed exactly as BabelBrain's "Total losses ratio" (both fields
    z-flipped, brain = ``MaterialMap >= 4``).

    When the transducer YAML carries ``calibration.isppa_w_per_cm2`` (CTX-500
    has it, the UMD DPX-500 does not), the calibrated reference and the
    required/reference factor are added. Exceeding the reference is reported,
    not blocked: the TPO power limit is adjustable, though the vendor calls it
    off-label.

    Writes ``{stem}_Summary.csv`` with one row per DC/PRF/Duration combination.

    Used in: step 05 (5c), run_babelbrain.py.

    Parameters
    ----------
    acoustic_file, allcomb_h5:
        Step-5b skull h5 (its ``*_Water_*`` companion must sit beside it) and
        the step-5c ``*_AllCombinations.h5``.
    tx_cfg : dict
        Transducer config, for the optional calibrated-reference columns.
    sub_id_full, target_name, target_side:
        Naming only.
    out_dir, display:
        CSV directory (defaults beside *allcomb_h5*); also render an HTML table.

    Returns
    -------
    str
        Path to the CSV.
    """
    import csv as _csv
    import numpy as _np
    from BabelViscoFDTD.H5pySimple import ReadFromH5py

    acoustic_file = str(acoustic_file)
    allcomb_h5    = str(allcomb_h5)
    water_file    = acoustic_file.replace('DataForSim.h5', 'Water_DataForSim.h5')

    for _f in (acoustic_file, water_file, allcomb_h5):
        if not os.path.isfile(_f):
            print(f'[TPO] Missing input — skipping summary:\n  {_f}')
            return ''

    # ── derating ratio, matching BabelBrain exactly ───────────────────────
    _ac = _read_acoustic(acoustic_file, skin_first=True)
    p_tis, matmap = _ac.p, _ac.mat
    p_wat = _read_acoustic(water_file, skin_first=True).p

    brain = (matmap >= 4)
    if not brain.any() or p_wat.max() <= 0:
        print('[TPO] No brain voxels or empty water field — skipping summary.')
        return ''
    p_brain = p_tis.copy()
    p_brain[~brain] = 0.0
    ratio    = float((p_brain.max() / p_wat.max()) ** 2)
    ratio_db = float(10.0 * _np.log10(ratio)) if ratio > 0 else float('nan')

    # ── calibrated reference ISPPA (optional) ─────────────────────────────
    _cal     = (tx_cfg or {}).get('calibration') or {}
    _cal_arr = _cal.get('isppa_w_per_cm2')
    if _cal_arr:
        _cal_arr = [float(v) for v in _cal_arr]
        ref_isppa = float(_np.mean(_cal_arr))
        ref_note  = (f'{ref_isppa:.1f} W/cm² '
                     f'(measured {min(_cal_arr):.1f}–{max(_cal_arr):.1f})')
    else:
        ref_isppa = float('nan')
        ref_note  = 'not in transducer YAML'

    # ── protocol table ────────────────────────────────────────────────────
    _th   = ReadFromH5py(allcomb_h5)
    _all  = _th.get('AllData', [])
    _idx  = _np.atleast_2d(_np.asarray(_th.get('Index', [])))

    def _scalar(d, key, fallback):
        if key in d:
            try:
                return float(_np.asarray(d[key]).ravel()[0])
            except (TypeError, ValueError, IndexError):
                pass
        return fallback

    rows = []
    for i, combo in enumerate(_all):
        _row_idx = _idx[i] if i < len(_idx) else [_np.nan] * 5
        DC  = _scalar(combo, 'DutyCycle',  _row_idx[0])
        PRF = _scalar(combo, 'PRF',        _row_idx[1])
        DUR = _scalar(combo, 'DurationUS', _row_idx[2])
        OFF = _scalar(combo, 'DurationOff', _row_idx[3])
        REP = _scalar(combo, 'Repetitions', 1)
        isppa_insitu = _scalar(combo, 'MaxIsppa', _row_idx[4])

        req_isppa = isppa_insitu / ratio
        req_ispta = req_isppa * DC
        factor    = req_isppa / ref_isppa if _np.isfinite(ref_isppa) else float('nan')
        max_insitu_at_ref = (ref_isppa * ratio) if _np.isfinite(ref_isppa) else float('nan')

        rows.append({
            'subject':                        sub_id_full,
            'target':                         f'{target_name}{target_side}',
            'tx':                             tx_cfg.get('name', tx_cfg.get('id', '')),
            'combo':                          i + 1,
            'DC':                             round(DC, 4),
            'PRF_Hz':                         round(PRF, 3),
            'duration_on_s':                  round(DUR, 3),
            'duration_off_s':                 round(OFF, 3),
            'repetitions':                    int(REP) if _np.isfinite(REP) else '',
            'planned_insitu_isppa_w_cm2':     round(isppa_insitu, 4),
            'derating_ratio':                 round(ratio, 6),
            'derating_dB':                    round(ratio_db, 3),
            'required_freefield_isppa_w_cm2': round(req_isppa, 2),
            'required_freefield_ispta_w_cm2': round(req_ispta, 2),
            'calibrated_ref_isppa_w_cm2':     ('' if not _np.isfinite(ref_isppa)
                                               else round(ref_isppa, 2)),
            'factor_vs_calibrated_ref':       ('' if not _np.isfinite(factor)
                                               else round(factor, 3)),
            'exceeds_calibrated_ref':         ('' if not _np.isfinite(factor)
                                               else bool(factor > 1.0)),
            'insitu_isppa_at_ref_w_cm2':      ('' if not _np.isfinite(max_insitu_at_ref)
                                               else round(max_insitu_at_ref, 3)),
        })

    if not rows:
        print('[TPO] No combinations found in the thermal output — skipping summary.')
        return ''

    out_dir  = str(out_dir) if out_dir else os.path.dirname(allcomb_h5)
    csv_path = os.path.join(
        out_dir,
        os.path.basename(allcomb_h5).replace('_AllCombinations.h5', '_Summary.csv'))
    os.makedirs(out_dir, exist_ok=True)
    with open(csv_path, 'w', newline='') as _fh:
        w = _csv.DictWriter(_fh, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)

    print(f'[TPO] Derating ratio {ratio:.6f} ({ratio_db:.2f} dB)   '
          f'calibrated ref ISPPA: {ref_note}')
    for r in rows:
        _flag = ('  ⚠ above calibrated reference — requires raising the TPO power '
                 'limit (vendor calls this off-label)'
                 if r['exceeds_calibrated_ref'] is True else '')
        print(f"[TPO] combo {r['combo']}: in-situ "
              f"{r['planned_insitu_isppa_w_cm2']} W/cm² needs free-field ISPPA "
              f"{r['required_freefield_isppa_w_cm2']} W/cm² "
              f"(ISPTA {r['required_freefield_ispta_w_cm2']}){_flag}")
        if r['insitu_isppa_at_ref_w_cm2'] != '':
            print(f"[TPO]   at the calibrated {r['calibrated_ref_isppa_w_cm2']} W/cm² "
                  f"reference the achievable in-situ ISPPA is "
                  f"{r['insitu_isppa_at_ref_w_cm2']} W/cm²")
    print(f'[TPO] Summary written: {os.path.basename(csv_path)}')

    if display:
        try:
            from IPython.display import HTML as _HTML, display as _display
            _hdr = ''.join(f'<th style="padding:3px 8px;text-align:left">{k}</th>'
                           for k in rows[0].keys())
            _body = ''
            for r in rows:
                _cells = ''
                for k, v in r.items():
                    _bg = ('#ffe0b2' if k == 'exceeds_calibrated_ref' and v is True
                           else '#ffffff')
                    _cells += (f'<td style="padding:3px 8px;background:{_bg}">'
                               f'{v}</td>')
                _body += f'<tr>{_cells}</tr>'
            _display(_HTML(
                f'<div style="overflow-x:auto"><table style="border-collapse:collapse;'
                f'font-size:12px"><tr>{_hdr}</tr>{_body}</table></div>'))
        except ImportError:
            pass

    return csv_path

"""
src/navigation.py
Brainsight trajectories and the per-subject navigation folder.

Split from utils.py on 2026-12-20; the function bodies are unchanged.
"""

import shutil
from pathlib import Path

from configs import _adopted_number, find_t1, normalise_sub_id, stem_for
from plantus import find_plantus_target_folder, get_vtx_coordinates, resolve_vtx


def write_brainsight_txt(
    transducer_mat_path: str | Path,
    entry_las: "np.ndarray",
    target_las: "np.ndarray",
    out_path: str | Path,
    name: str = "TUS_Target",
    coordinate_system: str = "NIfTI:S:Scanner",
    append: bool = False,
    vtx: int | None = None,
) -> None:
    """Write, or append to, a BrainSight-compatible target file.

    Used by: :func:`write_brainsight_for_vtx`.

    Parameters
    ----------
    transducer_mat_path:
        PlanTUS ``*_transducer.txt``, a 4x4 matrix in Scanner/RAS space; only
        the rotation block is used.
    entry_las, target_las:
        Entry (skin) and focus in RAS mm, shape (3,), i.e. the two outputs of
        :func:`get_vtx_coordinates`. The ``_las`` suffix is historical; the
        values must be RAS.
    out_path, name, coordinate_system:
        Output path; label prefix of the rows; header string (default
        ``"NIfTI:S:Scanner"``).
    append:
        Append data rows to an existing file instead of writing header + rows.
    vtx:
        When given, written as a ``# Vertex: N`` header line so step 5 can
        tell which placement the file belongs to.
    """
    import numpy as np

    M = np.loadtxt(transducer_mat_path)
    if M.shape != (4, 4):
        raise ValueError(f"Expected 4×4 matrix, got {M.shape}")

    R = M[:3, :3].copy()
    R[:, 2] /= np.linalg.norm(R[:, 2])

    entry_las  = np.asarray(entry_las, float)
    target_las = np.asarray(target_las, float)

    # The vertex is recorded so downstream steps can tell which placement a
    # trajectory came from; readers skip '#' lines, so this is safe to add.
    _vtx_line = '' if vtx is None else f'# Vertex: {int(vtx)}\n'
    header = (
        "# Version: 13\n"
        f"# Coordinate system: {coordinate_system}\n"
        "# Created by: write_brainsight_txt (TUS_pipeline src/navigation.py)\n"
        + _vtx_line +
        "# Units: millimetres, degrees, milliseconds, and microvolts\n"
        "# Encoding: UTF-8\n"
        "# Notes: Each column is delimited by a tab. "
        "Each value within a column is delimited by a semicolon.\n"
        "# Target Name\tLoc. X\tLoc. Y\tLoc. Z\t"
        "m0n0\tm0n1\tm0n2\tm1n0\tm1n1\tm1n2\tm2n0\tm2n1\tm2n2\n"
    )

    def _row(label: str, loc: "np.ndarray") -> str:
        # BrainSight convention: m{col}n{row} → write column-major (R[:, col])
        return (
            f"{label}\t"
            f"{loc[0]:.4f}\t{loc[1]:.4f}\t{loc[2]:.4f}\t"
            f"{R[0,0]:.4f}\t{R[1,0]:.4f}\t{R[2,0]:.4f}\t"
            f"{R[0,1]:.4f}\t{R[1,1]:.4f}\t{R[2,1]:.4f}\t"
            f"{R[0,2]:.4f}\t{R[1,2]:.4f}\t{R[2,2]:.4f}\n"
        )

    out_path = Path(out_path)
    mode = "a" if append else "w"
    with open(out_path, mode) as f:
        if not append:
            f.write(header)
        f.write(_row(f"{name}_target", target_las))
        f.write(_row(f"{name}_entry",  entry_las))

    action = "Appended to" if append else "Saved"
    print(f"{action} BrainSight file:", out_path)
    print("  Target (Scanner):", target_las)
    print("  Entry  (Scanner):", entry_las)


def merge_brainsight_files(
    in_paths: "list[Path]",
    out_path: "Path",
) -> None:
    """Merge multiple BrainSight .txt files into a single file.

    Keeps the full header (comment lines starting with ``#``) from the first
    file; appends only the data rows from subsequent files.

    Used in: step 04 (combined L+R output).

    Parameters
    ----------
    in_paths:
        Ordered list of BrainSight files to merge (e.g. [L_file, R_file]).
    out_path:
        Output combined .txt file path.
    """
    from pathlib import Path as _Path

    out_path = _Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    with open(out_path, "w") as fout:
        for i, src in enumerate(in_paths):
            with open(src) as fin:
                lines = fin.readlines()
            if i == 0:
                fout.writelines(lines)
            else:
                # Skip header comment lines from subsequent files
                fout.writelines(l for l in lines if not l.startswith("#"))

    print(f"Merged {len(in_paths)} BrainSight files → {out_path}")


def write_brainsight_for_vtx(
    m2m_dir: Path,
    sub_id_full: str,
    target_name: str,
    target_side: str,
    coordinate_system: str = "NIfTI:S:Scanner",
    vtx: int | None = None,
) -> Path:
    """Write the per-vertex Brainsight ``.txt`` for a PlanTUS placement.

    Combines :func:`find_plantus_target_folder`, :func:`resolve_vtx`,
    :func:`get_vtx_coordinates` and :func:`write_brainsight_txt`. One file per
    vertex, ``{label}_vtx{N}_brainsight.txt`` with a ``# Vertex: N`` header,
    so exports accumulate and step 5 can select a placement.

    Used in: step 04, run_planTUS.py, run_sweep.py.

    Parameters
    ----------
    m2m_dir, sub_id_full, target_name, target_side:
        ``m2m_{sub}`` directory, subject ID, target label, side suffix.
    coordinate_system:
        String written to the Brainsight header.
    vtx:
        Vertex to export; ``None`` takes the newest ``vtx*`` folder.

    Returns
    -------
    Path
        The file written.
    """
    target_folder = find_plantus_target_folder(m2m_dir, sub_id_full, target_name, target_side)

    vtx_id  = resolve_vtx(target_folder, vtx)
    vtx_dir = target_folder / f"vtx{vtx_id}"

    entry_ras, target_ras = get_vtx_coordinates(vtx_dir, target_folder, vtx_id)
    trans_mat_path       = next(vtx_dir.glob("*_transducer.txt"))

    label = stem_for(sub_id_full, target_name, target_side)

    # One file per vertex, and no fixed-name copy.  There used to be a second
    # file without the vertex in its name, on the belief that BrainSight
    # required it; the user confirmed on 2026-08-07 that it does not.  It could
    # only ever hold the most recent export, so its only real effect was to
    # make "which placement is this?" unanswerable — the question that cost
    # sub-S01 an 11 mm steering error.
    #
    # Nothing needs it: `VTX = None` resolves through resolve_vtx(), which reads
    # the vtx* folders, not this file.
    out_path = target_folder / f"{label}_vtx{vtx_id}_brainsight.txt"
    write_brainsight_txt(
        transducer_mat_path=trans_mat_path,
        entry_las=entry_ras,
        target_las=target_ras,
        out_path=out_path,
        name=label,
        coordinate_system=coordinate_system,
        vtx=vtx_id,
    )
    return out_path


def write_navigation_folders(rows, data_dir):
    """One folder per subject with what neuronavigation needs: ``derivatives/navigation/sub-<ID>/tus/``.

    For each subject in *rows*: a copy of the T1 the placements were planned
    on, each adopted placement's Brainsight trajectory as step 4 exported it
    (target and entry, in that T1's scanner coordinates), and ``README.md``
    with one row of numbers per placement and protocol. Copies, not links, so
    the folder can be carried whole to the session computer (PI, 2026-12-08:
    Brainsight only, one folder per subject). A trajectory copied on an
    earlier call whose placement is no longer adopted is removed; nothing else
    in the folder is touched.

    **Only the adopted candidate is placed.** The first three vertices of the
    sweep's order are run to the end (PI, 2026-12-23), so a thermal summary no
    longer says which one is kept, and the subject's ``ADOPTED.tsv``
    (columns target, protocol, side, chosen, date) does. A target, side and
    protocol with more than one vertex and no row there gets no trajectory, and
    ``README.md`` names it as waiting for a choice; one with a single vertex is
    placed as before, there being nothing to choose between. The file is read
    once, by :func:`reports.collect_adopted_rows`, which marks each row
    ``adopted`` yes, no or empty; a row naming a vertex with no thermal summary
    places nothing, and ``README.md`` says so. The pages and the
    experiment's table still carry every candidate: they are the comparison the
    choice is made from.

    When *data_dir*, the folder of the subject list, holds ``PROTOCOLS.tsv`` (columns target, protocol,
    project, navigation), it decides the sheet: a pair marked ``no`` is left
    out, and a ``project`` column names the study each pair belongs to. A pair
    the file does not list is written with that said in its note. Without the
    file every adopted placement is written and there is no project column.

    Used in: run_place.py (run_status.py until the split of 2026-12-23).

    Returns
    -------
    list of Path
        The folders written.
    """
    import filecmp                                                # noqa: PLC0415
    from datetime import date                                     # noqa: PLC0415

    legend = [
        "- TPO: focal depth to dial into the TPO, mm, pad included; pad: gel pad assumed, mm",
        "- FF ISPPA: free-field ISPPA the TPO needs for the planned in-situ value, W/cm2",
        "- MI: mechanical index; dT skull: peak temperature rise in skull, degrees C",
        "- standoff: simulated minus planned exit-plane-to-skin distance, mm",
        "- Definitions: `config/basics/simulation_metrics.md` in the TUS package", ""]
    # The site folder's own table of target and protocol pairs, when it has one
    project_of, nav_yes = {}, None
    table_path = Path(data_dir) / "PROTOCOLS.tsv" if rows else None
    if table_path is not None and table_path.is_file():
        nav_yes = set()
        for line in table_path.read_text(encoding="utf-8").splitlines():
            f = [c.strip() for c in line.split("\t")]
            if line.startswith("#") or len(f) < 2 or f[0] == "target":
                continue
            project_of[(f[0], f[1])] = "" if len(f) < 3 or f[2] == "-" else f[2]
            if len(f) > 3 and f[3].lower() == "yes":
                nav_yes.add((f[0], f[1]))
        legend = legend[:-1] + [
            "- project: the lab's project for that study, empty where there is none",
            f"- The pairs `{table_path.name}` marks no are left out", ""]

    cols = (["target", "side", "vtx", "protocol"] + (["project"] if nav_yes is not None else [])
            + ["TPO mm", "pad mm", "FF ISPPA", "MI", "dT skull", "standoff",
               "Brainsight file", "note"])
    folders = []
    for sub in sorted({r["subject"] for r in rows}):
        s_rows = sorted([r for r in rows if r["subject"] == sub],
                        key=lambda r: (r["target"], r["side"], r["stim"], r["vtx"]))
        if nav_yes is not None:
            s_rows = [r for r in s_rows if (r["target"], r["stim"]) in nav_yes
                      or (r["target"], r["stim"]) not in project_of]
        if not s_rows:
            continue
        dirs = s_rows[0]["dirs"]
        nav = dirs.nav
        nav.mkdir(parents=True, exist_ok=True)

        t1 = find_t1(dirs.anat, normalise_sub_id(sub)[1])
        if not (nav / t1.name).is_file() or not filecmp.cmp(t1, nav / t1.name, shallow=False):
            shutil.copy2(t1, nav / t1.name)

        n_vtx = {}
        for r in s_rows:
            n_vtx.setdefault((r["target"], r["side"], r["stim"]), set()).add(r["vtx"])

        # Which candidate was adopted: collect_adopted_rows read the subject's ADOPTED.tsv and
        # marked each row yes, no, or empty where the pair has no row there. The first three
        # of the sweep's order are run to the end, so a thermal summary no longer says which
        # vertex is kept (PI, 2026-12-23). A pair with one vertex needs no adoption.
        unadopted, keep = [], []
        for r in s_rows:
            if r.get("adopted") == "yes":
                keep.append(r)
            elif r.get("adopted") == "no":
                continue
            elif len(n_vtx[(r["target"], r["side"], r["stim"])]) == 1:
                keep.append(r)
            else:
                unadopted.append((r["target"], r["side"], r["stim"]))
        # A pair whose ADOPTED.tsv row names a vertex that is not among its candidates
        marked = {(r["target"], r["side"], r["stim"]) for r in s_rows if r.get("adopted") == "no"}
        no_thermal = sorted(marked - {(r["target"], r["side"], r["stim"]) for r in keep})
        s_rows, unadopted = keep, sorted(set(unadopted))

        table = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
        kept = set()
        for r in s_rows:
            name = f"{sub}_{r['target']}-{r['side']}_vtx{r['vtx']}_brainsight.txt"
            src = Path(r["plantus_folder"]) / name if r.get("plantus_folder") else None
            note = r.get("note", "").strip("; ")
            if src is not None and src.is_file():
                shutil.copy2(src, nav / name)
                kept.add(name)
            else:
                name, note = "", (note + "; " if note else "") + "no Brainsight file"
            n = len(n_vtx[(r["target"], r["side"], r["stim"])])
            if n > 1:
                note = (note + "; " if note else "") + f"adopted of {n} candidates"
            if nav_yes is not None and (r["target"], r["stim"]) not in project_of:
                note = (note + "; " if note else "") + f"not in {table_path.name}"
            so = r.get("standoff_diff_mm")
            cells = [r["target"], r["side"], str(r["vtx"]), r["stim"]]
            if nav_yes is not None:
                cells.append(project_of.get((r["target"], r["stim"]), ""))
            cells += [_adopted_number(r.get("tpo_mm"), ".1f"), _adopted_number(r.get("pad_mm"), ".0f"),
                      _adopted_number(r.get("freefield_isppa"), ".1f"), _adopted_number(r.get("MI"), ".2f"),
                      _adopted_number(r.get("dT_skull"), ".2f"), "" if so is None else f"{so:+.1f}",
                      name, note]
            table.append("| " + " | ".join(cells) + " |")
        for p in nav.glob("*_brainsight.txt"):
            if p.name not in kept:
                p.unlink()

        md = ["---", f'title: "{sub} navigation"', f"date: {date.today().isoformat()}", "---", "",
              f"What neuronavigation needs for {sub}, copied from the pipeline's outputs by "
              "`run_place.py`, which rewrites this folder; carry it whole.", "",
              f"- `{t1.name}`: the T1 the placements were planned on",
              "- `*_brainsight.txt`: one trajectory per placement, target and entry",
              "- Their coordinates are that T1's scanner coordinates (NIfTI:S:Scanner)",
              "- One row per placement and protocol", ""]
        md += legend + table + [""]
        if unadopted:
            md += ["**Not here, because no candidate is adopted yet.** Each of these was run "
                   f"with more than one candidate and has no row in `ADOPTED.tsv`, so "
                   "no trajectory of it is in this folder:", ""]
            md += [f"- {tgt}-{side}, {stim}" for tgt, side, stim in unadopted] + [""]
        if no_thermal:
            md += ["**Not here, because the adopted vertex has no thermal summary.** "
                   "`ADOPTED.tsv` names a vertex for each of these that is not among the "
                   "candidates run to the end, so no trajectory of it is in this folder:", ""]
            md += [f"- {tgt}-{side}, {stim}" for tgt, side, stim in no_thermal] + [""]
        (nav / "README.md").write_text("\n".join(md), encoding="utf-8")
        folders.append(nav)
    return folders

---
name: tus-prepare
description: Take an experiment's subjects from a T1 to a simulated TUS placement with this package's scripts, one stage per run; stops for the vertex choice and never judges safety
---

Runs the preparation in [README_TUS.md](../../../README_TUS.md) with the scripts in `src/`.
Each run reads what the outputs on disk say, does the next stage for every placement at
that stage, and stops. The steps themselves are documented in the README and in the
docstring of `src/run_prepall.py`; this skill fixes only their order and the points where
a person decides.

## Where this runs

"The package" is the folder holding this `.claude/`: it has `src/`, `config/` and
`README_TUS.md`, wherever it was downloaded. Run every command from there. The scripts need
the `mri` conda environment (README_TUS.md,
[Python environment](../../../README_TUS.md#python-environment)). Find its Python once,
`conda run -n mri python -c "import sys; print(sys.executable)"`, and call it by that path,
so a job started under nohup runs in the same environment.

## 1. Find the inputs

- **Station YAML**: this machine's file in `config/sites/`, named in the one-line file
  `config/sites/THIS_STATION` there. Every script below reads that file, so none takes the
  station as an argument. No `THIS_STATION`: go to step 2.
- **Pipeline YAML**: the experiment's file, in the project, never in the package
  ([Multi-subject batch](../../../README_TUS.md#multi-subject-batch-pipeline-yaml-recommended)).
  Ask where it is. None: copy `config/template_pipeline.yaml` to the place the person names
  (for example `analysis/configs/pipeline_TUS.yaml`) and fill it with them: targets, side,
  pad, stimulation protocol, subject folder, the four method choices. Never fill a field
  they did not give. It names no machine and its paths are relative to the package, so the
  same file serves every machine. A `site:` key left in an older one stops every script:
  delete the key, with the person's OK. A copy received from elsewhere (a
  shared drive, for one) is never edited where it lies: copy it to a folder of this
  machine's, outside the package, and work on that copy.
- **Subject folder**: `data_root` from the station YAML joined with the pipeline YAML's
  `sub_list_dir`.
- **Masks**: every target's mask must exist in `masks/standardized/`. A missing one is made
  by a person in Step 2 ([Step 2](../../../README_TUS.md#step-2-mni-mask-generation)): stop.

## 2. First run on a machine: the station YAML

- Copy `config/sites/template_station.yaml` to `station_<SITE>_<STATION>.yaml`, as its header
  says. A site not yet in `config/sites/` needs `template_site.yaml` copied to
  `site_<SITE>.yaml` as well; the station file names it in `site:`.
- Fill the software paths only with what is found here (`which charm`, `$FSLDIR`,
  `which wb_command`, `$FREESURFER_HOME`, the BabelBrain application). Show each with
  where it was found.
- A tool not found: stop. Installs and the FreeSurfer licence are the person's
  ([Software Dependencies](../../../README_TUS.md#software-dependencies)).
- Ask for every other field: transducer, neuronavigation and its version, coordinate
  system, computing device and backend, data paths. Never infer one.
- Then write the station file's name, one line, in `config/sites/THIS_STATION`. It is this
  machine's own and is not in git.
- This file holds this machine's paths. It is committed with the package, one per machine,
  by whoever commits there; this skill commits nothing.

## 3. Bring the subject list up to date

- List the `sub-*` folders in the subject folder. A folder the pipeline YAML does not list:
  ask its side or sides, then add one entry per side.
- A new participant: ask for the T1 as NIfTI (DICOM conversion is not part of this
  package). Make `sub-<ID>/anat/` and copy the T1, never move it, to `sub-<ID>/anat/sub-<ID>_T1w.nii.gz`
  (`.nii` if that is what was given).
- A subject computed on BSWIFT II: its T1 goes there with the lab's one transfer tool, from
  the clone's `AItools/station_transfer_tools/`:
  `uv run transfer.py to-bswift --sub-list <SUB_LIST> --paths sub-<ID>/anat --dry-run`, show
  what it prints, then the same without `--dry-run`. Never an `scp` or `rsync` typed by hand,
  and never a new script: `project_guard` refuses one
  ([README_station_transfer_tools.md](../../../../../../AItools/station_transfer_tools/README_station_transfer_tools.md)).
- Never remove a subject from the YAML, and never remove a `skip: true`.

## 4. Read each placement's stage

A placement is one subject entry, one side and one target. Read its stage from the files,
never from an earlier session, and show every placement in one table.

| Found | Stage |
|---|---|
| No T1 in `sub-<ID>/anat/` | needs a T1: step 3 |
| No `VERTICES_EXPLORED.md` in `m2m_<sub>/PlanTUS/<sub>_<target>_mask-<L or R>/` | to sweep: step 5 |
| The table, but no thermal summary for the protocol | to choose: step 6 |
| `m2m_<sub>/<sub>_<target>-<L or R>_target_vtx*-ThermalField_<protocol>_Summary.csv` | done: steps 7 and 8 |

`<protocol>` is the stimulation YAML's file name without `stimulation_` and `.yaml`. For
side `''` the `-L` or `-R` is absent. `m2m_<sub>/` is `derivatives/SimNIBS/sub-<ID>/m2m_<sub>/`;
the whole layout is in `README_TUS.md`, "Where a subject's files are".

First look at the newest file in `<subject folder>/code/tus-pipeline/logs/`. If it has no `Finished` line:

- its process still running (`pgrep -f` on its command): show its last step lines and stop
- no process: the job died; show the log's end and stop for the person

A log that finished with a failed or skipped step: show that step's error lines and stop.
Never re-run with other settings unless the person says so.

## 5. To sweep and thermal: seg, reg, sweep and babel in one run, outliving the session

- Start only when every placement to sweep has its T1.
- Mark `skip: true  # swept` on each subject entry whose every target is past the sweep, so
  this run does not solve it again.
- Dry run first and show what it prints:
  `<python> src/run_prepall.py --config <pipeline YAML> --steps seg,reg,sweep,babel --dry-run`.
- With `babel` after `sweep`, the run goes on to thermal for the first three rows of each
  table the sweep writes, in the table's order, with no person in between. It takes no `--vtx`.
- On a station with a 12-hour job limit, submit one subject at a time: a subject is about an
  hour of seg and about 30 minutes a placement.
- Costs are in each runner's docstring (a sweep is about 5 minutes per candidate). Ask
  before starting.
- How it is started then depends on the station, and on nothing else.

**A station with `scheduler`** (`scheduler: slurm` in the station YAML): the script submits
itself, so the dry run prints one `sbatch` line in place of the steps. Never start a long run
on a login node by hand.

- Show that line, then ask.
- Run the same command without `--dry-run`, from the package folder.
- It prints the job id and the log the job will write.
- `--no-submit --dry-run` shows the per-step commands instead.
- Follow it with `squeue -j <job id>` and that log.

**A station without one**: start it under nohup; the log goes beside the data, never into the
package or a repository.

  ```bash
  mkdir -p "<subject folder>/code/tus-pipeline/logs"
  nohup "<python>" src/run_prepall.py --config "<pipeline YAML>" \
      --steps seg,reg,sweep \
      > "<subject folder>/code/tus-pipeline/logs/prepall_$(date +%Y%m%d_%H%M).log" 2>&1 &
  ```

- Results computed on BSWIFT II come back to this station with
  `nohup uv run transfer.py from-bswift --sub-list <SUB_LIST> --subjects sub-<ID> > /dev/null 2>&1 &`,
  after its `--dry-run`. It is read from its log, `<SUB_LIST>/code/station-transfer/logs/`, and
  it is done when that log's md5 check says every file agrees, not when the copy stops.
- Stop. Give the person the log's path, or the job id; the next run starts from the outputs.

## 6. To thermal: the sweep's first three, each run to the end

The sweep's order is **this package's own rule** (`src/scoring.py`, ranked by efficiency, the
share of the achievable overlap the lobe reaches), not an outside tool's; say so when showing
the table. The run's log prints the candidates in the same order; the order that counts is the
table's, `VERTICES_EXPLORED.md`. It is a shortlist and not a
prediction: across the UMD targets the top-ranked candidate was the one adopted in 6 of 22
target-sides ([Choosing a placement](../../../README_TUS.md#choosing-a-placement-sweep-judge-then-thermal)).
One candidate is therefore not enough to run. Run thermal on the **first three rows of that
order** for each placement, and let the person compare the real numbers afterwards rather than
the sweep's proxies (PI, 2026-12-23).

A run of step 5 with `--steps seg,reg,sweep,babel` has already done this, by the same rule, and
this step then only shows the tables. What follows is for a placement whose thermal is still
missing: a sweep made without `babel`, another protocol, or a thermal run that failed.

- For each placement, show its `VERTICES_EXPLORED.md` as written and the registration check,
  `derivatives/tus-pipeline/sub-<ID>/reports/registration/<sub>_MNI2native_regcheck.png`.
- Point to [Choosing a placement](../../../README_TUS.md#choosing-a-placement-sweep-judge-then-thermal)
  for how to read the table.
- Take the first three rows **as the table has them**. Add no second order of your own, do not
  pick among the three, and do not drop one.
- Fewer than three rows: run what there is, and say how many there were.
- Write no reason for a candidate, anywhere.
- The person adopts one of the three in step 7, after the numbers are in, not here.
- Thermal costs about 5 to 7 minutes a candidate on BSWIFT II (4:34 and 7:24, 2026-12-21), so
  three per placement. Say the total before starting, and ask if it is more than a day's queue.
- More candidates (`run_sweep.py --stratify`, `--seed-vtx`) only when the person asks.
- Write one `run_babelbrain.py` line per candidate, three per placement, into
  `<subject folder>/code/tus-pipeline/logs/babel_<YYYYmmdd_HHMM>.sh`, ending with
  `echo "Finished $(date '+%Y-%m-%d %H:%M:%S')"`:

  ```bash
  "<python>" src/run_babelbrain.py --config "<pipeline YAML>" \
      --sub <sub> --target <target> --side <side> --stim "<stimulation YAML>" --vtx <N>
  ```

- On a station with `scheduler`, write this line instead, one per placement, which submits
  one job each (`--vtx` names one placement, so it takes one target):

  ```bash
  "<python>" src/run_prepall.py --config "<pipeline YAML>" \
      --steps babel --subjects <sub> --mask-label <target> --target-side <side> \
      --stim "<stimulation YAML>" --vtx <N>
  ```

- The protocol is the pipeline YAML's `stim`, unless the person names another.
- Never pass `--reuse-files` to a thermal run.
- Show the file, ask, then start it: under nohup on a local machine, its log beside it under
  the same name; as it is on a station with a scheduler, where each line returns a job id at
  once. Stop.
- On BSWIFT II the first thermal runs were made on 2026-12-21, under `-p restricted`, which is
  what reaches the card; `AllocTRES` shows no gres there. Stop after the first job of a new
  subject for the person to read its log.

## 7. Done: record and show the numbers

- Run `run_status.py` with the pipeline YAML when any thermal summary of its subjects is
  newer than the experiment's table,
  `<pipeline YAML's folder>/../derivatives/tus/ADOPTED_PLACEMENTS.csv`, or that file is
  missing. Otherwise show the existing table.

  ```bash
  "<python>" src/run_status.py --config "<pipeline YAML>"
  ```

- It writes one page per subject, target and protocol, beside the thermal QC figures
  (`derivatives/tus-pipeline/sub-<ID>/reports/<target>/<protocol>/`, `.md` and `.html`), and the experiment's table
  (`ADOPTED_PLACEMENTS.md`, `.html` and `.csv`), which links each page. The navigation folder
  is `run_place.py`'s, below.
- Show the experiment's table from its markdown, and the HTML paths. Never read the HTML.
- Temperature rise, MI and the standoff check are shown as numbers. Never call a value
  safe, acceptable or within a limit: that review is a person's, before stimulation.

**Then the person adopts one of the three.** This is the point the whole run exists for: three
candidates have real numbers, and one is kept. Until 2026-12-23 the adopted vertex was the only
one a thermal run was made for, so the run itself was the record; with three runs it no longer
is, and the choice is written down (PI, 2026-12-23).

- Show the three candidates of each placement side by side, in the sweep's order.
- Do not rank among them, do not recommend, and write no reason for the choice.
- Ask for one vertex per placement.
- Write it to `<subject folder>/derivatives/tus-pipeline/sub-<ID>/ADOPTED.tsv`, a tab-separated file with the header
  `target  protocol  side  chosen  date` and one row per adopted placement:

  ```
  target	protocol	side	chosen	date
  aMCC_NeuroSynth112	aMCC_offline_ErrorMonitoring	_L	11911	2026-12-23
  ```

- `chosen` is the vertex number; `side` is the pipeline's own side field.
- A placement with no row is three candidates and no adoption yet; say which those are.
- An existing row is replaced only on the person's word, and the old value is reported first.
- **Delete no candidate's outputs.** That is the PI's word alone, and `ADOPTED.tsv` is what
  says which ones are no longer wanted.
- Then run `run_status.py` again, the same line as above. It reads `ADOPTED.tsv` and fills
  the `adopted` column of `ADOPTED_PLACEMENTS.csv`: `yes` for the vertex kept, `no` for the
  other candidates of that placement. Until it is run again the column is empty.
- Then run `run_place.py`, which writes the navigation folder and nothing else:

  ```bash
  "<python>" src/run_place.py --config "<pipeline YAML>"
  ```

- It copies only the adopted placement's trajectory into `derivatives/navigation/sub-<ID>/tus/`, and a pair
  with several candidates and no row gets none, that folder's `README.md` naming it as
  waiting. The pages and the experiment's table still show all three; they are what the
  choice was made from.
- `run_status.py` stopped writing that folder on 2026-12-23, so a run of it alone no longer
  refreshes it.

## 8. The handoff to neuronavigation: the project is built last, where it is opened

The neuronavigation project is **not** built in the subject folder this pipeline writes. A
Brainsight project records the absolute path of every file it reads, so one built in a subject
folder on a working machine records a path the session computer does not have, and opens there
asking the person to locate each file in turn. Built where it will be opened, after the subject
folder is already there, it records the right path from the start (measured 2026-12-23).

So the order is: this pipeline finishes, the subject folder is copied to the site's
neuronavigation drive, and the project is built there, last of all.

- This skill builds no project
- The subject folder goes to the drive with `uv run transfer.py to-drive --sub-list <SUB_LIST> --subjects sub-<ID>`
- That route runs from the lab iMac only, which is on the drive's own network
- It never sends or overwrites a `.bsproj`: the project is made and changed on the drive
- Name step 7's `derivatives/navigation/sub-<ID>/tus/` as what the build reads
- Say that the project is built on the drive, not in the subject folder here
- The drive, its paths and its build machine are the project folder's facts
- They are not this package's: read that folder's own notes for them
- A project built in the wrong place is repaired, not rebuilt
- Its file references are re-pointed; the project folder's notes say how

## 9. The handoff to the task

The session reads a stimulation value from the pipeline and never from a typed number. Two
project files carry it across, and both are the project's own, not this package's. **This skill
names the files and stops**: their values are the experiment owner's, and it fills in and
approves none.

- `analysis/configs/proj_<slug>_condition_table.m` writes
  `task/CONDITIONS_proj_<slug>.csv`. Its `SUBS` links the task ID the run sheet issues to the
  subject folder this pipeline prepared, `{101 'sub-<ID>'}`, and the script is run again so the
  table's `sub` column is filled. That column is how the session reads a value from the
  pipeline; it is never typed.
- `analysis/configs/proj_<slug>_tpo_table.m` writes `task/TPO_PARAMS_proj_<slug>.csv`, one row
  per ID, condition and side. A real ID's rows come from the experiment's
  `analysis/derivatives/tus/ADOPTED_PLACEMENTS.csv` (step 7), **never typed**: the vertex, the
  focus, the free-field Isppa and the protocol are read from that table, from the rows whose
  `adopted` column says `yes`. The table carries every candidate; run `run_status.py` again
  after `ADOPTED.tsv` is written, or the column is still empty.
- These are MATLAB scripts; they are run where MATLAB is, which is not always where this
  pipeline runs. Report that the ID is ready to be linked, name the file and the line, and stop
  for the person.
- No study ID, no name and no initials goes into any file of this package, and a name never
  sits beside a study ID anywhere.

## End of every run

Report two lists:

- what changed: files written, entries added or marked, jobs started with their logs
- what waits for a person: installs, hardware facts, masks, T1s, vertex choices, the copy to
  the neuronavigation drive and the project built there, the condition and TPO tables, the
  safety review

Nothing here touches git. The pipeline YAML is the project's, for its owner to commit.

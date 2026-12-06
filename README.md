# ASRP

![The lab's "neutral to AA" motion, lower face from the front: our coarse lattice, our fine mesh, Ziva full face](data/preview/prototype_aa_front.gif)

*The lab's own "neutral to AA" motion, lower face from the front, final shape. Left: our lips on the coarse lattice (the panel's default). Middle: our lips on the fine mesh. Right: Ziva's result for the whole face. The bones in all three are ours, moved from the lab's motion file; Ziva's export holds only the lips. How far the lips are from Ziva's, and what that does and does not show: [docs/15-prototype.en.md](docs/15-prototype.en.md) section 3 (Chinese: [docs/15-prototype.md](docs/15-prototype.md)).*

**See it run.** A recording of the prototype in Blender, done with the mouse (81 seconds, no sound): [release demo-2026-11-17](https://github.com/JoKFA/FEBio_Blender_Init/releases/tag/demo-2026-11-17), file `asrp_prototype_demo.mp4`. It opens the asset, runs the lab's neutral to "AA" motion, switches between the physics layer and the final shape, and compares the lips with Ziva's. What each step is and what the numbers mean: [docs/15-prototype.en.md](docs/15-prototype.en.md).

ASRP replaces Ziva (the physics plug-in under the lab's facial controller) with FEBio, and Maya with Blender, so that the lab's research can go on after Ziva's end of sale and the whole computation is open and checkable. It is for developers who join the project and for the lab's lead. This page covers how to install, run and check the code; what the project is and where it stands is in [docs/01-overview.md](docs/01-overview.md).

**Scope.** The prototypes cover the lab's bones plus the lips (one tissue), for two motions: neutral to the phoneme "AA", and a head shake. The other 40 tissues of the face are not developed yet (phase two). The lab's own tools (the controller, the "piano" expression UI in Maya, the paper's experiments) are the lab's; we read their files and give their training code one function, `final_shape`, that returns the lip shape without Maya.

**Where to read more.** Tasks and their status: [docs/09-roadmap-and-tasks.md](docs/09-roadmap-and-tasks.md). Open questions and risks: [docs/11-risks-and-questions.md](docs/11-risks-and-questions.md). What was measured on the lab's Ziva machine: [docs/13-explanations.md](docs/13-explanations.md) entry E-11. The prototype's numbers and their limits: **[docs/15-prototype.md](docs/15-prototype.md)**. All of these documents are in Chinese. Two have an English translation: [docs/15-prototype.en.md](docs/15-prototype.en.md) (the prototype: how to run it, how far it is from Ziva) and [docs/16-pipeline.en.md](docs/16-pipeline.en.md) (the whole pipeline from Maya to Blender).

## Run the prototype

**With the mouse, in Blender.** Do "Setup (Windows)" and "Install the Blender add-on" below once. Then the ASRP panel has three steps: Open asset, choose a motion (the lab's neutral to "AA", a head shake, or a test jaw opening), Run. The result plays on the asset, and Compare with Ziva reports how far the lips are from Ziva's. Every step with screenshots: [docs/15-prototype.en.md](docs/15-prototype.en.md) section 2 (Chinese: [docs/15-prototype.md](docs/15-prototype.md)).

**From the command line.** After the setup below (`uv sync`, `uv run asrp doctor` all `ok`), three commands, no Maya or Ziva needed (the output folders are git-ignored). The motion is a test hinge motion made by `tools/placeholder_jaw_motion.py`, not the lab's own motion; the commands for the lab's motion and the comparison with Ziva are at the end of docs/15 section 2:

```bash
uv run asrp import-asset data/lab_export runs/prototype_scene
uv run python tools/placeholder_jaw_motion.py runs/prototype_scene/scene.json runs/prototype_scene/placeholder_jaw.json
uv run asrp run runs/prototype_scene/scene.json runs/prototype_scene/placeholder_jaw.json
```

The last line printed is `run COMPLETE: 51 frames; plausibility PASSED`. The result is `runs/<date>_placeholder-jaw_001/`; how to play it in Blender and what is in the folder: [docs/15-prototype.md](docs/15-prototype.md). Run times are on one page only, docs/15 section 3.

- `src/asrp_core/`: solver core. Runs in its own process with its own venv; no `bpy`.
- `blender_addon/asrp_blender/`: thin Blender add-on. UI only; calls the core as a subprocess.
- `docs/`: the project's design documents (Chinese). They are the single source of truth for scope, design, standards and tasks.

**Start here: [docs/README.md](docs/README.md).**

## Commands

| Command | What it does |
|---|---|
| `uv run asrp doctor` | check that FEBio, Blender and Python are usable |
| `uv run asrp check <scene.json> [trajectory.json]` | check a scene (and a motion against it) |
| `uv run asrp import-asset <export folder> <new folder>` | turn the lab export in `data/lab_export` into a `scene.json`. Options `--tetmesh`, `--attachments`, `--tissue-settings`: [docs/16-pipeline.en.md](docs/16-pipeline.en.md) section 4 |
| `uv run asrp list-motions <export folder>` | list the motions of an export folder, one JSON line each (the panel's motion list) |
| `uv run asrp convert-motion <lab motion file> <scene.json> <new trajectory.json> --starts-at-rest --transitions <lab transition table> --title "<name>"` | turn a lab motion file (`combined_checkpoints.pkl`) that the lab's transition table lists as starting at neutral into a `trajectory.json` |
| `uv run asrp set-motion-title <trajectory.json> "<title>"` | set the name the Blender panel shows for a motion |
| `uv run asrp run <scene.json> <trajectory.json> [--threads N]` | generate the FEBio model, solve it, run the five plausibility checks (a, b, b2, c, d), write a run folder (generated mode). FEBio uses 4 threads by default; `--threads 1` makes the playback files bit-identical between runs |
| `uv run asrp run --feb <model.feb>` | stand-in mode: run an existing `.feb` as is, same run folder |
| `uv run asrp compare <run folder> <Ziva export folder> --out <folder>` | compare a run of ours with a Ziva export folder: a report, heat-map data and Ziva's lips as a playback package. The output holds Ziva's shapes, so `--out` must be outside the repo or under `runs/` |
| `uv run python tools/verify.py [--level docs\|fast\|merge\|release\|panel\|auto]` | the project check, see "Checks" below; no argument means `merge` |

`asrp run` options: `--runs-dir` (default `runs`, an English-only path), `--name`, `--timeout`.

## Setup (Windows)

```bash
uv sync
uv run asrp doctor
```

`doctor` reports Python, FEBio, Blender and whether the project path is ASCII-only.
FEBio binaries need a free registration at febio.org (GitHub releases are source only).
Override tool locations with `ASRP_FEBIO` / `ASRP_BLENDER`.

The lab's Maya scene goes in `assets/` and solver runs in `runs/`: both are git-ignored and must never be committed. Exports and derived data go in `data/`; `data/lab_export/`, `data/preview/` and `data/tetmesh/` are committed because this repo is private (docs ADR-19). The lab's `.mb` files, paper and video are never committed.

## Scene files

A scene is `scene.json` (what to solve) plus `trajectory.json` (how the drivers move); formats in `src/asrp_core/scene.py` and `src/asrp_core/trajectory.py`, contents in docs/04 section 5. Check them before a run; errors fail, warnings do not:

```bash
uv run asrp check tests/fixtures/s1/scene.json tests/fixtures/s1/trajectory.json
```

Turn the lab export into a scene (into an empty folder; the report lands next to scene.json):

```bash
uv run asrp import-asset data/lab_export runs/lab_scene
uv run asrp check runs/lab_scene/scene.json
```

## Checks (definition of done)

```bash
uv run python tools/verify.py
```

With no argument this is the merge level, the check before a small merge request between task cards. A task card is merged once, when it is closed, and its check is `--level release` on the final commit (no separate merge-level run). Every level starts with `ruff check` and the check that no lab or vendor file is tracked by git (`tools/check_no_lab_files.py`). Each level has a time limit (docs/08 section 5):

| Level | Runs | Limit | When |
|---|---|---|---|
| `--level docs` | the tests about the documents and the gate itself | 30 s | only documents changed |
| `--level fast` | the everyday tests: no solver, no Blender | 1 min | after every change |
| `merge` (no argument) | `fast`, then the heavy tests that guard what the branch changed, then the Blender smoke if the add-on or the playback bridge changed | 5 min | before a small merge request between cards |
| `--level release` | `fast` with every heavy test (real lip runs, the sealed baselines, the lab facts), `asrp doctor`, and the Blender smoke: Blender's own validation of the add-on manifest, the add-on round trip (`tools/check_blender_addon.py`) and the playback check (`tools/check_playback.py`: S1 through real FEBio, loaded with the add-on, Blender's evaluated mesh compared with the FEBio log frame by frame) | 30 min | when a task card is closed (its merge check); before anything goes to the lab |
| `--level panel` | the checks of the prototype panel (`tools/check_panel.py` and the tests bound to it) | none | by hand, when the prototype panel itself is changed |

`--level auto` picks `docs` or `fast` from what the branch changed against `main` (`uv run python tools/verify.py --level auto`; each machine's own settings, not part of the repo, can call it after every change). Which tests are heavy and which paths each guards is listed in `tests/tiers.py`. Blender is located like `asrp doctor` does (`ASRP_BLENDER`, PATH, default install).

## Install the Blender add-on

Do "Setup (Windows)" above first: the panel runs the core program through `uv`, and Run needs FEBio. Then build the add-on package once (from the repo root; again after changing the add-on). The only command line step:

```bash
mkdir -p dist
"C:/Program Files/Blender Foundation/Blender 5.2/blender.exe" --factory-startup --command extension build --source-dir blender_addon/asrp_blender --output-dir dist
```

In PowerShell, put `&` in front of the quoted path. This writes `dist/asrp_blender-0.0.1.zip`.

Then, with the mouse, in Blender (Start menu, no environment variable, nothing else to type):

1. Edit > Preferences > Add-ons, the small arrow at the top right (Add-ons menu) > Install from Disk..., pick `dist/asrp_blender-0.0.1.zip`. Make sure the box in front of ASRP is ticked.
2. Close the Preferences. In the 3D view press N, open the ASRP tab. The first time it says "Choose the ASRP project folder.": press Choose project folder and pick the folder you downloaded ASRP into (the one that holds `pyproject.toml` and `src`). Blender remembers it; it is also in Preferences > Add-ons > ASRP.
3. Steps 1 to 3 of the panel (Open the asset, Choose a motion, Run) are then ready.

The same from the command line (installs into your Blender profile and ticks the add-on):

```bash
"C:/Program Files/Blender Foundation/Blender 5.2/blender.exe" --command extension install-file -r user_default -e dist/asrp_blender-0.0.1.zip
```

The project is found in this order: the environment variable `ASRP_PROJECT` (if set), the folder chosen in the add-on preferences, the repo the add-on file lives in (when it is loaded from the repo, as the checks do).

## Playing a result in Blender

A solved run is a folder with `playback.json` (surface mesh, mm) and `playback.pc2` (per-frame positions). `runs/` is git-ignored, so a fresh clone has to run something first: the lab lips (the three commands above) or the small S1 test block (`uv run python tests/s1_dynamic_jaw.py`, writes `runs/s1_dynamic_jaw`).

In Blender (with the add-on installed, above): delete the default cube, then sidebar (N) > ASRP > Advanced > Load result, pick the run folder (the one that contains `playback.json`), View > Frame Selected (numpad `.`), press play. The object is scaled 0.001 so mm data shows in metres. Load result brings in the lips only; the skull and jaw in the pictures come from `tools/render_prototype.py`:

```bash
"C:/Program Files/Blender Foundation/Blender 5.2/blender.exe" --background --factory-startup --python-exit-code 1 --python tools/render_prototype.py -- runs/<run folder> --out runs/<run folder>/render
```

It checks the Blender result against the solver's numbers, then renders three side views (rest, settled, jaw fully open). Add `--frames-dir <folder>` to render every frame. That is how this animation was made:

![The lab's real lips opening and closing as the jaw turns, computed by FEBio and played back in Blender](data/preview/prototype_motion.gif)

*The lab's real lips, pulled by the jaw (red: lips computed by FEBio; blue: jaw; grey: skull). Prototype one: a test jaw motion, not the lab's own. It is from an earlier run (our own 15 kPa material, the fine mesh) and shows that the pipeline works, not today's defaults.*

## Lab asset

The product needs neither Maya nor Ziva. These tools migrate the lab's scene once; the results in `data/lab_export/` are committed, so they are only needed when the scene changes (docs ADR-18, docs/03 and docs/12 part 1). In PowerShell, put `&` in front of the commands below that start with a quoted path.

Read the scene without Maya: nodes, attributes, connections, keyframes. The report needs the Ziva scene (v36): the non-Ziva copy has no Ziva nodes to report on.

```bash
uv run python tools/mb_inventory.py "assets/<ziva scene>.mb" data/asset_inventory.json
uv run python tools/asset_report.py data/asset_inventory.json
```

Export meshes, weights and joints from the non-Ziva scene with plain Maya, then check them against the `.mb`:

```bash
"C:/Program Files/Autodesk/Maya2027/bin/mayapy.exe" tools/maya_export.py "assets/<non-ziva scene>.mb" data/lab_export
uv run python tools/check_lab_export.py data/lab_export "assets/<non-ziva scene>.mb"
```

Bring the export into Blender and render the preview (this checks the meshes landed right; there is no physics in it):

```bash
"C:/Program Files/Blender Foundation/Blender 5.2/blender.exe" --background --factory-startup --python-exit-code 1 --python tools/blender_import_preview.py -- data/lab_export data/preview
```

What only Ziva can give comes from `tools/ziva_machine_export.py`, run in Maya's Script Editor on the Ziva machine; What was taken on 2026-11-12, how, and what is still to fetch: docs/12 and docs/13 E-11.

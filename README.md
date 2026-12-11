# ASRP

![The lab's "neutral to AA" motion, lower face from the front: our coarse lattice, our fine mesh, Ziva full face](data/preview/prototype_aa_front.gif)

*The lab's own "neutral to AA" motion, lower face from the front, final shape. Left: our lips on the coarse lattice (the panel's default). Middle: our lips on the fine mesh. Right: Ziva's result for the whole face. The bones in all three are ours, moved from the lab's motion file; Ziva's export holds only the lips. How far the lips are from Ziva's, and what that does and does not show: [docs/15-prototype.en.md](docs/15-prototype.en.md) section 3 (Chinese: [docs/15-prototype.md](docs/15-prototype.md)).*

**See it run.** A recording of the prototype in Blender, done with the mouse (81 seconds, no sound): [release demo-2026-11-17](https://github.com/JoKFA/FEBio_Blender_Init/releases/tag/demo-2026-11-17), file `asrp_prototype_demo.mp4`. It opens the asset, runs the lab's neutral to "AA" motion, switches between the physics layer and the final shape, and compares the lips with Ziva's. What each step is and what the numbers mean: [docs/15-prototype.en.md](docs/15-prototype.en.md).

ASRP replaces Ziva (the physics plug-in under the lab's facial controller) with FEBio, and Maya with Blender, so that the lab's research can go on after Ziva's end of sale and the whole computation is open and checkable. It is for developers who join the project and for the lab's lead. This page covers how to install, run and check the code; what the project is and where it stands is in [docs/01-overview.md](docs/01-overview.md).

**Scope.** The prototypes cover the lab's bones plus the lips (one tissue), for two motions: neutral to the phoneme "AA", and a head shake. The other 40 tissues of the face are not developed yet (phase two). The lab's own tools (the controller, the "piano" expression UI in Maya, the paper's experiments) are the lab's; we read their files and give their training code one function, `final_shape`, that returns the lip shape without Maya.

**Where to read more.** Tasks and their status: [docs/09-roadmap-and-tasks.md](docs/09-roadmap-and-tasks.md). Open questions and risks: [docs/11-risks-and-questions.md](docs/11-risks-and-questions.md). What was measured on the lab's Ziva machine: [docs/13-explanations.md](docs/13-explanations.md) entry E-11. The prototype's numbers and their limits: **[docs/15-prototype.md](docs/15-prototype.md)**. All of these documents are in Chinese. Two have an English translation: [docs/15-prototype.en.md](docs/15-prototype.en.md) (the prototype: how to run it, how far it is from Ziva) and [docs/16-pipeline.en.md](docs/16-pipeline.en.md) (the whole pipeline from the lab export to Blender).

## Run it

The v1 prototype (single lip, the Blender panel, `import-asset`, `check`, `run <scene.json> <trajectory.json>`) is retired; it is reachable in the tag `prototype-2026-12-02`. Today a run is a session on a store revision. After the setup below (`uv sync`, `uv run asrp doctor` all `ok`), the flow is: import the lab bundle, pick a build profile, convert a motion to a segment, `asrp run`, export the playback and load it in Blender, `asrp compare` with a Ziva export. Every command with its output: [docs/16-pipeline.en.md](docs/16-pipeline.en.md) (Chinese: [docs/16-pipeline.md](docs/16-pipeline.md)).

```bash
uv run asrp import-bundle <bundle folder> --store <store>
uv run asrp run <revision> <segment> --store <store> --profile <profile> --threads 1
```

- `src/asrp_core/`: solver core. Runs in its own process with its own venv; no `bpy`.
- `blender_addon/asrp_blender/`: thin Blender add-on. UI only; calls the core as a subprocess.
- `docs/`: the project's design documents (Chinese). They are the single source of truth for scope, design, standards and tasks.

**Start here: [docs/README.md](docs/README.md).**

## Commands

| Command | What it does |
|---|---|
| `uv run asrp doctor` | check that FEBio, Blender and Python are usable |
| `uv run asrp import-bundle <bundle> --store <store>` | import the lab's static export bundle (a folder with `seal.json`) into a scene store as a new revision |
| `uv run asrp scene inspect <revision> --store <store>` | list a revision: objects, surfaces, materials, attachments, drivers |
| `uv run asrp build <revision> --store <store> --profile <profile> --out <build folder>` | seal a revision with a build profile (`legacy-v1`, `demo-v1` or a file) as a reusable solver build |
| `uv run asrp convert-motion <lab motion file> <revision> <out segment> --store <store> --transitions <lab transition table> --starts-at-rest` | turn a lab motion file (`combined_checkpoints.pkl`) that the lab's transition table lists as starting at neutral into a segment |
| `uv run asrp list-motions <folder>` / `uv run asrp set-motion-title <segment> "<title>"` | list the segments of a folder, one JSON line; set a segment's title |
| `uv run asrp run <revision> <segment> --store <store> --profile <profile> [--threads N]` | a plain run: create a session, solve the segment, export the state. `--threads 1` makes the results repeatable. Options `--runs-dir` (default `runs`, an English-only path), `--expect-store-id`, `--timeout` |
| `uv run asrp session create\|advance\|list-states` and `uv run asrp results inspect\|export-state\|export-playback` | the same run in explicit steps, and reading its results: [docs/16-pipeline.en.md](docs/16-pipeline.en.md) sections 4 and 5 |
| `uv run asrp run --feb <model.feb>` | run a ready `.feb` as is |
| `uv run asrp compare <results.json> <Ziva export folder> --object <id> --surface <id> --ziva-physics <stream> --out <folder>` | compare one surface of a results manifest with a Ziva export: a report, heat-map data and Ziva's lips as a playback package. The output holds Ziva's shapes, so `--out` must be outside the repo or under `runs/` |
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

## Scenes and motions

A scene lives in a store: the lab's static export bundle is imported once, and every edit makes a new revision. A motion is a segment file (`asrp-segment/1`). Formats and commands: [docs/architecture/store-and-results-interface.md](docs/architecture/store-and-results-interface.md) (Chinese), steps in [docs/16-pipeline.en.md](docs/16-pipeline.en.md).

```bash
uv run asrp import-bundle <bundle folder> --store <store>
uv run asrp scene inspect <revision> --store <store>
```

## Checks (definition of done)

```bash
uv run python tools/verify.py
```

With no argument this is the merge level, the check before a small merge request between task cards. A task card is merged once, when it is closed, and its check is `--level release` on the final commit (no separate merge-level run). Every level starts with `ruff check` and the check that no lab or vendor file is tracked by git (`tools/check_no_lab_files.py`). Each level has a time limit, written only in `BUDGET_S` of `tools/verify.py` (docs/08 section 5):

| Level | Runs | When |
|---|---|---|
| `--level docs` | the tests about the documents and the gate itself | only documents changed |
| `--level fast` | the everyday tests: no solver, no Blender | after every change |
| `merge` (no argument) | `fast`, then the heavy tests that guard what the branch changed, then the Blender smoke if the add-on or the playback bridge changed | before a small merge request between cards |
| `--level release` | `fast` with every heavy test (real lip runs, the sealed baselines, the lab facts), `asrp doctor`, and the Blender smoke: Blender's own validation of the add-on manifest, the add-on round trip (`tools/check_blender_addon.py`) and the playback check (`tools/check_playback.py`: S1 through real FEBio, loaded with the add-on, Blender's evaluated mesh compared with the FEBio log frame by frame) | when a task card is closed (its merge check); before anything goes to the lab |
| `--level panel` | the checks of the prototype panel (`tools/check_panel.py` and the tests bound to it) | by hand, when the prototype panel itself is changed |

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
2. Close the Preferences. The add-on gives two operators (press F3 in the 3D view and search for them): `Check backend` and `Load result manifest`. What to fill in: [docs/16-pipeline.en.md](docs/16-pipeline.en.md) section 5.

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

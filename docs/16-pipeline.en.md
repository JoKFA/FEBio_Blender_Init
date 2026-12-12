# 16 The whole pipeline from the lab export to Blender

> **English translation.** The Chinese page [16-pipeline.md](16-pipeline.md) is the source; where the two differ, the Chinese page is right. The
> other documents this page links to are in Chinese.

> For whom: researchers who follow the commands step by step. Each section gives the command, what it writes, and where to read more. All options, output keys and refusal codes are in [store-and-results-interface.md](architecture/store-and-results-interface.md); this page only strings the order together.
> v1 was retired in [T-55](tasks/T-55.md) (`asrp import-asset`, `asrp check`, `asrp run <scene.json> <trajectory.json>`, `jobs`, the prototype panel). It is reachable only in the tag `prototype-2026-12-02` ([ADR-61](decisions/ADR-61.md)). By ruling G-14 this page is updated in step with the product.

**In one sentence**: import the lab's static export bundle into a scene store, pick a build profile, convert the lab's motion into a segment, compute the result with one `asrp run`, export a playback package and play it in Blender, then compare with Ziva's export. The computation is never done inside Blender ([ADR-03](decisions/ADR-03.md)); Blender only reads a results manifest ([06](06-ui.md)).

```
① import the bundle ─→ ② build profile ─→ ③ convert the motion ─→ ④ asrp run (or an explicit session) ─→ ⑤ export playback → Blender plays it
   import-bundle         legacy-v1 etc.      convert-motion           results manifest results.json                │
                                                                                                                 └─→ ⑥ asrp compare against Ziva's export
```

## 0. Before you start (once per computer)

1. `uv sync`, then `uv run asrp doctor`. Every line should say `ok`. FEBio is a free download after registering at febio.org; set `ASRP_FEBIO` if it is not found.
2. Blender add-on: build the package with Blender's `extension build` into `dist/`, then Edit > Preferences > Add-ons > Install from Disk, tick ASRP, open it and set `ASRP project folder` to the repository folder (the one with `pyproject.toml`) (commands in the root [README](../README.md)).
3. Every path the solver sees must be ASCII-only.
4. Keep the store, session folders and build folders outside the repository or under `runs/`. Ziva's export is the lab's data and lives outside the repository ([12](12-lab-export-checklist.md)).

```
$ uv run asrp doctor
[ok   ] python       3.13.6 (...\.venv\Scripts\python.exe)
[ok   ] uv           ...\uv.EXE
[ok   ] febio        C:\Program Files\FEBioStudio\bin\febio4.exe (from default install location)
[ok   ] blender      C:\Program Files\Blender Foundation\Blender 5.2\blender.exe (from default install location)
[ok   ] ascii path   ...
```

## 1. ① Import the bundle into a store

```bash
uv run asrp import-bundle BUNDLE --store STORE
```

`BUNDLE` is a static export folder holding `seal.json` (exported on the Ziva machine with `tools/ziva_machine_export.py`, see [12](12-lab-export-checklist.md)). It writes one new scene revision into the store `STORE`. The output is one line of JSON: `revision` is the `REVISION` of every later command, and `store_id` can be given to `--expect-store-id`. Importing the same bundle again gives a new revision.

```
{"event_id":"34bee2b0-...","revision":"fd4a6cec...","store_id":"a1bf809e-...","warnings":[]}
```

To see what is in the store: `uv run asrp scene inspect REVISION --store STORE`. Details in interface page 2.8 and [scene-and-data.md](architecture/scene-and-data.md).

## 2. ② The build profile

```bash
uv run asrp build REVISION --store STORE --profile PROFILE --out BUILD
```

The build profile (`PROFILE`) fixes the compute mesh, the channels included and how each kind of attachment is computed. `legacy-v1` is the sealed lips regression profile and `demo-v1` is the profile of the new demo scene ([build-and-attachments.md](architecture/build-and-attachments.md)); a profile file also works. It writes `BUILD`, a folder outside the store that must not exist yet, holding `build.json`. `asrp run` and `session create` build by themselves, so you can skip this step when you only want a result; it is for checking that the profile works first.

```
{"build_id":"f5677e0e...","manifest":"build.json","revision":"f5934ae1...","store_id":"77e60e64-...","warnings":[]}
```

## 3. ③ Convert the lab's motion into a segment

```bash
uv run asrp convert-motion MOTION REVISION OUT --store STORE --transitions TABLE --starts-at-rest
```

`MOTION` is the lab's `combined_checkpoints.pkl` (read as data only; no code in the file is run), `--transitions TABLE` names the lab's transition table, and `--starts-at-rest` is the caller's declaration; the table must also say the segment starts at neutral, or the command refuses. Write `STORE` as an absolute path. It writes one `asrp-segment/1` file, `OUT`. `asrp set-motion-title SEGMENT TITLE` changes the title and `asrp list-motions DIRECTORY` lists the segments of a folder.

```
{"drivers":["jaw01"],"end_frame":28,"landmarks":300,"motion_sha256":"f6f751a8...","revision":"2d7883c2...","segment":"...\\segment_aa.json","start_frame":0,"store_id":"6d429e73-...","table_sha256":"40480c6c...","transitions":["dataV22_AU0_neutral to dataV22_phoneme_AA"],"unused_columns":[...]}
```

Formats: interface page 2.1 and 3.1.

## 4. ④ Run: a plain `asrp run` or an explicit session

A plain run does everything in one command (it equals `session create`, `session advance --parent root` and `results export-state`):

```bash
uv run asrp run REVISION SEGMENT --store STORE --expect-store-id UUID --profile PROFILE --runs-dir RUNS --threads 1
```

It writes a 6-character session folder under `RUNS`, holding the session, its states and a movable state package under `export/`. The output is one line of JSON: `session`, `state_id`, `results` (the live state's manifest), `export` and `warnings`.

```
progress   creating the session
progress   solving the root segment in ...\runs\sface8
progress   solving frame 1 / 46
(one progress line every few frames, omitted)
progress   solving frame 46 / 46
progress   checking
progress   publishing
progress   exporting the state
{"export":"...\\runs\\sface8\\export\\results.json","export_sha256":"145ef2bb...","results":"...\\runs\\sface8\\states\\387b87e0...\\results.json","results_sha256":"4ebc71db...","session":"...\\runs\\sface8","session_id":"ced13a6b-...","state_id":"387b87e0...","warnings":["volume_ratio_unmarked_mesh"]}
```

To continue from a state (a motion in several segments), use an explicit session:

```bash
uv run asrp session create REVISION --store STORE --profile PROFILE --out SESSION
uv run asrp session advance SESSION --parent root --segment SEGMENT
uv run asrp session list-states SESSION
uv run asrp results export-state RESULTS --out OUT
```

`--parent` is `root` or the ID of an earlier state. Sessions, state identity and clearing: interface pages 2.9 and 2.10 and [sessions-and-results.md](architecture/sessions-and-results.md). To run a ready model directly, use `asrp run --feb MODEL.feb` (interface page 2.4).

```
$ uv run asrp session advance session_01 --parent root --segment motions/segment.json
{"parent_state_id":null,"results":"states/2a32bde9.../results.json","results_sha256":"01b092c1...","reused":false,"session_id":"356252a2-...","state_id":"2a32bde9...","warnings":["volume_ratio_unmarked_mesh"]}
```

## 5. ⑤ Export the playback and play it in Blender

```bash
uv run asrp results inspect RESULTS
uv run asrp results export-playback RESULTS --object OBJECT --surface SURFACE --layer physics --out OUT
```

`results inspect` lists the objects, surfaces and layers of the result; `--layer` is `physics` or `final` (add `--with-ancestors` to join several segments from the root to the leaf). It writes `playback.json` and `playback.pc2` under `OUT`.

```
{"manifest":"playback.json","receipt_sha256":"8e055f89...","results_sha256":"4af99b82..."}
```

The steps in Blender (there is no panel; the add-on keeps two operators):

1. `Check backend`: the button under `ASRP project folder` in Edit > Preferences > Add-ons > ASRP. It runs `asrp doctor` and shows in the status bar whether the backend is usable.
2. `Load result manifest`: File > Import > `ASRP result manifest (results.json)`. Pick the results manifest `results.json` in the file browser and fill, on its right, `Object`, `Surface` and `Layer` (`Physics` or `Final`), and optionally `Expected manifest SHA-256` and `With ancestors`. The add-on calls the `export-playback` above to verify, previews the result on a mesh of its own, and Space plays it.

The host contract is in [06](06-ui.md).

## 6. ⑥ Compare with Ziva

```bash
uv run asrp compare RESULTS ZIVA --object OBJECT --surface SURFACE --ziva-physics STREAM --ziva-driver SOURCE_NAME --out OUT
```

`ZIVA` is the folder exported on the Ziva machine, kept outside the repository. Before comparing, the command checks the vertex count, the frame-0 rest coordinates in original order (within `1e-4 mm`), the frame count and the driver frame by frame; if any differs it refuses and names the first place. The difference is for reference only, with no pass line ([ADR-17](decisions/ADR-17.md)). It writes `compare_report.json`, `heatmap.json`, `heatmap_<layer>.f32` and `ziva_playback/` under `OUT`.

```
{"layers":{"final":{"available":false,"reason":"no Ziva stream was given for the final layer (--ziva-final)"},"physics":{"max_mm":1.000007...,"mean_mm":0.99999999...}},"out":"...\\compare_out","pairing":{"driver":{...},"frames":47,"rest_gate_mm":0.0001,"rest_max_mm":4.2e-06,"vertices":10240},"report":"compare_report.json"}
```

The output holds Ziva's shapes, so `OUT` must also be outside the repository or under `runs/`. Refusal codes and keys: interface page 2.7.

## 7. Where to read more

| To find out | See |
|---|---|
| All options, output keys and refusal codes of every command | [store-and-results-interface.md](architecture/store-and-results-interface.md) |
| Build profiles, meshes, attachments | [build-and-attachments.md](architecture/build-and-attachments.md) |
| The structure of the store, sessions and results | [scene-and-data.md](architecture/scene-and-data.md), [sessions-and-results.md](architecture/sessions-and-results.md) |
| Reading a results manifest in Blender | [06](06-ui.md) |
| How each Ziva setting is expressed in FEBio, and the pitfalls | [05](05-ziva-to-febio.md), [05 pitfalls](05-febio-pits.md) |
| What the plausibility checks look at | [07](07-validation.md) section 3 |
| The export on the Ziva machine | [12](12-lab-export-checklist.md) |
| The v1 12-step flow (history) | the tag `prototype-2026-12-02`; described in [15](15-prototype.en.md) and [archive/prototype/](archive/prototype/04-v1-architecture.md) |

"""Which tests are too heavy for the everyday run, what each of them guards, and what belongs to the prototype panel.

This is the one place (docs/08-engineering-standards.md, section 5). tests/conftest.py skips what is listed here in
a plain run; tools/verify.py brings a heavy test into the merge level when a path it guards changed, runs all of
HEAVY at the release level, and runs PANEL only at the panel level.

The rule for HEAVY: the everyday run starts no solver and no Blender, and reads none of the lab's large files.
A key is a test file, or one function of it (`tests/test_x.py::test_name`); the value is the path prefixes it guards.
Times are what each took on the development machine on 2026-12-02, to show why it is here.
"""

# Everything `asrp run` goes through.
SOLVE = ("src/asrp_core/generate.py", "src/asrp_core/simulate.py", "src/asrp_core/febio.py", "src/asrp_core/run.py",
         "src/asrp_core/embed.py", "src/asrp_core/plausibility.py", "src/asrp_core/scene.py",
         "src/asrp_core/trajectory.py", "src/asrp_core/tetmesh.py", "src/asrp_core/skinning.py",
         "src/asrp_core/playback.py", "src/asrp_core/provenance.py", "src/asrp_core/cli.py")
# The lips asset and the code that imports it.
ASSET = ("src/asrp_core/asset/", "data/lab_export/", "data/tetmesh/", "tools/build_tetmesh.py")
COMPARE = ("src/asrp_core/compare.py", "src/asrp_core/ziva_compare.py", "src/asrp_core/ziva_export.py")
STORE = ("src/asrp_core/revision_store.py", "src/asrp_core/v1_revision.py")

HEAVY = {
    # Real solver runs.
    "tests/test_baseline.py": (*SOLVE, *ASSET, "tools/baseline.py"),         # 112 s; the sealed lips baselines C01
    "tests/test_generate.py": (*SOLVE, "src/asrp_core/asset/"),               # 35 s
    "tests/test_run.py": SOLVE,                                               # 25 s
    "tests/test_simulate.py": SOLVE,                                          # 15 s
    "tests/test_febio.py": ("src/asrp_core/febio.py",),                       # 12 s
    "tests/test_s3_attachment.py": ("src/asrp_core/generate.py", "src/asrp_core/febio.py"),  # 7 s
    "tests/test_prototype.py": ASSET,                                         # two fine-mesh lip runs; needs ASRP_SLOW=1
    # The saved lip mesh and the lab's files, which change rarely.
    "tests/test_tetmesh.py": ("src/asrp_core/tetmesh.py", "data/tetmesh/", "tools/build_tetmesh.py",
                              "tools/permutations.py"),                       # 43 s
    "tests/test_tetmesh_lattice.py": ("src/asrp_core/tetmesh.py", "src/asrp_core/asset/", "data/tetmesh/"),  # 8 s
    "tests/test_asset.py": (*ASSET, "src/asrp_core/scene.py", "src/asrp_core/tetmesh.py", "src/asrp_core/generate.py",
                            "src/asrp_core/skinning.py", "src/asrp_core/cli.py"),  # 20 s
    "tests/test_lab_facts.py": (*ASSET, "docs/", "src/asrp_core/final_shape.py", "src/asrp_core/trajectory.py",
                                "src/asrp_core/febio.py", "src/asrp_core/plausibility.py", "src/asrp_core/cli.py",
                                "tools/local_paths.py"),                      # 76 s
    "tests/test_lab_motion.py": (*SOLVE, "src/asrp_core/asset/"),             # 6 s
    "tests/test_t42_convert_motion.py": ("src/asrp_core/trajectory.py", "src/asrp_core/cli.py",
                                         "src/asrp_core/asset/"),             # 8 s
    "tests/test_compare_command.py": (*COMPARE, *SOLVE, "src/asrp_core/asset/"),  # 30 s
    "tests/test_t42_compare.py": (*COMPARE, *SOLVE),                          # 16 s
    "tests/test_render_prototype.py": ("tools/render_prototype.py",),         # 3 s, starts Blender
    # The ticket tests of card T-44 that do not need the panel (about 11 minutes together).
    "tests/test_c02_import.py": (*STORE, "src/asrp_core/scene_cli.py", "src/asrp_core/cli_common.py"),
    "tests/test_c02_publish_kill.py": STORE,
    "tests/test_c02_scene_view.py": (*STORE, "src/asrp_core/scene_view.py", "src/asrp_core/scene_cli.py"),
    "tests/test_c02_scene_edit.py": ("src/asrp_core/scene_edit.py", "src/asrp_core/scene_view.py",
                                     "src/asrp_core/scene_cli.py", "src/asrp_core/v1_revision.py"),
    "tests/test_c02_bundle.py": ("src/asrp_core/results", "src/asrp_core/cli_common.py", "src/asrp_core/playback.py"),
    "tests/test_c02_archived_run.py": ("src/asrp_core/legacy_results.py", "src/asrp_core/results",
                                       "src/asrp_core/v1_revision.py", "src/asrp_core/simulate.py",
                                       "src/asrp_core/playback.py"),
    "tests/test_c02_export_playback.py": ("src/asrp_core/export_playback.py", "src/asrp_core/results",
                                          "src/asrp_core/legacy_results.py", "src/asrp_core/revision_store.py"),
    "tests/test_c02_run_revision.py": ("src/asrp_core/run_revision.py", "src/asrp_core/simulate.py",
                                       "src/asrp_core/cli.py", "src/asrp_core/results",
                                       "src/asrp_core/legacy_results.py"),
    "tests/test_c02_job_mailbox.py": ("src/asrp_core/jobs.py", "src/asrp_core/run_revision.py", "src/asrp_core/cli.py"),
    # The one add-on behaviour that guards against a silently wrong result: a cache is attached only to the mesh
    # it was made for (rows, rest coordinates, polygons, ids). About four minutes, in headless Blender.
    "tests/test_c02_attach.py": ("blender_addon/", "src/asrp_core/export_playback.py"),
}

# Bound to the prototype panel, which will be redesigned after the foundation is built. Kept, runnable by name and
# through `tools/verify.py --level panel`, and in no other level.
PANEL = (
    "tests/test_t42_panel.py",
    "tests/test_compare_blender.py",
    "tests/test_c02_open_view.py",
    "tests/test_c02_compare_preview.py",
    "tests/test_c02_addon_boundary.py",
    "tests/test_c02_addon_layout.py",
    "tests/test_c02_blend_save.py",
    "tests/test_c02_edit_document.py",
    "tests/test_c02_locate_store.py",
    "tests/test_c02_job_owner.py",
)
PANEL_SCRIPTS = ("tools/check_panel.py",)

# A change under one of these brings the Blender smoke (manifest, add-on round trip, playback) into the merge level.
BRIDGE = ("blender_addon/", "src/asrp_core/playback.py", "src/asrp_core/export_playback.py",
          "tools/check_blender_addon.py", "tools/check_playback.py")

"""Which tests are too heavy for the everyday run, what each of them guards.

This is the one place (docs/08-engineering-standards.md, section 5). tests/conftest.py skips what is listed here in
a plain run; tools/verify.py brings a heavy test into the merge level when a path it guards changed, runs all of
HEAVY at the release level.

The rule for HEAVY: the everyday run starts no solver and no Blender, and reads none of the lab's large files.
A key is a test file, or one function of it (`tests/test_x.py::test_name`); the value is the path prefixes it guards.
Times are what each took on the development machine on 2026-12-02, to show why it is here.
"""

CLI = ("src/asrp_core/cli.py", "src/asrp_core/cli_common.py")
DOCTOR = ("src/asrp_core/doctor.py",)
# Everything the solver tests exercise through the normal run entry.
SOLVE = ("src/asrp_core/febio.py", "src/asrp_core/run.py",
         "src/asrp_core/embed.py", "src/asrp_core/plausibility.py", 
         "src/asrp_core/trajectory.py", "src/asrp_core/tetmesh.py", "src/asrp_core/skinning.py",
         "src/asrp_core/playback.py", "src/asrp_core/provenance.py", *CLI, *DOCTOR)
# The lips asset and the code that imports it.
ASSET = ("src/asrp_core/asset/", "data/lab_export/", "data/tetmesh/", "tools/build_tetmesh.py")
COMPARE = ("src/asrp_core/compare.py", "src/asrp_core/ziva_compare.py", "src/asrp_core/ziva_export.py",
           "src/asrp_core/export_playback.py", "src/asrp_core/results.py")
STORE = ("src/asrp_core/revision_store.py", )
SCENE_CLI = (*CLI, *STORE, "src/asrp_core/scene_cli.py")
# The T-45 modules and everything they import from the core, plus the test helpers that build their inputs.
T45 = (*SCENE_CLI, "src/asrp_core/scene_v2.py", "src/asrp_core/ziva_bundle.py", 
       "src/asrp_core/edge_provenance.py", "src/asrp_core/scene_view.py", "src/asrp_core/scene_edit.py",
       "src/asrp_core/skinning.py", "src/asrp_core/tetmesh.py", "src/asrp_core/asset/",
       "tests/t45_bundle.py", "tests/c02_support.py")
RESULTS_CLI = (*CLI, *STORE, "src/asrp_core/results", "src/asrp_core/scene_view.py")
# The T-46 modules (build, candidate run, FEBio writer, checks, results) and the helpers that build their inputs.
T46 = (*T45, *RESULTS_CLI, "src/asrp_core/build", "src/asrp_core/profiles/", 
       "src/asrp_core/backends/", "src/asrp_core/checks", "src/asrp_core/scene_edit.py",
       "src/asrp_core/export_playback.py", "src/asrp_core/playback.py", "src/asrp_core/trajectory.py",
       "src/asrp_core/embed.py", "src/asrp_core/plausibility.py", "src/asrp_core/febio.py",
       "src/asrp_core/legacy_v1.py", "src/asrp_core/solver_settings.py",
       "src/asrp_core/run.py", "tests/t46_scene.py", "tests/t46_standin.py")
# the frozen lips-ours v2 store the real-asset tests read through tests/lab_v2.py
LAB_V2 = ("tests/lab_v2.py", "tools/local_paths.py")
REAL_FINAL_SHAPE = (*ASSET, *LAB_V2, "src/asrp_core/final_shape.py", "src/asrp_core/landmark_geometry.py",
                    "src/asrp_core/skinning.py", "src/asrp_core/tetmesh.py")
REAL_LIP_ATTACHMENTS = ("data/lab_export/", "data/asset_inventory.json", "src/asrp_core/asset/coords.py",
                        "tools/lip_attachments.py", "tools/asset_report.py")
LAB_MOTIONS = ("src/asrp_core/motions.py", "src/asrp_core/trajectory.py", "src/asrp_core/lab_motion.py",
               "data/lab_export/trajectories/")

# The session modules (sessions.py, session_*.py) and the segment documents they read and write.
SESSION = ("src/asrp_core/session", "src/asrp_core/segment.py")
T47_SLOW = (*T46, *SOLVE, *SESSION, "src/asrp_core/results", "tests/t47_session.py",
            "tests/t47_standin.py")

# The T-55 session tree, compare, motion and audit tests: each starts the CLI and the stand-in solver many times.
T55 = (*T47_SLOW, *COMPARE, "src/asrp_core/motions.py", "src/asrp_core/lab_motion.py", "tests/c02_support.py",
       "tests/test_t55_support.py", "tests/test_lab_motion.py", "tests/test_t55_review_fixes.py",
       "tests/test_t55_audit.py", "tests/test_t55_run.py")

T57 = ("src/asrp_core/tetgen.py", "src/asrp_core/tetmesh.py", "src/asrp_core/scene_view.py", "tests/t57_support.py",
       "tests/fixtures/t57/", "tools/local_paths.py")

# T-57 S3: the generator wired into the scene layer (import, edit, build). Everything that publishes a tissue mesh, builds it or
# starts a session on it, plus the helpers that make the inputs.
T57_S3 = (*T57, *T47_SLOW, "src/asrp_core/scene_tet.py", "src/asrp_core/scene_edit.py", "src/asrp_core/ziva_bundle.py",
          "src/asrp_core/build_mesh.py", "tests/t57_store.py", "tests/cube_scene.py")

HEAVY = {
    # Real solver runs.
    "tests/test_baseline.py": (*SOLVE, *ASSET, "tools/baseline.py"),         # 112 s; the sealed lips baselines C01
    "tests/test_run.py": SOLVE,                                               # 25 s
    "tests/test_febio.py": ("src/asrp_core/febio.py", *DOCTOR),                # 12 s
    
    # The one test of test_head.py that runs FEBio; the rest of that file stays in the everyday run.
    # The saved lip mesh and the lab's files, which change rarely.
    "tests/test_tetmesh.py": ("src/asrp_core/tetmesh.py", "data/tetmesh/", "tools/build_tetmesh.py"),  # 43 s
    "tests/test_tetmesh_lattice.py": ("src/asrp_core/tetmesh.py", "src/asrp_core/asset/", "data/tetmesh/"),  # 8 s
    "tests/test_lab_facts.py": (*ASSET, "docs/", "src/asrp_core/final_shape.py", "src/asrp_core/landmark_geometry.py", "src/asrp_core/trajectory.py",
                                "src/asrp_core/lab_motion.py",
                                "src/asrp_core/febio.py", "src/asrp_core/plausibility.py", "src/asrp_core/cli.py",
                                *LAB_V2),                                     # 76 s
    "tests/test_lab_motion.py": (*SOLVE, "src/asrp_core/asset/", "src/asrp_core/lab_motion.py", "src/asrp_core/segment.py", "src/asrp_core/revision_store.py", "tests/cube_scene.py",
                                "tests/t47_session.py", "tools/local_paths.py"),  # 6 s
    "tests/test_t42_convert_motion.py": ("src/asrp_core/trajectory.py", "src/asrp_core/cli.py",
                                         "src/asrp_core/asset/", "src/asrp_core/lab_motion.py", "src/asrp_core/segment.py", "src/asrp_core/revision_store.py", "tests/cube_scene.py",
                                         "tests/t47_session.py", "tools/local_paths.py"),             # 8 s
    "tests/test_compare_command.py": (*COMPARE, *SOLVE, "tests/test_t55_compare.py", "tests/test_t55_support.py", "src/asrp_core/asset/"),  # 30 s
    "tests/test_t42_compare.py": (*COMPARE, *SOLVE, *LAB_V2, "tests/test_t55_compare.py", "tests/test_t55_support.py"),                          # 16 s
    "tests/test_final_shape.py::test_real_asset_equals_the_kernel_with_a_settled_like_base": REAL_FINAL_SHAPE,
    "tests/test_final_shape.py::test_real_asset_at_rest_gives_the_base": REAL_FINAL_SHAPE,
    "tests/test_final_shape.py::test_the_bind_pose_model_equals_the_labs_formula_on_the_labs_files": REAL_FINAL_SHAPE,
    "tests/test_final_shape.py::test_the_jaw_input_does_not_change_the_real_result": REAL_FINAL_SHAPE,
    "tests/test_lip_attachments.py::test_exported_sets_have_the_card_counts_and_do_not_overlap": REAL_LIP_ATTACHMENTS,
    "tests/test_lip_attachments.py::test_upper_lip_is_on_the_skull_and_lower_lip_on_the_jaw": REAL_LIP_ATTACHMENTS,
    "tests/test_lip_attachments.py::test_upper_and_lower_groups_are_apart_in_height": REAL_LIP_ATTACHMENTS,
    "tests/test_lip_attachments.py::test_export_matches_the_inventory_it_was_made_from": REAL_LIP_ATTACHMENTS,
    # the frozen lips-ours revision and the committed trajectory files as the tools' fixed baseline
    "tests/test_motions.py::test_the_test_motion_tools_write_segments_that_move_as_the_committed_motions":
        (*LAB_MOTIONS, "src/asrp_core/segment.py", "tools/head_shake_motion.py", "tools/placeholder_jaw_motion.py",
         "tools/local_paths.py"),
    "tests/test_compare.py::test_ziva_against_itself_is_zero_and_shifted_by_one_millimetre_is_one":
        ("src/asrp_core/compare.py", "src/asrp_core/asset/coords.py", "data/lab_export/", "tools/local_paths.py"),
    
    # What is kept of the ticket tests of card T-44: the contract of each command, not its corner cases.
    
    
    
    
    # What is kept of card T-45: the contract of import-bundle, migrate-v1, v2 inspect and the edge query, the store
    # lock, on synthetic bundles. About 65 s of subprocess starts in all, too much for the everyday level.
    "tests/test_t45_import.py": T45,
    "tests/test_t45_identity.py": T45,
    "tests/test_t45_refusals.py": T45,
    # T-45 on the real full-face capture and the lab's lips (data found through tools/local_paths.py; NOT VERIFIED without it).
    "tests/test_t45_real.py": (*T45, "data/lab_export/", "tools/local_paths.py", "tools/ziva_machine_export.py"),  # 43 s
    # The one add-on behaviour that guards against a silently wrong result: a cache is attached only to the mesh
    # it was made for (rows, rest coordinates, polygons, ids). In headless Blender.
    # It drives `asrp results inspect`, `results export-playback` and `scene inspect`, so it guards them too.
    # T-46 on the real lips, the three sealed T-43 baselines, the real FEBio and a headless Blender, and the official
    # FEBio dy01 example (NOT VERIFIED without the sealed baselines, FEBio or Blender).
    "tests/test_t46_real.py": (*T46, *SOLVE, "tools/baseline.py",
                               "tools/check_playback.py", "tests/t46_official.py", "tests/t46_blender_playback.py",
                               "blender_addon/"),
    # T-55 fix round 2: the add-on's load (sweep, receipt and PC2 checks, rate, timeout, doctor) in one headless Blender
    # with a fake core (NOT VERIFIED without Blender).
    "tests/test_t55_playback.py": ("blender_addon/", "tests/t55_blender_loading.py"),
    # T-46 command contracts on a synthetic stand-in solver; the end-to-end milestone stays in fast.
    "tests/test_t46_contract.py": T46,
    # ADR-63 point 2: build, candidate run, results inspect and export through the CLI with the v1 modules unimportable.
    # ADR-63 point 3: the build record per object ID, one tissue under legacy-v1, the run reading it.
    "tests/test_t46_build_objects.py": T46,
    # T-47 slice 2 on the real FEBio: a session chain against one whole input (synthetic scene), the whole-input builder
    # itself (runs today, without the session code), and the sealed lips-ours baseline as one session root
    # (NOT VERIFIED without the sealed baselines or FEBio).
    "tests/test_t47_continuation_real.py": (*T46, *SOLVE, *SESSION, "tests/t47_session.py"),
    "tests/test_t47_harness_real.py": (*T46, *SOLVE, "tests/t47_session.py"),
    "tests/test_t47_baseline_root.py": (*T46, *SOLVE, *SESSION, "tools/baseline.py",
                                        "tools/local_paths.py", "tests/t47_session.py"),
    # T-47 slice 5: the session on the real lips (still, move, omit against one go; E-25's volume ratios as a warning).
    # NOT VERIFIED without the sealed lips-ours baseline or FEBio.
    "tests/test_t47_lips_real.py": (*T46, *SOLVE, *SESSION, "tools/local_paths.py",
                                    "tests/t47_session.py", "tests/test_t47_baseline_root.py"),
    # T-47 slices 1 to 5 on the synthetic scene and the stand-in solver: the refusal tables, the kill, lock and cache
    # transactions, the display bindings, the outside review's findings and the settings start the CLI or the stand-in
    # solver many times (about 200 s in all). The chain end to end (tests/test_t47_session.py), the example agreement
    # and the stand-in's own check stay in the everyday level.
    "tests/test_t47_transactions.py": T47_SLOW,
    "tests/test_t47_bindings.py": T47_SLOW,
    "tests/test_t47_review.py": T47_SLOW,
    "tests/test_t47_settings.py": T47_SLOW,
    "tests/test_t47_examples.py::test_export_state_accepts_a_relative_out_folder": T47_SLOW,  # 3 s, stand-in session
    # T-57 S2: the product generator against the S1 reference arrays, bit for bit: 15 synthetic shapes (22 mirror runs) in both modes,
    # and the 41 lab tissues in both modes (NOT VERIFIED without the Ziva capture). The generator's refusals, checks, mirror and
    # layout tests run the generator many times (about 15 s); they run when T-57 code changes. The document tests stay in the
    # everyday level (tests/test_t57_document.py).
    "tests/test_t57_synth.py": T57,
    "tests/test_t57_lab.py": T57,
    # T-57 S5a: acceptance 6 on the real demo bundle through `import-bundle` and `scene edit set_tet_mesh` (41 tissues, both modes,
    # generated once each here); NOT VERIFIED without the capture. Guards what publishes a mesh, the scene layer and the helpers.
    "tests/test_t57_real.py": (*T57, *T57_S3, "tests/t57_real_support.py", "tests/t45_bundle.py", "tests/c02_support.py"),
    "tests/test_t57_generator.py": T57,
    # The real lips from the frozen lips-ours v2 store (a legacy-v1 build, about 27 s): these skipped as NOT VERIFIED on
    # machines whose .local/paths.json named no baselines_v2, so they sat in the everyday level unnoticed.
    **{f"tests/test_skinning.py::{name}": (*LAB_V2, *T46, "src/asrp_core/skinning.py") for name in (
        "test_the_converted_matrices_put_the_rest_lips_back_within_a_thousandth_of_a_millimetre",
        "test_the_fast_formula_equals_the_general_matrix_skinning_when_landmarks_move",
        "test_our_result_matches_the_labs_own_formula_on_the_labs_own_files",
        "test_the_comparison_can_fail_lab_weights_shifted_by_one_landmark_miss_the_threshold",
        "test_the_real_geometry_matrix_takes_the_lips_back_to_their_local_space_and_out_again")},
    # T-57 S3: import, cache, faults, set_tet_mesh, creation checks, the legacy-v1 build of generated meshes (two genus-1 and fold
    # samples), and the session chain that must never call the generator. Child processes patch the generator and the publish seams.
    "tests/test_t57_import.py": T57_S3,
    "tests/test_t57_edit.py": T57_S3,
    "tests/test_t57_build.py": T57_S3,
    # T-57 S4: check (d) under policy /2 through the real session entries (split and welded generated mesh, stand-in solver).
    "tests/test_t57_checks_d_session.py": T57_S3,
    # T-55: about 98 s together in the everyday level on 2026-12-11 (fix2 24 s, review_fixes 19 s, audit 11 s, compare,
    # tree, motion, run 9 to 10 s each, tools 5 s), which took that level to 126 s against its 60 s budget.
    "tests/test_t55_fix2.py": T55,
    "tests/test_t55_review_fixes.py": T55,
    "tests/test_t55_audit.py": T55,
    "tests/test_t55_compare.py": T55,
    "tests/test_t55_tree.py": T55,
    "tests/test_t55_motion.py": T55,
    "tests/test_t55_run.py": T55,
    "tests/test_t55_tools.py": T55,
}

# The release level runs these two at a time and every other file three at a time (docs/08, section 5): they start
# a real lip or whole-face solve, read the whole-face capture, or start Blender, and the coming whole-face solves
# will need more memory. A new test file that does any of this goes here.
RESOURCE_HEAVY = (
    "tests/test_t46_real.py",                # real lips at 1 and default threads, Blender, dy01
    "tests/test_baseline.py",                # the three sealed lip baselines rerun (C01)
    
    "tests/test_t45_real.py",                # the whole-face capture
    "tests/test_tetmesh.py",                 # the saved lip mesh settling in FEBio
    "tests/test_t47_lips_real.py",           # a real lip session chain, its one-go input and a cold start
    "tests/test_t47_baseline_root.py",       # the sealed lips-ours trajectory as one real session root
    "tests/test_t57_real.py",                # the real import and the all-on edit of the 41 lab tissues (about 8 min)
)

# Seconds each file took in a release run on the development machine (main c79f99a, 2026-12-08, one process).
# Only used to balance the release processes; a file missing here counts as one second.
SECONDS = {
    "tests/test_t46_real.py": 319, "tests/test_baseline.py": 95, 
    "tests/test_t46_contract.py": 63, "tests/test_lab_facts.py": 63,
    "tests/test_t45_real.py": 190, "tests/test_tetmesh.py": 38,
    "tests/test_compare_command.py": 23, 
    "tests/test_run.py": 19, "tests/test_t42_compare.py": 19,
    "tests/test_t45_refusals.py": 17, "tests/test_t45_import.py": 17,
    "tests/test_t42_convert_motion.py": 15, 
    "tests/test_t46_milestone.py": 8, "tests/test_t45_identity.py": 8, 
    "tests/test_tetmesh_lattice.py": 7, "tests/test_lab_motion.py": 6,
    "tests/test_t46_build_objects.py": 6, "tests/test_skinning.py": 4, "tests/test_final_shape.py": 3,
    "tests/test_smooth_motion.py": 3, "tests/test_lip_attachments.py": 3,
    "tests/test_febio.py": 2,
    # T-47, measured on its branch after the last review round (2026-12-09, one process, ASRP_HEAVY=1 ASRP_SLOW=1).
    "tests/test_t47_lips_real.py": 150, "tests/test_t47_review.py": 140, "tests/test_t47_transactions.py": 121,
    "tests/test_t47_baseline_root.py": 64, "tests/test_t47_settings.py": 29, "tests/test_t47_bindings.py": 19,
    "tests/test_t47_continuation_real.py": 14, "tests/test_t47_session.py": 5, "tests/test_t47_harness_real.py": 4,
    "tests/test_t47_examples.py": 3,
    # T-57 S2, measured 2026-12-11 with the product generator (one process, ASRP_HEAVY=1).
    "tests/test_t57_lab.py": 2, "tests/test_t57_real.py": 560, "tests/test_t57_synth.py": 35, "tests/test_t57_generator.py": 15,
    "tests/test_t57_import.py": 120, "tests/test_t57_edit.py": 60, "tests/test_t57_build.py": 60,
    # T-57 S4, 2026-12-12 (one process, ASRP_HEAVY=1, with a reference rule; the real policy /2 code is not written yet).
    "tests/test_t57_checks_d_session.py": 14,
    # T-55, the everyday-level times of 2026-12-11.
    "tests/test_t55_fix2.py": 24, "tests/test_t55_review_fixes.py": 19, "tests/test_t55_audit.py": 11,
    "tests/test_t55_compare.py": 10, "tests/test_t55_tree.py": 10, "tests/test_t55_motion.py": 10,
    "tests/test_t55_run.py": 9, "tests/test_t55_tools.py": 5,
}


# A change under one of these brings the Blender smoke (manifest, add-on round trip, playback) into the merge level.
BRIDGE = ("blender_addon/", "src/asrp_core/playback.py", "src/asrp_core/export_playback.py",
          "tools/check_blender_addon.py", "tools/check_playback.py",
          # the playback smoke builds a real session and loads its manifests through the core
          *SESSION, "src/asrp_core/results", "tests/t47_session.py")

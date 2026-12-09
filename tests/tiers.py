"""Which tests are too heavy for the everyday run, what each of them guards, and what belongs to the prototype panel.

This is the one place (docs/08-engineering-standards.md, section 5). tests/conftest.py skips what is listed here in
a plain run; tools/verify.py brings a heavy test into the merge level when a path it guards changed, runs all of
HEAVY at the release level, and runs PANEL only at the panel level.

The rule for HEAVY: the everyday run starts no solver and no Blender, and reads none of the lab's large files.
A key is a test file, or one function of it (`tests/test_x.py::test_name`); the value is the path prefixes it guards.
Times are what each took on the development machine on 2026-12-02, to show why it is here.
"""

CLI = ("src/asrp_core/cli.py", "src/asrp_core/cli_common.py")
DOCTOR = ("src/asrp_core/doctor.py",)
# Everything the solver tests exercise through the normal run entry.
SOLVE = ("src/asrp_core/generate.py", "src/asrp_core/simulate.py", "src/asrp_core/febio.py", "src/asrp_core/run.py",
         "src/asrp_core/embed.py", "src/asrp_core/plausibility.py", "src/asrp_core/scene.py",
         "src/asrp_core/trajectory.py", "src/asrp_core/tetmesh.py", "src/asrp_core/skinning.py",
         "src/asrp_core/playback.py", "src/asrp_core/provenance.py", *CLI, *DOCTOR)
# The lips asset and the code that imports it.
ASSET = ("src/asrp_core/asset/", "data/lab_export/", "data/tetmesh/", "tools/build_tetmesh.py")
COMPARE = ("src/asrp_core/compare.py", "src/asrp_core/ziva_compare.py", "src/asrp_core/ziva_export.py")
STORE = ("src/asrp_core/revision_store.py", "src/asrp_core/v1_revision.py")
SCENE_CLI = (*CLI, *STORE, "src/asrp_core/scene_cli.py")
# The T-45 modules and everything they import from the core, plus the test helpers that build their inputs.
T45 = (*SCENE_CLI, "src/asrp_core/scene_v2.py", "src/asrp_core/ziva_bundle.py", "src/asrp_core/scene_migration.py",
       "src/asrp_core/edge_provenance.py", "src/asrp_core/scene_view.py", "src/asrp_core/scene_edit.py",
       "src/asrp_core/scene.py", "src/asrp_core/skinning.py", "src/asrp_core/tetmesh.py", "src/asrp_core/asset/",
       "tests/t45_bundle.py", "tests/c02_support.py")
RESULTS_CLI = (*CLI, *STORE, "src/asrp_core/results", "src/asrp_core/scene_view.py")
# The T-46 modules (build, candidate run, FEBio writer, checks, results) and the helpers that build their inputs.
T46 = (*T45, *RESULTS_CLI, "src/asrp_core/build", "src/asrp_core/profiles/", "src/asrp_core/candidate_run",
       "src/asrp_core/backends/", "src/asrp_core/checks", "src/asrp_core/scene_edit.py",
       "src/asrp_core/export_playback.py", "src/asrp_core/playback.py", "src/asrp_core/trajectory.py",
       "src/asrp_core/embed.py", "src/asrp_core/plausibility.py", "src/asrp_core/febio.py",
       "src/asrp_core/legacy_v1.py", "src/asrp_core/solver_settings.py",
       "src/asrp_core/run.py", "src/asrp_core/generate.py", "tests/t46_scene.py", "tests/t46_standin.py")
REAL_SKINNING = (*ASSET, "src/asrp_core/skinning.py", "src/asrp_core/scene.py", "src/asrp_core/tetmesh.py",
                 "tests/landmark_layer_check.py", "tools/local_paths.py")
REAL_FINAL_SHAPE = (*ASSET, "src/asrp_core/final_shape.py", "src/asrp_core/skinning.py", "src/asrp_core/scene.py",
                    "src/asrp_core/tetmesh.py", "tools/local_paths.py")
REAL_LIP_ATTACHMENTS = ("data/lab_export/", "data/asset_inventory.json", "src/asrp_core/asset/coords.py",
                        "tools/lip_attachments.py", "tools/asset_report.py")
LAB_MOTIONS = ("src/asrp_core/motions.py", "src/asrp_core/trajectory.py", "data/lab_export/trajectories/")

T47_SLOW = (*T46, *SOLVE, "src/asrp_core/session", "src/asrp_core/results", "tests/t47_session.py",
            "tests/t47_standin.py")

HEAVY = {
    # Real solver runs.
    "tests/test_baseline.py": (*SOLVE, *ASSET, "tools/baseline.py"),         # 112 s; the sealed lips baselines C01
    "tests/test_generate.py": (*SOLVE, "src/asrp_core/asset/"),               # 35 s
    "tests/test_run.py": SOLVE,                                               # 25 s
    "tests/test_simulate.py": SOLVE,                                          # 15 s
    "tests/test_febio.py": ("src/asrp_core/febio.py", *DOCTOR),                # 12 s
    "tests/test_s3_attachment.py": ("src/asrp_core/generate.py", "src/asrp_core/febio.py", *DOCTOR),  # 7 s
    "tests/test_prototype.py": (*ASSET, *SOLVE),                              # two fine-mesh lip runs; needs ASRP_SLOW=1
    # The one test of test_head.py that runs FEBio; the rest of that file stays in the everyday run.
    "tests/test_head.py::test_a_moving_skull_with_hard_tissue_passes_b_and_b2_and_a_wrong_expected_transform_fails_b":
        SOLVE,
    "tests/test_smooth_motion.py::test_real_febio_follows_a_plate_moved_by_the_smooth_curve":
        (*SOLVE, "tests/cube_scene.py", "tests/test_generate.py"),
    # The saved lip mesh and the lab's files, which change rarely.
    "tests/test_tetmesh.py": ("src/asrp_core/tetmesh.py", "data/tetmesh/", "tools/build_tetmesh.py"),  # 43 s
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
    "tests/test_skinning.py::test_the_converted_matrices_put_the_rest_lips_back_within_a_thousandth_of_a_millimetre":
        REAL_SKINNING,
    "tests/test_skinning.py::test_the_fast_formula_equals_the_general_matrix_skinning_when_landmarks_move": REAL_SKINNING,
    "tests/test_skinning.py::test_our_result_matches_the_labs_own_formula_on_the_labs_own_files": REAL_SKINNING,
    "tests/test_skinning.py::test_the_comparison_can_fail_lab_weights_shifted_by_one_landmark_miss_the_threshold":
        REAL_SKINNING,
    "tests/test_skinning.py::test_the_real_geometry_matrix_takes_the_lips_back_to_their_local_space_and_out_again":
        REAL_SKINNING,
    "tests/test_final_shape.py::test_real_asset_equals_the_kernel_with_a_settled_like_base": REAL_FINAL_SHAPE,
    "tests/test_final_shape.py::test_real_asset_at_rest_gives_the_base": REAL_FINAL_SHAPE,
    "tests/test_final_shape.py::test_the_bind_pose_model_equals_the_labs_formula_on_the_labs_files": REAL_FINAL_SHAPE,
    "tests/test_final_shape.py::test_the_jaw_input_does_not_change_the_real_result": REAL_FINAL_SHAPE,
    "tests/test_lip_attachments.py::test_exported_sets_have_the_card_counts_and_do_not_overlap": REAL_LIP_ATTACHMENTS,
    "tests/test_lip_attachments.py::test_upper_lip_is_on_the_skull_and_lower_lip_on_the_jaw": REAL_LIP_ATTACHMENTS,
    "tests/test_lip_attachments.py::test_upper_and_lower_groups_are_apart_in_height": REAL_LIP_ATTACHMENTS,
    "tests/test_lip_attachments.py::test_export_matches_the_inventory_it_was_made_from": REAL_LIP_ATTACHMENTS,
    "tests/test_motions.py::test_the_committed_head_shake_is_listed_as_ours_without_landmarks": LAB_MOTIONS,
    "tests/test_motions.py::test_the_three_committed_motions_have_their_titles_in_the_prototype_order": LAB_MOTIONS,
    "tests/test_motions.py::test_the_committed_test_motions_are_what_their_tools_write_for_a_freshly_imported_scene":
        (*ASSET, "src/asrp_core/scene.py", "src/asrp_core/trajectory.py", "tools/head_shake_motion.py",
         "tools/placeholder_jaw_motion.py"),
    "tests/test_compare.py::test_ziva_against_itself_is_zero_and_shifted_by_one_millimetre_is_one":
        ("src/asrp_core/compare.py", "src/asrp_core/asset/coords.py", "data/lab_export/", "tools/local_paths.py"),
    "tests/test_ziva_comparison_report.py::test_the_report_in_the_repository_is_what_the_tool_writes_today":
        (*ASSET, *SOLVE, *COMPARE, "tools/ziva_comparison.py", "tools/head_shake_motion.py", "tools/local_paths.py",
         "data/preview/ziva_comparison.json"),
    "tests/test_render_prototype.py": ("tools/render_prototype.py",),         # 3 s, starts Blender
    # What is kept of the ticket tests of card T-44: the contract of each command, not its corner cases.
    "tests/test_c02_import.py": SCENE_CLI,
    "tests/test_c02_scene_view.py": (*SCENE_CLI, "src/asrp_core/scene_view.py"),
    "tests/test_c02_scene_edit.py": (*SCENE_CLI, "src/asrp_core/scene_edit.py", "src/asrp_core/scene_view.py"),
    "tests/test_c02_bundle.py": (*RESULTS_CLI, "src/asrp_core/playback.py"),
    "tests/test_c02_archived_run.py": (*RESULTS_CLI, "src/asrp_core/legacy_results.py", "src/asrp_core/simulate.py",
                                       "src/asrp_core/playback.py"),
    "tests/test_c02_export_playback.py": (*RESULTS_CLI, *SOLVE, "src/asrp_core/export_playback.py",
                                          "src/asrp_core/legacy_results.py"),
    "tests/test_c02_run_revision.py": (*RESULTS_CLI, *SOLVE, "src/asrp_core/run_revision.py", "src/asrp_core/jobs.py",
                                       "src/asrp_core/legacy_results.py"),
    "tests/test_c02_job_mailbox.py": (*RESULTS_CLI, *SOLVE, "src/asrp_core/jobs.py", "src/asrp_core/run_revision.py"),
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
    "tests/test_c02_attach.py": (*RESULTS_CLI, "blender_addon/", "src/asrp_core/export_playback.py",
                                 "src/asrp_core/playback.py"),
    # T-46 on the real lips, the three sealed T-43 baselines, the real FEBio and a headless Blender, and the official
    # FEBio dy01 example (NOT VERIFIED without the sealed baselines, FEBio or Blender).
    "tests/test_t46_real.py": (*T46, *SOLVE, "src/asrp_core/scene_migration.py", "tools/baseline.py",
                               "tools/check_playback.py", "tests/t46_official.py", "tests/t46_blender_playback.py",
                               "blender_addon/"),
    # T-46 command contracts on a synthetic stand-in solver; the end-to-end milestone stays in fast.
    "tests/test_t46_contract.py": T46,
    # ADR-63 point 2: build, candidate run, results inspect and export through the CLI with the v1 modules unimportable.
    "tests/test_t46_without_v1.py": (*T46, "tests/test_import_direction.py"),
    # ADR-63 point 3: the build record per object ID, one tissue under legacy-v1, the run reading it.
    "tests/test_t46_build_objects.py": T46,
    # T-47 slice 2 on the real FEBio: a session chain against one whole input (synthetic scene), the whole-input builder
    # itself (runs today, without the session code), and the sealed lips-ours baseline as one session root
    # (NOT VERIFIED without the sealed baselines or FEBio).
    "tests/test_t47_continuation_real.py": (*T46, *SOLVE, "src/asrp_core/session", "tests/t47_session.py"),
    "tests/test_t47_harness_real.py": (*T46, *SOLVE, "tests/t47_session.py"),
    "tests/test_t47_baseline_root.py": (*T46, *SOLVE, "src/asrp_core/session", "tools/baseline.py",
                                        "tools/local_paths.py", "tests/t47_session.py"),
    # T-47 slice 5: the session on the real lips (still, move, omit against one go; E-25's volume ratios as a warning).
    # NOT VERIFIED without the sealed lips-ours baseline or FEBio.
    "tests/test_t47_lips_real.py": (*T46, *SOLVE, "src/asrp_core/session", "tools/local_paths.py",
                                    "tests/t47_session.py", "tests/test_t47_baseline_root.py"),
    # T-47 slices 1 to 3 on the synthetic scene and the stand-in solver: a few tests per file stay in the
    # everyday level (about 8 s) to show each slice runs end to end; the refusal cases, the parametrized
    # gates and the kill, lock and cache transactions (each starts the stand-in solver or the CLI many times,
    # about 230 s in all) run here. Times are per function with its parametrized cases, 2026-12-08.
    # test_t47_transactions.py
    "tests/test_t47_transactions.py::test_the_session_sequence_runs_with_the_eight_v1_modules_unimportable_and_readers_are_strict": T47_SLOW,  # 7.7 s
    "tests/test_t47_transactions.py::test_a_time_out_is_solver_failed_kills_the_solver_and_changes_nothing": T47_SLOW,  # 7.5 s
    # The two fixtures below cost 3-4 s each; slice 2's end-to-end chain in test_t47_session.py stays fast.
    "tests/test_t47_transactions.py::test_the_same_parent_and_input_is_reused_without_the_solver_and_moves_the_pointer": T47_SLOW,
    "tests/test_t47_transactions.py::test_each_comparison_state_keeps_position_velocity_and_stress_of_everything_at_its_own_frames": T47_SLOW,
    "tests/test_t47_transactions.py::test_a_second_writer_is_refused_at_once_readers_go_on_and_a_killed_writers_lock_blocks_nothing": T47_SLOW,  # 11.2 s
    "tests/test_t47_transactions.py::test_a_cache_with_a_file_missing_and_one_with_other_bytes_are_told_apart_and_a_damaged_cache_can_be_cleared": T47_SLOW,  # 6.3 s
    "tests/test_t47_transactions.py::test_clear_archive_keeps_the_results_and_the_id_refuses_continuing_and_can_run_twice": T47_SLOW,  # 5.4 s
    "tests/test_t47_transactions.py::test_a_killed_advance_publishes_nothing_changes_nothing_and_the_next_write_succeeds": T47_SLOW,  # 9.6 s
    "tests/test_t47_transactions.py::test_a_finished_request_is_reused_after_the_parents_cache_was_cleared": T47_SLOW,  # 4.4 s
    "tests/test_t47_transactions.py::test_a_failed_must_do_check_publishes_nothing_and_changes_nothing": T47_SLOW,  # 4.2 s
    "tests/test_t47_transactions.py::test_a_run_whose_log_fails_while_its_restart_files_are_complete_is_solver_failed_and_publishes_nothing": T47_SLOW,  # 3.4 s each
    "tests/test_t47_transactions.py::test_two_inputs_on_one_parent_give_two_children_that_touch_neither_each_other_nor_the_parent": T47_SLOW,  # 4.1 s
    "tests/test_t47_transactions.py::test_a_state_published_while_the_pointer_could_not_move_is_complete_and_the_same_request_moves_it": T47_SLOW,  # 4.1 s
    "tests/test_t47_transactions.py::test_a_bad_record_in_a_comparison_childs_stress_file_is_refused_at_that_file_and_publishes_nothing": T47_SLOW,  # 7.6 s
    "tests/test_t47_transactions.py::test_the_end_state_of_a_kill_between_the_two_publication_steps_is_reused_and_the_pointer_moved": T47_SLOW,  # 3.9 s
    "tests/test_t47_transactions.py::test_a_comparison_session_locks_its_plan_and_its_root_asks_for_all_nodes_and_all_elements": T47_SLOW,  # 3.6 s
    "tests/test_t47_transactions.py::test_a_live_child_state_reads_and_exports_without_the_store_its_parent_or_any_cache": T47_SLOW,  # 4.9 s
    "tests/test_t47_transactions.py::test_a_session_folder_of_exactly_100_characters_runs_a_root_and_a_child": T47_SLOW,  # 3.2 s
    "tests/test_t47_transactions.py::test_a_damaged_published_state_with_the_same_identity_is_refused_never_recomputed_over": T47_SLOW,  # 3.1 s
    "tests/test_t47_transactions.py::test_a_session_folder_moved_to_another_path_continues": T47_SLOW,  # 3.1 s
    "tests/test_t47_transactions.py::test_the_same_file_on_two_parents_with_equal_end_values_gives_two_states_differing_only_by_the_parent": T47_SLOW,  # 2.2 s
    "tests/test_t47_transactions.py::test_the_package_works_after_it_was_moved_and_exporting_again_and_exporting_an_export_behave_as_2_10_says": T47_SLOW,  # 2.2 s
    "tests/test_t47_transactions.py::test_another_solver_program_is_refused_with_environment_mismatch": T47_SLOW,  # 4.0 s
    "tests/test_t47_transactions.py::test_another_effective_thread_count_is_refused_and_the_locked_one_runs": T47_SLOW,  # 1.9 s
    "tests/test_t47_transactions.py::test_the_same_root_in_another_session_is_another_state_with_the_same_arrays": T47_SLOW,  # 1.6 s
    "tests/test_t47_transactions.py::test_the_two_lineages_never_share_a_state_and_differ_only_in_the_plan": T47_SLOW,  # 1.6 s
    "tests/test_t47_transactions.py::test_two_sessions_from_one_revision_with_other_thread_counts_share_the_build_and_lock_other_settings": T47_SLOW,  # 1.3 s
    "tests/test_t47_transactions.py::test_moving_a_rigid_surface_without_a_solver_curve_is_another_state": T47_SLOW,  # 0.9 s
    "tests/test_t47_transactions.py::test_another_interpolation_is_another_state_and_its_settings_digest_says_so": T47_SLOW,  # 0.9 s
    "tests/test_t47_transactions.py::test_a_different_settle_window_is_another_state": T47_SLOW,  # 0.9 s
    "tests/test_t47_transactions.py::test_session_create_refuses_as_2_9_says_and_writes_nothing": T47_SLOW,  # 6.2 s
    "tests/test_t47_transactions.py::test_two_creates_of_one_folder_at_the_same_time_give_one_session_and_one_conflict": T47_SLOW,  # 0.7 s
    "tests/test_t47_transactions.py::test_what_must_not_change_a_state_id": T47_SLOW,  # 2.3 s
    "tests/test_t47_transactions.py::test_export_state_prints_the_packages_own_digest_and_the_live_one": T47_SLOW,  # 0.8 s
    "tests/test_t47_transactions.py::test_session_create_onto_an_existing_folder_is_a_conflict_and_leaves_it_as_it_was": T47_SLOW,  # 0.4 s
    # The last two of the file, moved 2026-12-09 to keep the fast level under its limit: together they were the only
    # users of the file's world fixture in the everyday run (4.2 s setup).
    "tests/test_t47_transactions.py::test_a_reader_recomputes_the_settings_digest_and_the_id_from_the_files": T47_SLOW,  # 4.2 s setup
    "tests/test_t47_transactions.py::test_a_package_whose_stream_array_has_other_bytes_is_refused_by_inspect_at_that_array": T47_SLOW,  # 1.5 s
    # test_t47_bindings.py
    "tests/test_t47_bindings.py::test_returning_to_neutral_gives_frames_0_to_14_of_a_cold_start_within_1e_9_mm": T47_SLOW,  # 6.3 s
    "tests/test_t47_bindings.py::test_a_nonzero_row_on_an_unsolved_base_physics_channel_is_refused_before_solving_and_zeros_publish": T47_SLOW,  # 1.6 s plus the shared session (4.4 s)
    # the four tests below share one session fixture (4.4 s setup: create, root and three children)
    "tests/test_t47_bindings.py::test_an_eye_only_segment_moves_the_eye_surface_by_w_times_t_and_nothing_else": T47_SLOW,
    "tests/test_t47_bindings.py::test_a_forehead_only_segment_moves_the_brow_surface_by_both_channels": T47_SLOW,
    "tests/test_t47_bindings.py::test_a_child_that_omits_the_eye_channels_holds_the_eye_where_the_eye_segment_left_it": T47_SLOW,
    "tests/test_t47_bindings.py::test_the_layer_rules_of_3_2_hold_in_every_state": T47_SLOW,
    "tests/test_t47_bindings.py::test_build_refuses_the_binding_combinations_of_scene_and_data_1_and_writes_nothing": T47_SLOW,  # 1.1 s each, two builds
    "tests/test_t47_bindings.py::test_the_candidate_entry_refuses_the_four_binding_build_as_unsupported_before_a_run": T47_SLOW,  # 2.0 s
    "tests/test_t47_bindings.py::test_a_sealed_build_whose_bindings_share_a_channel_is_refused_where_it_is_read": T47_SLOW,  # 2.9 s
    "tests/test_t47_bindings.py::test_a_driven_reference_surface_whose_final_stays_at_rest_fails_the_state_and_its_neighbour_publishes": T47_SLOW,  # 1.8 s plus the shared session
    "tests/test_t47_bindings.py::test_a_driven_channel_whose_skin_column_is_all_zero_is_refused_before_solving_and_zero_rows_publish": T47_SLOW,  # 4.1 s: own session, root and two children
    # test_t47_review.py: the outside review's findings (G-22..G-30), stand-in sessions throughout
    "tests/test_t47_review.py": T47_SLOW,
    # test_t47_examples.py (the example agreement tests stay in the everyday level: no solver, 0.5 s)
    "tests/test_t47_examples.py::test_export_state_accepts_a_relative_out_folder": T47_SLOW,  # 2.5 s, stand-in session
    # test_t47_settings.py
    "tests/test_t47_settings.py::test_the_build_names_its_own_revision_so_a_store_with_a_newer_one_does_not_change_the_settings": T47_SLOW,  # 3.6 s
    "tests/test_t47_settings.py::test_a_published_candidate_result_inspects_and_exports_the_same_after_the_store_and_the_build_are_gone": T47_SLOW,  # 2.9 s
    "tests/test_t47_settings.py::test_a_settings_file_changes_substeps_rhoi_and_interpolation_on_the_same_build_and_is_copied": T47_SLOW,  # 1.8 s
    "tests/test_t47_settings.py::test_the_thread_count_of_a_run_changes_the_run_record_and_not_the_build": T47_SLOW,  # 1.5 s
    "tests/test_t47_settings.py::test_with_a_scene_that_declares_nothing_else_the_run_records_and_sends_the_defaults": T47_SLOW,  # 1.8 s
    "tests/test_t47_settings.py::test_a_scene_that_declares_smooth_motion_and_newmark_shows_it_in_the_curves_and_in_the_segment_record": T47_SLOW,  # 1.8 s
    "tests/test_t47_settings.py::test_a_settings_file_with_only_rhoi_keeps_the_scenes_substeps": T47_SLOW,  # 1.5 s
    "tests/test_t47_settings.py::test_the_refusal_harness_lets_a_good_command_through_and_the_solver_starts": T47_SLOW,  # 1.1 s
    "tests/test_t47_settings.py::test_the_build_is_format_2_and_its_physical_part_has_gravity_damping_and_fps_with_their_sources": T47_SLOW,  # 3.1 s
    "tests/test_t47_settings.py::test_a_scene_that_does_not_declare_its_substeps_is_refused_and_nothing_is_defaulted": T47_SLOW,  # 1.0 s
    "tests/test_t47_settings.py::test_a_store_whose_revision_was_altered_is_refused_by_its_digest": T47_SLOW,  # 0.5 s
    "tests/test_t47_settings.py::test_a_store_that_does_not_have_the_revision_the_build_names_is_missing": T47_SLOW,  # 0.5 s
    "tests/test_t47_settings.py::test_a_bad_settings_file_is_refused_by_the_candidate_run_before_a_run_exists": T47_SLOW,  # 3.2 s
    "tests/test_t47_settings.py::test_a_store_with_another_identity_is_refused_as_a_store_mismatch": T47_SLOW,  # 0.5 s
    "tests/test_t47_settings.py::test_the_callers_own_expected_identity_is_checked_too": T47_SLOW,  # 0.5 s
    "tests/test_t47_settings.py::test_a_store_that_is_not_there_is_missing": T47_SLOW,  # 0.5 s
    "tests/test_t47_settings.py::test_a_candidate_run_with_the_wrong_frame_rate_for_the_build_is_refused_before_a_run_exists": T47_SLOW,  # 0.4 s
    "tests/test_t47_settings.py::test_an_old_format_build_folder_is_refused_as_unsupported_before_a_run_exists": T47_SLOW,  # 0.4 s
    "tests/test_t47_settings.py::test_a_runs_folder_inside_the_store_is_refused_and_the_store_is_untouched": T47_SLOW,  # 0.8 s
    "tests/test_t47_settings.py::test_a_missing_store_option_is_a_usage_error_and_nothing_is_created": T47_SLOW,  # 0.3 s
    "tests/test_t47_settings.py::test_the_recorded_settings_cannot_be_changed_in_a_published_result_without_the_inspect_noticing": T47_SLOW,  # 0.3 s
    # moved 2026-12-09 to keep the fast level under its limit (a build and a candidate run each)
    "tests/test_t47_settings.py::test_a_scene_that_declares_other_values_shows_them_in_the_solver_input_and_in_the_record": T47_SLOW,  # 2.9 s
    "tests/test_t47_settings.py::test_a_reader_recomputes_the_build_id_from_the_record_alone": T47_SLOW,  # 2.1 s
    # test_t47_session_settings.py
    "tests/test_t47_session_settings.py::test_other_substeps_on_the_same_revision_is_the_same_build_and_other_settings_in_the_state_identity": T47_SLOW,  # 3.0 s
    "tests/test_t47_session_settings.py::test_substeps_declared_nowhere_is_refused_at_settings_and_a_file_that_gives_them_is_enough": T47_SLOW,  # 2.1 s
    "tests/test_t47_session_settings.py::test_the_settings_refusal_cases_are_wrong_only_where_they_say": T47_SLOW,  # 1.9 s
    "tests/test_t47_session_settings.py::test_a_scene_without_rhoi_gets_the_default_and_says_so": T47_SLOW,  # 1.6 s
    "tests/test_t47_session_settings.py::test_a_revision_with_a_session_setting_still_under_solver_is_refused_by_build_candidate_run_and_session_create": T47_SLOW,  # 4.8 s
    "tests/test_t47_session_settings.py::test_the_repointed_build_harness_runs_when_the_revision_is_clean": T47_SLOW,  # 1.2 s
    "tests/test_t47_session_settings.py::test_scene_edit_cannot_change_session_defaults_and_an_allowed_edit_carries_them_over": T47_SLOW,  # 3.0 s
    "tests/test_t47_session_settings.py::test_session_create_takes_each_setting_from_the_file_then_the_scene_and_copies_the_file": T47_SLOW,  # 3.8 s
    "tests/test_t47_session_settings.py::test_a_hand_written_settings_file_in_any_key_order_and_spacing_is_accepted_and_copied_as_written": T47_SLOW,  # 0.8 s
    "tests/test_t47_session_settings.py::test_migration_writes_the_declared_session_settings_into_session_defaults_and_none_into_solver": T47_SLOW,  # 1.3 s
    "tests/test_t47_session_settings.py::test_migration_of_a_scene_that_declares_only_its_substeps_writes_only_that": T47_SLOW,  # 0.6 s
    "tests/test_t47_session_settings.py::test_bundle_import_writes_the_ziva_solvers_substeps_into_session_defaults": T47_SLOW,  # 0.5 s
    "tests/test_t47_session_settings.py::test_a_bad_settings_file_is_refused_by_session_create_before_anything_is_written": T47_SLOW,  # 6.5 s
    # test_t47_session.py
    "tests/test_t47_session.py::test_legal_inputs_next_to_the_refusals": T47_SLOW,  # 2.4 s
    "tests/test_t47_session.py::test_a_volume_ratio_outside_the_band_publishes_with_the_warning": T47_SLOW,  # 1.1 s
    "tests/test_t47_session.py::test_a_normal_ending_fault_in_the_raw_records_is_refused_before_a_state_exists": T47_SLOW,  # 9.9 s
    "tests/test_t47_session.py::test_an_inverted_element_is_refused": T47_SLOW,  # 0.9 s
    "tests/test_t47_session.py::test_a_hard_attached_tissue_that_leaves_its_bone_is_refused": T47_SLOW,  # 0.9 s
    "tests/test_t47_session.py::test_a_run_that_did_not_end_right_is_solver_failed": T47_SLOW,  # 4.0 s
    "tests/test_t47_session.py::test_a_root_with_too_few_records_is_refused_too": T47_SLOW,  # 0.8 s
    "tests/test_t47_session.py::test_a_spring_anchor_that_leaves_its_body_is_refused": T47_SLOW,  # 0.8 s
    "tests/test_t47_session.py::test_a_gravity_root_whose_tissue_did_not_settle_is_refused_at_c": T47_SLOW,  # 0.7 s
    "tests/test_t47_session.py::test_a_bad_child_segment_is_refused_where_3_1_says": T47_SLOW,  # 3.0 s
    "tests/test_t47_session.py::test_a_segment_that_is_not_strict_json_is_refused_at_the_file": T47_SLOW,  # 1.8 s
    "tests/test_t47_session.py::test_a_child_that_pulls_a_held_channel_back_to_zero_is_a_seam_mismatch": T47_SLOW,  # 0.5 s
    "tests/test_t47_session.py::test_a_landmark_seam_mismatch_names_the_landmark_row_0": T47_SLOW,  # 0.5 s
    "tests/test_t47_session.py::test_a_bad_root_segment_is_refused_where_3_1_says": T47_SLOW,  # 9.9 s
    "tests/test_t47_session.py::test_an_unknown_format_is_unsupported": T47_SLOW,  # 0.5 s
    "tests/test_t47_session.py::test_a_child_seam_that_differs_from_the_parents_end_is_refused_with_actual_and_expected": T47_SLOW,  # 0.5 s
    "tests/test_t47_session.py::test_results_inspect_accepts_the_state": T47_SLOW,  # 1.0 s
    # test_t47_harness.py
    "tests/test_t47_harness.py::test_febio_defaults_for_a_missing_control_item": T47_SLOW,  # 1.3 s
    "tests/test_t47_harness.py::test_a_restart_told_to_hang_mid_run_has_also_written_its_first_archive": T47_SLOW,  # 0.9 s
    "tests/test_t47_harness.py::test_a_restart_told_to_hang_after_its_first_dump_has_written_the_archive_at_its_start_time": T47_SLOW,  # 0.9 s
    "tests/test_t47_harness.py::test_a_root_told_to_hang_hangs_after_its_first_step_reports_its_pid_and_dies_with_its_tree": T47_SLOW,  # 0.7 s
    "tests/test_t47_harness.py::test_python_cpu_count_sets_the_thread_count_the_product_would_use": T47_SLOW,  # 0.7 s
    "tests/test_t47_harness.py::test_a_stress_defect_spoils_one_record_of_the_stress_file_only": T47_SLOW,  # 1.0 s
    "tests/test_t47_harness.py::test_a_restart_asked_for_element_data_of_rigid_stubs_crashes_like_febio_4_13_and_a_root_does_not": T47_SLOW,  # 1.0 s
    "tests/test_t47_harness.py::test_stress_of_deformable_and_spring_elements_is_written_by_a_root_and_carried_into_a_restart": T47_SLOW,  # 0.3 s
    "tests/test_t47_harness.py::test_each_misbehaviour_is_visible_in_the_raw_files": T47_SLOW,  # 2.7 s
    "tests/test_t47_harness.py::test_restart_refusals_copied_from_febio": T47_SLOW,  # 1.5 s
    "tests/test_t47_harness.py::test_restart_continues_from_the_archive_in_a_fresh_folder": T47_SLOW,  # 0.3 s
    "tests/test_t47_harness.py::test_hang_for_the_other_kind_of_run_does_not_hang": T47_SLOW,  # 0.3 s
    "tests/test_t47_harness.py::test_journal_records_what_the_solver_was_given": T47_SLOW,  # 0.3 s
    # Cheap in themselves, but each is the first user of a module fixture that builds a session or a build (3 to 4 s).
    "tests/test_t47_transactions.py::test_the_package_holds_what_2_10_lists_and_nothing_it_excludes": T47_SLOW,  # 3.9 s
    "tests/test_t47_settings.py::test_the_store_is_read_only_for_a_good_run": T47_SLOW,  # 3.6 s
    "tests/test_t47_settings.py::test_another_revision_that_differs_in_its_session_defaults_is_a_build_that_differs_only_by_the_revision": T47_SLOW,  # 3.5 s
    "tests/test_t47_settings.py::test_no_session_or_segment_setting_appears_anywhere_in_the_build_folder": T47_SLOW,  # 3 s
    "tests/test_t47_harness.py::test_a_restart_from_a_12_decimal_archive_time_writes_one_record_per_must_point": T47_SLOW,  # 0.3 s
}

# Bound to the prototype panel, which will be redesigned after the foundation is built. Kept, runnable by name and
# through `tools/verify.py --level panel`, and in no other level.
PANEL = (
    "tests/test_t42_panel.py",
    "tests/test_compare_blender.py",
)
PANEL_SCRIPTS = ("tools/check_panel.py",)

# A change under one of these brings the Blender smoke (manifest, add-on round trip, playback) into the merge level.
BRIDGE = ("blender_addon/", "src/asrp_core/playback.py", "src/asrp_core/export_playback.py",
          "tools/check_blender_addon.py", "tools/check_playback.py")

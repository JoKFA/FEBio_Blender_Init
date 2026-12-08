---
title: "Replacing a Discontinued Commercial Soft-Tissue Solver in Facial Animation Research: An Open Single-Lip Prototype with FEBio and Blender, and Its Layered Validation"
# Working title. Settle it together with the target venue (outline.md section 3.2).
author:
  - name: TODO
    affiliation: TODO
date: "Draft, 2026-12-01"
abstract: |
  A lab's facial animation pipeline computes soft-tissue deformation with the Ziva plug-in in Maya. To keep the
  lab's existing controller and motion inputs, we built a single-lip prototype in which FEBio solves the finite-element
  problem, Blender provides the interface and playback, and a standalone core program handles motion conversion,
  solver calls and skinning. On the tested inputs, the jaw angle and the landmark skinning reproduce the reference
  within acceptance tolerances of 0.01 degrees and 0.01 mm. The training interface reproduces 145 saved results with
  a maximum vertex difference of 0.000007 mm. The lattice configuration passes the applicable plausibility checks in the
  reported cases; on the fine mesh a few tetrahedra at the mouth corners exceed the volume-ratio bound. At frame 36 of the neutral-to-AA motion, the physics layer of the lattice configuration lies at a mean
  distance of 1.88 mm and a maximum of 5.12 mm from the corresponding lip vertices of Ziva's full-face scene, reported
  as a quantitative reference between the two systems. The upper lip responds very differently on the lattice and
  the fine mesh. The reference data were recovered in a single session on the lab machine while the Ziva licence was
  valid, without modifying the lab's files. On synthetic models, the capabilities FEBio needs for a whole face (tissue
  attachments, shell skin, muscle fibres and restarting from a saved state) were verified one by one and in
  combination. The lab researchers' review of whether the prototype suits their further research is still pending.
keywords: [facial simulation, soft-tissue finite elements, FEBio, Blender, solver replacement, cross-validation, reproducibility]
bibliography: references.bib
link-citations: true
---

<!--
The English text for submission, translated from the Chinese working draft paper.cn.md (2026-12-01). Both drafts follow
outline.md section 2 in the same order. Every number comes from the project documents ("材料" at the end of each
outline section); when a number changes, change both drafts. The lab's paper is under review and is cited only as
[TODO: lab paper], with no title, authors or content (outline.md section 3.1).
Figures 3 and 5 use internal walkthrough and archived material from the private repository; clear the asset licence
before any public use.
-->

# Introduction {#sec:intro}

<!-- SAR: situation. Outline: outline.md section 2.1. -->

Physics-based facial simulation lets the lips and cheeks deform naturally under bone motion, gravity and inertia, which purely geometric animation methods struggle to achieve. In research, such simulation often serves as a "physics backend": an algorithm on top decides which expression to make, and a solver underneath computes how the soft tissue actually moves.

Our partner lab's controller outputs the jaw motion and the positions of 300 landmarks around the lips [TODO: lab paper]. Ziva in Maya first computes the soft-tissue deformation, and Maya then adds the landmark displacements through skinning weights. In April 2024 Unity announced that it would stop actively selling and supporting the Ziva products, offering eligible active subscriptions only a five-year licence conversion [@unity2024ziva]. The existing physics pipeline therefore faces a long-term maintenance risk: once the licences expire, no solver is left. Ziva is also a closed commercial plug-in; its internal solver cannot be inspected and is hard to describe fully in the methods section of a paper.

Our goal is to validate an open replacement pipeline for a single-lip scene while keeping the lab's controller and motion files. The prototype computes the soft-tissue deformation with the open biomechanics finite-element software FEBio [@maas2012febio; @maas2017febio], uses the open-source Blender for the interface and playback, and joins the two with a standalone core program, `asrp_core` (the ASRP core).

Our contributions are:

1. **A working open single-lip prototype**: without changing the lab's controller or motion files, a researcher opens the asset, picks a motion and runs it in Blender in three steps, and the result plays on the same objects (sections [@sec:design] and [@sec:implementation]);
2. **A layered validation method based on error isolation**: since a pass line on millimetre differences is hard to justify after a solver is replaced, a first layer of checks keeps the errors of motion conversion, landmark skinning and the training interface within their own tolerances, isolating the difference to the physics layer; we then report five plausibility checks and use Ziva as a quantitative reference (section [@sec:results]);
3. **Mesh connectivity and the upper-lip response**: under the same neutral-to-AA motion we quantify the upper-lip displacement on a fine mesh whose lips are separated along the mouth slit and on a coarse lattice whose lips are joined there, and compare both with the same point in Ziva (section [@sec:discussion]);
4. **Training and playback as separate lines**: the lip shape used to train the controller involves no physics, while playback computes the physics frame by frame, and the two differ substantially; we provide a training interface that does not go through Maya;
5. **Reproducible engineering practice**, and the pitfalls met along the way;
6. **Recovering reference data from discontinued software**: in a single session on the lab machine while the licence was valid, without modifying the lab's files, we recovered all of Ziva's solver settings, two sets of per-frame lip reference results and the lab's motion files, and read them back vertex by vertex; without this step no cross-validation would be possible (section [@sec:implementation]);
7. **Verifying the capabilities needed for a whole face**: on synthetic models that contain no lab data, we verify one by one and in combination that FEBio can provide the tissue attachments, shell skin, muscle fibres and restarts that a whole face requires (section [@sec:discussion]).

![Workflow before and after the replacement. Both pipelines use the same lab controller and motion inputs; in the prototype the ASRP core joins the FEBio solve and Blender playback, and the two computation stages give the physics layer and then the final shape.](figures/fig1_workflow.svg){#fig:workflow}

Section [@sec:background] describes Ziva, how the lab uses it, and related work; section [@sec:design] presents the system design; section [@sec:implementation] the implementation; section [@sec:results] reports the cross-validation; section [@sec:discussion] discusses the findings and limitations; section [@sec:conclusion] concludes.

# Background and Related Work {#sec:background}

<!-- SAR: situation. Outline: outline.md section 2.2. -->

## Ziva and how the lab uses it

Ziva VFX is the closed-source finite-element soft-tissue plug-in the lab uses in Maya; its internal solver cannot be publicly examined. In this workflow it computes the soft-tissue deformation driven by the bones, and Maya then applies the landmark skinning.

In the lab's scene, Ziva's physics layer has 41 soft tissues, 43 materials, 140 attachments, 10 bones, 18 muscle fibres, 2 skin layers and 1 embedder, stepped along the timeline frame by frame. At each step the lab's controller gives the jaw rotation and the positions of 300 landmarks; after Ziva computes the physics, Maya adds the landmark displacements to the lips through skinning weights to give the final shape.

A replacement must meet four requirements: the lab's controller and motion files stay unchanged; it replaces Ziva's physics layer in the lab's original use; it is open and its results are reproducible; and it runs on a computer without Maya.

## Related work

**Anatomy-based facial simulation.** Driving facial animation with physical models of muscle and soft tissue has a long history [@lee1995realistic]. Sifakis et al. inferred facial muscle activations from sparse motion-capture markers [@sifakis2005automatic]; Teran et al. proposed robust quasistatic finite elements for flesh simulation [@teran2005robust]. Later work generated simulation-ready anatomical face models automatically [@cong2015fully], used physics-based face models for modelling and animation [@ichim2017phace], or used anatomical muscles for high-quality facial capture [@bao2019high]; recent work combines learning methods, such as implicit physical face models driven by expression and style [@yang2023implicit] and deep super-resolution of 3D simulations [@park2024near]. Soft-tissue simulation in production is described in [@kim2020dynamic]. These works address how to model and drive a face; this paper addresses a different question: how a research pipeline that already depends on a commercial solver can replace that solver without changing the layers above it.

**Finite-element platforms for biomechanics.** FEBio is open finite-element software developed for biomechanics [@maas2012febio; @maas2017febio]. ArtiSynth combines multibody dynamics with finite elements for interactive biomechanical modelling [@lloyd2012artisynth] and has been used for coupled simulation of the jaw, tongue and hyoid [@stavness2011coupled]; SOFA is a multi-model framework for interactive physical simulation [@faure2012sofa]; Vega is an open library for nonlinear finite-element deformable-body simulation [@sin2013vega]. Three-dimensional finite-element models of the face have also been studied specifically [@barbarino2009development]. We chose FEBio because it is built for biomechanics, open, has published verification, and works entirely through input and output files, which suits a backend run as a separate program.

**Tetrahedral meshing and embedding.** Finite elements need a volume mesh. TetGen generates high-quality Delaunay tetrahedral meshes but needs a clean input surface [@si2015tetgen]; TetWild and fTetWild handle defective input [@hu2018tetwild; @hu2020ftetwild]. Regular lattices are described in [@molino2003crystalline; @labelle2007isosurface], and splitting a cube into tetrahedra in [@kuhn1960some]. Embedding a detailed display mesh in a coarser simulation mesh is common practice; Nesme et al. showed that a coarse embedding mesh can join parts that lie close together but are mechanically separate [@nesme2009preserving], which bears directly on what we observe in section [@sec:discussion].

**Skinning as a control layer.** Linear blend skinning [@magnenat1988joint] and pose-space deformation [@lewis2000pose] are common control layers in character animation; blendshapes are surveyed in [@lewis2014practice]. The lab's landmark layer is a form of linear skinning.

**Verification, validation and reporting.** Computational biomechanics distinguishes verifying the implementation from validating the model [@anderson2007verification; @henninger2010validation; @asme2018vv40]. Following reporting recommendations for finite-element studies, we record the mesh, materials, constraints, solver settings and comparison metrics [@erdemir2012considerations]. Park et al. built corresponding frames of simulations at different resolutions under the same bone and muscle drive [@park2024near]. We align the two pipelines with the same motion input and compare the physics layer and the final shape separately.

# System Design {#sec:design}

<!-- SAR: action. Outline: outline.md section 2.3; source: docs/archive/prototype/04-v1-architecture.md, sections 1, 2, 4, 6, 9, 12. -->

This section describes the design of the delivered prototype.

## Three layers and design principles

The system has three layers. On top is the Blender add-on, which handles only the interface: opening the asset, choosing a motion, starting a run, playing the result and showing Ziva side by side. In the middle is our core program, a standalone command-line program responsible for asset import, scene description, tetrahedral meshes, generating the FEBio input, reading results back, the landmark layer, playback packages, comparison reports and provenance. At the bottom is FEBio, whose code we do not change. Only files pass between the layers: the add-on gives the core program folder paths, the core program gives FEBio an input file, and FEBio returns a log and results.

The design follows three principles:

1. **Blender handles only the interface**: the add-on contains no computation, so a crash of the add-on, or a different interface later, leaves the computation untouched;
2. **The core program does not depend on Blender**: it runs on its own from the command line, so the lab's controller can later call it directly;
3. **Modules exchange data only through files**: the input and output of every step can be opened and checked on their own, so a problem can be traced to a specific step.

![The prototype's twelve-step pipeline and runtime data flow. ASRP takes the lab's scene and motion files, generates the FEBio input, reads back the physics result and adds the landmark displacements, then hands the playback package to Blender.](figures/fig2_pipeline.svg){#fig:pipeline}

## Where the lab's code ends

We replace only two pieces of software: Ziva (physics) and Maya (posing joints, skinning, reading meshes, playback). The controller, the landmarks and their weights, the target poses and the motion files belong to the lab and stay unchanged.

| Task | Done before by | Done after the replacement by |
|---|---|---|
| Decide the jaw rotation and where each landmark goes | The lab's controller | The lab, unchanged |
| Physics: gravity settling, the jaw carrying the lips, attachments, inertia | Ziva | FEBio plus our physics stage |
| Add the landmark displacements to the lips by weight | Maya | Our landmark layer |
| Give the lip shape to the controller for training | Maya | Our training interface |
| Open the scene and play it | Maya | The Blender add-on |

## Two computation stages

The final lip shape is the sum of two stages. The **physics stage**, computed by FEBio, covers jaw motion, gravity, inertia and attachments. The **landmark stage** adds the displacements of the 300 landmarks to the physics result through skinning weights, a purely geometric computation. The order, physics first and skinning second, comes from the lab's scene and source code and was measured in Ziva: Ziva's pre-skinning shape plus "weights times landmark translation" reproduces Ziva's post-skinning shape with a maximum error of 0.000016 mm over 47 frames and 10,240 vertices. With two stages, any difference to Ziva can be traced at a glance to one stage, which is the basis of the cross-validation in section [@sec:results].

## The physics backend interface and the interfaces to the lab

The physics computation is abstracted into three operations: prepare, run, deliver. FEBio is the first implementation. Ziva does not run in our software; the results it exported on the lab machine are read in the same "deliver" format and serve as a reference backend. Replacing the solver later means rewriting only this layer.

There are two interfaces to the lab's code:

| Interface | The lab provides | We return |
|---|---|---|
| Playback: a whole motion | A motion file computed by the controller | A run folder: the physics-only shape, the final shape, a playback package, and the results of the five checks |
| Training: one query per step | The jaw rotation and the positions of the 300 landmarks | The positions of all lip vertices (rest shape plus the landmark layer, no physics) |

## Run folders and failure handling

Each run keeps its inputs, generated model, log and provenance in its own folder. A playback package is delivered only after both the solve and the post-processing succeed. If the solve or post-processing fails, or the run is cancelled, the diagnostics are kept. The interface hides the old result when a new run starts.

# Implementation {#sec:implementation}

<!-- SAR: action. Outline: outline.md section 2.4. -->

## Asset import and coordinates

On import, one scene unit is converted to 0.962 mm, and Y-up is converted to Z-up by `(x, y, z) → (x, −z, y)`. The system uses mm–N–MPa–s throughout. When writing to FEBio, geometric lengths are multiplied by a physical scale factor of 0.67, which shrinks the skull width from 216.6 mm to about 145 mm; after the solve, displacements are divided by the same factor to return to the geometric scale. Materials, gravity and spring stiffnesses already converted to N/mm keep their physical values. When attachment parameters given per unit area are converted to spring stiffness, the scaled physical area is used. Ziva's solver scale has yet to be calibrated, and the cause of the gravity-sag difference is still undetermined.

## Tetrahedral meshes and embedding

The lab's lips are a single surface (10,240 vertices, 20,480 triangles), whereas finite elements need a volume mesh; moreover, 266 triangles of this surface pass through the surface itself, mostly inside the two mouth corners, and TetGen [@si2015tetgen] refuses such input outright. We prepared two tetrahedral meshes, both available:

- **Fine mesh**: generated with fTetWild [@hu2020ftetwild], about 26,700 tetrahedra, conforming to the surface; the upper and lower lips are separated along the mouth slit and can move independently (except at the very ends of the mouth corners, where the lips of the lab's surface pass into each other and, further out, lie against each other with a gap thinner than an element, so that this stretch is joined; see section [@sec:results]);
- **Lattice**: space is divided into axis-aligned cubes, each split into 6 tetrahedra [@kuhn1960some], with an edge length of 25.368 mm converted from Ziva's own tetrahedron size, giving 126 tetrahedra. The upper and lower lips form one piece in the lattice, and in our measurements it computes faster than the fine mesh.

fTetWild gives different results for the same input on each run, so both meshes are generated once, explicitly, committed to the repository and hash-checked when read; they are never regenerated at run time. The lab's detailed lip surface does not take part in the computation directly: it is embedded in the tetrahedral mesh by barycentric coordinates and moves with the tetrahedra.

## Attachments

In Ziva the lips are attached to the bones and the surrounding tissues; FEBio has nothing of that name. We express attachments in three ways: hard binding (attached points join the bone's rigid body), springs, and anchors that follow the jaw in proportion. The two meshes come with two attachment configurations:

- **Fine-mesh configuration (command-line import default, `ours`)**: the upper lip (74 vertices) is hard-bound to the skull, the lower lip (76 vertices) hangs on the jaw by springs, and the two mouth corners (348 and 309 vertices) hang by springs on anchors that move half as far as the jaw relative to the head;
- **Lattice configuration (Blender panel default, `ziva-soft`)**: in the lattice the upper and lower lips share nodes, so a hard attachment would also pin the other lip; all four attachment groups therefore use springs. The spring stiffness is Ziva's soft-constraint stiffness (0.1 N/mm³, converted from the 1×10⁸ N/m³ recorded in the scene) times the mean surface area of each vertex group, times k². The single-lip prototype uses the group-mean surface area as a first-order approximation; per-point area integration for multi-tissue scenes is left for later.

## Generating the FEBio model

The generator translates the scene description and the motion into FEBio input: bones are rigid bodies whose transforms are prescribed per frame from the motion file; the soft tissue uses a dynamic analysis that includes inertia. We met several pitfalls: the body-load direction in FEBio 4.13 is opposite to the formula in the manual, so gravity is written with its sign flipped and guarded by a check that "tissue must sink with gravity"; FEBio reads a personal configuration file on each computer, which we always disable; and programs such as FEBio may fail to open paths with non-ASCII characters, so every path the solver sees is ASCII-only.

## Motion conversion and the landmark layer

The lab's motion files are Python pickle files, and reading them the usual way executes code inside them. We wrote a safe reader that accepts only basic containers and arrays and converts the motion into our own format: the per-frame jaw rotation goes to FEBio, and the per-frame landmark displacements stay for the landmark layer. The landmark layer does not enter FEBio; it is added through skinning weights after the physics result is computed [@magnenat1988joint].

## Training interface

When the lab trains its controller, each step needs only "given the jaw and the landmarks, what shape are the lips", with no time stepping in between. We provide a training interface that does not go through Maya: given the jaw rotation and the positions of the 300 landmarks, it returns the positions of all lip vertices. The result is the rest shape plus the landmark layer, FEBio is not called, and the same input always gives the same output.

## Recovering the reference data

Ziva has been discontinued, so the reference results could only come from a Ziva installation that still runs, and every licence expires eventually. We worked on the lab machine in a single session while the licence was valid (Maya 2023.3.1, Ziva 2.2.0-hotfix2), using a single-file export tool in Maya that runs a preflight, a rescue of static data, a pilot export and the full export in turn, and never saves or overwrites the lab's files. We recovered all solver settings (43 materials, the StVK constitutive model of the 41 tissues, BackwardEuler integration, 140 soft attachments); two sets of per-frame vertices under the neutral-to-AA motion, one from the full-face scene and one from a lips-only scene, plus the head-shake motion; and the 84 motion files behind the 97 entries of the transition table, all readable. Per-frame results are taken from the frames actually present in each file and read back from the Alembic cache vertex by vertex. The returned files are listed in a manifest, and a check keeps them from being committed to the repository; a reader that does not need Maya inventories the `.mb` scene and is checked point by point against the exported meshes.

## Blender add-on

The researcher works in three steps on the Blender panel: open the asset (skull, jaw, upper and lower teeth and lips appear in the view), choose a motion from a list, and press Run. The computation runs in the background, the panel shows progress and allows cancelling; when it finishes, the result plays directly on the objects created when the asset was opened. The lips can be switched between "physics only" and "final shape", and Ziva's lips can be placed alongside, coloured by per-vertex difference.

![Walkthrough of the Blender panel. After opening the asset and choosing a motion, the run shows the final shape at frame 36 of neutral to AA. Internal material; clear the licence before public use.](../../data/preview/walk_3_aa_result.png){#fig:blender-panel}

## Reproducibility

The run folder keeps the inputs, the generated FEBio model, the log and the results. The provenance record holds input fingerprints, software versions, parameters and the solver thread count. Scene loading checks the generated mesh, the hash of its source surface and the unit factor. In repeated runs on the same machine with the same input, FEBio's single-thread playback files are bit-identical, and with the default four threads the per-point, per-frame coordinate difference meets the 1×10⁻⁹ mm reproducibility threshold. Reproduction across machines remains to be verified [@peng2011reproducible].

# Verification and Results {#sec:results}

<!-- SAR: result. Outline: outline.md section 2.5. The difference to Ziva is a reference with no pass line (ADR-17). -->

## Validation layers and acceptance criteria

Because FEBio and Ziva differ in tetrahedral mesh, constitutive model, time integration and solver scale, setting a pass line on the millimetre difference to Ziva has no mechanical basis. We therefore use a three-layer validation that first isolates errors and then gives a quantitative reference. The first layer verifies the non-physical stages with strict tolerances and deliberately broken controls, so that no module outside the physics layer introduces deviation; the second runs automatic plausibility checks and reports surface-quality metrics alongside; the third submits the per-vertex distance to Ziva as a quantitative reference for review by the lab researchers.

| Layer | What is checked | Result |
|---|---|---|
| 1 Non-physical stages | Motion conversion, landmark skinning and the training interface, each against its own acceptance tolerance | The tested motion and skinning comparisons pass. The training interface reproduces 145 saved results, maximum vertex difference 0.000007 mm |
| 2 Plausibility of the prototype | Status of the five checks per case; folded faces and short edges reported next to Ziva's | The lattice configuration (panel default) passes four, the hard-attachment check does not apply; the fine-mesh configuration passes four and fails the tetrahedron check (volume ratio out of bounds at the mouth corners). Surface-quality metrics are a reference only |
| 3 Review for research use | Lab researchers judge from the prototype runs and the quantitative comparison whether it suits their further research | Pending |

![Three-layer validation based on error isolation. Layer 1 isolates motion-driving and skinning differences to the physics layer; layer 2 confirms physical plausibility; the per-vertex distance to Ziva is a quantitative reference, and the lab researchers' review is pending.](figures/fig4_validation.svg){#fig:validation}

## Layer 1: non-physical stages

- **Motion conversion**: the jaw angle given to FEBio matches Ziva's recorded `jaw01` frame by frame, with a measured maximum difference of 5.6×10⁻¹⁴ degrees (far below the 0.01-degree tolerance);
- **Landmark layer**: Ziva's pre-skinning shape plus "weights times our converted displacements" equals Ziva's post-skinning shape, with a measured maximum vertex difference of 0.000016 mm (below the 0.01 mm tolerance), for both Ziva runs (full face and lips only);
- **Training interface**: it reproduces the 145 training results saved by the lab, the worst difference being 0.000007 mm (below the 0.0001 mm tolerance);
- **Broken controls**: each of the three checks has deliberately broken controls (landmark columns shifted by one, motion shifted by one frame, the hold returning to neutral, a pivot offset, or the settled shape used as the base), and the corresponding check catches each of them reliably.

Once this layer passes, the error introduced by the tested non-physical stages is held within the order of 10⁻⁵ mm, and the remaining millimetre-scale shape difference to Ziva belongs to the replaced physics layer, including the mesh, materials, attachments, solver settings and modelling scope (in Ziva's full-face reference 40 further tissues surround the lips; the prototype has the lips only).

## Layer 2: plausibility of the prototype

The five plausibility checks ask whether the whole motion was computed, whether hard-attached points follow the bone, whether spring anchors follow the rigid body, whether gravity pulls downward, and whether the tetrahedra stay valid (none inverted, and every tetrahedron's volume within 0.5 to 2 times its rest volume in every frame). We also report folded faces and too-short edges on the display surface next to Ziva's own counts: Ziva's physics layer has no folded faces and its final shape has at most 4, so folded faces are a reference only, not a pass line.

The fine mesh fails the tetrahedron check. The maximum volume ratio is 3.987 (frame 37) under neutral to AA and 5.017 under the 12-degree jaw opening; the lattice stays between 0.880 and 1.716 and passes. We traced the cause to a defect of the lab's lip surface at both mouth corners. Over |x| = 26–29 mm the lower face of the upper lip passes into the upper face of the lower lip, so that about 1.3 mm³ on each side is enclosed twice by the surface; further out, to |x| ≈ 33 mm, the two lips lie against each other with a gap of only 0.13–0.2 mm. The fine mesh fills the interpenetrating region as interior, and the gap is thinner than an element, so this stretch of upper and lower lip is joined and the opening ends at x ≈ ±25.6 mm. When the mouth opens, the displacement difference between the lips concentrates on 7 tiny tetrahedra at the very end of the opening (7 of 26,721), stretching them to nearly four times their volume. We ran the same surface scan over all 41 soft tissues of the lab's scene (skin and bones excluded): 16 other tissues have self-intersections or very thin places, but the gaps next to these defects open by at most 0.53 mm over Ziva's 9 motions (1.75 mm for the lips), tetrahedral meshes generated with the same parameters all succeed at the first attempt, and driving them with Ziva's motions breaks no tetrahedron at the defects. This kind of defect therefore makes elements fail only in the lips. We did not relax the bound: an element whose volume has grown fourfold cannot be trusted and should be reported. How much these elements affect the surface shape and the distances to Ziva has not yet been measured.

## Quantitative comparison with Ziva

Neutral to AA is sampled at 30 frames per second, 47 frames in total. Frames 0–14 are gravity settling, frames 15–36 apply the motion, and frames 37–46 hold the drive constant. The jaw reaches −5.16 degrees at frame 36. For each frame we compute the Euclidean distance over the 10,240 corresponding lip vertices and report the mean, the 95th percentile (P95) and the maximum. The full-face run is the main reference; the lips-only run shows how a change in the reference scene affects the comparison.

| Prototype mesh | Ziva reference scene | Frame 36 mean / P95 / max (mm) | Frame 46 mean / P95 / max (mm) |
|---|---|---:|---:|
| Lattice | Full face | 1.88 / 3.60 / 5.12 | 1.88 / 3.60 / 5.09 |
| Lattice | Lips only | 2.14 / 3.75 / 4.44 | 2.15 / 3.75 / 4.43 |
| Fine mesh | Full face | 2.21 / 4.91 / 7.64 | 2.21 / 4.91 / 7.63 |
| Fine mesh | Lips only | 2.32 / 4.32 / 7.10 | 2.33 / 4.33 / 7.11 |

The table gives physics-layer distances. For the final shape the three statistics are identical at the precision shown, changing by at most 0.000003 mm at these two frames; both sides add the same landmark displacements. The per-frame data come from the four archived comparison reports listed on the [prototype results page](../15-prototype.md).

![Front view of the physics layer at frame 36 of neutral to AA. Left to right: lattice, fine mesh, and the lips exported from Ziva's full-face scene. In all three the bones are driven by the prototype from the motion file. Internal material; clear the licence before public use.](../../data/preview/prototype_aa36_front_physics.png){#fig:aa-frame}

![Per-frame vertex distance of the physics layer for neutral to AA (left: mean; right: maximum). Each frame uses the 10,240 corresponding lip vertices; because both sides add the same landmark displacements, the final-shape curves overlap the physics layer (within 0.000006 mm). Dashed lines mark frame 14, the end of settling, and frame 36, the end of the drive.](figures/fig6_distances.svg){#fig:aa-distances}

**Table 1. Solver settings in the neutral-to-AA comparison**

| Setting | FEBio prototype | Ziva reference |
|---|---|---|
| Young's modulus, Poisson's ratio, density | 12 kPa, 0.4, 1060 kg/m³ | Same recorded values |
| Output frame rate, nominal substeps | 30 frames/s, 1 substep per frame | Same recorded values |
| Constitutive model | neo-Hookean | StVK, compression resistance 20000 |
| Time integration | FEBio transient dynamics | Backward Euler |
| Attachments | Rigid binding (`ours`) or explicit springs (`ziva-soft`), by configuration | Soft-constraint stiffness 0.1 N/mm³ (converted from 1×10⁸ N/m³) |
| Solver scale | Geometric lengths times 0.67 | Ziva's internal scale; physical conversion still to be calibrated |

**Table 2. Verification of the non-physical stages and prototype runs**

| Check | Acceptance condition | Result or broken control |
|---|---|---|
| Jaw drive | Per-frame angle difference below 0.01 degrees; relative transform and pivot aligned | Pass (measured maximum 5.6×10⁻¹⁴ degrees). Sign flip, wrong frame, hold returning to neutral and pivot offset are all caught |
| Landmark skinning | Per-frame maximum vertex difference below 0.01 mm | Both Ziva scenes pass, maximum 0.000016 mm; shifted columns (11.9 mm) and wrong frame (1.5 mm) are caught |
| Training interface | Maximum vertex difference below 0.0001 mm | All 145 pass, maximum 0.000007 mm; shifted columns (≥ 74 mm) and the settled shape as base (1.22 / 5.39 mm) are caught |
| Applicable plausibility checks | Motion completed, hard attachments follow, spring anchors follow, gravity settling, valid tetrahedra | Lattice passes four (volume ratio 0.880–1.716), hard attachment not applicable; fine mesh passes four and fails valid tetrahedra (maximum volume ratio 3.987 for neutral to AA, 5.017 for the 12-degree opening); the flipped-gravity control is caught by the gravity-settling check |

Detailed records of the checks and controls are in [T-31](../archive/tasks/T-31.md), [T-34](../archive/tasks/T-34.md) and the [validation specification](../07-validation.md).

## Further experiments and speed

In the 12-degree jaw-opening test, the mid-upper-lip displacement and the added mouth opening at frame 32 relative to frame 14 are 12.1 mm and 9.3 mm on the lattice, and 0.4 mm and 27.0 mm on the fine mesh. This test serves as an internal comparison within the prototype. The head-shake test runs through computation and playback, but no pair of adjacent refinements from 1 to 16 substeps meets the 5% time-step convergence criterion, so we report it only as a pipeline demonstration.

In the gravity stage, the mean sag at frame 14 relative to frame 0 is 0.059 mm for the lattice, 0.122 mm for the fine mesh, 0.293 mm for Ziva's full face and 1.777 mm for Ziva's lips only. The lips-only Ziva result is still falling at frame 14. These figures compare displacements at the same moment.

**Table 3. Archived solve timings**

| Configuration | Tetrahedra / computation points | Timing scope | Time |
|---|---:|---|---:|
| FEBio lattice | 126 / 56 | 47 frames | 1.14 s total; about 0.025 s/frame |
| FEBio fine mesh | 26,721 / 6,747 | 47 frames | 26.53 s total; about 0.577 s/frame |
| Ziva full face | To be confirmed | Lab log, per step | about 1.47–1.60 s |
| Ziva lips only | To be confirmed | Lab log, per step | about 0.0095 s |

FEBio used 4 threads on a Windows 11 development machine with 16 logical processors, with concurrent load during the measurement. The Ziva logs come from the lab machine, where Maya was set to 16 threads; the number of threads the solver actually used is to be confirmed. Since the machines, model scope and timing scope differ, these records only indicate the order of magnitude.

# Discussion {#sec:discussion}

<!-- SAR: result. Outline: outline.md section 2.6. -->

**Mesh configuration and the upper-lip response.** In the physics layer at frame 36 relative to frame 14 of neutral to AA, the mid-upper lip moves 0.15 mm on the fine-mesh baseline (`ours`, upper lip hard-bound); with the fine mesh also switched to all-soft springs (`ziva-soft`) it moves only 0.22 mm, whereas the lattice (`ziva-soft`) moves 5.51 mm and Ziva's full-face reference 4.80 mm. Under the same all-soft attachment rule the lattice is still much closer to Ziva, which rules out attachment stiffness as the main cause. The fine mesh separates the lips along the mouth slit, while the lattice joins them there. A comparison on regular lattices of the same resolution (12.5 mm) shows further that the upper lip moves 5.29 mm when the two lips share nodes and only 0.82 mm when the lattice is cut along the slit. Work on embedded simulation has reported that a coarse mesh can join adjacent regions that are mechanically separate [@nesme2009preserving]. Although the main comparison of 0.22 mm against 5.51 mm changes both the mesh resolution and the meshing method, these additional controls support the conclusion that whether the mouth slit is connected in the computational mesh is the key factor deciding whether the jaw carries the upper lip.

![Mid-upper-lip displacement at frame 36 relative to frame 14 of neutral to AA, for the fine-mesh baseline (hard binding), the fine-mesh soft-constraint control, the lattice (soft constraint) and Ziva's full-face reference.](figures/fig7_upper_lip.svg){#fig:upper-lip}

**Training and playback are two lines.** The lip shape used to train the controller is the rest shape plus the landmark layer, with no physics; during playback the physics runs frame by frame and the jaw carries the lower lip. For the 76 lower-lip vertices attached to the jaw, the lab's target pose moves them on average only 1.24 mm from rest, whereas in the final shape of Ziva's full-face playback they move on average 12.79 mm at frame 36 relative to frame 0 (in our single-lip playback the jaw likewise carries the lower lip). Any comparison of results must state whether it uses the training line or the playback line.

**Towards the whole face.** The prototype has only one tissue, the lips, but the capabilities a whole face requires have been verified on synthetic models that contain no lab data. In four block tests, three ways of attaching soft tissue to soft tissue agree with theory within 1%; ANS shell skin agrees with theory (EAS shells crash on restart, so we chose ANS); fibre shortening matches the hand calculation; and restarting from a saved state shows zero difference at the joint. Combined, the synthetic model scales from 2 tissues to 8 tissues plus skin (up to 9,814 nodes and 41,472 tetrahedra); in 33 cases a full run and a restarted run agree frame by frame (within 10⁻¹⁰ mm), and 1 and 4 threads give identical results. Two controls designed to fail (an EAS shell restart and direct-chain springs across 41 tissues) fail as expected. The computation time and memory for 41 tissues and the whole face are so far only extrapolated.

**Limitations.** This paper treats only one soft tissue, the lips; there is no contact; the mean gravity sag at frame 14 (lattice 0.059 mm, fine mesh 0.122 mm) is 2.4–5 times smaller than Ziva's full-face reference (0.293 mm), and the gap is larger against the lips-only Ziva run; the candidate causes, solver scale and modelling scope, have not been resolved; on the fine mesh 7 tetrahedra at the mouth corners exceed the volume-ratio bound (caused by the self-interpenetration of the lab's lip surface at the corners), with an effect not yet measured, and fixing them depends on how the lab treats the overlapping lips at the corners and on Ziva's own tetrahedral mesh; the head shake has not converged in time step; and the constitutive models differ, StVK in Ziva and neo-Hookean in ours [@bonet2008nonlinear].

**Research use.** The current evidence covers end-to-end runs of the tested single-lip scene, tolerance-based verification of the named non-physical stages, and a quantitative comparison with Ziva. Ziva provides a reference for comparing the two systems. Whether the prototype suits further research still requires review by the lab researchers.

# Conclusion {#sec:conclusion}

<!-- SAR: result. Outline: outline.md section 2.7. -->

In the tested single-lip scene, keeping the lab's existing controller and motion files, we ran the complete pipeline from motion input through the FEBio solve to playback in Blender. Motion conversion, landmark skinning and the training interface meet their acceptance tolerances on the tested inputs, the lattice runs pass the applicable plausibility checks, and on the fine mesh a few tetrahedra at the mouth corners exceed the volume-ratio bound. The per-vertex distance to Ziva gives a quantitative reference for comparing the two implementations, and the lattice and fine-mesh configurations show different upper-lip responses. The lab researchers' review of whether the prototype suits their further research is still pending. Future work includes modeling several soft tissues and skin, continuing a simulation from a selected parent state, and providing an in-process query package for training.

# Software and Data Availability {#sec:availability}

The prototype was validated with FEBio 4.13.0 [@febio4software], Blender 5.2 [@blender5software] and Python 3.13. Offline generation of the fine mesh depends on pytetwild 0.2.3 [@pytetwild]; solving and playback read the generated, hash-checked mesh. The release location, version and licence of the project code are to be confirmed. What can be made public of the lab's assets, motion files, derived data and Ziva reference data will be decided once licensing is cleared.

# References

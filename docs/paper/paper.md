---
title: "Replacing a Discontinued Commercial Soft-Tissue Solver in Facial Animation Research: An Open Implementation with FEBio and Blender, and Its Cross-Validation"
# Working title. Settle it together with the target venue (outline.md section 3.2).
author:
  - name: TODO
    affiliation: TODO
date: "Draft, 2026-11-30"
abstract: |
  TODO: write about 200 words from the summary in outline.md section 1, in three parts.
  Situation: a research controller for facial expressions relies on the commercial Ziva plug-in in Maya for its
  soft-tissue physics; Ziva was discontinued in April 2024 and is closed source.
  Action: an open implementation that computes the physics with FEBio, plays and drives it from Blender, and joins
  them with a core program that reads the lab's exported assets and motion files unchanged.
  Result: a three-layer cross-validation against Ziva: every layer except physics matches the original exactly,
  the physics passes five plausibility checks, and the remaining difference to Ziva is reported as a reference
  (mean 1.88 mm, max 5.12 mm on the lab's neutral-to-AA motion); whether the upper and lower lips share mesh
  nodes decides whether the jaw carries the upper lip.
keywords: [facial simulation, soft-tissue finite elements, FEBio, Blender, solver replacement, cross-validation, reproducibility]
bibliography: references.bib
link-citations: true
---

<!--
How this file is organised: one section per section of the outline in outline.md section 2, in the same order, each
tagged with its SAR step. Under every heading, the TODO list says what to write; the numbers come from the files
named in outline.md ("材料" at the end of each outline section), never from memory. Delete a TODO when its paragraph
is written. The lab's paper is cited only as [TODO: lab paper] until the lab agrees (outline.md section 3.1).
-->

# Introduction {#sec:intro}

<!-- SAR: situation. Outline: outline.md section 2.1. -->

TODO:

- The lab's research rests on a controller that drives 300 lip landmarks and the jaw; the soft-tissue physics under it ran in Ziva inside Maya [TODO: lab paper].
- Ziva was discontinued in April 2024 [@unity2024ziva]; once the licences expire the lab has no physics, and Ziva is closed, so its method cannot be described.
- Goal: replace Ziva and Maya with open software without changing the lab's controller or motion files, and show that the replacement is right.
- Contributions (outline.md section 2.1, C1–C5): an open implementation; a way to cross-validate a replaced solver; mesh topology as a modelling choice; training and playback as two separate lines; reproducible engineering.

**[Figure 1, to draw]** Before and after: the controller stays; Maya + Ziva becomes Blender + FEBio.

# Background and Related Work {#sec:background}

<!-- SAR: situation. Outline: outline.md section 2.2. -->

## Ziva and how the lab uses it

TODO:

- Ziva Dynamics, founded in 2015 in Vancouver; Ziva VFX, a Maya plug-in for finite-element muscle and soft-tissue simulation, public from 2017; bought by Unity in January 2022 [@betakit2022ziva]; discontinued in April 2024 [@unity2024ziva]. Prefer an official source for each fact before submission.
- The lab's scene: 41 soft tissues, 43 materials, 140 attachments, 10 bones, 18 muscle fibres, 2 skin layers, 1 embedder, stepped frame by frame (E-21).
- What a replacement must meet: the lab's controller and motion files unchanged; Ziva's physics replaced in the lab's original use (ADR-45); open and reproducible; runs without Maya.

## Related work

TODO, one paragraph each:

- Anatomy-based facial simulation [@lee1995realistic; @sifakis2005automatic; @teran2005robust; @cong2015fully; @ichim2017phace; @bao2019high; @yang2023implicit; @park2024near; @kim2020dynamic].
- Finite-element platforms for biomechanics and models of the face and mouth [@maas2012febio; @maas2017febio; @lloyd2012artisynth; @faure2012sofa; @sin2013vega; @stavness2011coupled; @barbarino2009development].
- Tetrahedral meshing and embedded simulation meshes [@si2015tetgen; @hu2018tetwild; @hu2020ftetwild; @molino2003crystalline; @labelle2007isosurface; @kuhn1960some; @nesme2009preserving].
- Skinning as a control layer [@magnenat1988joint; @lewis2000pose; @lewis2014practice].
- Verification, validation and reporting in computational biomechanics [@anderson2007verification; @henninger2010validation; @erdemir2012considerations; @asme2018vv40].
- Still to find (outline.md section 4.10): precedents for showing that a replaced solver is right.

# System Design {#sec:design}

<!-- SAR: action. Outline: outline.md section 2.3; source: the archived prototype design, docs/archive/prototype/04-v1-architecture.md, sections 1, 2, 4, 6, 9, 12. -->

TODO:

- Three layers: the Blender add-on (interface only), the core program (a standalone command-line program), FEBio (unchanged); three design principles (ADR-03).
- Where the lab's code ends and ours begins: we replace only Ziva (physics) and Maya (joints, skinning, reading meshes, playback).
- Two stages: physics, then the landmark skinning layer on top; the order, checked in Ziva to 0.000016 mm (E-11).
- The physics backend interface: prepare, run, deliver; Ziva's exported results read as a reference backend.
- Two interfaces to the lab's code: playback (a whole motion) and training (one query per step).
- Run folders, provenance, and what happens on failure (never show an old result).
- The whole pipeline from Maya to Blender in twelve steps (docs/16).

**[Figure 2, to draw]** System structure and the twelve steps: which part does each step, and where the lab's code ends.

# Implementation {#sec:implementation}

<!-- SAR: action. Outline: outline.md section 2.4. -->

## Asset import and coordinates

TODO: one unit and axis conversion for the whole pipeline (x 0.962, Y up to Z up); the physical scale k (ADR-36).

## Tetrahedral meshes and embedding

TODO: the lip surface intersects itself and TetGen refuses it [@si2015tetgen]; a fine conforming mesh with fTetWild [@hu2020ftetwild] (ADR-20) and a regular lattice [@kuhn1960some] that joins the lips like Ziva (ADR-44); the display mesh embedded in the tets [@nesme2009preserving].

## Attachments

TODO: hard binding, springs and anchors; Ziva's soft constraint converted to spring stiffness.

## Generating the FEBio model

TODO: rigid drivers, dynamic settings; the pitfalls (gravity sign opposite to the manual, per-machine configuration, non-ASCII paths) and the checks that guard them.

## Motion conversion and the landmark layer

TODO: a safe reader for the lab's motion files (no code in them is run); physics first, then skinning [@magnenat1988joint] (ADR-29).

## Training interface

TODO: the lip shape for one training step without Maya: rest shape plus the landmark layer, no physics (ADR-30).

## Blender add-on

TODO: three steps (open asset, pick a motion, run), playback on the same objects, Ziva side by side.

**[Figure 3]** The panel's three steps (screenshots from docs/15 section 2.2).

## Reproducibility

TODO: run folders with provenance; tet meshes generated once, committed and hash-checked; one thread bit-identical, more threads within 1e-9 mm (ADR-38) [@peng2011reproducible].

# Verification and Results {#sec:results}

<!-- SAR: result. Outline: outline.md section 2.5. Ziva is a reference with no pass line (ADR-17). -->

TODO:

- What "passes" means, three layers: the implementation is right; the physics is plausible; the lab can carry on (researchers' review, not done yet).
- Layer 1: jaw motion matches Ziva's record within 0.01 degrees; landmark layer within 0.01 mm on both Ziva runs; the training interface reproduces the lab's 145 saved results, worst 0.000007 mm; a deliberately broken control for every check.
- Layer 2: five plausibility checks; folded faces and short edges reported next to Ziva's own (ADR-43).
- Difference to Ziva (reference only): neutral to AA, frame 36, physics layer against Ziva's full face: lattice mean 1.88 mm, max 5.12 mm; fine mesh mean 2.28 mm.
- Experiments: neutral to AA, jaw opening 12 degrees, head shake, gravity sag; fine mesh against lattice; both Ziva runs (full face, lips only).
- Speed, with the machine and thread count on both sides.

**[Figure 4, to draw]** The three layers: which layers match exactly, where the difference lies.

**[Figure 5]** Neutral to AA from the front: lattice, fine mesh, Ziva's full face (from docs/15; asset licence to be cleared).

**[Figure 6, to draw]** Difference per frame, physics layer and final shape, against both Ziva runs.

**[Table 1]** Ziva's settings against ours: what could be matched and what could not.

**[Table 2]** Each check: what it tests, its threshold, the measured result, its broken control.

**[Table 3]** Speed: machines, threads, time per frame.

# Discussion {#sec:discussion}

<!-- SAR: result. Outline: outline.md section 2.6. -->

TODO:

- Mesh topology as a modelling choice: the jaw carries the upper lip 0.22 mm on the fine mesh, 5.51 mm on the lattice, 4.80 mm in Ziva [@nesme2009preserving].
- Training and playback are two lines: the lower lip moves 1.24 mm in the target shape and 12.79 mm in the played-back final shape (E-13).
- Limitations: one tissue; no contact; the gravity sag gap (T-41); the head shake's time-step convergence (T-33); different material models, StVK against neo-Hookean [@bonet2008nonlinear].
- Keep the claims inside outline.md section 2.6 ("can say / cannot say").

**[Figure 7, to draw]** How far the jaw carries the upper lip: fine mesh, lattice, Ziva.

# Conclusion {#sec:conclusion}

<!-- SAR: result. Outline: outline.md section 2.7. -->

TODO: open FEBio and Blender replace Ziva and Maya in the lab's original use; which of the three layers is passed; code availability (except what licences restrict); next: several tissues, skin, continuing frame by frame.

# Software and Data Availability {#sec:availability}

TODO: FEBio 4.13 [@febio4software], Blender 5.2 [@blender5software], pytetwild 0.2.x [@pytetwild]; what of our code and data can be released (outline.md section 3.1).

# References

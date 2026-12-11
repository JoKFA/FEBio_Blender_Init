# ASRP Deliverables Roadmap — Post-Prototype to Full Product

**Goal:** Replace **Maya + Ziva**'s physics layer with an open-source, reproducible **FEBio + Blender** platform for lab experiments and Maya-free new models.  
**Scope Boundary:** ASRP delivers the **physics layer, landmark display layer, training query, and Blender tools**; controller algorithms, piano UI, skin post-processing, and offline skin registration remain the lab's.  
**Baseline:** Prototypes 1–2 proved single-lip FEBio + landmark output across jaw opening, neutral-to-AA, and head shake, with Ziva comparison and lip query (`< 0.0001 mm`).

---

### Stage 1 — Full-Face Soft-Tissue Engine, Lab Data & Training Query *(Skinless)*
- **What:** Scale to **41 tissues, 10 bones, 140 attachments** (long-range/graded); run **one read-only Ziva export** (+ 2 brief answers on attachments and burn edits) for skinless geometry, weights, and scale/gravity calibration; add **chained sessions & neutral reset**; build a **Python 3.9 query** (lips, eyes, forehead, jaw). *(Single-lip baseline and versioned storage are done; Stages 1–2 use automated runs and lightweight previews before the Stage 3 UI.)*
- **Purpose:** Capture cross-muscle coupling, enable piano-style chaining, and remove calibration guesswork.
- **Deliverable:** Skinless full-face run, standalone query, and speed/memory/Ziva scoreboard.

### Stage 2 — Skin Layer, Calibration, Optimization & UI Blueprint
- **What:** Add **two thin-shell skin layers** and graded attachments *(needs follow-up skin data/curve bindings, scoped once Stage 1 clarifies needs)*; calibrate scale, gravity, **neo-Hookean vs. StVK**, head-shake convergence, and all motions; optimize runtime/memory **benchmarking against Ziva's full-face pace with both skin layers (~1.5 s/step)** without altering physics; draft the **Blender UI blueprint** for lab review.
- **Purpose:** Add skin coupling, close physics/speed gaps, and lock UI design before coding.
- **Deliverable:** Skin-included engine, calibration report, optimized solver, and approved UI blueprint.

### Stage 3 — Full Blender Add-on & Maya-Free Authoring
- **What:** Build the **Blender add-on** (anatomy browser, chained sessions, `physics`/`final` toggle, Ziva heatmaps, safe `.blend` links, review capture); add **Maya-free authoring** to tag bones/tissues/skin, mesh, attach, and publish new models; verify manually from clean startup.
- **Purpose:** Enable daily experiments and new models without Maya or Ziva.
- **Deliverable:** Self-contained Blender workspace, authoring workflow, and user guide.

### Stage 4 — Lab-Scoped Extensions, Windows Packaging & Acceptance
- **Early Gate (Stage 3 → 4):** Clarify inputs for optional extensions—**burn materials, active fibers & strain energy, Maya host, or EMG/rendering**—and include only agreed items.
- **What & Why:** Deliver a **Windows 11 installer** (no command line, FEBio check), lock **4 external interfaces** (query, results, `.blend` links, interactive session interface), provide English manuals, run an independent walkthrough and cross-machine check, and sign off **4 workflows**: training query, continuous expressions, skin dynamics, neutral reset.
- **Deliverable:** Reproducible, lab-accepted Windows product for routine research.

---

**Lab Checkpoints:** **Stage 1** (skinless Ziva export + 2 answers) · **Stage 2** (skin data + UI review) · **Early Stage 4** (extensions scope) · **Late Stage 4** (4-workflow sign-off).  
**Success Principle:** Verified by research utility, automated sanity checks, and transparent millimeter reporting vs. Ziva—no arbitrary cutoffs.

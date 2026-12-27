# Code Atlas Implementation Plan

> **For agentic workers:** Execute inline using superpowers:executing-plans. Checkboxes track the completed implementation and verification.

**Goal:** Deliver an interactive, source-accurate Supershop request walkthrough inspired by the supplied post.

**Architecture:** Curated educational scenarios reference a validated build-time source manifest. An isolated React entry composes timeline, SVG architecture graph, source inspector, and playback. Existing commerce entry stays separate; only the local portfolio composition exposes the additional page.

**Tech Stack:** React 19, TypeScript, Vite 8, native SVG, Node filesystem/crypto, Vitest, Playwright, existing FastAPI.

---

### Task 1: Source integrity and behavioral acceptance

- [x] Add `frontend/learning-e2e/atlas.spec.ts` and `frontend/playwright.learning.config.ts` covering entry, playback, source navigation, scenario switching and mobile layout.
- [x] Observe the initial missing-page assertion fail against `/learn` before adding implementation.
- [x] Add a source integrity test comparing the exported numbered code against the actual project files and rejecting missing/ambiguous anchors and out-of-scope paths.

### Task 2: Current-source manifest and scenario catalog

- [x] Create `frontend/src/learning/source-manifest.json` with explicit file and unique anchor pairs.
- [x] Implement `frontend/scripts/build-learning-source.mjs` with root containment, source-extension restriction, unique anchors, full file content, snippets, source hashes and check mode.
- [x] Add `atlas:source`, `predev`, `prebuild` package scripts. Generate `frontend/src/learning/generated/sources.json`.
- [x] Build typed scenarios in `frontend/src/learning/catalog.ts`: shopping, buy-now, cart confirmation and recovery. Each step supplies node, source reference, explanation, boundary, input/output and an actual relationship.

### Task 3: Functional workspace

- [x] Implement `frontend/src/learning/CodeAtlas.tsx` as composition and playback state; `ArchitectureGraph.tsx` for SVG graph/zoom/pan; `SourceInspector.tsx` for real code, focus and full-file viewing; `Icon.tsx` for consistent native line icons; `atlas.css` for the concept-derived visual system.
- [x] Implement autoplay, pause, step controls, seek, reset, speed, scenario reset, URL state, search, overview and copy feedback. Disable impossible actions, respect reduced motion, and keep readable responsive controls.
- [x] Split original entry into `frontend/src/application.tsx` and route learning through dynamic imports in `frontend/src/main.tsx`.

### Task 4: Local integration

- [x] Add `/demo/learn` in `src/ecommerce_agent/portfolio/web.py`, only on the local portfolio composition. Add a real route response/CSP regression test.
- [x] Add a learning link in the portfolio header, preserving existing children.
- [x] Add `scripts/start_code_atlas.ps1`; document access, learning flow, source refresh and educational/runtime boundaries in `docs/CODE_ATLAS.md` and `START_HERE.md`.

### Task 5: Verify and hand off

- [x] Run source checks, `npm run typecheck`, focused Vitest, frontend build and portfolio route tests; inspect all command results.
- [x] Use Playwright because the Browser Use invocation failed with `insufficient_credits`. Exercise primary controls, console health, desktop and phone layouts, and capture screenshots.
- [x] Inspect generated concept and rendered screenshot with `view_image`; record layout, palette, typography, code readability and mobile comparison in the verification report.
- [x] Perform final independent review as prescribed by executing-plans, fix material findings, and report the working local URL plus validated limitations.

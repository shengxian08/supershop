# Supershop source learning improvements

**Goal:** Implement the user-approved plan while preserving the white reference layout and original chat UI.

**Architecture:** Separate step and module-inspection states; enrich the 16 shopping steps with offline notes and one consistent synthetic example. Resolve explanation blocks through existing build-time source anchors. Reuse existing SSE and source APIs unchanged.

- [x] Curate 16 accurate key-code explanations, data transitions and next-module notes, plus all 15 diagram module guides.
- [x] Add tested optional multi-range source metadata resolved from actual source anchors, retaining existing focus fields.
- [x] Implement explicit module inspection, return-to-step behavior and hidden unrelated I/O.
- [x] Add code explanation navigation, visible full-file controls and function/range indicators.
- [x] Add first-step-onward clickable guide history and visible data summaries.
- [x] Preserve real answers and raw execution logs together without new request submissions.
- [x] Verify source integrity, typecheck, targeted frontend tests, build and browser behavior at desktop/mobile widths.
- [x] Perform independent review; preserve the running preview and update user documentation.

## Constraints

- Primary example: 帮我找 350 元以内的耳机; all fictional request/session/run/product identifiers remain stable and visibly labeled 示例.
- Only the shopping scenario receives full new lesson content; other scenarios reuse the new interactions and existing prose.
- No backend/API/database changes, no call-based live navigation or new timing/error-analysis features.
- No sidebar in the original chat, no model calls for lesson rendering, inspection or log navigation.

## Validation ledger

- 16 shopping lessons / 42 exact anchored code blocks / 15 module guides.
- Source generator: 9 passing tests, 24 exact source files and 34 validated references; legacy fields preserved.
- Learning/reference browser acceptance: 7 passed, including all16 steps, module return, code focus, history, full-file and phone layout; no POST from tutorial controls.
- Focused frontend suite: 118 passed across 6 files.
- TypeScript, targeted ESLint and final frontend build passed.
- Production-page read-only QA: guide/module return/source focus and phone layout passed. Recovered an existing actual request and verified its answer plus raw event log are retained together; 0 agent submissions and 0 page errors.
- Independent content and UI reviews completed; actual tools field, CNY NBSP display format, real response keys and polling parallelism corrected.
- Existing reference style retained. No backend, database, new endpoints, runtime-call grouping or original-chat sidebar changes. No paid model calls were made for lesson authoring or this final QA.

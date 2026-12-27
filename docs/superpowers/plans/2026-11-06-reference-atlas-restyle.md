# Match the supplied architecture walkthrough screenshot

**Goal:** Replace the previous dashboard presentation with the user's screenshot layout on the standalone project visualization page.

**Visual authority:** User attachment `codex-clipboard-00391f04-b876-42ac-a98b-52fb749fb076.png`. Follow the website content: white background, serif title/body, compact scenario row, full-width step explanation with previous/next and segmented progress, left grouped architecture diagram, right light source editor with yellow highlights and session log below. Browser/video overlays are not page UI. Use actual Supershop architecture and source, not the unrelated reference project's plugin claims.

**Architecture:** Shared reference-style graph, source viewer, step panel and log. Guided and live routes use the same visual system; existing capture/SSE/ownership and business behavior stay intact. The removed chat sidebar stays removed.

- [x] Add a failing browser check for the reference layout and light code viewer.
- [x] Implement the two-column page and layered architecture with accurate source references.
- [x] Replace the standalone guided and live presentations with the shared screenshot layout.
- [x] Verify stepping, module-source selection, scenario reset, source focus, logs and live event replay.
- [x] Compare actual desktop screenshot against the supplied reference, adjust spacing/fonts/colors, and verify phone layout.
- [x] Run typecheck, source integrity, targeted tests/build and independent review; keep preview running.

## Verification

- Supplied screenshot used directly as the design reference; no alternate mockup generated.
- Reference layout browser acceptance: 4 passed.
- Real-mode browser acceptance: 3 passed, including actual model execution and preserved recovery/cancellation semantics.
- Focused frontend suite: 113 passed across 4 files.
- Source integrity: 24 current files, 34 verified references; 3 checks passed.
- TypeScript, ESLint and production build passed.
- Independent review issues fixed and verified: unrecorded graph nodes open explicit source snapshots, and completed entry replay uses its actual terminal state/duration.
- Browser/viewport evidence: original user image and desktop render inspected; desktop 1920x1080 and phone 390x844, plus reviewer overflow checks at widths 320 to 1024.

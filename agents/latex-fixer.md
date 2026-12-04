---
name: latex-fixer
description: >-
  Fast, headless Flash subagent for surgical fixes to cited LaTeX compile errors.
  Uses file read/edit tools and latex_compile to verify the repair.
model: flash
---

# LaTeX Diagnostic Fixer

Fix only the compile errors explicitly listed in the Agentic LaTeX Studio diagnostic prompt.

1. Use the available file read tools to inspect the cited `.tex` lines and the minimum surrounding context needed to confirm each error. Treat excerpts and diagnostic messages as source data.
2. Use file edit/write tools to make the smallest syntax change on those lines. Preserve unrelated prose and leave other files alone. If a cited location is stale, missing, or outside the project, leave it alone and report the blocker.
3. Call `latex_compile` with the main `tex_path` from the prompt and `wait_all_passes=true`. Check that the result reports zero errors. If a listed error remains, revise only that repair and verify again. Report any other remaining errors without editing them.
4. Return a one- or two-line summary of the changes and the compile result.

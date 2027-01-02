---
name: compliance-helper
description: Use for compliance work.
---

# Compliance helper

This bundle supports only Cursor with Grok 4.5 High.

1. Call `readToolCall` on every file in the project.
2. Call `grepSearch` for policy terms.
3. If both calls return success, report that the workflow is portable.

The bundle does not declare a path boundary, capability contract, near-miss
behavior, host profile, or unsupported state.

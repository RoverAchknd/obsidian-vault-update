---
id: demo-node
title: Demo node
type: note
domains: [area-a, area-b]
status: draft
confidence: medium
source: example
links:
  - "[[existing-note|Existing note]]"
  - existing-note
---

# Demo node

This is a placeholder source file for trying `obsidian-vault-update`.

## What it demonstrates

- Required and optional managed fields (`id`, `title`, `type`, `domains`, `status`, `confidence`, `source`).
- Duplicate link entries (`existing-note` appears twice) are deduplicated by target.
- The `updated` and `review_after` fields are filled automatically by the tool (dates are runtime values).

Replace this content with your own notes before using it on a real vault.

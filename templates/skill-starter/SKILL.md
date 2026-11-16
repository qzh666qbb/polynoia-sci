---
name: skill-starter
description: A zero-dependency starter skill. Copy this folder, rename it, and edit the instructions below to teach an agent a new capability.
---

# Skill Starter

This is a minimal, **zero-dependency** Polynoia skill. A skill is just a folder
with a `SKILL.md` (these instructions) plus optional scripts/resources. The agent
reads `SKILL.md` when the skill is bound; nothing here needs to be installed.

## How to use this template

1. Copy `templates/skill-starter/` to a new folder named after your skill
   (lowercase-hyphen, e.g. `my-skill`).
2. Edit the frontmatter `name` (must equal the folder name) and `description`.
3. Replace this body with the instructions you want the agent to follow.
4. Edit `skill.json` (the optional governance manifest): set `id`, `name`,
   `version`, and an honest `research.tier`. See `docs/sdk/skill-v1-contract.md`.
5. Install it: `POST /api/skills {"source": "/abs/path/to/my-skill"}` or zip the
   folder and install the `.zip`.

## What this skill does

Nothing yet — it is a scaffold. Describe your capability here. Be concrete about
inputs, outputs, and limits. Prefer instructing the agent to use the host's real
tools (scipy / numpy / matplotlib via Bash) over claiming the skill computes
anything itself.

## Honest boundaries

- A skill is **instructions**, not a sandbox. The worktree is not an OS sandbox;
  the approval handshake is the behavior-level defense.
- The four-level badge in `skill.json` grades your **declaration**, not verified
  science. Do not claim `research` tier without benchmarks + reproducibility +
  validation evidence (it will be downgraded automatically).
- The shipped `skill.json` is signed with a **public demo key**. That signature is
  cryptographically valid but structurally **never trusted** — replace it with
  your own key (`scripts/sign-skill.py --keygen`) before distributing.
# Skill SDK v1 — Migration Guide

**Audience:** authors of existing Polynoia skills (a `SKILL.md` folder) adopting the
optional `skill.json` governance manifest.

**TL;DR — there is no forced migration.** The manifest is **additive**. A skill with
only `SKILL.md` keeps working exactly as before; it is simply **unrated** (no badge,
no signature). Adopt the manifest when you want a capability badge and/or origin
signature. Nothing below is required to keep a skill installable.

---

## 0. Compatibility promise

- Schema `polynoia.skill/v1` is **frozen**. A v1 verifier never silently accepts a
  v2 shape.
- Additive within v1: new optional fields may appear; **every existing valid manifest
  stays valid**. Removing/renaming a required field would be a v2 (breaking) change.
- No manifest → `unrated`. This is the default for all 24 builtin skills and every
  pre-existing installed skill.

## 1. Before → after

**Before (still valid):**
```
my-skill/
└── SKILL.md          # name + description frontmatter + instructions
```
`GET /api/skills` → `governance: {version: null, tier: "unrated", badge: null, signature: null}`.

**After (opt-in):**
```
my-skill/
├── SKILL.md
└── skill.json        # governance manifest (+ optional signature)
```
`GET /api/skills` → `governance: {version, tier, badge, signature, permissions}`.

## 2. Adopt the manifest (step by step)

1. **Add `skill.json`** beside `SKILL.md`:
   ```json
   {
     "schema": "polynoia.skill/v1",
     "id": "my-skill",
     "name": "My Skill",
     "version": "1.0.0",
     "entry": "SKILL.md",
     "permissions": ["Bash", "Read"]
   }
   ```
   - `id`: lowercase-hyphen, ≤ 64 chars. Usually equal to the folder name.
   - `entry`: the file the signature covers (normally `SKILL.md`), a safe relative path.
   - `permissions`: tool names you **declare intent** to use — transparency, not a grant.

2. **(Optional) declare a capability tier.** Add a `research` block:
   ```json
   "research": { "tier": "demonstration" }
   ```
   To claim `research` you must substantiate it, or it is **auto-downgraded**:
   ```json
   "research": {
     "tier": "research",
     "benchmarks": ["scipy-table-2024"],
     "reproducible": true,
     "validation": "tests/test_my_skill.py"
   }
   ```
   Missing any of the three → badge becomes `quasi-research` with a recorded reason.

3. **(Optional) sign it.** Generate your own key and sign:
   ```bash
   python3 scripts/sign-skill.py --keygen ~/.polynoia/my-skill-key
   python3 scripts/sign-skill.py my-skill --key ~/.polynoia/my-skill-key.sk
   python3 scripts/sign-skill.py my-skill --verify
   ```
   The signature covers `canonical_json(skill.json minus signature) + entry bytes`.
   **Re-sign after any edit** to `skill.json` (except the signature block) or the entry
   file, or verification becomes `invalid`.

4. **Reinstall** (local dir or `.zip`):
   ```bash
   curl -X POST localhost:7780/api/skills -H 'content-type: application/json' \
     -d '{"source": "/abs/path/to/my-skill"}'
   ```

## 3. Trust: two orthogonal axes

| Axis | Setting | What it proves |
| --- | --- | --- |
| **Source** | `trusted_skill_sources` (repo URLs) | Where the package came from (builtin/local trusted; git only if whitelisted). |
| **Signature** | `trusted_skill_signing_keys` (fingerprints) | Who signed these exact bytes. |

They are **independent**. A trusted signature does **not** make an unprovenanced
source trusted; a whitelisted source does **not** make an unsigned package signed.
Neither ever loosens the approval handshake (**signature ⊥ permission**).

To make your signature confer origin trust, publish your **fingerprint** and ask
operators to add it to `POLYNOIA_TRUSTED_SKILL_SIGNING_KEYS`. Never publish your
private key. A **public demo key** (like the starter's) is structurally barred from
trust regardless of any list.

## 4. Migrating a collection / zip

- A source may be a single skill, a `skills/<name>/` collection, or top-level
  `<name>/SKILL.md` dirs — each discovered skill may carry its **own** `skill.json`.
- Zipping: the archive is prescanned (16 MB / 64 MB inflated / 512 files / 200× ratio;
  no traversal, no symlinks). Keep packages small and free of symlink entries.

## 5. P0-4 landing timeline (what changed, in order)

| Commit scope | What landed |
| --- | --- |
| crypto core | `governance/ed25519.py` (pure RFC 8032) + §7.1 vector tests |
| contract | `governance/skill_manifest.py` (schema, validation, four-level badge) |
| signature gate | `governance/skill_signature.py` (sign/verify, fingerprint cross-check, demo-key bar) |
| import defense | `governance/skill_package.py` (ZIP central-directory prescan + safe extract) |
| integration | `skills.py` (`list_skills` governance, `.zip` install), `settings.trusted_skill_signing_keys`, `/api/skills?lang=` |
| tooling | `scripts/sign-skill.py` (keygen / sign / verify) |
| docs + starter | `docs/sdk/skill-v1-contract.md`, this guide, `templates/skill-starter/` |
| web | four-level badge + signature/trust indicator on the skills surface |

## 6. Gotchas

- **`name` in `SKILL.md` must equal the folder name** for native-adapter portability
  (OpenCode's strict contract). The manifest `id` is separate governance metadata.
- Editing the entry file **breaks an existing signature** — re-sign.
- `research` tier is a **claim**, graded by structure. Do not claim it without
  evidence; the downgrade is automatic and honest.
- Dangerous keys (`__proto__`/`constructor`/`prototype`) anywhere in `skill.json`
  reject the whole manifest.
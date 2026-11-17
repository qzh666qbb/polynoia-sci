# Polynoia Skill SDK — v1 Contract (FROZEN)

**Status:** frozen · **Contract version:** `1` · **Schema id:** `polynoia.skill/v1`

**Single source of truth:** [`apps/server/polynoia/governance/skill_manifest.py`](../../apps/server/polynoia/governance/skill_manifest.py).
This document is a *normative restatement* of that module. If the two ever disagree,
the module wins and this doc is a bug. The shape below is frozen: a v1 verifier
**never** silently accepts a v2 shape, and additive changes within v1 must keep every
existing manifest valid.

Pattern borrowed from ErgalicsStudio's frozen plugin SDK (MIT): one authoritative
types file, a frozen version with a compatibility promise, and a **machine-decidable
four-level badge** instead of free-text marketing.

---

## 1. What a skill is

A skill stays a **folder** with a `SKILL.md` (YAML frontmatter `name` + `description`,
then agent-facing instructions) plus optional scripts/resources. Governance metadata
lives in an **optional** `skill.json` beside it.

> A package with **no** `skill.json` is **UNRATED** — no badge, no signature — and
> remains governed by source-trust alone. The manifest is purely **additive**: every
> existing skill keeps working unchanged.

## 2. `skill.json` fields

| Field | Type | Required | Rule |
| --- | --- | --- | --- |
| `schema` | string | yes | Must equal `polynoia.skill/v1` (frozen). |
| `id` | string | yes | `^[a-z0-9]+(-[a-z0-9]+)*$`, ≤ 64 chars. |
| `name` | string | yes | Non-empty (trimmed). |
| `version` | string | yes | SemVer `MAJOR.MINOR.PATCH` (optional `-pre`/`+build`). |
| `entry` | string | yes | Safe **relative** path inside the package (see §5). |
| `description` | string | no | Free text. |
| `permissions` | string[] | no | Tool names the skill **declares intent** to use. Not a grant. |
| `kinds` | string[] | no | Payload kinds the skill **declares it introduces**. Must not collide with a platform-reserved kind (rejected at install — see §5). Additive: omitted when empty, so existing manifests' hashes/signatures are unchanged. |
| `research` | object | no | Capability declaration (see §3). |
| `signature` | object | no | Ed25519 signature block (see §4). |

### `research` object

| Field | Type | Rule |
| --- | --- | --- |
| `tier` | string | One of `research` / `quasi-research` / `demonstration` / `educational`. |
| `units` | object | Optional metric→unit map (strings). |
| `benchmarks` | string[] | Verification benchmark references. |
| `reproducible` | bool | Reproducibility flag. |
| `validation` | string | Validation reference (e.g. a test path). |
| `scope` | object | Optional applicability notes (strings). |

## 3. The four-level badge (machine-decidable)

The badge is computed from the **declared structure**, never from running the
skill's science. `effective_tier(manifest)`:

- No manifest / no `research` block → **unrated** (no badge).
- `tier == "research"` **requires all three**: non-empty `benchmarks`,
  `reproducible == true`, non-empty `validation`. Missing any → **downgraded to
  `quasi-research`** with a recorded reason listing what is missing.
- Any other valid tier passes through unchanged.

| Tier | zh | en | Color | Meaning |
| --- | --- | --- | --- | --- |
| `research` | 科研级 | research | green | Substantiated research declaration. |
| `quasi-research` | 准科研级 | quasi-research | blue | Research-shaped, or a downgraded claim. |
| `demonstration` | 演示级 | demonstration | amber | Demonstrates a capability. |
| `educational` | 教学级 | educational | purple | Teaching scaffold. |

> **Honest caliber:** the badge certifies *declaration shape*, not verified behavior
> or safety. Every badge carries a hint stating this; a downgrade carries its reason.
> Colors/severity reuse the P0-3 science-output token vocabulary so badges and metric
> strips read as one visual language.

## 4. Signature (Ed25519)

Module: [`skill_signature.py`](../../apps/server/polynoia/governance/skill_signature.py).
Crypto: [`ed25519.py`](../../apps/server/polynoia/governance/ed25519.py) — pure-Python
RFC 8032 (zero dependency), pinned to the §7.1 test vectors.

- **Signing payload** = `canonical_json(manifest minus signature)` UTF-8 bytes **+**
  the entry file bytes. Canonical JSON sorts keys, so the CLI and server agree
  byte-for-byte regardless of key order or locale.
- **Fingerprint** = `ed25519:<sha256(pub) first 16 bytes hex>` (32 hex chars).
- The embedded `pub` is **cross-checked** against the claimed `fingerprint`; a
  mismatch is `invalid` (catches "claims a trusted fingerprint, embeds another key").

`signature` block: `{ "alg": "ed25519", "pub": <hex>, "fingerprint": <string>, "sig": <hex> }`.

### Verify statuses

| Status | `valid` | `trusted` | Needs trust confirmation | When |
| --- | --- | --- | --- | --- |
| `unsigned` | false | false | yes | No signature block. |
| `invalid` | false | false | no | Malformed hex / wrong length / fingerprint mismatch / signature fails. |
| `demo_key` | true | **false** | no | Valid signature from a **published demo key** (structurally barred). |
| `unknown_key` | true | false | yes | Valid signature from a key not in the trust list. |
| `trusted` | true | true | no | Valid signature from an explicitly trusted, non-demo key. |

Trust list: `settings.trusted_skill_signing_keys` (env
`POLYNOIA_TRUSTED_SKILL_SIGNING_KEYS`, a JSON list of fingerprints). Demo keys:
`DEMO_KEY_FINGERPRINTS` (the starter template's published key is pinned here).

> **signature ⊥ permission.** A signature proves **origin** — who signed these exact
> bytes — never behavior safety. `trusted` is a *provenance display signal*: it never
> loosens a permission and never feeds `approval_policy.classify_tool`.
> `signature_grants_permission(result)` is `False` for **every** status (regression-
> tested). Source-trust (`trusted_skill_sources`) is a **separate axis**: a trusted
> signature does not make an unprovenanced source trusted, and vice versa.

## 5. Validation & import defense

- **Dangerous keys** `__proto__` / `constructor` / `prototype` are rejected anywhere
  in the manifest (the null-prototype-equivalent defense for a JS consumer; Python
  dicts are immune, the web consumer is not).
- **`entry` path** must be relative, inside the package: no absolute path, no `..`
  component, no drive letter, no backslash.
- An invalid manifest **fails closed** (`parse_manifest → None`); it is never coerced
  into a half-trusted package.
- **Reserved-kind guard** (LingFrame P0-2, [`contracts.py`](../../apps/server/polynoia/contracts.py)):
  a package whose `kinds` claim collides with a platform-reserved payload kind (the
  frozen `MessagePayload` union — `text` / `tasks` / `diff` / …) is **rejected at
  install** (`install_skill → ValueError`). This is the `ApiOverrideVerifier` analog:
  a skill may introduce a *new* kind, never forge/override a platform-owned one. The
  platform's MCP tool schemas + payload kinds are aggregated into one canonical
  snapshot, frozen at startup (`ensureMutable`), and diffed against a committed
  baseline in CI — a breaking change requires a version bump **and** a migration note.

### ZIP import ([`skill_package.py`](../../apps/server/polynoia/governance/skill_package.py))

Before a `.zip` is inflated, the **central directory is prescanned** (metadata only):

| Limit | Value |
| --- | --- |
| Compressed package size | 16 MB |
| Total uncompressed size | 64 MB |
| Entry count | 512 |
| Per-entry inflation ratio | 200× (flagged above 1 MB inflated) |

Rejected: path traversal, absolute/drive/backslash names, **symlink entries**, zip
bombs, oversized packages, malformed archives. Extraction then **re-validates** every
resolved target stays inside the destination (defense in depth). A local `.zip` is
user-controlled → `local` origin; the manifest signature is the extra provenance
layer, never a permission grant.

## 6. Signing CLI

[`scripts/sign-skill.py`](../../scripts/sign-skill.py) (self-bootstraps into the
server's uv env):

```bash
python3 scripts/sign-skill.py --keygen ~/.polynoia/skill-key   # → .sk (0600) / .pk
python3 scripts/sign-skill.py path/to/skill --key ~/.polynoia/skill-key.sk
python3 scripts/sign-skill.py path/to/skill --verify --trusted ed25519:…
```

## 7. Honest boundaries (never overclaim)

1. The badge grades **declaration**, not verified science.
2. `permissions` are **declared intent**, not grants.
3. A signature proves **origin**, not behavior safety; the worktree is **not** an OS
   sandbox. The last line of defense stays the approval handshake + host boundary.
4. A **public demo key** is structurally barred from trust.
5. Trust only ever **tightens**; it never loosens an approval decision.

## 8. Starter template

[`templates/skill-starter/`](../../templates/skill-starter/) — zero-dependency, ships
a `skill.json` pre-signed with the published demo key (verifies as `demo_key`). Copy,
rename, re-sign with your own key. See its `README.md`.
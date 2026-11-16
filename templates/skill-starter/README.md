# skill-starter (zero-dependency)

A minimal Polynoia skill template. **No build step, no dependencies** — a skill is
a folder the agent reads, not a package you compile.

```
skill-starter/
├── SKILL.md        ← agent-facing instructions (YAML frontmatter: name + description)
├── skill.json      ← OPTIONAL governance manifest (SDK v1) + demo signature
├── demo-key.sk     ← PUBLISHED demo private key (hex). NOT secret. Replace it.
├── demo-key.pk     ← PUBLISHED demo public key (hex)
└── README.md
```

## Quick start

```bash
# 1. copy + rename
cp -r templates/skill-starter my-skill
#    edit my-skill/SKILL.md frontmatter: name MUST equal the folder name (my-skill)

# 2. generate YOUR OWN keypair (keep the .sk private)
python3 scripts/sign-skill.py --keygen ~/.polynoia/my-skill-key

# 3. edit my-skill/skill.json (id/name/version/research.tier), then sign it
python3 scripts/sign-skill.py my-skill --key ~/.polynoia/my-skill-key.sk

# 4. verify
python3 scripts/sign-skill.py my-skill --verify

# 5. install (local dir or .zip)
curl -X POST localhost:7780/api/skills \
  -H 'content-type: application/json' \
  -d '{"source": "/abs/path/to/my-skill"}'
```

## Why is the shipped signature "demo_key"?

`skill.json` ships pre-signed with the **published** demo key in `demo-key.sk`.
Anyone can sign with it, so the server **structurally bars it from trust**: it
verifies as `demo_key` (cryptographically valid, `trusted: false`). This is a
live demonstration of the rule *a valid signature proves origin, not safety, and
a public key confers no trust*. Replace it with your own key before distributing.

## Honest boundaries

- The badge grades your **declaration**, not verified science. `research` tier
  requires `benchmarks` + `reproducible: true` + `validation`; otherwise it is
  downgraded to `quasi-research` with a recorded reason.
- `permissions` are **declared intent**, not a grant. Authorization stays with the
  approval handshake (signature ⊥ permission).
- A skill is instructions, not a sandbox. The worktree is not an OS sandbox.

See `docs/sdk/skill-v1-contract.md` (frozen contract) and
`docs/sdk/skill-v1-migration.md` (adopting the manifest on an existing skill).
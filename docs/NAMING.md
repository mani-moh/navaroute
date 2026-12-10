# NavaRoute canonical names

Single source of truth for names in this repo. File stems, repo names,
branch names, bucket names, Lambda names, bot handles and DNS names do
**not** change in Phase 1 — only display names, docs, comments and
workflow display names change. Anything that would break a live link,
a decryption, or a test stays as an alias until its Phase 2/3 plan
lands. See the audit that motivated this doc:
`~/workspace/navaroute-naming-inventory.md` (2026-12-10, head `d59603f`).

## Brand and owner

| Canonical | Never use | Notes |
|---|---|---|
| Display `NavaRoute`, code/slug `navaroute`, env `NAVAROUTE_*` | `Navaroute`, `Nava-Route`, `Nava Route` | `pyproject` name stays `navaroute` |
| Owner `John` | `Ryan` (old name) | Every `Ryan` in docs/code is a bug |
| Upstream client `PattN` (`patterniha/PattN`) | `PattnClient` is code-only spelling | Code class names keep their spelling until a rename PR |
| Legacy predecessor repo `mani-moh/pattn` | — | In prose call it `navaroute-legacy (ex-pattn)`; do NOT rename the repo |

## Tiers and tests

| Canonical | Never use |
|---|---|
| Prose `Tier 1` / `Tier 2`, code `tier1` / `tier2`, files `tier1-*` / `tier2-*` | `tier-1`, `Tier-1`, `Tier-2` |
| Tier 1 = GitHub Realping, Tier 2 = Iran Realping (owner PC) | — |
| Tier 2 tool: `NavaRoute Tier 2 Tester` (exe file stays `NavaRouteTier2.exe`; dashboard title stays `NavaRoute Tier 2 — Iran Tester`; workflow name stays `Build Tier 2 App`) | `NavaRouteTier2` as a display name |
| Test modes `realping`, `udp`, `udp-realping`; label `UDP then Realping` | `UDP-then-Realping` |

## Feeds — canonical pattern `<group>-<variant>`

Variant `base` is implicit (no suffix); `tested` = Tier 1 passers;
`tested-iran` = Tier 2 passers; encoding suffix `_base64`.

| Group | base | tested | tested-iran |
|---|---|---|---|
| global | `all` | `tested` (short form of `all-tested`) | `tested-iran` (short form of `all-tested-iran`) |
| online pool | `online` | `online-tested` | `online-tested-iran` |
| last 7 days | `online-week` | `online-week-tested` | `online-week-tested-iran` |
| latency top 100 | `fastest-100` | `fastest-100-tested` | `fastest-100-tested-iran` |
| balanced 500 | `balanced-500` | `balanced-500-tested` | `balanced-500-tested-iran` |
| throughput top 100 | `speed-100` | — (no workflow produces it) | — |

Slices follow the same pattern: `protocols/<p>-tested[-iran]`,
`countries/<cc>-tested[-iran]`, `categories/<c>-tested[-iran]`
(each with a `_base64` twin). The single source of truth for variant
naming is `src/tier1.py` (`TESTED_TIERS`, `variant_name`).

### The two top-100s (disambiguation)

| File (unchanged) | Ranked by | Canonical display name |
|---|---|---|
| `fastest-100` | measured connection latency, from the online pool | `latency-100` |
| `speed-100` | measured HTTPS download throughput (Mbps), GitHub runners | `throughput-100` |

Do NOT rename the files — rename only display labels, docs and code
constants describing them. `speed-100` has no `-tested` variants.

### Alias policy (Phase 2/3)

The short global forms `tested.txt` / `tested-iran.txt` ARE the canonical
global names (`all-tested` / `all-tested-iran` do not exist and must never
be introduced as filenames — see the plan doc). Renaming a live feed
filename breaks raw links, the public site, the mirror page and the
Tier 2 app, so Phase 1 adds **no alias copies**: if a future change ever
adds `all-tested[.txt]` as a copy, it must be added in the same PR as the
publisher change (`src/tier1.py`, `scripts/tier1_pattn.py`,
`tools/tier2/tier2_pattn.py`), the public site, the mirror page and the
tests that pin feed names (`tests/test_tier1.py` `OldFeedNamesTests`,
`tests/test_rebrand.py`), and the old name must keep working until every
consumer moves.

## Iran schemes — three parallel schemes, one canonical

| Scheme | Names | Status |
|---|---|---|
| Tier 2 / master (canonical) | `tested-iran`, `*-tested-iran`, `data/iran_results.json` | Current |
| Standalone / `iran-results` branch (legacy) | `iran-tested.txt`, `iran-tested_base64.txt`, `data/iran-verification.json` | Legacy: word order is reversed from the canonical scheme. Rename to `iran-standalone-tested` / `iran-standalone-verification.json` ONLY in the same PR that renames the branch files; until then, document as legacy and do not touch. |
| Category / upstream claim | `categories/iran-optimized` | A claim, not a test. Display label is `iran-claimed`; file stem stays until the alias plan lands. |

## Discovery — one name

`Daily Extended Discovery`. Workflow **file** stays
`daily-deep-discovery.yml` for now (file rename is Phase 2); the
workflow display name is already `NavaRoute Daily Extended Discovery`.

- Class/file `NemotronClient` / `src/discovery/nemotron_client.py` →
  `DiscoveryClient` / `src/discovery/discovery_client.py` is Phase 2:
  it needs every import and test updated in the same PR
  (`src/discovery/agent.py`, `tests/test_discovery.py`,
  `tests/test_discovery_provider.py`, `tests/test_nemotron_default.py`,
  including `patch()` target strings). Until then the file carries a
  TODO and docs use the canonical name. Model IDs
  (`nvidia/nemotron-*`) are upstream names and never change.
- Provider defaults, single truth: the scheduled workflow is
  **NVIDIA-direct**, `DISCOVERY_PROVIDER=nvidia`,
  `NVIDIA_MODEL=nvidia/nemotron-3.5-super-vl-120b-a12b`.
  **OpenRouter is the fallback, not the default.**
  (`DEFAULT_OPENROUTER_MODEL` is `nvidia/nemotron-3.5-super-vl:free`.)
  Stale claims removed: `thinkingmachines/inkling-2-small:free` as a
  default, and Kimi K2.6 / Mistral Large 4 as discovery models — they
  appear nowhere in the code defaults.

## Blackout Kit feeds — descriptive names, filenames frozen

| File (never rename) | Canonical descriptive name | Contents (encrypted) |
|---|---|---|
| `kit-1_base64.txt` | `kit-resolvers` | resolver lists (IP:port) |
| `kit-2_base64.txt` | `kit-connections` | connection entries |
| `kit-3_base64.txt` | `kit-installers` | app/installer download links |
| `kit-4_base64.txt` | `kit-guides` | method notes (how-tos) |

The filename is BK1 additional authenticated data (AAD) — renaming a
file breaks decryption. There is no `kit-1` plain file and none is
invented. Use the descriptive names in prose and docs only.

## Mirror / relay / bot / server

| Canonical | Never use as if different |
|---|---|
| `Arvan mirror` (bucket `repoget`, region `ir-central1`) | — |
| GitHub Action in feed-data: `feed-data sync` | — |
| Server job (Soar server, hourly): `relay sync` | `Sync data files` vs `Relay sync` as if different things; mirror cadence is hourly, not every 6 hours |
| Lambda stays `navaroute-telegram-bot`, bot `@awsmanibot`, command `/key`, env `BLACKOUT_KEY` | — |
| Whole bot/key flow in prose: `Blackout Key Bot` | — |
| Server: `Soar` (product) / `WhiteDNS` (service) / `whitedns` (EC2 server) | — |
| DNS `lhd.dpdns.org` | Never changes |

## Stale facts fixed in Phase 1 (2026-12-10)

- Public-site FAQ: 181 → **574 sources** (`STATUS.md` / `sources.json`).
- Mirror cadence: every 6 hours → **hourly relay sync**.
- Discovery default: OpenRouter / `nvidia/nemotron-3.5-super-vl:free` →
  **NVIDIA-direct, `nvidia/nemotron-3.5-super-vl-120b-a12b`**; OpenRouter is fallback.
- `docs/PUBLIC-SITE.md`: Pipeline Explorer is a single self-contained
  `index.html`, not a "Vite app".
- `TIERED-TESTING.md`: "OS dashboard" (undefined) → the public site's
  Feeds sort. (Completed by the follow-up patch on this branch, 2026-12-10 —
  it was listed here before the fix landed.)
- Mirror page (`scripts/build_mirror_page.py`): removed the
  `speed-100-tested[-iran]` rows — those files do not exist and no
  workflow produces them. (Completed by the follow-up patch on this branch,
  2026-12-10 — same note as above.)

## Deliberately left for Phase 2/3 (and why)

- **Feed filename renames** (`tested.txt` → `all-tested`, `speed-100` /
  `fastest-100` stems, `iran-tested` branch files, kit files): break
  live raw links, mirror objects, decryption (kit AAD) or tests. Need
  the alias plan above, executed with publisher + consumer + test
  changes in one PR.
- **`NemotronClient` → `DiscoveryClient` file/class rename**: needs all
  imports, `patch()` strings and tests in one PR; not verifiable
  offline here. TODO is in `src/discovery/nemotron_client.py`.
- **Workflow file rename** `daily-deep-discovery.yml` → e.g.
  `daily-extended-discovery.yml`: file name is referenced by badges,
  docs and the `name:`/job id; rename only with all references in one
  PR. Display name is already canonical.
- **Standalone Iran scheme rename** (`iran-tested` →
  `iran-standalone-tested`): files live on the protected
  `iran-results` branch, not `master`; rename only together with the
  branch files.
- **`iran-optimized` file stem → `iran-claimed`**: stem change needs
  the categorizer, feed publisher, stats table and mirror in one PR.
  Display label is already `iran-claimed`.
- **Tier 2 artifact name `NavaRouteTier2` / cache dir / credential
  target**: renaming breaks existing installs' cache and stored PAT.
  Display name is already `NavaRoute Tier 2 Tester`.
- **Arvan mirror object names** (`lite500`, `verified`, `tier1_*`,
  `iran_*`): live mirror objects outside this repo; the banned names
  persist there by design (see `tools/relay/README.md`).
- **"Blackout folder 148 → 45 chats"**: not found in any file in this
  repo at audit time (searched all fetched docs, scripts and configs);
  not fixed — needs a pointer to where the number lives.
- **Pipeline doc HEAD/sizes** (feed-data `ee0fa1b`, kit-2 4,665 B,
  kit-4 6,051 B): no pipeline doc in this repo states a HEAD or those
  sizes; nothing to update here.

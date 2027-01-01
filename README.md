<div align="center">

# 🏭 LLM Skill Factory

**Author, measure, and run `SKILL.md` files — with an eval harness, not vibes.**

A local studio (Streamlit UI + CLI) that generates skills, validates them, versions them as
plain files, and measures whether they actually help: base model vs. base + skill, on a
held-out prompt set, with a bootstrap 95% confidence interval.

[![CI](https://github.com/Mine-FNL/LLM-Skill-Factory-Tool/actions/workflows/ci.yml/badge.svg)](https://github.com/Mine-FNL/LLM-Skill-Factory-Tool/actions)
[![Coverage](https://img.shields.io/badge/coverage-79%25-brightgreen.svg)](tests/)
[![Tests](https://img.shields.io/badge/tests-166%20passing-brightgreen.svg)](tests/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10+-blue.svg)](https://www.python.org/downloads/)
[![v0.4.0](https://img.shields.io/badge/version-0.4.0-blueviolet.svg)](CHANGELOG.md)
[![Docs](https://img.shields.io/badge/docs-site-blue)](https://mine-fnl.github.io/LLM-Skill-Factory-Tool/)

<p align="center">
  <img src="docs/hero.svg" width="900" alt="LLM Skill Factory: author → measure → run. The lift figure shown is an illustrative example, not a measured result.">
</p>

</div>

---

## ⭐ Star this repo

If the eval harness or the generator saves you time, **[star the repo](https://github.com/Mine-FNL/LLM-Skill-Factory-Tool)** — stars are how an early project gets discovered, and it costs one click. The single most valuable contribution is a **[real measured lift number](CONTRIBUTING.md#2-share-a-real-measured-lift-number)**.

---

## Quick start (about 2 minutes)

```bash
git clone https://github.com/Mine-FNL/LLM-Skill-Factory-Tool.git
cd LLM-Skill-Factory-Tool
python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -e ".[dev]"

streamlit run app.py     # authoring UI → http://localhost:8501
make demo                # offline eval proof — no API key, ~10 seconds
```

Then in the UI: **Config** → pick a provider, paste a key → **New Skill**.

`make demo` is the 10-second "does it work?" check: it runs the whole eval pipeline on
scripted data and prints a lift summary plus a judge-calibration panel. No key, no network.

New to Python or the terminal? Follow the gentler **[step-by-step guide → INSTALL.md](INSTALL.md)**.

### Is there a live demo?

No. This project has no hosted deployment, no backend, and no GitHub Pages site yet. What you can run without installing anything:

- **[`site/index.html`](site/index.html)** — a browser playground for the companion linter
  [`skillmd-lint`](https://github.com/Mine-FNL/skillmd-lint). Open the file locally: no build,
  no network, no tracking. It mirrors the **23 rules of skillmd-lint v1.1** (E001–E010, W001–W013);
  21 of them can fire in the browser, because E001 and W007 are file/folder-mode only. Upstream
  is now **v1.4.0 with 33 rules**, so treat the playground as a v1.1 snapshot.
- **`docs/index.html`** — this project's landing-page source. Publish it with
  *Settings → Pages → Deploy from a branch → `main` / `/docs`*.

---

## Skills that have been measured

A table generated from any `metadata.json` with a real `lift_pp` field. To populate it:

```bash
# Save a real eval against your saved skill.
python -m skill_factory eval <slug> --save

# Regenerate this table.
python scripts/render_measured_skills.py
```

<!-- BEGIN MEASURED-SKILLS -->
<!-- Run `python scripts/render_measured_skills.py` to refresh. -->
_No skills have been measured yet. Run `python -m skill_factory eval <slug> --save` against a saved skill to populate this table._
<!-- END MEASURED-SKILLS -->

> No skill in this repo has a published measured lift yet — every number in the docs and demos is labelled synthetic or illustrative. Real measured lift numbers are the most valuable contribution to this project; the `eval-report` issue template makes sharing them back easy.

---

## Why this exists

A `SKILL.md` is the open standard for modular AI expertise: a folder with a markdown file at the root that turns a general-purpose LLM into a specialist. Anthropic introduced skills in Claude Code in October 2025, published Agent Skills as an open standard in December 2025, and [donated the standard to the Agentic AI Foundation](https://www.anthropic.com/news/donating-agent-skills-to-the-agentic-ai-foundation) (under the Linux Foundation) on 22 October 2026. Anthropic reports that 70+ agent platforms have integrated it, including ChatGPT, Cursor, GitHub Copilot and VS Code ([source](https://claude.com/resources/articles/building-agents-with-skills-equipping-agents-for-specialized-work)). A skill is a folder — `SKILL.md` at the root plus optional scripts and reference files — discovered from the filesystem and portable across agents.

But two problems are still unsolved:

1. **Authoring is artisanal.** Existing tools hand you a blank markdown file. The result depends entirely on your prompt-engineering intuition.
2. **Nobody measures whether the skill actually helps.** The whole pitch is "skills make models better" — but nobody runs the A/B.

LLM Skill Factory attacks both. It ships:

- A **structured generation pipeline** (spec → outline → draft → refine → validate → save) with a meta-skill that encodes best-practice rules for the model to follow.
- A **filesystem-first versioned library** — every skill is plain `SKILL.md` + `metadata.json`, git-friendly and inspectable.
- An **eval harness** (`python -m skill_factory eval <slug>`) that measures the lift of any skill over the base model with a bootstrap 95% CI.

<p align="center">
  <img src="docs/architecture.svg" width="760" alt="LLM Skill Factory architecture: Streamlit UI → core package → skill library → eval harness → EvalReport">
</p>

---

## How it compares

| Capability | LLM Skill Factory | Promptfoo | Anthropic's skill docs |
|---|---|---|---|
| Generates SKILL.md | ✓ multi-stage pipeline + meta-skill | ✗ | ✗ (guidance only) |
| Validates against the open spec | ✓ built-in best-practice validator | ✗ | ✓ (documented rules) |
| **Measures skill lift (base vs. base + skill)** | **✓ bootstrap 95% CI, SKILL.md-aware** | ✓ generic prompt/model evals, not SKILL.md-aware | ✗ |
| Versioned, filesystem-first storage | ✓ `skills/<slug>/v<n>/` | ✗ (YAML configs, results in SQLite) | n/a |
| Hierarchical skills (base + overlays) | ✓ batch generator | ✗ | ✓ (documented pattern) |
| Multi-provider | ✓ OpenRouter, MiniMax, Kimi, any OpenAI-compatible endpoint | ✓ many providers | n/a |
| UI | ✓ Streamlit | ✓ its own web UI | ✗ |
| Usable without the UI | ✓ pure-core package, no Streamlit imports | ✓ | n/a |
| Container image | ✓ multi-stage, non-root, HEALTHCHECK (~1.1 GB) | ✓ official image (their docs say self-hosting is not for production) | ✗ |

The differentiator is the **eval harness**: it understands the SKILL.md format and runs the comparison that matters — base vs. base + skill, on prompts the skill is supposed to help with — and it reports a confidence interval instead of a bare delta.

> Competitor columns are our reading of their public docs (Promptfoo's self-hosting page, Anthropic's Agent Skills docs) as of December 2026. Corrections welcome — open an issue.

---

## Features

- **Eval harness with bootstrap 95% CI** — measure any skill against the base model on a held-out prompt set. Persists to `metadata.json`. The headline feature.
- **`skill-factory run`** — load any saved skill and invoke it against a real model from the CLI (`python -m skill_factory run <slug> --prompt "..."`).
- **Multi-stage generation pipeline** with approval gates: *spec → outline → draft → refine → validate → save*.
- **Skill types**: domain-expert, specialist, workflow, hybrid.
- **Hierarchical skills** with a base skill plus specialist **overlays**.
- **Batch generator** that produces one overlay per entity from a base skill (JSON preset or pasted list).
- **Versioned, filesystem-first library** — every skill is plain `SKILL.md` + `metadata.json`.
- **Editor** with live markdown preview, best-practice **validator**, and targeted LLM "refine this section".
- **Multi-provider**: OpenRouter, MiniMax, Kimi/Moonshot, or any custom OpenAI-compatible endpoint. Switch in the UI; keys remembered per provider.
- **Testing playground** that runs a skill as a system prompt against any model and records thumbs/notes.
- **Reference material ingestion**: paste text or upload files (`.txt`, `.md`, `.markdown`, `.rst`, `.csv`, `.json`; `.pdf` when `pypdf` is installed).
- **Export**: download a skill as a zip (with a `USAGE.md` guide) or copy it into another app.

---

## Measuring a skill (eval harness)

The eval and run commands operate on **saved** skills in `skills/` (override with `--skills-dir`). The repo ships examples but the library starts empty, so import one first:

```bash
# Import a shipped example into the library.
mkdir -p skills/backend-api-engineer/v1
cp examples/backend-api-engineer/SKILL.md skills/backend-api-engineer/v1/

# Dry-run: show what would be evaluated without any LLM calls.
python -m skill_factory eval backend-api-engineer --dry-run

# Full run with the default model; persist the report into metadata.json.
python -m skill_factory eval backend-api-engineer --save

# Pin the model, use a separate judge model, and score against another eval set.
python -m skill_factory eval backend-api-engineer \
    --eval-set financial-statement-analyst \
    --model anthropic/claude-sonnet-4.6 \
    --judge-model anthropic/claude-sonnet-4.6 \
    --save
```

Without a matching skill the CLI exits 2 with `skill '<slug>' not found` — author one in the UI, or import an example as above.

Output shape:

```text
▶ evaluating 'backend-api-engineer' v1 on 'backend-api-engineer' (7 prompts)…

  eval set : backend-api-engineer (n=7)
  eval model: anthropic/claude-sonnet-4.6
  judge     : anthropic/claude-sonnet-4.6

  base pass  :   42.9%
  skill pass :   85.7%
  lift       :  +42.9pp
  95% CI     : [+15.0, +70.0]pp (bootstrap n=1000)

  prompt_id                       base skill  lift
  ----------------------------------------------------
  idempotency-on-money-move          ✗     ✓   +100
  pagination-at-scale                ✗     ✓   +100
  ...
  ✓ lift > 0
```

> **Note on the example above.** The numbers are *illustrative*, not measured. The eval harness shipped in v0.3.0; the first real measurement is still pending. Run `make demo` to see the real output format on synthetic data, or `--save` an eval against your own skill to produce a real number.

Eval sets ship in [`evals/`](evals/): `backend-api-engineer` (7 prompts), `quant-research-analyst` (6), `financial-statement-analyst` (6), a 2-prompt `demo` set with one judge control for fast verification, and `template.yaml` to copy for your own domain.

### Judge self-calibration

The eval harness ships with a **judge self-check** to catch miscalibration before you trust a lift number. Each eval set can declare `controls:` — prompts where you *know* what the right score is (e.g. a prompt that's deliberately impossible should score 0). The runner warns if the judge consistently over- or under-scores against the controls, so a broken judge cannot silently inflate the lift.

---

## Production deployment

This project ships a container image. Run it however you prefer:

```bash
# Container: non-root user, multi-stage build, in-tree HEALTHCHECK.
docker build -t skill-factory:0.4 .
docker run --rm -p 8501:8501 \
    -e LLM_PROVIDER=openrouter \
    -e OPENROUTER_API_KEY=sk-or-... \
    skill-factory:0.4

# Bare metal / venv
pip install -e .
streamlit run app.py

# CLI version + health probe
python -m skill_factory               # prints the version
python -m skill_factory healthcheck   # full check (exit 0 = ready)
```

The image is ~1.1 GB because it installs `requirements.txt`, which includes the dev tooling; the eval sets in `evals/` ship inside the image, so the eval CLI works in the container too.

What "production-ready" means here (full detail in [`SECURITY.md`](SECURITY.md) and [`ARCHITECTURE.md`](ARCHITECTURE.md)):

| Concern              | Implementation                                                                                                    |
|----------------------|-------------------------------------------------------------------------------------------------------------------|
| API call resilience  | Configurable timeout + retry with exponential backoff + full jitter on transient HTTP / network failures (`LLMClient`). |
| Typed errors         | `RetryableLLMError` distinguishes transient from permanent failures for the UI / batch runner.                    |
| Input limits         | Hard size caps on reference text (`SF_MAX_REF_TEXT_BYTES`, default 200 KB) and uploads (default 5 MB).             |
| Path safety          | Reserved-slug protection (Windows device names, `.`, `..`), path-traversal guard, kebab-case enforcement.         |
| Logging              | stdlib `logging` via `skill_factory.logging_setup`; JSON format for container aggregators.                        |
| Health probe         | `python -m skill_factory.healthcheck` — Docker `HEALTHCHECK`-compatible, JSON output, `--strict` for prod.        |
| Container hardening  | Multi-stage `Dockerfile`, non-root user (`uid 10001`), `HEALTHCHECK` directive wired to the in-tree module.        |
| CI                   | GitHub Actions: ruff + pytest matrix on Python 3.10 / 3.11 / 3.12 + Docker build smoke.                          |
| Dependency updates   | Dependabot configured for pip + GitHub Actions, weekly, grouped.                                                  |

### Operational knobs

All environment variables with sensible defaults; you don't need to set them unless your deployment differs.

| Env var                     | Purpose                                            | Default |
|-----------------------------|----------------------------------------------------|---------|
| `LLM_PROVIDER`              | `openrouter` / `minimax` / `kimi` / `custom`       | `openrouter` |
| `LLM_TIMEOUT`               | Per-request HTTP timeout in seconds                | `60`    |
| `LLM_MAX_RETRIES`           | Retry attempts (exponential backoff + jitter)      | `3`     |
| `SF_MAX_REF_TEXT_BYTES`     | Reject oversized pasted / uploaded reference text  | `204800` (200 KB) |
| `SF_MAX_UPLOAD_BYTES`       | Reject oversized file uploads                      | `5242880` (5 MB) |
| `SF_MAX_NAME_LEN`           | Reject oversized skill slugs                       | `64`    |
| `SKILL_FACTORY_LOG_LEVEL`   | `DEBUG` / `INFO` / `WARNING` / `ERROR`             | `WARNING` |
| `SKILL_FACTORY_LOG_FORMAT`  | `plain` or `json`                                  | `plain` |
| `SKILLS_DIR`                | Where skills are written                           | `./skills` |
| `SF_EVALS_DIR`              | Where eval-set YAMLs live                          | `./evals` |

### Auth

The Streamlit app is **single-tenant**. Locally, Streamlit binds to localhost. The container image binds to `0.0.0.0:8501` and trusts any client that can reach the port, so if you expose it beyond localhost, put it behind your existing reverse-proxy / auth layer (nginx, oauth2-proxy, Cloudflare Access, etc.).

---

## Development

```bash
make dev               # pip install -e ".[dev,pdf]"
make lint              # ruff check
make format            # ruff format
make test              # pytest
make test-cov          # pytest + coverage
make typecheck         # mypy on skill_factory/
```

The core package [`skill_factory/`](skill_factory/) contains all logic and has **no Streamlit imports**, so it's fully unit-testable and reusable outside the UI. The Streamlit layer lives in [`ui/`](ui/) and [`app.py`](app.py). The eval package lives in [`skill_factory/eval/`](skill_factory/eval/) and is fully CLI-driven.

Current state on Python 3.11: 166 tests passing, ~79% line coverage, ruff and mypy clean.

### Contributing

See [`CONTRIBUTING.md`](CONTRIBUTING.md) for the dev workflow and commit conventions. The highest-leverage contributions right now are **new reference eval sets** (drop a YAML in `evals/`), **real measured lift numbers** from running evals against shipped skills, and **judge self-calibration prompts** that catch common failure modes.

---

## Roadmap

Shipped in v0.4: the `run` command (author → measure → run from the CLI).

Deferred — the interfaces/seams exist, the work was intentionally left for follow-up:

- **Bundle authoring** — generate the full skill folder (SKILL.md + `scripts/` + `references/` + `assets/`), not just SKILL.md.
- **Distribution CLI** — `skill-factory install <skill> --target ~/.claude/skills/` or `--target api` (upload to a Skills API).
- **Public skill registry** — push/pull skills, search, fork, rate.
- **Activation test harness** — measure description precision/recall against positive + negative trigger phrases.

## Related projects (in the SKILL.md ecosystem)

Real, sibling repos. Each is the kind of project this tool was built to author or measure:

- **[Mine-FNL/skillmd-lint](https://github.com/Mine-FNL/skillmd-lint)** — standalone Python CLI that validates SKILL.md against the open spec (v1.4.0: 33 rules, JSON Schema support, CI-friendly, offline). Run it in your saved-skill CI to catch spec violations before an agent loads them. Install it from git — it is not on PyPI.
- **[Mine-FNL/skillmd-lint-action](https://github.com/Mine-FNL/skillmd-lint-action)** — GitHub Action wrapping `skillmd-lint` (v1.0.1). 6 inputs (`path`, `strict`, `fail-on-warnings`, `version`, `extra-args`, `index-url`), 2 outputs (`errors`, `warnings`), inline PR annotations.
- **[Mine-FNL/skillmd-lint-vscode](https://github.com/Mine-FNL/skillmd-lint-vscode)** — VS Code extension with live SKILL.md diagnostics (v0.1.0).
- **[Browser playground](site/index.html)** — single-page browser mirror of skillmd-lint v1.1's rules. No build, no API, paste-and-lint.
- **[ECOSYSTEM.md](ECOSYSTEM.md)** — map of the SKILL.md toolchain with a status table.
- **[delzarsolutionsllc/grok-custom-skills](https://github.com/delzarsolutionsllc/grok-custom-skills)** — an external collection of reusable Grok-compatible agent skills.
- **[Mine-FNL/fnl-fusion-releases](https://github.com/Mine-FNL/fnl-fusion-releases)** — public release artifacts for the FNL Fusion installers.
- **[Mine-FNL/qstocks-filing-tool](https://github.com/Mine-FNL/qstocks-filing-tool)** — jurisdiction-agnostic PDF → lossless filing JSON (adjacent problem, same org).

If you maintain a SKILL.md pack or a similar agent-skills collection, open an issue or PR — we'd love to add it here, and we'd love to use this tool to measure your packs.

## License

MIT — see [LICENSE](LICENSE).

## More from Mine-FNL

Other public, MIT-licensed projects from [Mine-FNL](https://github.com/Mine-FNL):

- **[skillmd-lint](https://github.com/Mine-FNL/skillmd-lint)** — lint and validate `SKILL.md` files against the open SKILL.md spec: 34 rules + JSON Schema, CLI, LSP server, pre-commit hook. Offline, no API key.
- **[skillmd-lint-action](https://github.com/Mine-FNL/skillmd-lint-action)** — the official GitHub Action for skillmd-lint: lints every `SKILL.md` in CI before it reaches `main`.
- **[skillmd-lint-vscode](https://github.com/Mine-FNL/skillmd-lint-vscode)** — VS Code extension that runs the real skillmd-lint CLI as you type, with findings in the Problems panel and a live status-bar tally.
- **[ticklab](https://github.com/Mine-FNL/ticklab)** — backtest and risk-analyse Uniswap V3 concentrated-liquidity LP strategies against real market data; no API keys, no signup.
- **[qstocks-filing-tool](https://github.com/Mine-FNL/qstocks-filing-tool)** — jurisdiction-agnostic PDF → lossless filing JSON with math-identity gates and stable SHA-256 text fingerprints.
- **[firm-bot](https://github.com/Mine-FNL/firm-bot)** — multi-tenant, local-first RAG chatbot for professional services firms: every factual claim must carry a `[file:page]` citation. Runs on Ollama.
- **[staylocal](https://github.com/Mine-FNL/staylocal)** — open-book extraction benchmark: 140 rows across seven subsets and four difficulty levels, with a dependency-free scorer.
- **[clinchflow-launchpad](https://github.com/Mine-FNL/clinchflow-launchpad)** — BD AI: multi-tenant outreach + onboarding for SaaS teams — cold-email sequences that pause on reply, bounce or unsubscribe. Next.js 16 + Supabase + Resend.
- **[scoop-bucket](https://github.com/Mine-FNL/scoop-bucket)** — Scoop bucket for Mine-FNL tools: `scoop bucket add Mine-FNL https://github.com/Mine-FNL/scoop-bucket` installs skillmd-lint on Windows.

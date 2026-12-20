# hsync-rendezvous — Agent Guidance

Rules for AI coding agents working in this repository: the P2P rendezvous node:
one `rdv/1` protocol, Python implementation in `python/`, C port in `c/`. This
file holds what most tasks need. Read the linked files when the task calls for
them:

| Read | When |
| --- | --- |
| [`agents/quality-gate.md`](agents/quality-gate.md) | Before writing or reviewing code: full quality gate, coding standards, test rules |
| [`agents/docs.md`](agents/docs.md) | Before writing `docs/` or `llm-wiki/` pages: structure, style, drift prevention |
| [`agents/build.md`](agents/build.md) | Before changing `compile.sh` or build targets: the option surface shared by every HSYNC repo |

## Git and commits

* This repository is its own git repository; commit here, never from a parent
  directory. If `git rev-parse --git-dir` fails, stop and report it: never
  `git init`.
* Before every commit, read `git status --short` and `git diff --cached`. Stage
  explicit paths; other work in progress may be present.
* Never stage `*.env` files (they hold credentials) or build outputs.
* Commit messages: English, Conventional Commits `type(scope): description`
  (feat, fix, docs, style, refactor, test, chore, perf, ci, build); concise.
* After changing a `uses:` in a GitHub workflow, run `gh actions-lock` and commit
  `.github/workflows/actions.lock` together with the workflow.

## Language and comments

* English only for code comments, docstrings, error messages, CLI help, commit
  messages, `llm-wiki/`, and `docs/`.
* Comment only what the code cannot say (rationale, invariants, protocol
  constraints, gotchas); delete comments that restate the code.

## Documentation

* **Before exploring or changing code**, read `llm-wiki/README.md` and the pages
  it points to; follow their `path/to/file::symbol` references. The wiki is a
  map: the code is the source of truth.
* A user-visible change (behaviour, commands, options, configuration, defaults,
  procedures) updates `docs/` in the same task; removed features lose their docs.
* Update `llm-wiki/` only when the change alters what it records: module layout,
  entry points, invariants, cross-repo contracts or decisions. Reference code as
  `path/to/file::symbol` (never line numbers) instead of copying values;
  `python ../hsync-common/scripts/dev/check_doc_links.py .` must pass.

## 🗂️ Repository Layout & Git Rules

| Path | Content |
|---|---|
| `protocol-spec/rdv-1.md` | Wire-protocol specification — the **single source of truth (SSOT)** |
| `fixtures/rendezvous-*.json` | Shared protocol fixtures (single source for every language) |
| `tests/` | **Language-neutral** black-box suite (spawns the binary, wire-only) |
| `bench/` | L1/L2/L3 benchmarks; L2/L3 are language-neutral |
| `python/` | Python + aioquic implementation (v1) and its white-box unit suite |
| `c/` | C11 implementation of the same contract (planned, v2) |
| `packaging/` | OS service units (`systemd`/`launchd`/`windows`) and the `.deb` payload |
| `compile.sh` | Root build entry point (`native`/`rpi`/`deb`/`deb-all`, `-l/--language`) |
| `llm-wiki/` | Internal agent knowledge base |
| `docs/` | End-user documentation |

* **One commit per repository**: `hsync-rendezvous` is its own git repository.
  Verify it before any git command with
  `git -C hsync-rendezvous rev-parse --git-dir`; if the check fails, **stop and
  report it as a blocker** — never `git init`, never commit these files from
  another repository.
* Inspect what you are about to commit (`git -C hsync-rendezvous status --short`
  and `git diff --cached`) and prefer explicit paths over `git add -A`.
* **Never stage build outputs or secrets**: `dist/`, `build/`, `*.deb`,
  `*.o`/`*.a`/`*.so`, `*.env`, and any local `group-keys` file.
* Each implementation is compiled by the build script inside **its own**
  directory (`python/compile.sh`, and `c/compile.sh` once the port lands);
  `compile.sh` at the root only *dispatches* and assembles artifacts
  (native/rpi/deb/deb-all).

## ⚠️ Domain-Critical Rules

* **Wire protocol — single source of truth**
  `protocol-spec/rdv-1.md` is the SSOT for the `rdv/1` wire protocol, shared by
  **every** implementation. Before modifying any frame, field, ALPN, framing rule
  or refusal semantic you **MUST** read it and follow it. **Never fork the spec**
  into `python/` or `c/`: the same frames must be byte-identical across
  languages.

* **Shared fixtures**
  `fixtures/rendezvous-*.json` are the shared protocol fixtures: the same bytes
  must validate every implementation. Any protocol change updates the spec, the
  fixtures, every implementation, the drift/parity tests and the docs
  **atomically**.

* **Language-neutral black-box suite**
  `tests/` at the repository root is the *contract* test suite. It spawns the
  binary resolved from `HSYNC_RENDEZVOUS_BIN` and observes only the public CLI and
  the `rdv/1` wire protocol: it **never** imports `hsync_rendezvous` (or any C
  object) and never touches internal state. The identical suite must pass against
  `python/` and `c/`. Frame builders live in `tests/harness.py` (single
  source, language-neutral) — do not duplicate them inside an implementation
  directory. Readiness is signalled through the `HSYNC_RENDEZVOUS_READY_FILE`
  seam; the suite is gated by `HSYNC_BB_RENDEZVOUS=1`.

* **No-log invariant**
  Identical in every language: the process NEVER writes peer data (IPs, CIDs,
  timestamps) to disk. The routing table is RAM-only; the TLS identity is a
  persistent ECDSA P-256 key+cert kept **by default** (`--identity PATH`
  overrides the XDG state path; `--ephemeral` keeps it in memory) — the
  operator's own key+cert (ADR-0034/ADR-0037), never peer data, so the
  fingerprint is stable and rotatable; diagnostics are
  stderr-only and split in two: an always-on, peer-free operational channel
  (`warn`/`error`) and the opt-in, peer-aware full operation log (`--debug` /
  `HSYNC_RENDEZVOUS_DEBUG=1`). Enforced for
  Python by `python/tests/test_nolog.py` (read-only filesystem sandbox): the C
  port must ship an equivalent enforcement test.

* **Rigid schema**
  Every `rdv/1` frame model rejects unknown fields (pydantic
  `extra="forbid"` in Python; an explicit unknown-field rejection in C). Unknown or targeted fields make the frame invalid and it is silently
  dropped — never reinterpreted, never partially applied.

* **Protected buckets**
  Tokens are derived as `HMAC-SHA256(key, "rdv/1-token" || node_fp || bucket)`
  hex (`hsync-common/hsync_common/protocol/rdv_tokens.py`) and compared in
  constant time; refusals are uniform (`token_required`) and never
  reveal whether a bucket exists. Group keys enter the process **only** through
  `--keys-fd` / `HSYNC_RENDEZVOUS_KEYS_FD` (a file descriptor, never a path inside
  the sandbox) and are read once at startup. Rate limits are in-memory sliding
  windows; `--no-rate-limit` is a CLI-only test/benchmark seam (no environment
  variable can enable it) that must never be documented as a production option.

* **Packaging — synchronous updates are mandatory**
  Any change to CLI flags, environment variables (`HSYNC_RENDEZVOUS_*`), option
  defaults or user-facing behavior **REQUIRES** an atomic update to:
  * the implementation CLI (`python/src/hsync_rendezvous/cli.py`, and `c/` once
    the port lands);
  * the man page `packaging/deb/usr/share/man/man1/hsync-rendezvous.1`
    (OPTIONS, ENVIRONMENT, FILES, EXAMPLES, `.TH` date/version);
  * the `.deb` payload under `packaging/deb/` and the language dispatch points in
    `compile.sh` (`validate_language`, `_build_native`, `_build_onedir`,
    `_container_native_cmd`, `_container_build_cmd`);
  * the OS service units `packaging/{systemd,launchd,windows}/`;
  * `README.md` and `docs/usage.md`;
  * the language-neutral suite `tests/` when the observable CLI/exit-code
    contract changes.

  A new language port also requires its own per-language binary script (e.g.
  `c/compile.sh`) and must be wired into `compile.sh`; the root script must
  keep failing fast for languages that do not exist yet.

## 🚀 Evolution & Breaking Changes

* **Zero Backward Compatibility**
  There are no existing production environments. **Backward compatibility is NOT required when the requested design intentionally changes a contract.** Prioritize the ideal architecture and optimal design over supporting legacy states, but do not introduce unrelated breaking changes. Update all affected callers, models, tests, configuration, persisted assumptions, protocol artifacts, consumers, packaging, and documentation atomically.

* **Clean Breaking Changes**
  Treat every major intervention as a completely new version of the application. Implement rigid contracts, mandatory protocol versions, and strict data fields. **CATEGORICALLY REMOVE** shims, legacy channels, migration phases, and fallback logic.

* **Multi-language obligation**
  Breaking the wire contract means bumping the mandatory `protocol_version`
  (`rdv/1` → `rdv/next`) and updating **atomically**: `protocol-spec/rdv-1.md`
  (or its successor), `fixtures/`, `python/`, `c/`, `tests/`, `bench/`,
  `compile.sh`/`packaging/`, `llm-wiki/` and `docs/`. No implementation may
  keep speaking the retired version, and no compatibility shim may exist in one
  language only.

## Quality gate

1. Before coding: state the observable behavior, affected contracts and
   consumers, failure and boundary cases, and existing code or tests to reuse.
2. Implement the smallest complete change: no speculative features, broad
   catches, silent fallbacks, weakened tests, or unrelated refactors. Reuse or
   extract shared logic instead of copying it.
3. Verify separately: re-read the request, read the full `git diff`, trace error
   and edge paths, check models, callers, schemas, and docs agree, then run the
   checks, targeted first.
4. Every bug fix gets a regression test that fails before the fix; new behavior
   gets success and failure tests.
5. At most two review-and-fix cycles unless asked. Read what each command
   printed; never report a check as passed if it did not run.
6. Report what changed, commands and results, checks not run and why, and
   remaining risks.

Commands (Python implementation, inside `python/`, through its virtualenv):

```bash
.venv/bin/python -m pytest -q
.venv/bin/python -m ruff check .
.venv/bin/python -m ruff format --check .
.venv/bin/python -m mypy src/hsync_rendezvous
```

The language-neutral black-box suite runs from the repository root with
`HSYNC_BB_RENDEZVOUS=1 python/.venv/bin/python -m pytest -q tests/`. The C
commands are in [`agents/quality-gate.md`](agents/quality-gate.md).

## Changelog

A user-facing change or bug fix may warrant one short line under
`## [Unreleased]` in `CHANGELOG.md` (Keep a Changelog). **Ask the user before
editing `CHANGELOG.md`.**

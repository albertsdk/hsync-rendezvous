# hsync-rendezvous — quality gate and coding standards

> Detail for the short rules in [`AGENTS.md`](../AGENTS.md).

## ✅ Implementation Quality Gate

Every code change must pass a bounded implementation and verification cycle before the task may be considered complete.

### 1. Acceptance Criteria Before Implementation

Before modifying code, the agent must identify:

* the requested observable behavior and the affected contracts — the CLI
  surface, the `rdv/1` wire protocol (spec + fixtures) and the no-log invariant;
* failure cases, boundaries, security implications (untrusted network input,
  token handling, path/traversal on the ready file), concurrency and state
  transitions (TTL prune, refresh, graceful shutdown);
* the existing implementation and tests (white-box in `python/tests/`,
  language-neutral in `tests/`);
* reusable models/utilities (pydantic models in `protocol.py`; the shared frame
  builders and fixtures) and whether the `hsync-common` SSOT already provides
  the needed contract;
* the cross-language and packaging impact (see the table below).

Do not invent unsupported requirements. Apply these checks proportionally to
trivial documentation-only or formatting-only changes.

| Implementation | Observable behavior | Cross-language / artifact impact |
| --- | --- | --- |
| `python/` | CLI, `rdv/1` wire behavior, no-log | spec, fixtures, `c/`, root `tests/`, `bench/`, `compile.sh`, `packaging/`, docs |
| `c/` | same CLI + `rdv/1` wire behavior | spec, fixtures, `python/`, root `tests/`, `bench/`, `compile.sh`, `packaging/`, docs |
| root (`tests/`, `bench/`, `fixtures/`, spec) | the shared contract itself | every implementation |

### 2. First Implementation Pass

Implement the smallest complete change satisfying the acceptance criteria. Do not add speculative functionality, hide failures with broad catches or silent fallbacks, weaken tests, or change unrelated code. In C, "silent fallback" includes ignoring a return code or an unchecked `malloc`/`read` result on the hot path.

### 3. Mandatory Verification Pass

After the first implementation pass, and before finalizing:

1. Re-read the original request and acceptance criteria without assuming the implementation is correct.
2. Inspect the **complete diff** (`cd hsync-rendezvous && git diff` / `git status`), including tests, fixtures, the spec, `compile.sh`, `packaging/`, the man page, `llm-wiki/` and `docs/`. Reviewing your own edit history is not enough — read the actual diff.
3. Trace normal, invalid-input, empty/missing, minimum/maximum, oversized, malformed, pipelined-frames, TTL-expiry, cancellation, graceful-shutdown, partial-write and rate-limit paths where applicable.
4. Verify consistency across the spec, the committed fixtures, the frame models of **every** implementation, the CLI/env contract (flags ↔ `HSYNC_RENDEZVOUS_*` ↔ man page ↔ service units), the packaging scripts and the documentation.
5. Run the narrowest relevant checks first (see below), then the broader ones when practical.
6. Correct every issue found and rerun the affected checks.

Documentation reference integrity (Documentation Maintenance §7) is part of step 4: every `path::symbol`, backticked path, link/anchor and quoted derived value in `llm-wiki/` must resolve or be corrected in the same task.

Diff inspection and executed checks are required; stating that the implementation was reviewed is insufficient.

#### Commands — Python (v1, in-project virtualenv)

Dependencies are installed with `poetry install`, which creates the in-project
`.venv` (the virtualenv is local and is **not** committed). `ruff` is **not** on
`PATH`: always invoke the tools through that virtualenv, prefixing every command
with `cd hsync-rendezvous/python &&`, one command per shell invocation.

```
# create/refresh the in-project virtualenv from pyproject.toml + poetry.lock
cd hsync-rendezvous/python && poetry install
# targeted unit test, then the full unit suite
cd hsync-rendezvous/python && .venv/bin/python -m pytest -q tests/test_handler.py::test_name
cd hsync-rendezvous/python && .venv/bin/python -m pytest -q
# lint + format check + types
cd hsync-rendezvous/python && .venv/bin/python -m ruff check .
cd hsync-rendezvous/python && .venv/bin/python -m ruff format --check .
cd hsync-rendezvous/python && .venv/bin/python -m mypy src/hsync_rendezvous
```

#### Commands — language-neutral code at the repository root (`tests/`, `bench/`)

These are linted with the root `ruff.toml` but run with the Python virtualenv's
interpreter (it is the test runner only):

```
cd hsync-rendezvous && python/.venv/bin/python -m ruff check tests bench
cd hsync-rendezvous && HSYNC_BB_RENDEZVOUS=1 python/.venv/bin/python -m pytest -q tests/
cd hsync-rendezvous && HSYNC_BB_RENDEZVOUS=1 HSYNC_RENDEZVOUS_BIN=/path/to/c/binary \
    python/.venv/bin/python -m pytest -q tests/
```

#### Commands — C (`c/`, once the sources exist)

```
cd hsync-rendezvous/c && clang-format --dry-run --Werror src/*.c include/*.h
cd hsync-rendezvous/c && clang-tidy src/*.c -- -std=c11 -Iinclude
cd hsync-rendezvous/c && make test          # -fsanitize=address,undefined build
```

Plus, when the change touches memory management or buffer arithmetic, the
ASan/UBSan run (and `valgrind` where ASan is unavailable); when it touches the
untrusted-input frame decoder, the libFuzzer targets (see the C section).

Notes:
* Read what a command **actually printed**: never report a check as passed when
  it did not run, and never treat `command not found` (exit 127) as a passing
  result. `ruff check` exits non-zero when violations remain — that is a real
  finding to fix, never to mask with `|| true`.
* The workspace-root `Makefile` fans out here too: `make lint` covers `python/`
  **and** the language-neutral `tests/` + `bench/`, `make test-python` runs
  `python/tests`, and `make test-bb-rendezvous` runs the black-box suite
  (`HSYNC_BB_RENDEZVOUS=1`). The commands above remain the single-project form.
* Never run `ruff check`/`ruff format` from the workspace root, and never chain
  several of these commands with `;` on one line.

### 4. Regression and Contract Tests

Every bug fix must include a regression test that fails against the faulty
behavior and passes after the fix. New behavior must cover its success path and
the relevant failure/boundary cases.

* **Protocol changes**: update `protocol-spec/rdv-1.md`, `fixtures/` and every
  implementation atomically, and keep a **drift test** that validates each
  implementation's frame models against the committed fixtures. The same fixtures
  must be consumed by the C suite: mirror the Python drift test, never
  re-derive the expected bytes locally.
* **CLI / env / packaging changes**: extend the language-neutral suite in
  `tests/` (exit codes, `--version`, fail-fast refusals) and update the man page,
  service units and `docs/usage.md`.
* A test may be omitted only when genuinely impractical, with the reason and the
  alternative verification reported.

**Black-box tests (`test_bb_*`)** must verify the public contract, never the implementation. Every new `test_bb_*` test must be able to answer **YES** to all of these questions:

* Does the test use only public CLI commands, documented environment variables,
  or `rdv/1` wire frames?
* If the internal implementation were completely rewritten — including in another
  language — while keeping the same contract, would the test still pass?
* Does the test verify a behavior that the end user or a remote client can
  actually observe?

Black-box tests must go through the shared harness in `tests/harness.py` (frame
builders, binary resolution via `HSYNC_RENDEZVOUS_BIN`, environment scrubbing) —
never a hand-rolled process spawn with an unscrubbed environment. Readiness is
awaited through the `HSYNC_RENDEZVOUS_READY_FILE` PID file, never with sleeps.
Randomized inputs must log their seed (`[seed] <n>`) so failures are
reproducible.

### 4-bis. Test Environment Isolation

* **Clean start**: every test or fixture must verify that the starting
  environment is clean (no leftover temp files, no stray `HSYNC_*` environment
  variables, no orphaned processes, no global state polluted by a previous
  test). The ready-file path must be a fresh, unique location.
* **Clean exit**: every test must restore the initial state when it finishes,
  even on error or interruption (`try`/`finally`, fixtures, `tmp_path`). Started
  node processes must be terminated (and reaped) on every exit path.
* **No cross-test contamination**: a test's outcome must never depend on
  execution order or on whether a previous test failed. C tests must not share
  global mutable state; the routing table must be owned per test instance.

### 5. Bounded Correction Cycle

Fix issues found during verification and repeat the relevant checks, for at most two review-and-correction cycles unless the user requests more. Do not finalize with known failures. If blocked by dependencies, credentials, external services, platform tooling (missing C compiler, sanitizer runtime, libFuzzer or `valgrind`), UAC/network availability or pre-existing failures, report the blocker precisely and stop changing code. Never claim a check passed unless it completed successfully.

### 6. Definition of Done

Completion requires satisfied acceptance criteria, complete diff review, passing relevant checks, adequate tests, synchronized spec/fixtures/implementations/packaging/documentation, and no known correctness or security defect. The final response must state what changed, the commands executed and their outcomes, the checks not executed and why, and the remaining risks or limitations.

For authentication, secrets (group keys), network trust, protocol contracts,
destructive or privacy-relevant paths (the no-log invariant), persistence and
concurrency changes, request an independent review when available; this does not
replace self-verification or tests.

## 🐍 Python Standards & Code Reuse (`python/**/*.py`, `tests/`, `bench/`)

### 1. Strict DRY & Duplication Prevention
* **Pre-implementation Check**: Before writing any new function, component, or logic, you **MUST** search the relevant module and shared utility/model locations (`python/src/hsync_rendezvous/`, `tests/harness.py`, `fixtures/`) for an existing implementation. Expand to a repository-wide search only when the wiki and local search are insufficient.
* **No Copy-Paste-Modify**: Copying, pasting, and slightly modifying existing code snippets for a new use case is **STRICTLY PROHIBITED** — including duplicating a frame builder that already lives in `tests/harness.py`.
* **Refactoring over Duplication**: If *similar* (but not identical) logic already exists, **DO NOT** create a duplicate. Instead, refactor the existing code to make it more generic, parameterized, and reusable. Briefly explain your refactoring logic when doing so.
* **Rule of Three**: If you identify or need the same logic/code block for a second time, treat it as a warning. If requested for a third time, you **MUST** extract it into a standalone utility function, helper, or common base class.
* **No Inline Helpers**: Writing nested or inline helper functions inside main functions is **PROHIBITED** if the logic is generic and extractable. Always promote exportation and centralized reuse.
* **Semantic Reuse over Superficial Similarity**: Extract shared logic only when behavior, invariants, and reasons to change are the same. Prefer small local duplication over an incorrect or unstable abstraction.

### 2. Typing & Data Models
* **Centralized Models**: Strictly use type hints. For data structures, **ALWAYS** reuse the `rdv/1` frame models of `hsync-common` (`hsync_common.protocol.rendezvous`); never define a frame model locally.
* **No Manual Parsing**: **DO NOT** perform manual parsing or complex dictionary navigation (e.g., `dict.get()`) if a pydantic class already exists to validate and instantiate that specific frame.
* **SSOT discipline**: shared contracts come from `hsync-common`, not from a local re-definition. The frame models, the CID pattern and the bucket-name rule are imported from `hsync-common`; `fixtures/` and `protocol-spec/rdv-1.schema.json` are generated mirrors refreshed by `hsync-common/scripts/sync_protocol_mirrors.py`, never edited by hand.

### 3. Modularity & Maintainability
* **File Responsibility Control**: Split a file when it contains multiple independently changing responsibilities (as `server.py`/`handler.py`/`routing.py` already do), not merely because of line count. Do not perform unrelated structural refactoring as part of a narrowly scoped fix.

## 🔧 C Standards & Code Reuse (`c/**/*.c`, `c/**/*.h`)

The C implementation is a second implementation of the **same** contract: it
never gets its own dialect, its own spec or its own fixtures.

### 1. Safety and C idioms
* **Zero warnings**: every translation unit compiles under
  `-std=c11 -Wall -Wextra -Wpedantic -Werror` (`clang` or `gcc`); a warning is a
  defect, not a note.
* **No undefined behaviour**: bounds are checked before every index/pointer
  access, signed overflow is avoided (an unsigned type or an explicit range check),
  strict aliasing is respected and no object is read after `free`. The whole
  suite runs under `-fsanitize=address,undefined` (plus `-fsanitize=thread` for
  the threading paths) and finishes clean; `valgrind` is the fallback where ASan
  is unavailable.
* **Checked allocations, single ownership**: every `malloc`/`realloc` result is
  checked, every allocation has exactly one owner and one matching `free`, and
  cleanup follows a single `goto cleanup` path so an early error return cannot
  leak. No `strcpy`/`strcat`/`sprintf`/`gets`: use `snprintf`, `memcpy` with an
  explicit size, and the `strn*` variants.
* **No process termination as error handling**: a production path returns an
  error code and the caller decides; `abort()`/`assert()` are reserved for
  programmer errors in debug builds, never for input validation.
* **No silent fallback**: do not ignore a return code, do not cast away `const`,
  do not add lenient re-interpretation, aliases or compatibility fallbacks to the
  frame decoding.
* **Fuzzing the untrusted input**: any component that processes raw network data
  or untrusted input — in this repository the `rdv/1` NDJSON frame decoder and
  its length/UTF-8/field validation — **must** ship libFuzzer targets
  (`clang -fsanitize=fuzzer,address`), seeded from the committed `fixtures/`.
* **Concurrency and state**: the routing table is in-memory state shared across
  sockets; protect it with a documented lock order, never hold a lock across a
  blocking call or a plugin callback, and never persist state to disk (the no-log
  invariant applies to C exactly as it does to Python).
* **Behavioural parity**: refusals (`token_required`, `rate_limited` +
  `retry_after`, and `overloaded` + advisory `retry_after` for capacity
  backpressure), framing, STUN-echo semantics and TTL handling must be
  indistinguishable from the Python implementation on the wire — that is exactly
  what the language-neutral `tests/` suite verifies.

### 2. Types and models
* **Typed frames**: represent every `rdv/1` frame with a `struct` per frame, one
  shared `enum` for the frame kind, and the project's JSON library — never
  hand-rolled string concatenation or manual byte slicing where a typed model
  applies. An unknown or targeted field rejects the frame (rigid schema), never a
  best-effort partial parse.
* **Fixed-width types**: protocol integers are `uint32_t`/`int64_t`/…, sizes are
  `size_t`, and every narrowing conversion is explicit and range-checked.

### 3. DRY, headers and modularity
* **No Copy-Paste-Modify**: copying a module and slightly adapting it for another
  purpose is **STRICTLY PROHIBITED**.
* **Rule of Three**: when the same logic is needed a second time, treat it as a
  warning; at the third occurrence you **MUST** extract it into a standalone
  function or a shared module with a single declaration in a header.
* **No inline helpers**: nested functions and GNU statement expressions are
  **PROHIBITED**; promote extractable logic to a `static` helper in the same
  translation unit or to a documented module-level function.
* **Semantic reuse over superficial similarity**: extract shared logic only when
  behaviour, invariants and reasons to change are the same; prefer small local
  duplication over an incorrect abstraction.
* **Modularity**: split a file when it carries multiple independently changing
  responsibilities, not merely because of line count; every non-`static` symbol
  has exactly one declaration in a header.

### 4. Build and layout
* The sources live under `hsync-rendezvous/c/` and must not fork
  `protocol-spec/rdv-1.md` or `fixtures/`.
* The C CLI exposes the same commands, flags, environment variables, exit codes
  and `--version` shape as the Python implementation, so the language-neutral
  suite passes unchanged against `HSYNC_RENDEZVOUS_BIN=<c binary>`.
* Do not add a dependency, change the language standard or bump pinned versions
  unless the task explicitly requires it: this is a no-log daemon, keep the
  dependency surface minimal (C11 plus the QUIC/JSON libraries the port chooses).

## ✂️ Comment Policy

* **Verify usefulness before writing**: whenever you add or edit a code comment,
  first check that it conveys information a reader **cannot deduce from the code
  itself** — rationale, invariants, protocol/format constraints, external
  references, non-obvious gotchas. Delete comments that merely restate what the
  code plainly does, paraphrase the next line, or duplicate a name.
* **Simplify without losing meaning**: prefer the shortest wording that preserves
  the non-derivable information; never drop a real constraint just to shorten the
  comment. A comment is justified only when its removal would lose meaning.
* **Keep the code compact**: comments must not add narration, redundant history
  or speculation; keep them focused and the surrounding code lean.

## 💬 Language Policy

* **English-only**: commit messages (subject and body), the internal agent wiki
  (`llm-wiki/`), and the user documentation (`docs/`) MUST be written in
  English, regardless of the language used in the task.
* This also applies to code comments, doc comments (Python docstrings and C
  `/** */` doc comments), error messages and CLI help strings.
* Commit messages follow Conventional Commits: `type(scope): description`
  (feat, fix, docs, style, refactor, test, chore, perf, ci, build). Keep the
  message concise: precise, but no elaboration.

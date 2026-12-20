# Uniform build interface (`compile.sh`)

Read this before changing `compile.sh` or adding a build target. The same
copy lives in every HSYNC repository that ships a `compile.sh`.

Every Python project that ships a runnable artifact exposes a `compile.sh` at
its project root with the same option surface, mirroring `hsync-client`:

| Option | Meaning |
| --- | --- |
| `-c, --clean` | Remove build artifacts before building |
| `-t, --target TARGET` | `native` (default), `rpi`, plus project-specific targets |
| `-v, --version VERSION` | Override the artifact version (also `HSYNC_VERSION`) |
| `-h, --help` | Usage |

Targets:

* `native` — host OS/arch standalone executable at `dist/<os>-<arch>/<app>[.exe]`.
* `rpi` — Raspberry Pi OS executables (armhf 32-bit + arm64 64-bit) at
  `dist/rpi/<arch>/<app>`, cross-built with Docker + qemu (PyInstaller cannot
  cross-compile). `hsync-desktop` builds arm64 only (PySide6 publishes no armv7
  Linux wheels).
* Project-specific: `deb`/`deb-all` (hsync-client, hsync-server,
  hsync-desktop, hsync-rendezvous), `-l/--language python|c` (hsync-rendezvous root
  entry point, which also owns `native`/`rpi` there). `hsync-desktop` builds
  `deb-all` for amd64 + arm64 only (PySide6 publishes no armv7 Linux wheels).
* `hsync-wd-os5` keeps the same option surface but has **no `native` target**:
  every artifact is a NAS package built against the firmware glibc. Its
  targets are `wd-os5-all` (default) and `wd-ex2-ultra-os5`, and its
  `compile.sh` stages the client from the `../hsync-client` checkout.

Keep the scripts structurally aligned (option parsing, logging helpers,
`qemu_handler_active`/`ensure_qemu_binfmt`, the `rpi`/`deb-all` container
invocation) whenever one changes. They are intentionally self-contained per
repository — each repo is independently clonable — so cross-repo structural
consistency, not a shared sourced file, is the contract. `hsync-common` is a
library with no entry point and has no `compile.sh`.

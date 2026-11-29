"""HSYNC P2P rendezvous node — Python implementation (v1).

No-log, in-memory, zero-knowledge "matchmaker" for the ``rdv/1`` wire protocol.
See ``protocol-spec/rdv-1.md`` at the repository root (single source of truth).
"""

__version__ = "1.2.0-beta.1"

# One-line version banner shared by the CLI and the module entry point; the
# protocol tag stays in step with the ``rdv/1`` spec.
VERSION_BANNER = f"hsync-rendezvous {__version__} (rdv/1, Python v1)"

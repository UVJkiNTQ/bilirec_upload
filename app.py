"""Compatibility entry point for existing systemd installations."""

from pathlib import Path

from bilirec_upload.__main__ import main

if __name__ == "__main__":
    main(default_root=Path(__file__).resolve().parent.parent)

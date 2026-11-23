"""Compatibility Streamlit entrypoint defined by code map."""

from __future__ import annotations

from dashboard.app import main

__all__ = ["main"]

if __name__ == "__main__":
    main()

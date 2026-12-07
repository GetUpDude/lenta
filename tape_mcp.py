# -*- coding: utf-8 -*-
"""Совместимость: python tape_mcp.py == python -m lenta.mcp."""
import sys

from lenta.mcp import main

if __name__ == "__main__":
    sys.exit(main() or 0)
# -*- coding: utf-8 -*-
"""Совместимость: python tape.py == python -m lenta."""
import sys

from lenta.tui import main

if __name__ == "__main__":
    sys.exit(main() or 0)
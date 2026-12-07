# -*- coding: utf-8 -*-
"""python -m lenta — то же, что команда lenta."""
import sys

from .tui import main

if __name__ == "__main__":
    sys.exit(main() or 0)

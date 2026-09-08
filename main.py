"""Backward-compatible launcher for ULTrecon.

Prefer the installed console script (`ultrecon ...`) after `pip install -e .`.
This shim keeps `python3 main.py ...` working from a checkout.
"""

from ultrecon.cli import main

if __name__ == "__main__":
    main()

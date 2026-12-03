"""Entrypoint for `python -m deal_prep`; delegates to cli.main()."""

import sys

from deal_prep.cli import main

if __name__ == "__main__":
    sys.exit(main())

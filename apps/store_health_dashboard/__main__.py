"""Module entry point for `python -m store_health_dashboard`."""
import sys

from .server import main

if __name__ == "__main__":
    sys.exit(main())

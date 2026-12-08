"""Download only the small benchmark files; default is an offline plan."""

import sys

import httpx

from workbench.evaluation.downloads import main

if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, httpx.HTTPError) as exc:
        print(
            str(exc) if isinstance(exc, ValueError) else type(exc).__name__,
            file=sys.stderr,
        )
        sys.exit(2)

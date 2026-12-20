"""Allow ``python -m env_drift`` as an alias for the ``env-drift`` command."""

import sys

from env_drift.cli import main

if __name__ == "__main__":
    sys.exit(main())

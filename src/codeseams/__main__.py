"""Run Seams as a Python module."""

import sys

from codeseams.cli import run
from codeseams.runtime import restore_library_path


def main() -> None:
    """Run the command line and pass through its exit code."""
    restore_library_path()
    sys.exit(run())


if __name__ == "__main__":
    main()


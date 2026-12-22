"""Check the host interpreter before importing the launcher or its plugins."""
import sys


def main():
    if sys.version_info < (3, 13):  # noqa: UP036 - explain the minimum to older hosts
        sys.exit("Error: Agent Box requires Python 3.13 or newer. "
                 "Run the launcher with python3.13 or update python3 on PATH.")

    from agtbox import cli

    cli.main()

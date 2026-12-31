"""`python -m sqlalign`, for where the `sqlalign` command is not on the PATH."""
import sys

from sqlalign.command import console

if __name__ == "__main__":
    sys.exit(console())

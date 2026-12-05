import asyncio
import os
import sys

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from scripts.check_sandbox_credentials import run_check


def main() -> int:
    return asyncio.run(run_check())


if __name__ == "__main__":
    sys.exit(main())

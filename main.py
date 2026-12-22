"""Sandbox entrypoint for Northstar Steady Crypto: hand the bind receipt to the grader.

The live bot runs outside the sandbox; this program only copies
PREDICTED.json from the repository root to /output/PREDICTED.json.
"""

import os
import shutil


def main() -> None:
    here = os.path.dirname(os.path.abspath(__file__))
    source = os.path.join(here, "PREDICTED.json")
    target_dir = "/output"
    os.makedirs(target_dir, exist_ok=True)
    for name in os.listdir(target_dir):
        path = os.path.join(target_dir, name)
        if os.path.isfile(path):
            os.remove(path)
    shutil.copyfile(source, os.path.join(target_dir, "PREDICTED.json"))


if __name__ == "__main__":
    main()

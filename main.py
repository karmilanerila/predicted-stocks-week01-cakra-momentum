"""Sandbox entrypoint for Cakra Momentum Levered Week.

The live trading loop runs outside the sandbox against predicted.gg;
the scored artifact is the bound agent receipt, so this entrypoint
copies PREDICTED.json into /output for the harness to read.
"""
import os
import shutil
import sys


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    src = os.path.join(here, "PREDICTED.json")
    if not os.path.isfile(src):
        print(f"PREDICTED.json missing at {src}", file=sys.stderr)
        return 1
    os.makedirs("/output", exist_ok=True)
    dst = "/output/PREDICTED.json"
    shutil.copyfile(src, dst)
    print(f"wrote {dst} ({os.path.getsize(dst)} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

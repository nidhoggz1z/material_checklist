"""Create a portable source archive from the deployment allowlist."""
from argparse import ArgumentParser
from pathlib import Path

from deploy.build_offline import ROOT, source_archive


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "src.tar")
    args = parser.parse_args()
    source_archive(args.output.resolve())
    print(args.output)

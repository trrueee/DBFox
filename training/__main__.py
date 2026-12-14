"""Run from a fresh Python process at the DBFox repository root."""
import argparse
from pathlib import Path

from .export import build, file_hash
from .scenarios import canonical


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--seed", type=int, default=20261214)
    parser.add_argument("--variants", type=int, default=2)
    options = parser.parse_args()
    manifest = build(options.out, options.seed, options.variants)
    print(canonical(manifest["splits"]))
    print("manifest_sha256:", file_hash(options.out / "manifest.json"))
    print("Scripted references, not a model score. No training or external API calls.")


if __name__ == "__main__":
    main()

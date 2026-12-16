# SPDX-License-Identifier: GPL-2.0-or-later
"""Build the fixture ledgers: bean-example output plus invented.beancount.

    uv run python tests/fixtures/build.py              # small, about 7.5k entries
    uv run python tests/fixtures/build.py --size large # about 111k entries

Each fixture goes to <out>/<size>/main.beancount and must pass bean-check.
The seed and all dates are fixed, so the same beancount version gives the
same bytes each time. The data is invented; it is not from a real person.
"""

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SEED = "1"
# size: (date of birth, first date, end date)
# Over a long range the random fund prices grow so high that a small buy can
# round to zero units, which bean-check refuses. With seed 1 this large range
# has no such buy; another range or seed can fail.
SIZES = {
    "small": ("1980-05-12", "2015-01-01", "2025-01-01"),
    "large": ("1850-01-01", "1870-01-01", "2025-01-01"),
}


def _script(name: str) -> str:
    """A console script of the running environment, such as bean-example."""
    path = shutil.which(name, path=str(Path(sys.executable).parent))
    if path is None:
        raise SystemExit(f"{name} not found next to {sys.executable}")
    return path


def build(size: str, out: Path) -> Path:
    birth, begin, end = SIZES[size]
    folder = out / size
    folder.mkdir(parents=True, exist_ok=True)
    main = folder / "main.beancount"
    subprocess.run(
        [
            _script("bean-example"),
            "--seed", SEED,
            "--date-birth", birth,
            "--date-begin", begin,
            "--date-end", end,
            "--output", str(main),
        ],
        check=True,
    )  # fmt: skip
    shutil.copyfile(HERE / "invented.beancount", folder / "invented.beancount")
    with main.open("a") as f:
        f.write('\ninclude "invented.beancount"\n')
    return main


def check(main: Path) -> None:
    """Run bean-check with no cache file; raise if the ledger has any error."""
    subprocess.run([_script("bean-check"), "--no-cache", str(main)], check=True)


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--size", choices=sorted(SIZES), default="small")
    parser.add_argument("--out", type=Path, default=HERE / "out")
    args = parser.parse_args()
    path = build(args.size, args.out)
    check(path)
    print(path)


if __name__ == "__main__":
    main()

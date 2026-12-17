"""Copy the dbt docs artifacts to the public site, with identifiers removed."""

import os
import re
import sys
from pathlib import Path

FILES = ("index.html", "manifest.json", "catalog.json")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
HOME = re.compile(r"/(?:Users|home)/[^/\"\s]+")


def scrub(text: str, identifiers: list[str]) -> str:
    for identifier in identifiers:
        text = text.replace(identifier, "<project-id>")
    text = EMAIL.sub("<email>", text)
    return HOME.sub("/home/user", text)


def leaks(text: str, identifiers: list[str]) -> list[str]:
    return [i for i in identifiers if i in text]


def main(source: Path, target: Path) -> None:
    identifiers = [
        value
        for name in ("GCP_PROJECT_ID", "GCP_PROJECT_NUMBER")
        if (value := os.getenv(name))
    ]
    if not identifiers:
        sys.exit("GCP_PROJECT_ID is not set: nothing to scrub, refusing to publish")
    target.mkdir(parents=True, exist_ok=True)
    for name in FILES:
        cleaned = scrub((source / name).read_text(), identifiers)
        if found := leaks(cleaned, identifiers):
            sys.exit(f"{name}: identifiers still present after scrub: {found}")
        (target / name).write_text(cleaned)
        print(f"scrubbed {name}")


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))

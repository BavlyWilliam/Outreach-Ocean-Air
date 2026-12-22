"""Rebuild config/cities.tsv: where each city is, for the Overture Maps lead search.

    1. Download https://download.geonames.org/export/dump/cities15000.zip
    2. python scripts/build_cities.py path/to/cities15000.zip

Data: GeoNames (https://www.geonames.org), licensed CC BY 4.0. Kept: cities above 15,000 people
in the countries of Ocean Air's markets, with their names in Latin and Arabic script.
"""
import io
import re
import sys
import zipfile
from pathlib import Path

COUNTRIES = set("ES MX AR CO CL PE EC UY PA CR DO GT VE BO PY IT SM AE BR".split())
OUT = Path(__file__).resolve().parent.parent / "config" / "cities.tsv"
LATIN_OR_ARABIC = re.compile(r"[A-Za-z\u00C0-\u024F\u1E00-\u1EFF\u0600-\u06FF .'’\-]{3,60}")


def main(path: str) -> None:
    rows = []
    with zipfile.ZipFile(path) as z, z.open("cities15000.txt") as f:
        for line in io.TextIOWrapper(f, encoding="utf-8"):
            c = line.rstrip("\n").split("\t")
            # PPLX is a district of a city already in the list.
            if c[8] not in COUNTRIES or c[7] == "PPLX":
                continue
            # Three-letter codes such as ROM or MAD are airports, not names.
            names = dict.fromkeys(n.strip() for n in [c[1], c[2], *c[3].split(",")]
                                  if LATIN_OR_ARABIC.fullmatch(n.strip()) and not re.fullmatch(r"[A-Z]{3}", n.strip()))
            rows.append((c[8], int(c[14] or 0), f"{float(c[4]):.4f}", f"{float(c[5]):.4f}", "|".join(names)))
    rows.sort(key=lambda r: (r[0], -r[1], r[4]))
    head = ("# Cities above 15,000 people in our markets: country, population, latitude, longitude, names.\n"
            "# Source: GeoNames (https://www.geonames.org), CC BY 4.0. Rebuilt with scripts/build_cities.py.\n")
    OUT.write_text(head + "".join("\t".join(map(str, r)) + "\n" for r in rows), encoding="utf-8", newline="\n")
    print(f"{len(rows)} cities, {OUT.stat().st_size // 1024} KB -> {OUT}")


if __name__ == "__main__":
    main(sys.argv[1])

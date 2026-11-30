"""Make a species list for the bioclip backend from iNaturalist research-grade observations.

BioCLIP 2 knows ~870k taxa worldwide and doesn't use location, so on look-alikes it can pick a
species from the wrong continent. Limiting it to what's been recorded where you were fixes most
of that. Run this once per trip or region; tagging itself then stays offline.

  python make_species_list.py --place "Costa Rica" --taxon Aves -o costa_rica_birds.csv
  python make_species_list.py --lat 10.5 --lng -85.4 --radius 100 -o guanacaste.csv

Common names are British English by default (--locale en-GB), using the place's own names where
iNaturalist has them: Black-necked Grebe and Great Northern Diver rather than Eared Grebe and
Common Loon. To refresh the names in a list you've edited by hand, keeping its rows and extra
columns:

  python make_species_list.py --place "United Kingdom" --update species_lists/uk_wildlife.csv

This sends the place (or coordinates) to the public iNaturalist API (api.inaturalist.org).
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

API = "https://api.inaturalist.org/v1"
HEADERS = {"User-Agent": "ai-species-tagger (species list helper)", "Accept": "application/json"}
PER_PAGE = 500
# iNaturalist asks API clients to keep to about one request a second.
PAUSE = 1.0


def get(path: str, **params) -> dict:
    url = f"{API}/{path}?{urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})}"
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.load(resp)


def find_place(query: str) -> tuple[int, str]:
    results = get("places/autocomplete", q=query, per_page=5)["results"]
    if not results:
        sys.exit(f"No iNaturalist place matches {query!r}")
    place = results[0]
    return place["id"], place.get("display_name") or place["name"]


def find_taxon(query: str) -> tuple[int, str]:
    results = get("taxa/autocomplete", q=query, per_page=5)["results"]
    if not results:
        sys.exit(f"No iNaturalist taxon matches {query!r}")
    taxon = results[0]
    return taxon["id"], f"{taxon['name']} ({taxon.get('preferred_common_name') or taxon['rank']})"


def update_names(path: Path, params: dict) -> int:
    """Replace the common_name column of an existing list with the names iNaturalist gives now
    (in params' locale and place), leaving its rows, counts and other columns as they are."""
    with path.open(newline="", encoding="utf-8-sig") as fh:
        rows = list(csv.reader(fh))
    header = rows[0]
    sci, common = header.index("scientific_name"), header.index("common_name")
    wanted = {r[sci] for r in rows[1:] if r}
    names: dict[str, str] = {}
    page = 1
    while wanted - names.keys():   # most counted first, so a list of common species stops early
        data = get("observations/species_counts", page=page, **params)
        for r in data["results"]:
            t = r["taxon"]
            if t["name"] in wanted and t.get("preferred_common_name"):
                names[t["name"]] = t["preferred_common_name"]
        total = data["total_results"]
        print(f"  page {page}: {min(page * PER_PAGE, total)} of {total} taxa, "
              f"{len(names)} of {len(wanted)} species named")
        if page * PER_PAGE >= total or not data["results"]:
            break
        page += 1
        time.sleep(PAUSE)

    changed = 0
    for r in rows[1:]:
        if r and r[sci] in names and r[common] != names[r[sci]]:
            print(f"  {r[sci]}: {r[common]} -> {names[r[sci]]}")
            r[common] = names[r[sci]]
            changed += 1
    for name in sorted(wanted - names.keys()):
        print(f"  {name}: not found, name left as it was")
    with path.open("w", newline="", encoding="utf-8") as fh:
        csv.writer(fh).writerows(rows)
    print(f"Renamed {changed} species in {path}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    where = ap.add_mutually_exclusive_group(required=True)
    where.add_argument("--place", help='an iNaturalist place name, e.g. "Costa Rica" or "Guanacaste"')
    where.add_argument("--lat", type=float, help="centre latitude (with --lng and --radius)")
    ap.add_argument("--lng", type=float)
    ap.add_argument("--radius", type=float, default=50, help="km around --lat/--lng (default 50)")
    ap.add_argument("--taxon", help='limit to a group, e.g. "Aves", "Mammalia", "Lepidoptera"')
    ap.add_argument("--min-obs", type=int, default=1,
                    help="leave out species with fewer research-grade observations (default 1)")
    ap.add_argument("--locale", default="en-GB",
                    help="language for common names (default en-GB); with --place, that place's own "
                         "names are preferred where iNaturalist has them")
    out = ap.add_mutually_exclusive_group(required=True)
    out.add_argument("-o", "--out", type=Path, help="CSV to write")
    out.add_argument("--update", type=Path,
                     help="instead of a new list, refresh the common names in this one in place")
    args = ap.parse_args()
    if args.lat is not None and args.lng is None:
        ap.error("--lat needs --lng")

    params = {"quality_grade": "research", "per_page": PER_PAGE, "locale": args.locale}
    if args.place:
        params["place_id"], name = find_place(args.place)
        params["preferred_place_id"] = params["place_id"]
        print(f"Place: {name} (id {params['place_id']})")
        time.sleep(PAUSE)
    else:
        params.update(lat=args.lat, lng=args.lng, radius=args.radius)
    if args.taxon:
        params["taxon_id"], name = find_taxon(args.taxon)
        print(f"Taxon: {name} (id {params['taxon_id']})")
        time.sleep(PAUSE)
    if args.update:
        return update_names(args.update, params)

    rows, page = [], 1
    while True:
        data = get("observations/species_counts", page=page, **params)
        for r in data["results"]:
            t = r["taxon"]
            if t.get("rank") in ("species", "subspecies", "variety") and r["count"] >= args.min_obs:
                rows.append((t["name"], t.get("preferred_common_name") or "", r["count"]))
        total = data["total_results"]
        print(f"  page {page}: {min(page * PER_PAGE, total)} of {total} taxa")
        if page * PER_PAGE >= total or not data["results"]:
            break
        page += 1
        time.sleep(PAUSE)

    with args.out.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["scientific_name", "common_name", "observations"])
        w.writerows(rows)
    print(f"Wrote {len(rows)} species to {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

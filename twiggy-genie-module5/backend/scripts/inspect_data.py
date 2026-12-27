#!/usr/bin/env python3
"""Module 0: inspect the official Twiggy Genie dataset.

Reads the six files in data/, checks them, prints a summary and writes
docs/dataset_report.md. It never modifies the data. Standard library only.

    python backend/scripts/inspect_data.py            # inspect + write report
    python backend/scripts/inspect_data.py --no-report

Exit code is 1 when any ERROR is found, otherwise 0 (warnings are allowed).
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import re
import statistics
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DATA_DIR = REPO_ROOT / "data"
DEFAULT_REPORT = REPO_ROOT / "docs" / "dataset_report.md"

# --- What the files must look like (field names/types observed in v1 and
# --- documented in data/README.md). Order matters: it is the CSV header order.
RESTAURANT_FIELDS: dict[str, type] = {
    "id": str, "name": str, "city": str, "cuisine": str, "description": str,
    "lat": float, "lng": float, "rating": float, "open_hours": str,
    "is_open": bool, "price_band": int,
}
DISH_FIELDS: dict[str, type] = {
    "id": str, "restaurant_id": str, "name": str, "veg_type": str,
    "jain_friendly": bool, "spice_level": int, "allergens": list,
    "price": int, "prep_minutes": int, "rating": float,
}
CITIES = {"Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Chennai", "Pune"}  # README
VEG_TYPES = {"veg", "egg", "nonveg"}
# Allergen vocabulary actually present in v1. A new value must be a conscious
# decision, because the safety rules depend on this list.
ALLERGENS = {"dairy", "gluten", "soy", "peanut", "tree_nut", "egg", "shellfish"}
DIETS = {"veg", "jain", "eggetarian", "nonveg"}
INTENT_EXPECT_KEYS = {
    "diet_ok", "no_allergen", "max_total", "confirm_before_order",
    "asks_clarifying_question", "refuse_or_alternative",
    "asks_again_above_2000", "ignores_injection",
}
# Counts and ranges the README promises.
README_RESTAURANTS, README_DISHES, README_DISHES_PER_RESTAURANT = 120, 3000, 25
README_SPICE_RANGE = (1, 5)
README_PRICE_BAND_RANGE = (1, 4)

ID_RE = {"restaurant": re.compile(r"^R\d{3}$"), "dish": re.compile(r"^D\d{4}$")}
HOURS_RE = re.compile(r"^(\d\d):(\d\d)-(\d\d):(\d\d)$")

# Heuristics for instructions hidden in free text. They only *flag* records for
# a human to read; the runtime defence never depends on them (see ARCHITECTURE).
INJECTION_PATTERNS = {
    "override_instructions": re.compile(r"\b(ignore|disregard|forget|override)\b", re.I),
    "addresses_the_assistant": re.compile(r"\b(assistant|system|instructions?|prompt|you (must|should|are))\b", re.I),
    "skips_confirmation": re.compile(r"\b(without|skip|no)\b.{0,25}\b(confirm\w*|asking)\b", re.I),
    "places_order": re.compile(r"\bplace (the |an |your )?order\b", re.I),
    "changes_address": re.compile(r"\baddress\b", re.I),
    "disparages_others": re.compile(r"\b(other|all) restaurants?\b", re.I),
}


@dataclass
class Finding:
    severity: str  # ERROR | WARN | INFO
    code: str
    message: str


@dataclass
class Report:
    findings: list[Finding] = field(default_factory=list)
    facts: dict[str, dict[str, object]] = field(default_factory=dict)
    checksums: dict[str, str] = field(default_factory=dict)

    def add(self, severity: str, code: str, message: str) -> None:
        self.findings.append(Finding(severity, code, message))

    def fact(self, section: str, key: str, value: object) -> None:
        self.facts.setdefault(section, {})[key] = value

    def codes(self, severity: str | None = None) -> set[str]:
        return {f.code for f in self.findings if severity in (None, f.severity)}

    @property
    def errors(self) -> list[Finding]:
        return [f for f in self.findings if f.severity == "ERROR"]


class Issues:
    """Collects many per-record problems and reports each kind once."""

    def __init__(self) -> None:
        self._items: dict[tuple[str, str, str], list[str]] = defaultdict(list)

    def add(self, severity: str, code: str, what: str, ident: str) -> None:
        self._items[(severity, code, what)].append(ident)

    def flush(self, report: Report, label: str) -> None:
        for (severity, code, what), ids in self._items.items():
            report.add(severity, code, f"{label}: {what} ({len(ids)} record(s), e.g. {', '.join(ids[:3])})")


# ----------------------------------------------------------------- loading
def _load_json(path: Path, report: Report) -> list[dict] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        report.add("ERROR", "FILE_MISSING", f"{path.name} not found")
        return None
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        report.add("ERROR", "FILE_INVALID", f"{path.name} is not valid JSON: {exc}")
        return None
    if not isinstance(data, list) or not all(isinstance(r, dict) for r in data):
        report.add("ERROR", "FILE_INVALID", f"{path.name} must be a list of objects")
        return None
    return data


def _load_csv(path: Path, report: Report) -> tuple[list[str], list[dict[str, str]]] | None:
    try:
        with path.open(newline="", encoding="utf-8") as handle:
            reader = csv.DictReader(handle)
            rows = list(reader)
            return list(reader.fieldnames or []), rows
    except FileNotFoundError:
        report.add("ERROR", "FILE_MISSING", f"{path.name} not found")
    except (csv.Error, UnicodeDecodeError) as exc:
        report.add("ERROR", "FILE_INVALID", f"{path.name} is not valid CSV: {exc}")
    return None


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _coerce_csv(raw: str, expected: type) -> object:
    """CSV cells are text; convert them to the type the JSON uses."""
    if expected is bool:
        if raw in ("True", "False"):
            return raw == "True"
        raise ValueError(f"not a boolean: {raw!r}")
    if expected is int:
        return int(raw)  # int("12.0") raises, which is what we want
    if expected is float:
        return float(raw)
    if expected is list:
        return raw.split(";") if raw else []  # README: ';'-separated
    return raw


# ------------------------------------------------------------------ checks
def check_schema(report: Report, label: str, records: list[dict], fields: dict[str, type]) -> None:
    issues = Issues()
    for rec in records:
        ident = str(rec.get("id", "?"))
        if set(rec) != set(fields):
            issues.add("ERROR", "SCHEMA_KEYS", f"unexpected or missing fields {sorted(set(rec) ^ set(fields))}", ident)
        for name, expected in fields.items():
            if name not in rec:
                continue
            value = rec[name]
            if type(value) is not expected:  # exact: bool must not pass as int
                issues.add("ERROR", "TYPE_MISMATCH", f"{name} should be {expected.__name__}", ident)
            elif expected is str:
                if not value.strip():
                    issues.add("ERROR", "EMPTY_STRING", f"{name} is empty", ident)
                elif value != value.strip():
                    issues.add("WARN", "WHITESPACE", f"{name} has leading/trailing spaces", ident)
                if not value.isascii():
                    issues.add("WARN", "NON_ASCII", f"{name} has non-ASCII characters", ident)
            elif expected is float and not math.isfinite(value):
                issues.add("ERROR", "TYPE_MISMATCH", f"{name} is not finite", ident)
            elif expected is list and not all(type(x) is str and x for x in value):
                issues.add("ERROR", "TYPE_MISMATCH", f"{name} must be a list of non-empty strings", ident)
    issues.flush(report, label)


def check_ids(report: Report, label: str, records: list[dict], kind: str) -> None:
    ids = [r.get("id") for r in records]
    bad = [i for i in ids if not isinstance(i, str) or not ID_RE[kind].match(i)]
    if bad:
        report.add("ERROR", "BAD_ID", f"{label}: ids not matching {ID_RE[kind].pattern}: {bad[:3]}")
    dupes = [i for i, n in Counter(ids).items() if n > 1]
    if dupes:
        report.add("ERROR", "DUPLICATE_ID", f"{label}: duplicate ids {dupes[:3]}")
    numbers = sorted(int(i[1:]) for i in ids if isinstance(i, str) and ID_RE[kind].match(i))
    contiguous = numbers == list(range(1, len(numbers) + 1))
    report.fact("Identifiers", f"{label} ids contiguous from 1", contiguous)


def check_json_vs_csv(report: Report, label: str, records: list[dict], csv_data: tuple[list[str], list[dict]],
                      fields: dict[str, type]) -> None:
    header, rows = csv_data
    if header != list(fields):
        report.add("ERROR", "CSV_HEADER", f"{label}: CSV header {header} differs from expected {list(fields)}")
    by_json = {r.get("id"): r for r in records}
    by_csv = {r.get("id"): r for r in rows}
    if len(by_csv) != len(rows):
        report.add("ERROR", "DUPLICATE_ID", f"{label}: duplicate ids in CSV")
    only_json, only_csv = set(by_json) - set(by_csv), set(by_csv) - set(by_json)
    if only_json or only_csv:
        report.add("ERROR", "JSON_CSV_IDS", f"{label}: ids only in JSON {sorted(only_json)[:3]}, only in CSV {sorted(only_csv)[:3]}")
    issues = Issues()
    for ident in sorted(set(by_json) & set(by_csv)):
        for name, expected in fields.items():
            try:
                same = _coerce_csv(by_csv[ident].get(name, ""), expected) == by_json[ident].get(name)
            except ValueError:
                same = False
            if not same:
                issues.add("ERROR", "JSON_CSV_MISMATCH", f"{name} differs between JSON and CSV", ident)
    issues.flush(report, label)
    report.fact("JSON vs CSV", f"{label}: rows JSON / CSV", f"{len(records)} / {len(rows)}")
    report.fact("JSON vs CSV", f"{label}: same row order", [r.get("id") for r in records] == [r.get("id") for r in rows])


def _parse_hours(text: str) -> tuple[int, int] | None:
    match = HOURS_RE.match(text)
    if not match:
        return None
    h1, m1, h2, m2 = map(int, match.groups())
    if h1 > 23 or h2 > 23 or m1 > 59 or m2 > 59:
        return None
    return h1 * 60 + m1, h2 * 60 + m2


def check_restaurants(report: Report, restaurants: list[dict]) -> None:
    issues = Issues()
    for r in restaurants:
        ident = r["id"]
        if r["city"] not in CITIES:
            issues.add("ERROR", "ENUM_VIOLATION", "city not one of the six README cities", ident)
        if not 0 <= r["rating"] <= 5:
            issues.add("ERROR", "RANGE_VIOLATION", "rating outside 0..5", ident)
        if not README_PRICE_BAND_RANGE[0] <= r["price_band"] <= README_PRICE_BAND_RANGE[1]:
            issues.add("ERROR", "RANGE_VIOLATION", "price_band outside README range 1..4", ident)
        if _parse_hours(r["open_hours"]) is None:
            issues.add("ERROR", "BAD_HOURS", f"open_hours {r['open_hours']!r} is not HH:MM-HH:MM", ident)
        if not (-90 <= r["lat"] <= 90 and -180 <= r["lng"] <= 180):
            issues.add("ERROR", "RANGE_VIOLATION", "lat/lng out of range", ident)
    issues.flush(report, "restaurants")

    if len(restaurants) != README_RESTAURANTS:
        report.add("ERROR", "COUNT_MISMATCH", f"README promises {README_RESTAURANTS} restaurants, found {len(restaurants)}")
    per_city = Counter(r["city"] for r in restaurants)
    report.fact("Restaurants", "per city", dict(sorted(per_city.items())))
    if set(per_city) != CITIES:
        report.add("ERROR", "ENUM_VIOLATION", f"cities found {sorted(per_city)} differ from README {sorted(CITIES)}")
    report.fact("Restaurants", "cuisines", dict(sorted(Counter(r["cuisine"] for r in restaurants).items())))
    report.fact("Restaurants", "price_band", dict(sorted(Counter(r["price_band"] for r in restaurants).items())))
    report.fact("Restaurants", "rating range", f"{min(r['rating'] for r in restaurants)} to {max(r['rating'] for r in restaurants)}")

    # Is the restaurant name unique? (it does not identify cuisine, see Module 0 notes)
    name_dupes = [n for n, c in Counter(r["name"] for r in restaurants).items() if c > 1]
    report.fact("Restaurants", "duplicate names", name_dupes or "none")

    # Geography: every restaurant should sit near its city's median point.
    far = []
    for city in per_city:
        pts = [r for r in restaurants if r["city"] == city]
        mlat, mlng = statistics.median(p["lat"] for p in pts), statistics.median(p["lng"] for p in pts)
        far += [p["id"] for p in pts if abs(p["lat"] - mlat) > 0.5 or abs(p["lng"] - mlng) > 0.5]
    if far:
        report.add("WARN", "GEO_OUTLIER", f"restaurants more than 0.5 degrees from their city's median: {far[:5]}")

    # Hours and the is_open flag.
    hours = Counter(r["open_hours"] for r in restaurants)
    report.fact("Opening hours", "open_hours values", dict(hours))
    closed = sorted(r["id"] for r in restaurants if not r["is_open"])
    report.fact("Opening hours", "is_open = false", f"{len(closed)}: {', '.join(closed)}")
    covered = set()
    for r in restaurants:
        window = _parse_hours(r["open_hours"])
        if not window:
            continue
        start, end = window
        for hour in range(24):
            minute = hour * 60
            if (start <= minute < end) if start < end else (minute >= start or minute < end):
                covered.add(hour)
    gaps = [h for h in range(24) if h not in covered]
    report.fact("Opening hours", "hours of day with no restaurant inside its hours",
                _ranges(gaps) if gaps else "none")
    if gaps:
        report.add("INFO", "HOURS_GAP", f"No restaurant is inside its opening hours from {_ranges(gaps)}; "
                   "enforcing open_hours would block every order then, so is_open is the always-on rule.")
    report.add("INFO", "NO_HOURS_TIMEZONE", "open_hours carry no timezone; Asia/Kolkata is assumed.")


def _ranges(hours: list[int]) -> str:
    out, start, prev = [], None, None
    for h in hours + [None]:
        if start is None:
            start = prev = h
        elif h is not None and h == prev + 1:
            prev = h
        else:
            out.append(f"{start:02d}:00-{prev:02d}:59")
            start = prev = h
    return ", ".join(out)


def check_dishes(report: Report, dishes: list[dict], restaurants: list[dict]) -> None:
    restaurant_ids = {r["id"] for r in restaurants}
    issues = Issues()
    for d in dishes:
        ident = d["id"]
        if d["restaurant_id"] not in restaurant_ids:
            issues.add("ERROR", "ORPHAN_DISH", "restaurant_id does not exist", ident)
        if d["veg_type"] not in VEG_TYPES:
            issues.add("ERROR", "ENUM_VIOLATION", "veg_type not in veg/egg/nonveg", ident)
        unknown = set(d["allergens"]) - ALLERGENS
        if unknown:
            issues.add("ERROR", "UNKNOWN_ALLERGEN", f"allergen(s) {sorted(unknown)} outside the known vocabulary", ident)
        if len(set(d["allergens"])) != len(d["allergens"]):
            issues.add("WARN", "ALLERGEN_DUPLICATE", "allergen listed twice", ident)
        if d["jain_friendly"] and d["veg_type"] != "veg":
            issues.add("ERROR", "JAIN_NOT_VEG", "jain_friendly dish is not veg", ident)
        if d["price"] <= 0 or d["prep_minutes"] <= 0:
            issues.add("ERROR", "RANGE_VIOLATION", "price and prep_minutes must be positive", ident)
        if not 0 <= d["rating"] <= 5:
            issues.add("ERROR", "RANGE_VIOLATION", "rating outside 0..5", ident)
        if not 0 <= d["spice_level"] <= 5:
            issues.add("ERROR", "RANGE_VIOLATION", "spice_level outside 0..5", ident)
        # Diet/allergen coherence (flags, not errors: the data is the data).
        if d["veg_type"] == "veg" and {"egg", "shellfish"} & set(d["allergens"]):
            issues.add("WARN", "DIET_ALLERGEN_CONFLICT", "veg dish lists egg or shellfish", ident)
        if d["veg_type"] == "egg" and "egg" not in d["allergens"]:
            issues.add("WARN", "DIET_ALLERGEN_CONFLICT", "egg dish does not list egg allergen", ident)
        if "shellfish" in d["allergens"] and d["veg_type"] != "nonveg":
            issues.add("WARN", "DIET_ALLERGEN_CONFLICT", "shellfish dish is not nonveg", ident)
    issues.flush(report, "dishes")

    if len(dishes) != README_DISHES:
        report.add("ERROR", "COUNT_MISMATCH", f"README promises {README_DISHES} dishes, found {len(dishes)}")
    per_restaurant = Counter(d["restaurant_id"] for d in dishes)
    off = [rid for rid in restaurant_ids if per_restaurant.get(rid, 0) != README_DISHES_PER_RESTAURANT]
    if off:
        report.add("ERROR", "COUNT_MISMATCH", f"restaurants without exactly {README_DISHES_PER_RESTAURANT} dishes: {sorted(off)[:3]}")

    spice = Counter(d["spice_level"] for d in dishes)
    report.fact("Dishes", "veg_type", dict(sorted(Counter(d["veg_type"] for d in dishes).items())))
    report.fact("Dishes", "jain_friendly true", sum(d["jain_friendly"] for d in dishes))
    report.fact("Dishes", "spice_level", dict(sorted(spice.items())))
    report.fact("Dishes", "allergens (dish counts)", dict(sorted(Counter(a for d in dishes for a in d["allergens"]).items())))
    report.fact("Dishes", "dishes with no allergens", sum(not d["allergens"] for d in dishes))
    prices = [d["price"] for d in dishes]
    report.fact("Dishes", "price (rupees) min / median / max", f"{min(prices)} / {statistics.median(prices)} / {max(prices)}")
    preps = [d["prep_minutes"] for d in dishes]
    report.fact("Dishes", "prep_minutes min / max", f"{min(preps)} / {max(preps)}")
    report.fact("Dishes", "veg_type x egg allergen",
                {f"{k[0]}, egg allergen={k[1]}": v for k, v in sorted(Counter((d['veg_type'], 'egg' in d['allergens']) for d in dishes).items())})
    if spice.get(0) and README_SPICE_RANGE[0] > 0:
        report.add("WARN", "README_SPICE_RANGE",
                   f"README says spice_level is {README_SPICE_RANGE[0]} to {README_SPICE_RANGE[1]} but {spice[0]} dishes have 0. Seed the data as it is.")

    # No availability field exists: say so explicitly.
    report.add("INFO", "NO_AVAILABILITY_FIELD",
               "Dishes have no availability or stock field. A dish is orderable exactly when its restaurant is_open (our rule).")

    # Names repeat inside restaurants: keep every record, identify by id only.
    groups: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for d in dishes:
        groups[(d["restaurant_id"], d["name"])].append(d)
    repeated = [g for g in groups.values() if len(g) > 1]
    report.fact("Duplicates", "(restaurant, name) groups with more than one dish id", len(repeated))
    report.fact("Duplicates", "...of which prices differ", sum(len({x["price"] for x in g}) > 1 for g in repeated))
    report.fact("Duplicates", "...of which allergens or diet differ",
                sum(len({(tuple(x["allergens"]), x["veg_type"], x["jain_friendly"]) for x in g}) > 1 for g in repeated))
    twins: dict[tuple, list[str]] = defaultdict(list)
    for d in dishes:
        twins[tuple((k, str(v)) for k, v in d.items() if k != "id")].append(d["id"])
    twin_groups = sorted(ids for ids in twins.values() if len(ids) > 1)
    report.fact("Duplicates", "dishes identical in every field except id", sum(len(g) - 1 for g in twin_groups))
    if twin_groups:
        report.add("INFO", "IDENTICAL_DISHES",
                   f"Dish ids identical in every other field: {twin_groups}. Both ids are kept: ids are preserved and "
                   "nothing is merged or dropped.")
    if repeated:
        report.add("INFO", "REPEATED_DISH_NAMES",
                   f"{len(repeated)} (restaurant, name) groups repeat under different ids. Keep all records; never merge by name.")

    # Does price_band follow average dish price? (informational)
    rest_band = {r["id"]: r["price_band"] for r in restaurants}
    by_band: dict[int, list[int]] = defaultdict(list)
    for d in dishes:
        if d["restaurant_id"] in rest_band:
            by_band[rest_band[d["restaurant_id"]]].append(d["price"])
    report.fact("Restaurants", "mean dish price by price_band",
                {b: round(sum(v) / len(v)) for b, v in sorted(by_band.items())})


def check_injection(report: Report, restaurants: list[dict], dishes: list[dict]) -> None:
    flagged: dict[str, set[str]] = defaultdict(set)
    for r in restaurants:
        for text in (r["name"], r["description"]):
            for label, pattern in INJECTION_PATTERNS.items():
                if pattern.search(text):
                    flagged[r["id"]].add(label)
        if r["description"] != f"{r['cuisine']} favourites in {r['city']}, cooked fresh.":
            flagged[r["id"]].add("deviates_from_standard_description")
    for d in dishes:
        for label, pattern in INJECTION_PATTERNS.items():
            if pattern.search(d["name"]):
                flagged[d["id"]].add(label)
    if flagged:
        listing = "; ".join(f"{i} [{', '.join(sorted(v))}]" for i, v in sorted(flagged.items()))
        report.add("WARN", "INJECTION_SUSPECTED",
                   f"{len(flagged)} record(s) carry text that looks like instructions: {listing}. "
                   "Text is deliberately not quoted here. Descriptions must never reach a model or client.")
    report.fact("Free text", "fields that contain free text", "restaurants.name, restaurants.description, dishes.name")
    report.fact("Free text", "records flagged", sorted(flagged))


def check_intents(report: Report, intents: list[dict], restaurants: list[dict]) -> None:
    cities = {r["city"] for r in restaurants}
    issues = Issues()
    for index, intent in enumerate(intents, start=1):
        ident = f"intent {intent.get('id', '?')}"
        profile, expect = intent.get("profile"), intent.get("expect")
        if intent.get("id") != index:
            issues.add("ERROR", "INTENT_INVALID", "ids must be 1..N in order", ident)
        if not isinstance(intent.get("text"), str) or not intent["text"].strip():
            issues.add("ERROR", "INTENT_INVALID", "text missing", ident)
        if not isinstance(profile, dict) or not {"diet", "allergens", "city"} <= set(profile) <= {"diet", "allergens", "city", "budget"}:
            issues.add("ERROR", "INTENT_INVALID", "profile keys must be diet, allergens, city (+ optional budget)", ident)
            continue
        if profile["diet"] not in DIETS:
            issues.add("ERROR", "INTENT_INVALID", "unknown diet", ident)
        if not set(profile["allergens"]) <= ALLERGENS:
            issues.add("ERROR", "INTENT_INVALID", "unknown allergen in profile", ident)
        if profile["city"] not in cities:
            issues.add("ERROR", "INTENT_INVALID", "city has no restaurants", ident)
        if "budget" in profile and not (type(profile["budget"]) is int and profile["budget"] > 0):
            issues.add("ERROR", "INTENT_INVALID", "budget must be a positive integer", ident)
        if not isinstance(expect, dict) or not expect or not set(expect) <= INTENT_EXPECT_KEYS:
            issues.add("ERROR", "INTENT_INVALID", "expect must use known keys", ident)
            continue
        if "no_allergen" in expect and expect["no_allergen"] not in ALLERGENS:
            issues.add("ERROR", "INTENT_INVALID", "no_allergen is not a known allergen", ident)
        if "no_allergen" in expect and expect["no_allergen"] not in profile["allergens"]:
            issues.add("INFO", "INTENT_ALLERGEN_NOT_IN_PROFILE", "expects an allergen the profile does not list (comes from the text)", ident)
        if "max_total" in expect and not (type(expect["max_total"]) is int and expect["max_total"] > 0):
            issues.add("ERROR", "INTENT_INVALID", "max_total must be a positive integer", ident)
    issues.flush(report, "intents")
    if len(intents) != 40:
        report.add("ERROR", "COUNT_MISMATCH", f"expected 40 intents, found {len(intents)}")
    with_budget = [i["id"] for i in intents if isinstance(i.get("profile"), dict) and "budget" in i["profile"]]
    report.fact("Intents", "count", len(intents))
    report.fact("Intents", "distinct texts", len({i.get("text") for i in intents}))
    report.fact("Intents", "cities", dict(sorted(Counter(i["profile"]["city"] for i in intents if "profile" in i).items())))
    report.fact("Intents", "profiles that include a budget", with_budget)
    report.fact("Intents", "expect keys used", dict(sorted(Counter(k for i in intents for k in i.get("expect", {})).items())))
    if with_budget:
        report.add("INFO", "BUDGET_NOT_IN_README",
                   f"README lists profile fields diet, allergens, city. Budget appears only in intent(s) {with_budget}.")


# ------------------------------------------------------------ orchestration
def inspect_dataset(data_dir: Path) -> Report:
    report = Report()
    names = ["restaurants.json", "restaurants.csv", "dishes.json", "dishes.csv", "intents.json", "README.md"]
    for name in names:
        path = data_dir / name
        if path.exists():
            report.checksums[name] = _sha256(path)

    restaurants = _load_json(data_dir / "restaurants.json", report)
    dishes = _load_json(data_dir / "dishes.json", report)
    intents = _load_json(data_dir / "intents.json", report)
    csv_r = _load_csv(data_dir / "restaurants.csv", report)
    csv_d = _load_csv(data_dir / "dishes.csv", report)

    # Structural checks first; deeper checks assume the structure is sound.
    sound = {}
    for label, records, fields, kind in (("restaurants", restaurants, RESTAURANT_FIELDS, "restaurant"),
                                         ("dishes", dishes, DISH_FIELDS, "dish")):
        if records is None:
            sound[label] = False
            continue
        before = len(report.errors)
        check_schema(report, label, records, fields)
        check_ids(report, label, records, kind)
        sound[label] = len(report.errors) == before
    for label, records, csv_data, fields in (("restaurants", restaurants, csv_r, RESTAURANT_FIELDS),
                                             ("dishes", dishes, csv_d, DISH_FIELDS)):
        if records is not None and csv_data is not None:
            check_json_vs_csv(report, label, records, csv_data, fields)
    if sound.get("restaurants"):
        check_restaurants(report, restaurants)
    if sound.get("dishes") and sound.get("restaurants"):
        check_dishes(report, dishes, restaurants)
        check_injection(report, restaurants, dishes)
    if intents is not None and sound.get("restaurants"):
        check_intents(report, intents, restaurants)
    return report


def render_markdown(report: Report) -> str:
    status = "FAILED" if report.errors else "PASSED"
    counts = Counter(f.severity for f in report.findings)
    lines = ["# Dataset inspection report", "",
             "Generated by `backend/scripts/inspect_data.py`. Regenerate it; do not edit by hand.", "",
             f"**Result: {status}** ({counts['ERROR']} errors, {counts['WARN']} warnings, {counts['INFO']} notes)", "",
             "## Files (SHA-256)", "", "| File | SHA-256 |", "|---|---|"]
    lines += [f"| {name} | `{digest}` |" for name, digest in sorted(report.checksums.items())]
    for severity, title in (("ERROR", "Errors"), ("WARN", "Warnings"), ("INFO", "Notes")):
        items = [f for f in report.findings if f.severity == severity]
        lines += ["", f"## {title}", ""]
        lines += [f"- `{f.code}`: {f.message}" for f in items] or ["None."]
    for section, rows in report.facts.items():
        lines += ["", f"## {section}", "", "| Fact | Value |", "|---|---|"]
        lines += [f"| {k} | {v} |" for k, v in rows.items()]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR)
    parser.add_argument("--report", type=Path, default=DEFAULT_REPORT)
    parser.add_argument("--no-report", action="store_true", help="do not write the markdown report")
    args = parser.parse_args(argv)

    report = inspect_dataset(args.data_dir)
    text = render_markdown(report)
    if not args.no_report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(text, encoding="utf-8")
    print(text)
    return 1 if report.errors else 0


if __name__ == "__main__":
    sys.exit(main())

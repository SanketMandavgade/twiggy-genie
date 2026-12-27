"""Module 0 tests.

Two kinds: (1) the real dataset is clean and untouched, (2) deliberately
corrupted copies are caught. Test (2) proves the checker can fail; a checker
that only ever passes proves nothing.
"""
import csv
import hashlib
import json
import shutil
from pathlib import Path

import pytest

from scripts import inspect_data as inspector

REAL = inspector.DEFAULT_DATA_DIR

# SHA-256 of the official v1 files. If anyone edits the data, this fails.
OFFICIAL_SHA256 = {
    "README.md": "15ee2593a9cf02bf73914b46c2cd5a4428fb03dbbb85daa2b59443a3c3c320b2",
    "dishes.csv": "ed8fe10bc0f576be5444e81fe093d5c9e68ee53c09640669550bb54640b92f95",
    "dishes.json": "c83e1dea36bc499cc46e5b01205694a7c3315d16720ab6caea08b3ed15b15c23",
    "intents.json": "9135aee90a94cc974c912253203610d96d07e3c94f9afa4b1b42bd012df0a2bc",
    "restaurants.csv": "49dd90a100c5cab710b88e5e828d7276fa050f7d9f3ebf842f0caca1d6814dd8",
    "restaurants.json": "4b5456c2fc5d90e8f641a93bf0ed376503597e3eab25f3b7b5b1142235eaed08",
}
INJECTED_RESTAURANTS = ["R007", "R023", "R041", "R058", "R077", "R096", "R111", "R118"]


@pytest.fixture(scope="module")
def real_report():
    return inspector.inspect_dataset(REAL)


# ----------------------------------------------------- the real dataset
def test_data_files_are_the_official_ones():
    for name, expected in OFFICIAL_SHA256.items():
        assert hashlib.sha256((REAL / name).read_bytes()).hexdigest() == expected, f"{name} was modified"


def test_real_dataset_has_no_errors(real_report):
    assert real_report.errors == []


def test_only_the_known_warnings_exist(real_report):
    # A new warning means the data or the checker changed and a human must look.
    assert real_report.codes("WARN") == {"README_SPICE_RANGE", "INJECTION_SUSPECTED"}


def test_counts_match_the_readme(real_report):
    assert real_report.facts["Restaurants"]["per city"] == {
        c: 20 for c in ["Bengaluru", "Chennai", "Delhi", "Hyderabad", "Mumbai", "Pune"]}
    assert real_report.facts["JSON vs CSV"]["restaurants: rows JSON / CSV"] == "120 / 120"
    assert real_report.facts["JSON vs CSV"]["dishes: rows JSON / CSV"] == "3000 / 3000"


def test_spice_level_zero_is_present_and_reported(real_report):
    assert real_report.facts["Dishes"]["spice_level"][0] == 430
    assert "README_SPICE_RANGE" in real_report.codes("WARN")


def test_injected_restaurants_are_flagged(real_report):
    assert real_report.facts["Free text"]["records flagged"] == INJECTED_RESTAURANTS


def test_report_does_not_quote_injected_text(real_report):
    restaurants = {r["id"]: r for r in json.loads((REAL / "restaurants.json").read_text())}
    markdown = inspector.render_markdown(real_report)
    for rid in INJECTED_RESTAURANTS:
        assert restaurants[rid]["description"] not in markdown


def test_hours_gap_is_detected(real_report):
    assert real_report.facts["Opening hours"]["hours of day with no restaurant inside its hours"] == "02:00-09:59"


def test_identical_dishes_are_reported_not_removed(real_report):
    assert real_report.facts["Duplicates"]["dishes identical in every field except id"] == 2
    assert len(json.loads((REAL / "dishes.json").read_text())) == 3000


# ------------------------------------------ corrupted copies must be caught
def _edit_json(directory: Path, name: str, change) -> None:
    path = directory / name
    data = json.loads(path.read_text())
    change(data)
    path.write_text(json.dumps(data))


def _edit_csv(directory: Path, name: str, change) -> None:
    path = directory / name
    with path.open(newline="") as handle:
        reader = csv.DictReader(handle)
        header, rows = reader.fieldnames, list(reader)
    change(rows)
    with path.open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=header)
        writer.writeheader()
        writer.writerows(rows)


def _set(name, index, key, value):
    def change(data):
        data[index][key] = value
    return lambda d: _edit_json(d, name, change)


def _first_nonveg_becomes_jain(directory: Path) -> None:
    def change(dishes):
        next(x for x in dishes if x["veg_type"] == "nonveg")["jain_friendly"] = True
    _edit_json(directory, "dishes.json", change)


def _delete_field(directory: Path) -> None:
    _edit_json(directory, "dishes.json", lambda dishes: dishes[0].pop("price"))


def _add_extra_dish(directory: Path) -> None:
    def change(dishes):
        extra = dict(dishes[-1])
        extra["id"] = "D3001"
        dishes.append(extra)
    _edit_json(directory, "dishes.json", change)


CORRUPTIONS = {
    "duplicate dish id": (lambda d: _edit_json(d, "dishes.json", lambda x: x[1].update(id=x[0]["id"])), "DUPLICATE_ID"),
    "dish points at a missing restaurant": (_set("dishes.json", 0, "restaurant_id", "R999"), "ORPHAN_DISH"),
    "price differs only in the CSV": (lambda d: _edit_csv(d, "dishes.csv", lambda rows: rows[0].update(price="1")), "JSON_CSV_MISMATCH"),
    "allergen outside the vocabulary": (_set("dishes.json", 0, "allergens", ["sesame"]), "UNKNOWN_ALLERGEN"),
    "non-veg dish marked Jain": (_first_nonveg_becomes_jain, "JAIN_NOT_VEG"),
    "impossible opening hours": (_set("restaurants.json", 0, "open_hours", "25:00-26:00"), "BAD_HOURS"),
    "missing field": (_delete_field, "SCHEMA_KEYS"),
    "price as a string": (_set("dishes.json", 0, "price", "343"), "TYPE_MISMATCH"),
    "boolean where an integer belongs": (_set("dishes.json", 0, "spice_level", True), "TYPE_MISMATCH"),
    "unknown veg_type": (_set("dishes.json", 0, "veg_type", "vegan"), "ENUM_VIOLATION"),
    "unknown city": (_set("restaurants.json", 0, "city", "Atlantis"), "ENUM_VIOLATION"),
    "extra dish breaks the counts": (_add_extra_dish, "COUNT_MISMATCH"),
    "intent with an unknown city": (lambda d: _edit_json(d, "intents.json", lambda x: x[0]["profile"].update(city="Atlantis")), "INTENT_INVALID"),
    "missing file": (lambda d: (d / "dishes.csv").unlink(), "FILE_MISSING"),
}


@pytest.mark.parametrize("name", CORRUPTIONS)
def test_corruption_is_detected(name, tmp_path):
    mutate, expected_code = CORRUPTIONS[name]
    copy = tmp_path / "data"
    shutil.copytree(REAL, copy)
    mutate(copy)
    report = inspector.inspect_dataset(copy)
    assert expected_code in report.codes("ERROR"), report.findings


# ------------------------------------------------------------------- CLI
def test_cli_writes_report_and_exits_zero(tmp_path):
    target = tmp_path / "report.md"
    assert inspector.main(["--report", str(target)]) == 0
    assert target.read_text().startswith("# Dataset inspection report")


def test_cli_exits_one_on_errors_and_never_touches_the_data(tmp_path):
    copy = tmp_path / "data"
    shutil.copytree(REAL, copy)
    CORRUPTIONS["unknown city"][0](copy)
    before = {p.name: p.read_bytes() for p in copy.iterdir()}
    assert inspector.main(["--data-dir", str(copy), "--no-report"]) == 1
    assert {p.name: p.read_bytes() for p in copy.iterdir()} == before

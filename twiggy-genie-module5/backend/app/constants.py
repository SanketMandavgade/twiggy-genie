"""Closed vocabularies taken from the official dataset (see docs/dataset_report.md).

The database CHECK constraints and, later, the safety rules are built from these.
A test keeps them identical to the vocabularies used by the Module 0 inspector.
"""

ALLERGENS = ("dairy", "gluten", "soy", "peanut", "tree_nut", "egg", "shellfish")
VEG_TYPES = ("veg", "egg", "nonveg")  # what a dish is
DIETS = ("veg", "jain", "eggetarian", "nonveg")  # what a user eats (used from Module 2)

MAX_LINE_QUANTITY = 20  # per dish in a cart
HIGH_VALUE_THRESHOLD = 2000  # rupees; orders strictly above this need a second confirmation (Module 4)

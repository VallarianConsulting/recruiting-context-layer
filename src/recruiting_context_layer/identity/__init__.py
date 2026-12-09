"""M3 identity resolution.

Deterministic rules (exact email / phone / LinkedIn) auto-merge; a Splink
model scores the rest — high merges, middle goes to the review queue, low
stays separate. Merges and splits are reversible through person_redirects +
audit_log; IDs follow the M1 permanent-identity rules.
"""

from .nicknames import canonicalise_first_name
from .records import IdentityRecord, load_world_records
from .resolve import Grade, Resolution, grade_resolution, resolve_records
from .rules import UnionFind, deterministic_pass
from .splink_model import splink_scorer

__all__ = [
    "Grade",
    "IdentityRecord",
    "Resolution",
    "UnionFind",
    "canonicalise_first_name",
    "deterministic_pass",
    "grade_resolution",
    "load_world_records",
    "resolve_records",
    "splink_scorer",
]
"""A1: read-only, offline catalogue for the approved ZHIMIAN v1.2.1 release.

Pass the original review ZIP explicitly; no fallback to an unpacked/older JSON,
model, network, or local question bank. This module does not score or select a path.
"""

from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
from types import MappingProxyType
from zipfile import ZipFile

VERSION = "v1.2.1"
ARCHIVE_SHA256 = "910035fc0669904a84ecb96f5aa1cf8aac95f11f2b23cce5a9e5cbcbbb300c22"
RUBRIC_SHA256 = "2dae1dbdee3a4bab926746323c3c92a3401c6be0fc7d633c21f95ecbcb842eed"
_PREFIX = "ZHIMIAN_P0_C00_R1_v1.2.1_FINAL_REVIEW/"
_QUESTION_IDS = frozenset("JAVA_001 JAVA_025 JAVA_029 JAVA_008 JAVA_038 "
                          "WEB_001 WEB_026 WEB_032 WEB_006 WEB_039".split())
_ROLES = {"Java": "java-backend", "Web": "web-frontend"}
_CONDITIONAL = "JAVA_025"
# IDs identified as new in §4 个新记录 of the approved 11-68项逐项审计.md.
_ADDED = frozenset(f"JAVA_025-{n}" for n in range(11, 15))
_QUESTION_FIELDS = "id role row original original_points supplement source original_source atoms".split()
_ATOM_FIELDS = ("id d label necessary eq met partial incorrect quote_requirement "
                "source_ref audit_boundary required").split()


class RubricError(ValueError):
    """Refusal to index an unapproved release or malformed catalogue."""


def _check(condition, reason):
    if not condition:
        raise RubricError(reason)


def _keys(obj, names):
    _check(type(obj) is dict and set(obj) == set(names), "invalid or missing fields")


def _texts(obj, names):
    _check(all(isinstance(obj[k], str) and obj[k].strip() for k in names), "invalid text field")


def _ids(items):
    _check(type(items) is list and all(type(i) is str and i for i in items), "invalid ID list")
    _check(len(set(items)) == len(items), "duplicate ID in list")
    return set(items)


def _unique_object(pairs):
    obj = dict(pairs)
    _check(len(pairs) == len(obj), "duplicate JSON key")
    return obj


def _freeze(value):
    if isinstance(value, dict):
        return MappingProxyType({k: _freeze(v) for k, v in value.items()})
    if isinstance(value, list):
        return tuple(map(_freeze, value))
    return value


@dataclass(frozen=True, slots=True)
class Atom:
    kind: str  # Normalized kind, not the raw required boolean of REQUIRED_IF.
    fields: Mapping  # All original anchors, equivalent answers and alias/branch metadata.


@dataclass(frozen=True, slots=True)
class QuestionLookup:
    status: str  # supported | unsupported
    question: Mapping | None  # Raw question metadata and immutable catalogue; never an opportunity ledger.


@dataclass(frozen=True, slots=True)
class FrozenRubric:
    version: str
    atoms: Mapping[str, Atom]
    questions: Mapping[str, Mapping]
    legacy_ids: frozenset[str]
    added_ids: frozenset[str]

    def lookup(self, job_id: str, question_id: str) -> QuestionLookup:
        question = self.questions.get(question_id) if isinstance(question_id, str) else None
        if question is None or _ROLES[question["role"]] != job_id:
            return QuestionLookup("unsupported", None)
        return QuestionLookup("supported", question)


def _validate_menu(menu, rows):
    _keys(menu, ("version", "rule", "common", "branches", "pending", "inactive_aliases"))
    _texts(menu, ("rule",))
    _check(menu["version"] == "pilot-1.2", "wrong activation schema")  # Not the release version.
    _keys(menu["branches"], ("LOCK", "NONLOCK"))
    groups = {}
    for name, expected in (("LOCK", range(7, 11)), ("NONLOCK", range(11, 15))):
        entry = menu["branches"][name]
        _keys(entry, ("ids", "prompt"))
        _texts(entry, ("prompt",))
        members = _ids(entry["ids"])
        declared = {k for k, a in rows.items() if a.kind == "REQUIRED_IF" and a.fields["branch"] == name}
        _check(members == declared == {f"JAVA_025-{i:02}" for i in expected}, "branch membership mismatch")
        groups[name] = members
    _check(groups["LOCK"].isdisjoint(groups["NONLOCK"]), "overlapping branches")
    common = _ids(menu["common"])
    retired = _ids(menu["inactive_aliases"])
    _check(common == {k for k, a in rows.items() if a.kind == "REQUIRED"}
           == {"JAVA_025-01", "JAVA_025-02", "JAVA_025-03", "JAVA_025-06"}, "wrong common IDs")
    _check(retired == {k for k, a in rows.items() if a.kind == "RETIRED_ALIAS"}
           == {"JAVA_025-04", "JAVA_025-05"}, "wrong retired aliases")
    _check(set(rows) == common | retired | groups["LOCK"] | groups["NONLOCK"], "incomplete menu")
    pending = _ids(menu["pending"])
    _check(pending == {f"JAVA_025-P{i}" for i in range(1, 5)} and pending.isdisjoint(rows),
           "wrong pending placeholders")
    for alias, targets in (("JAVA_025-04", (8, 9, 12, 13)), ("JAVA_025-05", (10, 14))):
        _check(set(rows[alias].fields["superseded_by"]) == {f"JAVA_025-{i:02}" for i in targets},
               "invalid alias lineage")


def _index(raw: bytes) -> FrozenRubric:
    """Structural layer, called only after the public loader pins both byte digests."""
    try:
        qs = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise RubricError("invalid rubric JSON") from exc
    _keys(qs, _QUESTION_IDS)
    directory = {}
    for qid, q in qs.items():
        conditional = qid == _CONDITIONAL
        _keys(q, [*_QUESTION_FIELDS, *(["activation"] if conditional else [])])
        _texts(q, set(_QUESTION_FIELDS) - {"row", "atoms"})
        expected_role = "Java" if qid.startswith("JAVA_") else "Web"
        _check(q["id"] == qid and q["role"] == expected_role, "question identity or role mismatch")
        _check(type(q["row"]) is int and q["row"] > 0, "invalid source row")
        _check(type(q["atoms"]) is list and q["atoms"], "missing atoms")
        rows = {}
        for a in q["atoms"]:
            _check(type(a) is dict and type(a.get("required")) is bool, "invalid required flag")
            if "kind" not in a:
                kind, extra = ("REQUIRED" if a["required"] else "OPTIONAL"), []
            else:
                kind = a["kind"]
                _check(conditional and not a["required"] and kind in ("REQUIRED_IF", "RETIRED_ALIAS"),
                       "unknown or misplaced kind")
                extra = ["kind", "branch" if kind == "REQUIRED_IF" else "superseded_by"]
            _keys(a, [*_ATOM_FIELDS, *extra])
            _texts(a, set(_ATOM_FIELDS) - {"required"})
            aid = a["id"]
            _check(re.fullmatch(re.escape(qid) + r"-[0-9]{2}", aid), "foreign or invalid atom ID")
            _check(aid not in directory, "duplicate atom ID")
            _check(a["d"] in ("T", "D", "L", "R", "C") and a["source_ref"] == qid + ":source",
                   "invalid dimension or source binding")
            if kind == "REQUIRED_IF":
                _check(a["branch"] in ("LOCK", "NONLOCK") and a["d"] == "R", "invalid atom branch")
            elif kind == "RETIRED_ALIAS":
                _check(_ids(a["superseded_by"]) and a["d"] == "R", "invalid alias targets")
            atom = Atom(kind, _freeze(a))
            rows[aid] = directory[aid] = atom
        if conditional:
            _validate_menu(q["activation"], rows)
    counts = Counter(a.kind for a in directory.values())
    _check(counts == {"REQUIRED": 50, "OPTIONAL": 12, "REQUIRED_IF": 8, "RETIRED_ALIAS": 2},
           "invalid catalogue cardinality")
    return FrozenRubric(VERSION, MappingProxyType(directory), _freeze(qs),
                        frozenset(directory) - _ADDED, _ADDED)


def load_frozen_rubric(archive_path: Path | str, *, version: str) -> FrozenRubric:
    """Load an explicitly provisioned approval artifact, never a caller-provided trust anchor."""
    _check(version == VERSION, "unapproved release version")
    # Hash and parse the same bounded bytes. Reopening the file could admit a replacement.
    with Path(archive_path).open("rb") as handle:
        archive = handle.read(285006 + 1)
    _check(sha256(archive).hexdigest() == ARCHIVE_SHA256, "unapproved archive digest")
    with ZipFile(BytesIO(archive)) as z:
        raw = z.read(_PREFIX + "rubric.json")
    _check(sha256(raw).hexdigest() == RUBRIC_SHA256, "wrong rubric digest")
    return _index(raw)

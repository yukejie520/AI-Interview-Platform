"""A1 acceptance suite. Set ZHIMIAN_FROZEN_RUBRIC_ZIP to the approved external ZIP.

Run: python -B -m unittest discover -s tests/agent/assessment -v
No archive means a hard setup error, not a passing or silently skipped golden test.
"""
from collections import Counter
from copy import deepcopy
from dataclasses import FrozenInstanceError
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from agent.assessment import frozen_rubric as m


class FrozenRubricTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not os.environ.get("ZHIMIAN_FROZEN_RUBRIC_ZIP"):
            raise RuntimeError("Provide the frozen v1.2.1 original in ZHIMIAN_FROZEN_RUBRIC_ZIP")
        cls.source = Path(os.environ["ZHIMIAN_FROZEN_RUBRIC_ZIP"])
        cls.index = m.load_frozen_rubric(cls.source, version="v1.2.1")
        prefix = "ZHIMIAN_P0_C00_R1_v1.2.1_FINAL_REVIEW/"
        with ZipFile(cls.source) as z:
            cls.raw = z.read(prefix + "rubric.json")
            cls.data = json.loads(cls.raw)
            cls.audit = z.read(prefix + "11-68项逐项审计.md").decode()

    def test_public_loader_integrity_and_versions(self):
        self.assertEqual(self.index.version, "v1.2.1")
        self.assertEqual(sha256(self.source.read_bytes()).hexdigest(),
                         "910035fc0669904a84ecb96f5aa1cf8aac95f11f2b23cce5a9e5cbcbbb300c22")
        self.assertEqual(sha256(self.raw).hexdigest(),
                         "2dae1dbdee3a4bab926746323c3c92a3401c6be0fc7d633c21f95ecbcb842eed")
        for version in ("v1.1", "v1.2", "latest", "", "v1.2.1 "):
            with self.subTest(version=version), self.assertRaisesRegex(m.RubricError, "version"):
                m.load_frozen_rubric(self.source, version=version)

    def test_public_loader_rejects_substitutions_even_if_json_identical(self):
        alternate = BytesIO()
        with ZipFile(alternate, "w") as z:
            z.writestr("ZHIMIAN_P0_C00_R1_v1.2_REVIEW/rubric.json", self.raw)
        original = self.source.read_bytes()
        samples = (original[:-1], original+b"!", bytes([original[0] ^ 1])+original[1:],
                   self.raw, b"", alternate.getvalue())
        with TemporaryDirectory() as tmp:
            target = Path(tmp) / self.source.name
            for blob in samples:
                target.write_bytes(blob)
                with self.subTest(size=len(blob)), self.assertRaisesRegex(m.RubricError, "archive digest"):
                    m.load_frozen_rubric(target, version="v1.2.1")
            with self.assertRaises(FileNotFoundError):
                m.load_frozen_rubric(Path(tmp)/"missing.zip", version="v1.2.1")

    def test_inner_digest_is_also_checked(self):
        # Test-only fault injection at the ZIP-member read, after outer trust succeeds.
        with patch.object(ZipFile, "read", return_value=self.raw+b" "), self.assertRaisesRegex(
                m.RubricError, "rubric digest"):
            m.load_frozen_rubric(self.source, version="v1.2.1")

    def test_full_catalogue_matches_independent_frozen_history_table(self):
        old, new = self.audit.split("## 4 个新记录（不计入旧68）")
        pattern = r"(?m)^\| ((?:JAVA|WEB)_[0-9]{3}-[0-9]{2}) \|"
        old_ids, new_ids = frozenset(re.findall(pattern, old)), frozenset(re.findall(pattern, new))
        self.assertEqual((len(old_ids),len(new_ids),len(self.index.atoms)), (68,4,72))
        self.assertTrue(old_ids.isdisjoint(new_ids))
        self.assertEqual(set(self.index.atoms), old_ids | new_ids)
        self.assertEqual((self.index.legacy_ids,self.index.added_ids), (old_ids,new_ids))
        self.assertNotIn("JAVA_001-08", self.index.atoms)
        self.assertEqual(Counter(a.kind for a in self.index.atoms.values()),
                         {"REQUIRED":50, "OPTIONAL":12, "REQUIRED_IF":8, "RETIRED_ALIAS":2})

    def test_full_rules_preserved_for_every_atom(self):
        for q in self.data.values():
            for source in q["atoms"]:
                atom = self.index.atoms[source["id"]]
                self.assertEqual(dict(atom.fields),
                                 {k:tuple(v) if isinstance(v,list) else v for k,v in source.items()})
                self.assertEqual(atom.kind, source.get("kind", "REQUIRED" if source["required"] else "OPTIONAL"))

    def test_both_roles_and_all_pilot_questions(self):
        pilot = {"java-backend": "JAVA_001 JAVA_025 JAVA_029 JAVA_008 JAVA_038".split(),
                 "web-frontend": "WEB_001 WEB_026 WEB_032 WEB_006 WEB_039".split()}
        for job, ids in pilot.items():
            for qid in ids:
                result = self.index.lookup(job, qid)
                self.assertEqual(result.status, "supported")
                self.assertEqual(result.question["original"], self.data[qid]["original"])
        self.assertEqual(set(self.index.questions), set(sum(pilot.values(), [])))

    def test_non_pilots_wrong_role_unknown_and_similar_ids_are_unsupported(self):
        for job, qid in (("java-backend","JAVA_002"), ("web-frontend","WEB_002"),
                         ("web-frontend","JAVA_025"), ("unknown","WEB_026"),
                         ("java-backend","JAVA_025-07"), ("java-backend","java_025"),
                         ("java-backend",""), ("java-backend",None)):
            with self.subTest(job=job,qid=qid):
                result = self.index.lookup(job,qid)
                self.assertEqual((result.status,result.question), ("unsupported",None))

    def test_branches_are_disjoint_and_aliases_only_historical(self):
        menu = self.index.lookup("java-backend","JAVA_025").question["activation"]
        lock = set(menu["branches"]["LOCK"]["ids"])
        nonlock = set(menu["branches"]["NONLOCK"]["ids"])
        self.assertEqual(lock, {f"JAVA_025-{i:02}" for i in range(7,11)})
        self.assertEqual(nonlock, {f"JAVA_025-{i:02}" for i in range(11,15)})
        self.assertFalse(lock & nonlock)
        self.assertEqual(set(menu["common"]), {f"JAVA_025-{i:02}" for i in (1,2,3,6)})
        self.assertTrue(set(menu["pending"]).isdisjoint(self.index.atoms))
        for n,targets in ((4,(8,9,12,13)), (5,(10,14))):
            alias = self.index.atoms[f"JAVA_025-{n:02}"]
            self.assertEqual(alias.kind,"RETIRED_ALIAS")
            self.assertEqual(set(alias.fields["superseded_by"]), {f"JAVA_025-{i:02}" for i in targets})
            self.assertIn(f"JAVA_025-{n:02}",self.index.legacy_ids)

    def test_views_cannot_mutate_nested_content(self):
        result = self.index.lookup("java-backend","JAVA_025")
        with self.assertRaises(TypeError):
            result.question["activation"]["branches"]["LOCK"]["ids"][0] = "other"
        with self.assertRaises(TypeError):
            self.index.atoms["x"] = None
        with self.assertRaises(TypeError):
            self.index.atoms["JAVA_025-07"].fields["d"] = "L"
        with self.assertRaises(FrozenInstanceError):
            self.index.version = "v1.1"

    def invalid(self, change, reason):
        data = deepcopy(self.data)
        change(data)
        with self.assertRaisesRegex(m.RubricError, reason):
            m._index(json.dumps(data,ensure_ascii=False).encode())

    def test_structure_rejects_missing_fields_and_unknown_kinds(self):
        for key in ("met","partial","incorrect","necessary","eq","quote_requirement","source_ref",
                    "audit_boundary","label","id","d","required"):
            with self.subTest(key=key):
                self.invalid(lambda d: d["WEB_039"]["atoms"][0].pop(key), "fields|flag")
        self.invalid(lambda d: d["JAVA_025"]["atoms"][6].update(kind="BONUS"), "kind")
        self.invalid(lambda d: d["JAVA_001"]["atoms"][0].update(required=1), "flag")
        self.invalid(lambda d: d["JAVA_025"].pop("activation"), "fields")
        self.invalid(lambda d: d["WEB_001"].pop("original"), "fields")
        self.invalid(lambda d: d["WEB_001"]["atoms"][0].update(eq=" "), "text")

    def test_structure_rejects_duplicate_and_foreign_ids(self):
        self.invalid(lambda d: d["JAVA_025"]["atoms"].append(d["JAVA_025"]["atoms"][0]), "duplicate")
        self.invalid(lambda d: d["WEB_006"]["atoms"][0].update(id="JAVA_025-01"), "foreign")
        self.invalid(lambda d: d["WEB_006"].update(role="Java"), "role")
        self.invalid(lambda d: d["WEB_006"]["atoms"][0].update(source_ref="WEB_001:source"), "source")
        with self.assertRaisesRegex(m.RubricError,"duplicate JSON key"):
            m._index(b'{"JAVA_001":{},"JAVA_001":{}}')

    def test_structure_rejects_damaged_menu(self):
        def menu(d):
            return d["JAVA_025"]["activation"]
        self.invalid(lambda d: menu(d)["branches"]["LOCK"]["ids"].__setitem__(0,"JAVA_025-11"), "membership")
        self.invalid(lambda d: d["JAVA_025"]["atoms"][6].update(branch="OTHER"), "atom branch")
        self.invalid(lambda d: d["JAVA_025"]["atoms"][6].update(branch="NONLOCK"), "membership")
        self.invalid(lambda d: menu(d)["branches"]["NONLOCK"]["ids"].pop(), "membership")
        self.invalid(lambda d: menu(d)["common"].append("JAVA_025-04"), "common")
        self.invalid(lambda d: menu(d)["inactive_aliases"].pop(), "retired")
        self.invalid(lambda d: menu(d)["pending"].__setitem__(0,"JAVA_025-01"), "pending")
        self.invalid(lambda d: d["JAVA_025"]["atoms"][3].update(superseded_by=["JAVA_025-04"]), "lineage")
        self.invalid(lambda d: menu(d).update(version="pilot-1.1"), "schema")

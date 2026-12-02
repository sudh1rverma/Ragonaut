"""Offline regressions for document citations. Run with python tests/test_document_citations.py."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from rag.citations import SourceStore, collect_seen, verify_answer  # noqa: E402
from rag.loaders import load_document  # noqa: E402


class DocumentCitationTests(unittest.TestCase):
    policy = "MWI_Creator_Monetization_Policy_v4.pdf"
    handbook = "handbook.md"

    @classmethod
    def setUpClass(cls):
        data_dir = Path(__file__).resolve().parents[1] / "data" / "mwi_dataset-main"
        pages = load_document(data_dir / "documents" / cls.policy)
        cls.store = SourceStore(data_dir, {
            cls.policy: {"title": "Monetization policy", "units": {page["loc"]: page for page in pages}},
            cls.handbook: {"title": "Handbook", "units": {
                "s3.1": {"heading": "3.1 Creator eligibility", "text": "Eligibility requirements."},
                "s3.1-2": {"heading": "3.1 Creator eligibility", "text": "Additional requirements."},
            }},
        })

    def test_existing_page_aliases_resolve_to_same_page(self):
        for locator in ("p2", "P2", "page 2", "pg. 2", "2"):
            with self.subTest(locator=locator):
                result = self.store.resolve("DOC", f"{self.policy}#{locator}")
                self.assertTrue(result["valid"])
                self.assertEqual(result["normalized"], f"[DOC: {self.policy}#p2]")
                self.assertTrue(result["text"].strip())

    def test_missing_page_does_not_fall_back_to_a_similar_page(self):
        for locator in ("p10", "page 10", "10", "page 20"):
            with self.subTest(locator=locator):
                result = verify_answer(f"Claim [DOC: {self.policy}#{locator}].", self.store)
                self.assertEqual(len(result["invalid"]), 1)
                self.assertEqual(result["answer"], "Claim.")

    def test_citation_requires_a_locator(self):
        result = self.store.resolve("DOC", self.policy)
        self.assertFalse(result["valid"])

    def test_numeric_section_aliases_and_heading_lookup(self):
        for locator in ("s3.1", "§3.1", "section 3.1.", "3.1", "3.1 Creator eligibility"):
            with self.subTest(locator=locator):
                self.assertEqual(self.store.doc_unit(self.handbook, locator)[0], "s3.1")
        self.assertEqual(self.store.doc_unit(self.handbook, "section 3.1-2")[0], "s3.1-2")
        self.assertEqual(self.store.doc_unit(self.handbook, "section 3.10"), (None, None))

    def test_only_the_retrieved_page_or_section_counts_as_seen(self):
        for filename, retrieved, cited in (
            (self.policy, "p1", "p2"),
            (self.handbook, "s3.1", "s3.1-2"),
        ):
            with self.subTest(filename=filename):
                citation = f"[DOC: {filename}#{cited}]"
                seen = collect_seen(f"#1 [DOC: {filename}#{retrieved}]\nRetrieved text.", self.store)
                result = verify_answer(f"Claim {citation}.", self.store, seen)
                self.assertEqual(result["unseen"], [citation])
                self.assertEqual(result["invalid"], [])
                seen |= collect_seen(f"{citation}\nMore evidence.", self.store)
                self.assertEqual(verify_answer(f"Claim {citation}.", self.store, seen)["unseen"], [])


if __name__ == "__main__":
    unittest.main()

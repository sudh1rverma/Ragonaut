"""Offline tests for the batch CLI. Run with python3 tests/test_batch_resume.py."""
import csv
import json
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import answer_batch  # noqa: E402


def saved_row(question_id, question, answer, error=None):
    return {"id": question_id, "question": question, "answer": answer, "citations": [], "error": error}


def scripted_answer(question, **options):
    return {"answer": f"Generated: {question}", "citations": [], "mode": "agent", "elapsed": 0}


class BatchResumeTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.questions = root / "questions.json"
        self.output = root / "answers.json"
        self.csv_output = root / "answers.csv"

    def run_batch(self, script, *, resume=True):
        args = ["answer_batch.py", str(self.questions), str(self.output), "--csv", str(self.csv_output)]
        if resume:
            args.append("--resume")
        with patch.object(sys, "argv", args), patch("rag.agent.RAGSystem") as rag:
            rag.return_value.answer.side_effect = script
            answer_batch.main()
        return [call.args[0] for call in rag.return_value.answer.call_args_list]

    def set_inputs(self, questions, rows):
        self.questions.write_text(json.dumps(questions), encoding="utf-8")
        self.output.write_text(json.dumps(rows), encoding="utf-8")

    def test_reuses_success_and_retries_failed_and_edited_questions(self):
        questions = [
            {"id": "Q3", "question": "Edited question"},
            {"id": "Q2", "question": "Failed question"},
            {"id": "Q1", "question": "Same question"},
        ]
        legacy_success = saved_row("Q1", "Same question", "Saved success")
        del legacy_success["error"]
        self.set_inputs(questions, [
            legacy_success,
            saved_row("Q2", "Failed question", "Unavailable", "503 Service Unavailable"),
            saved_row("Q3", "Old question", "Old answer"),
        ])
        self.assertEqual(self.run_batch(scripted_answer), ["Edited question", "Failed question"])
        results = json.loads(self.output.read_text(encoding="utf-8"))
        self.assertEqual([row["id"] for row in results], ["Q3", "Q2", "Q1"])
        self.assertEqual([row["answer"] for row in results], [
            "Generated: Edited question", "Generated: Failed question", "Saved success",
        ])
        with self.csv_output.open(encoding="utf-8", newline="") as fh:
            self.assertEqual([row["id"] for row in csv.DictReader(fh)], ["Q3", "Q2", "Q1"])

    def test_interrupted_retry_keeps_successful_checkpoints(self):
        questions = [
            {"id": "Q1", "question": "First retry"},
            {"id": "Q2", "question": "Second retry"},
            {"id": "Q3", "question": "Already done"},
        ]
        self.set_inputs(questions, [saved_row("Q3", "Already done", "Saved success")])
        with self.assertRaises(KeyboardInterrupt):
            self.run_batch([scripted_answer("First retry"), KeyboardInterrupt])
        checkpoint = json.loads(self.output.read_text(encoding="utf-8"))
        self.assertEqual([row["id"] for row in checkpoint], ["Q1", "Q3"])
        self.assertEqual(self.run_batch(scripted_answer), ["Second retry"])

    def test_all_reused_rows_follow_current_input(self):
        self.set_inputs([{"id": "Q2", "question": "Keep this"}], [
            saved_row("Q1", "Removed question", "Old answer"),
            saved_row("Q2", "Keep this", "Saved success"),
        ])
        self.assertEqual(self.run_batch(scripted_answer), [])
        self.assertEqual(json.loads(self.output.read_text(encoding="utf-8")), [
            saved_row("Q2", "Keep this", "Saved success"),
        ])

    def test_without_resume_reruns_saved_success(self):
        self.set_inputs([{"id": "Q1", "question": "Same question"}], [
            saved_row("Q1", "Same question", "Saved success"),
        ])
        self.assertEqual(self.run_batch(scripted_answer, resume=False), ["Same question"])

    def test_failed_checkpoint_write_leaves_previous_json_readable(self):
        questions = [{"id": "Q1", "question": "Pending question"}]
        previous = [saved_row("Q1", "Pending question", "Unavailable", "503")]
        self.set_inputs(questions, previous)

        def interrupted_write(rows, fh, **kwargs):
            fh.write("[")
            raise OSError("simulated write failure")

        with patch("answer_batch.json.dump", side_effect=interrupted_write):
            with self.assertRaisesRegex(OSError, "simulated write failure"):
                self.run_batch(scripted_answer)
        self.assertEqual(json.loads(self.output.read_text(encoding="utf-8")), previous)
        self.assertEqual(set(self.output.parent.iterdir()), {self.questions, self.output})


if __name__ == "__main__":
    unittest.main()

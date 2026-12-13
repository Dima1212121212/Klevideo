import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from adapters import ComfyAdapter, StageBlocked
from comfy_route import corrections, graph_for
from codex_qa import FactItemReview, VisualCheck
from state import Journal


class DirectH3(unittest.TestCase):
    def test_retry_only_failed_fact_even_at_high_visual_score(self):
        items = [{"id": identity, "times": [0.2, 3.0, 5.8], "cuts": []} for identity in ("one", "two")]
        qa = {identity: FactItemReview(id=identity, score=9, reason="Macro", revised_prompt="", findings=[], checks=[
            VisualCheck(index=0, status=status, evidence="Frame 0", fix=fix)
        ]) for identity, status, fix in [("one", "pass", ""), ("two", "fail", "Keep the cube below the waterline.")]}
        self.assertEqual(corrections(items, qa), {1: "Keep the cube below the waterline."})
    def test_graph_has_pinned_sampler_and_length_grid(self):
        graph = graph_for("Test", 6, 768, 432, 7, ["source.png"], "slvideo_run/h3_001_take1")
        self.assertEqual(graph["8"]["class_type"], "MiniMaxH3ReferenceToVideo")
        self.assertEqual(graph["8"]["inputs"]["ref_images.ref_image_0"], ["20", 0])
        self.assertEqual(graph["8"]["inputs"]["length"], 158)
        self.assertEqual(graph["12"]["inputs"]["steps"], 4)
        high = graph_for("Test", 6, 768, 432, 7, ["source.png"], "slvideo_run/h3_001_take1", quality="high8")
        self.assertEqual(high["12"]["inputs"]["steps"], 8)
        self.assertEqual(high["8"], graph["8"])
        text_only = graph_for("Test", 6, 768, 432, 7, [], "slvideo_run/text")
        self.assertNotIn("ref_images.ref_image_0", text_only["8"]["inputs"])

    def test_restore_submitted_id_and_stop_when_history_and_queue_lose_it(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        journal = Journal(Path(temporary.name) / "jobs.sqlite")
        self.addCleanup(journal.db.close)
        engine = ComfyAdapter(journal)
        graph = {"existing": True}
        journal.intent("h3_001", 1, "comfy", graph)
        journal.update("h3_001", 1, "comfy", state="submitted", external_id="old-id")
        with patch("adapters.request", new=Mock(side_effect=[{}, {"queue_running": [], "queue_pending": []}, {}])) as api:
            self.assertEqual(engine.submit("h3_001", 1, graph), "old-id")
            api.assert_not_called()
            with self.assertRaises(StageBlocked):
                engine.poll("h3_001", 1, "old-id")
        row = journal.get("h3_001", 1, "comfy")
        self.assertEqual((row["state"], row["external_id"]), ("unknown", "old-id"))

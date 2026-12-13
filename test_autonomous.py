"""Regression coverage for the false-reject and production-length pilot."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from autonomous import Pipeline, Progress, command
from cli import execute, shot_schedule
from adapters import StageBlocked
from mix_video import timeline
from models import Script, VideoBrief
from remote_worker import LEGACY_SETUP_NAVIGATION_ERROR, setup_job_key
from vision import Review, material_findings, review_shot

HERE = Path(__file__).resolve().parent
PILOT = HERE.parent / "projects/olympus_local_pilot"

def sample(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))

def review(category, frames, severity="major"):
    return Review.model_validate({"score": 5, "findings": [{
        "category": category, "severity": severity, "confidence": .95,
        "frames": frames, "observation": "visible evidence", "fix": "fix the local deformation",
    }]})


class Autonomous(unittest.TestCase):
    def test_reconciled_cast_reuses_bound_project_only_for_matching_count(self):
        receipt = ("setup_director_0001", {"ok": False, "error": "Mago Cast has 1 scenes for 2 planned shots"})
        self.assertEqual(setup_job_key([receipt], True, 1), "setup_director_0002")
        self.assertEqual(setup_job_key([receipt], True, 2), receipt[0])
        self.assertEqual(setup_job_key([receipt], False, 1), receipt[0])

    def test_duplicate_project_names_need_distinct_visible_scenes(self):
        from production.workers.mago_worker import identify_visible_project
        headings = {"current": ["1. Introduction", "2. Caldera"], "other": ["1. Introduction", "2. Outro"]}
        self.assertIsNone(identify_visible_project(headings, ["1. Introduction"]))
        self.assertEqual(identify_visible_project(headings, ["Mago", "2.  Caldera"]), "current")
        self.assertEqual(identify_visible_project(headings, ["2. Outro"]), "other")
        self.assertIsNone(identify_visible_project(headings, ["2. Caldera", "2. Outro"]))
        receipt = ("setup_director_0004", {"ok": False, "error": "Mago project title is ambiguous"})
        self.assertEqual(setup_job_key([receipt], True), "setup_director_0005")
        self.assertEqual(setup_job_key([receipt], False), receipt[0])

    def test_scene_editor_is_scoped_by_heading_even_without_generate_button(self):
        from types import SimpleNamespace
        from production.workers.mago_worker import Mago
        driver = Mago.__new__(Mago)
        snapshot = sample(PILOT / "mago_pilot_snapshot.json")["records"][0]
        driver.current = Mock(return_value=(None, None, json.loads(snapshot["state_json"]), None))
        tree = sample(PILOT / "qa/uia_20261122_025539.json")["tree"]
        # A disabled/hidden first-scene Generate button cannot shift the other panels.
        driver.window = Mock()
        driver.window.descendants.return_value = [
            SimpleNamespace(element_info=SimpleNamespace(control_type=row["type"]), window_text=lambda row=row: row["name"])
            for i, row in enumerate(tree)
            if not (i == 96 and row["name"].startswith("Generate"))
        ]
        panel = driver.scene_controls(1)
        self.assertEqual([e.window_text() for e in panel if e.element_info.control_type == "Spinner"], ["3,8", "4,2"])
        panel = driver.scene_controls(2)
        self.assertEqual([e.window_text() for e in panel if e.element_info.control_type == "Spinner"], ["4,7", "4,3"])
        self.assertEqual(setup_job_key([("setup_director_0003", {"ok": False, "error":
                         "Mago scene controls not in expected order"})], True), "setup_director_0004")

    def test_submit_from_script_without_touching_scenes(self):
        from production.workers.mago_worker import Mago
        driver = Mago.__new__(Mago)
        driver.script_submitted = Mock(return_value=False)
        driver.plans = Mock(return_value={})
        driver.tab = Mock()
        driver.click = Mock()
        editor, chat = Mock(), Mock()
        editor.rectangle.return_value.width.return_value = 900
        chat.rectangle.return_value.width.return_value = 400
        driver.elements = Mock(side_effect=lambda kind, label=None: [editor, chat] if kind == "Edit" else [])
        driver.find = Mock()
        driver.find.return_value.window_text.return_value = "16:9 Aspect ratio"
        driver.submit_script({"script": "Текст", "aspect": "16:9"})
        driver.tab.assert_called_once_with("Script")
        editor.iface_value.SetValue.assert_called_once_with("Текст")
        driver.click.assert_called_once_with("Button", r"Run production pipeline \(local\)")
        driver.script_submitted.return_value = True
        driver.click.reset_mock()
        driver.submit_script({"script": "Текст", "aspect": "16:9"})
        driver.click.assert_not_called()

    def test_mago_wait_knows_completed_failed_and_historical_plans(self):
        from production.workers.mago_worker import Mago
        driver = Mago.__new__(Mago)
        driver.plans = Mock(return_value={"old": {"status": "FAILED", "error": "old"},
                                          "current": {"status": "RUNNING"}})
        self.assertFalse(driver.check_plans("Render", {"old"}))
        driver.plans.return_value["current"]["status"] = "COMPLETED"
        self.assertTrue(driver.check_plans("Render", {"old"}))
        driver.plans.return_value["current"] = {"status": "FAILED", "error": "GPU exhausted"}
        with self.assertRaisesRegex(RuntimeError, "GPU exhausted"):
            driver.check_plans("Render", {"old"})

    def test_setup_navigates_from_home_via_director(self):
        from production.workers.mago_worker import Mago
        home = sample(PILOT / "mago_uia.json")[0]["tree"]
        dialog = sample(PILOT / "qa/uia_20261122_023950.json")["tree"]
        director = [{"type": "Button", "name": "Create project"}]
        driver = Mago.__new__(Mago)
        screen = home
        def elements(kind, name):
            return [item for item in screen if item["type"] == kind and item["name"] == name]
        def invoke(item):
            nonlocal screen
            screen = {"Mago Director": director, "Create project": dialog}[item["name"]]
        driver.elements = Mock(side_effect=elements)
        driver.invoke = Mock(side_effect=invoke)
        self.assertEqual(driver.local_project_button()["name"], "Create local project")
        self.assertEqual([call.args[0]["name"] for call in driver.invoke.call_args_list],
                         ["Mago Director", "Create project"])

    def test_setup_accepts_already_open_local_project_dialog(self):
        from production.workers.mago_worker import Mago
        driver = Mago.__new__(Mago)
        driver.elements = Mock(return_value=[object()])
        driver.invoke = Mock()
        self.assertIs(driver.local_project_button(), driver.elements.return_value[0])
        driver.invoke.assert_not_called()

    def test_setup_resumes_before_creation_without_replaying_unknown_jobs(self):
        legacy = ("setup", {"ok": False, "error": LEGACY_SETUP_NAVIGATION_ERROR})
        pending = ("setup_director_0001", None)
        done = ("setup_director_0001", {"ok": True})
        failed = ("setup_director_0001", {"ok": False, "retryable_before_create": True})
        self.assertEqual(setup_job_key([], False), "setup_director_0001")
        self.assertEqual(setup_job_key([legacy], False), "setup_director_0001")
        self.assertEqual(setup_job_key([legacy, pending], False), pending[0])
        self.assertEqual(setup_job_key([legacy, done], True), done[0])
        self.assertEqual(setup_job_key([legacy, failed], False), "setup_director_0002")
        self.assertEqual(setup_job_key([legacy, failed], True), failed[0])
        self.assertEqual(setup_job_key([("setup", {"ok": False, "error": "timeout"})], False), "setup")
        disabled = ("setup_director_0001", {"ok": False, "error":
                    "(-2147220992, None, (None, None, None, 0, None))"})
        self.assertEqual(setup_job_key([legacy, disabled], True), "setup_director_0002")

    def test_one_block_per_resume(self):
        source = PILOT / "qwen_001"
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name in ("script.json", "resolved_settings.json"):
                (root / name).write_bytes((source / name).read_bytes())
            endpoints = {"ollama": "", "comfy": ""}
            with patch.object(Pipeline, "run", side_effect=StageBlocked("disabled")) as worker, patch("builtins.print"):
                self.assertEqual(execute(root, False, endpoints=endpoints), 3)
                self.assertEqual(execute(root, False, resume=True, endpoints=endpoints), 3)
                self.assertEqual(worker.call_count, 2)
            self.assertEqual(sample(root / "status.json")["reason"], "disabled")

    def test_minute_plan_and_render_percent(self):
        schedule = shot_schedule("60s")
        self.assertEqual(sum(schedule), 60)
        self.assertTrue(all(5 <= span <= 15 for span in schedule))
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with patch("builtins.print"):
                Progress(root).report("render", "Рендер: завершено сцен", 5, 11)
            self.assertEqual(sample(root / "status.json")["percent"], 45)

    def test_olympus_reviewer_feedback_does_not_block(self):
        self.assertFalse(material_findings(review("creative", [0, 1]), 3))  # V1 dust vortex
        self.assertFalse(material_findings(review("minor_drift", [0, 1]), 3))  # V2 terrain
        self.assertFalse(material_findings(review("morphing", [0, 1]), 3, [.4, .6, .9], [.5]))
        self.assertFalse(material_findings(review("morphing", [0, 9]), 3))
        self.assertTrue(material_findings(review("morphing", [0, 1]), 3, [.1, .2, .4], [.5]))

    def test_only_confirmed_findings_trigger_retry_and_resume_uses_cache(self):
        script = Script.model_validate(sample(PILOT / "qwen_001/script.json"))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            scene = path / "scene.mp4"
            with patch("vision.contact_sheet"), patch("vision.inspect_sheet", side_effect=[
                review("morphing", [2, 3]), review("minor_drift", [2, 3])]) as vision:
                self.assertFalse(review_shot("", None, scene, script.shots[2], path, 5)["confirmed"])
                self.assertFalse(review_shot("", None, scene, script.shots[2], path, 5)["confirmed"])
                self.assertEqual(vision.call_count, 2)

    def test_asset_reference_is_used_on_third_attempt(self):
        from PIL import Image
        brief = VideoBrief.model_validate(sample(PILOT / "qwen_001/resolved_settings.json")["brief"])
        script = Script.model_validate(sample(PILOT / "qwen_001/script.json"))
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            pipeline = Pipeline(root, brief, script, {"ollama": "", "comfy": ""})
            try:
                # The pilot marks a difficult subject. It still gets two local attempts.
                asset = {"token": "caldera", "name": "Caldera", "description": "complex relief"}
                cast = {"assets": [asset], "shots": [{"tags": {"environments": ["caldera"]}}] * 3}
                paths = []
                for index in range(3):
                    image = root / str(index) / "asset.png"
                    image.parent.mkdir()
                    Image.new("RGB", (256, 256)).save(image)
                    paths.append(image)
                with patch.object(pipeline, "wait_gpu"), patch.object(pipeline, "reference", return_value=paths[-1]) as gen, \
                     patch.object(pipeline.worker, "upload_reference", return_value="already_uploaded.png"), \
                     patch.object(pipeline.worker, "call", side_effect=[{"path": p} for p in paths]) as worker, \
                     patch("autonomous.inspect_sheet", return_value=Review(score=5, findings=[])):
                    pipeline.prepare_assets(cast)
                    self.assertEqual([x.args[2].get("reference_only") for x in worker.call_args_list], [None, None, True])
                    self.assertEqual(gen.call_count, 1)
                    self.assertEqual(gen.call_args.args[-1], (paths[1],))
            finally:
                pipeline.close()

    def test_real_ffmpeg_mixes_and_checks_local_pilot(self):
        if not (HERE / "win32/ffmpeg.exe").exists() or not (PILOT / "mago_master_v2.mp4").exists():
            self.skipTest("local pilot media or ffmpeg unavailable")
        brief_data = sample(PILOT / "qwen_001/resolved_settings.json")["brief"]
        brief = VideoBrief.model_validate(brief_data)
        script = Script.model_validate(sample(PILOT / "qwen_001/script.json"))
        script.shots[0].screen_text = "ОЛИМП"
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            pipeline = Pipeline(root, brief, script, {"ollama": "", "comfy": ""})
            try:
                voice = root / "test_voice.wav"
                command([pipeline.ffmpeg, "-v", "error", "-f", "lavfi", "-i", "sine=frequency=310:duration=2",
                         "-af", "volume=2", voice])
                details = [{"id": shot.id, "duration": 15.5/3, "qa": {"confirmed": []}} for shot in script.shots]
                length, edges = timeline(pipeline, 15.5, details)
                self.assertEqual((length, edges[-1]), (15, 15))
                with patch.object(pipeline, "verify_speech", return_value={"status": "fixture"}):
                    result = pipeline.finish(PILOT / "mago_master_v2.mp4", PILOT / "music_v1.wav",
                                             {i: voice for i in (1, 2, 3)}, details)
                self.assertTrue(result["technical_pass"])
                self.assertEqual(result["frames"], 360)
                self.assertEqual(result["codex"]["imagegen_calls"], 0)
                self.assertTrue((root / "text_shot_01.png").exists())
            finally:
                pipeline.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from autonomous import HERE, PILOT, Pipeline, command, read
from codex_qa import ItemReview, review_batch
from adapters import StageBlocked
from imagegen_adapter import ImageGenAdapter
from mix_video import SpeechTooLong, speech_timeline
from models import Reference, Script, VideoBrief
from narration import revise
from state import Journal
from vision import Finding


class ProductionRevision(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.script = Script.model_validate(read(PILOT / "qwen_001/script.json"))
        raw = read(PILOT / "qwen_001/resolved_settings.json")["brief"]
        brief = VideoBrief.model_validate({**raw, "qa_backend": "codex", "cloud_qa_limit": 3})
        self.pipeline = Pipeline(self.root, brief, self.script, {"ollama": "", "comfy": ""})
        self.addCleanup(self.pipeline.close)

    def test_exact_reference_text_requires_a_matching_screen_label(self):
        from cli import clear_unspecified_reference_text

        references = [Reference(id="cube", role="ice", reason="Visual aid", exact_text="Cube description"),
                      Reference(id="label", role="label", reason="Scene label", exact_text="25 км")]
        first = self.script.shots[0].model_copy(update={"reference_ids": ["cube", "label"],
                                                       "screen_text": "25 км", "text_method": "programmatic"})
        scenario = self.script.model_copy(update={"references": references, "shots": [first]})
        corrected = clear_unspecified_reference_text(scenario)
        self.assertEqual([ref.exact_text for ref in corrected.references], ["", "25 км"])

    def test_asset_batch_retries_only_flagged_asset_with_changed_prompt(self):
        assets = [{"token": f"token_{i}", "name": f"Asset {i}", "prompt": "original"} for i in (1, 2)]
        cast = {"assets": assets, "shots": [{}] * len(self.script.shots)}
        actions = []

        def generate(_, key, payload):
            actions.append((key, payload))
            output = self.root / key / "asset.png"
            output.parent.mkdir()
            Image.new("RGB", (20, 20)).save(output)
            return {"path": output}

        def review(key, entries):
            actions.append((key, [item["id"] for item in entries]))
            return {item["id"]: ItemReview(id=item["id"], score=6 if item["id"] == "asset_001" else 9,
                    reason="Correct malformed shape", revised_prompt="Accurate silhouette " + key, findings=[])
                    for item in entries}

        ref = self.root / "ref.png"
        with patch.object(self.pipeline.worker, "call", side_effect=generate), \
             patch.object(self.pipeline, "record_asset_history"), \
             patch.object(self.pipeline, "reference", return_value=ref) as imagegen, \
             patch.object(self.pipeline.worker, "upload_reference", return_value="uploaded.png"), \
             patch.object(self.pipeline, "batch_review", side_effect=review):
            self.pipeline.prepare_assets(cast)
        self.assertEqual([key for key, _ in actions], ["asset_001_1", "asset_002_1", "assets_initial",
                          "asset_001_2", "assets_second", "asset_001_3"])
        self.assertEqual(actions[3][1]["prompt"], "Accurate silhouette assets_initial")
        self.assertEqual(actions[5][1]["reference"], "uploaded.png")
        self.assertEqual(imagegen.call_args.args[-1], (self.root / "asset_001_2/asset.png",))

    def test_asset_worker_reads_saved_prompt_before_generating(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from production.workers.mago_worker import Mago

        driver = Mago.__new__(Mago)
        driver.open_bound = Mock()
        driver.tab = Mock()
        item = {"token": "ice", "prompt": "Original", "selected_asset_id": "first"}
        driver.current = Mock(side_effect=lambda: (None, None, {"keys": [dict(item)]}, {}))
        editor = Mock()
        editor.element_info.control_type = "Edit"
        editor.window_text.side_effect = lambda: item["prompt"]
        def type_prompt(value, **options):
            if options.get("with_spaces"):
                item.update(prompt=value)
        driver.asset_controls = Mock(return_value=[editor])
        driver.make_visible = Mock()
        driver.asset_target = Mock()

        def generate(_):
            self.assertEqual(item["prompt"], "Corrected ice cube")
            item["selected_asset_id"] = "second"

        driver.invoke = Mock(side_effect=generate)
        source = self.root / "sample.png"
        Image.new("RGB", (20, 20)).save(source)
        driver.media = Mock(return_value=source)
        with patch.dict("sys.modules", {"pywinauto.keyboard": SimpleNamespace(send_keys=type_prompt)}):
            result = driver.asset({"token": "ice", "attempt": 2, "prompt": "Corrected ice cube"}, self.root)
        driver.asset_target.assert_called_once_with("ice", "Generate Local")
        self.assertEqual(result["committed_prompt"], "Corrected ice cube")

    def test_scene_batch_waits_for_all_first_takes_and_retries_only_major_defect(self):
        cast = {"shots": [{"timeline_id": shot.id} for shot in self.script.shots]}
        actions = []

        def render(index, binding, attempt, fix=""):
            actions.append((index, attempt, fix))
            folder = self.root / f"{index}_{attempt}"
            folder.mkdir()
            return {"asset_id": folder.name, "path": folder / "scene.mp4"}, 5, ()

        def review(key, entries):
            self.assertEqual(key, "scenes_initial")
            self.assertEqual(len(actions), len(self.script.shots))
            self.assertEqual(entries[1]["start_s"], self.script.shots[0].duration)
            defect = Finding(category="flicker", confidence=.95, severity="major", frames=[1, 2],
                             observation="Rock jumps in adjacent frames.", fix="Lock the camera mount.")
            distant = defect.model_copy(update={"frames": [0, 5]})
            return {entry["id"]: ItemReview(id=entry["id"], score=5, reason="Review", revised_prompt="",
                    findings=[defect] if index == 0 else [distant]) for index, entry in enumerate(entries)}

        with patch.object(self.pipeline, "render_take", side_effect=render), \
             patch.object(self.pipeline, "batch_review", side_effect=review), \
             patch.object(self.pipeline, "wait_gpu"), patch("autonomous.review_shot", return_value={"confirmed": []}):
            selected, _ = self.pipeline.render_batch(cast)
        self.assertEqual(actions[-1], (0, 2, "Lock the camera mount."))
        self.assertEqual(len(actions), len(self.script.shots) + 1)
        self.assertEqual(selected[0], "0_2")

    def test_narration_uses_cast_and_rewrites_only_overlong_lines(self):
        cast = {"shots": [{"cast_dialogue": [{"speaker": "NARRATOR", "line": "Черновик Mago"}]}] *
                len(self.script.shots)}
        shot = self.script.shots[0]
        current = {}
        from cli import save
        save(self.root / "shot_reviews.json", [{"id": shot.id, "qa": {"review": {"reason": "Visible icy rim"}}}])

        def reply(root, key, prompt, schema, endpoint):
            self.assertIn("Черновик Mago", prompt)
            self.assertIn(shot.narration, prompt)
            self.assertIn("Visible icy rim", prompt)
            chosen = [shot] if "timing" in key else self.script.shots
            return {"lines": [{"id": item.id, "narration": "Гора на Марсе", "pronunciation": "Гора на Марсе",
                               "delivery": "Бодро и ясно"} for item in chosen]}

        with patch("cli.qwen", side_effect=reply):
            current = revise(self.pipeline, cast)
            rewritten = revise(self.pipeline, cast, current, {
                1: {"measured_s": 9, "available_s": 5, "max_words": 5}
            })
        self.assertEqual(rewritten, current)
        self.assertTrue((self.root / "narration_final.txt").is_file())

    def test_codex_batch_resume_consumes_one_request(self):
        image = self.root / "asset.png"
        Image.new("RGB", (30, 30)).save(image)
        entries = [{"id": "asset_001", "path": image, "prompt": "Example"}]
        journal = Journal(self.root / "qa.sqlite")
        self.addCleanup(journal.db.close)
        payload = {"items": [{"id": "asset_001", "score": 8, "reason": "Good",
                              "revised_prompt": "", "findings": []}]}

        def response(args, **kwargs):
            Path(args[args.index("--output-last-message") + 1]).write_text(json.dumps(payload), encoding="utf-8")
            kwargs["stdout"].write(b'{"type":"turn.completed","usage":{"input_tokens":10}}\n')

        with patch("codex_qa.shutil.which", return_value="codex.cmd"), \
             patch("codex_qa.subprocess.run", side_effect=response) as invoked:
            for _ in range(2):
                result = review_batch(self.root, journal, 1, "low", "assets_initial", entries, None)
                self.assertEqual(result["asset_001"].score, 8)
        invoked.assert_called_once()

    def test_imagegen_successful_resume_keeps_reference_and_budget(self):
        adapter = ImageGenAdapter(self.root, self.pipeline.journal, 1)

        def response(args, **kwargs):
            folder = Path(args[args.index("-C") + 1])
            Image.new("RGB", (256, 256)).save(folder / "reference.png")
            from subprocess import CompletedProcess
            return CompletedProcess(args, 0, '{"type":"turn.completed","usage":{"input_tokens":17}}\n', '')

        with patch("imagegen_adapter.subprocess.run", side_effect=response) as invoked:
            reference = adapter.request("text_example", "Add exact lettering")
            self.assertEqual(adapter.request("text_example", "Add exact lettering"), reference)
            with self.assertRaises(StageBlocked):
                adapter.request("repair_other", "Repair the asset shape")
        invoked.assert_called_once()
        self.assertEqual(read(reference.with_name("manifest.json"))["usage"], {"input_tokens": 17})

    def test_imagegen_resumes_from_exact_session_with_forward_slashes(self):
        from state import digest

        journal = self.pipeline.journal
        key, prompt = "repair_asset_001", "Repair the background"
        session = "01a20375-8d02-7e81-8a9f-a3352729778d"
        payload = {"prompt": prompt, "input_hashes": []}
        row = journal.intent(key, 1, "imagegen", payload)
        self.assertEqual(row["input_hash"], digest(payload))
        journal.update(key, 1, "imagegen", state="unknown", external_id=session)
        generated = self.root / ".codex" / "generated_images" / session / "exec-example.png"
        generated.parent.mkdir(parents=True)
        Image.new("RGB", (256, 256)).save(generated)
        folder = self.root / "imagegen" / key
        folder.mkdir(parents=True)
        events = [
            {"type": "item.completed", "item": {"type": "agent_message", "text": f"[image]({generated.as_posix()})"}},
            {"type": "turn.completed", "usage": {"input_tokens": 13}},
        ]
        (folder / "events.jsonl").write_text("\n".join(map(json.dumps, events)), encoding="utf-8")
        with patch("imagegen_adapter.Path.home", return_value=self.root), \
             patch("imagegen_adapter.subprocess.run") as invoked:
            recovered = ImageGenAdapter(self.root, journal, 1).request(key, prompt)
        invoked.assert_not_called()
        self.assertEqual(recovered.read_bytes(), generated.read_bytes())

    def test_ffmpeg_speech_fit_has_hard_ceiling_and_reports_overflow(self):
        ffmpeg = HERE / "win32/ffmpeg.exe"
        if not ffmpeg.is_file():
            self.skipTest("FFmpeg unavailable")
        audio, mixed = self.root / "voice.wav", self.root / "mixed.wav"
        command([ffmpeg, "-v", "error", "-f", "lavfi", "-i", "sine=frequency=370:duration=2.3", audio])
        segments = speech_timeline(ffmpeg, mixed, {1: audio}, [0, 2.1])
        self.assertGreater(segments[0]["tempo"], 1.15)
        self.assertLessEqual(segments[0]["tempo"], 1.25)
        with self.assertRaises(SpeechTooLong) as raised:
            speech_timeline(ffmpeg, mixed, {1: audio}, [0, 1.6])
        self.assertIn(1, raised.exception.measurements)

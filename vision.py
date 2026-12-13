"""Structured local vision. A low score alone cannot trigger a video retry."""
from __future__ import annotations

import base64
import json
import subprocess
from pathlib import Path
from typing import Literal

from PIL import Image, ImageDraw
from pydantic import BaseModel, Field, ValidationError

from adapters import request

REGRESSION_NOTES = (
    "Olympus scene 3 v1: a sand vortex was a mild creative/logic issue, not a blocking artifact. "
    "Olympus scene 3 v2: the reviewer accepted the shot, including subtle landscape drift. "
    "A deliberate cut, camera reveal, parallax, lighting change or subtle generative drift is not a defect. "
    "Use flicker for obvious unintended frame-to-frame camera shake, distinguished from a smooth move; "
    "do not infer shake when the evidence is only widely spaced keyframes."
)


class Finding(BaseModel):
    category: Literal["technical", "morphing", "flicker", "object_error", "wrong_text",
                      "minor_drift", "intentional_cut", "creative", "uncertain"]
    severity: Literal["minor", "major"]
    confidence: float = Field(ge=0, le=1)
    frames: list[int]
    observation: str
    fix: str


class Review(BaseModel):
    score: int = Field(ge=1, le=10)
    findings: list[Finding]


def material_findings(review: Review, frame_count: int, times=(), cuts=()) -> list[Finding]:
    return [
        finding for finding in review.findings
        if finding.category in {"technical", "morphing", "flicker", "object_error", "wrong_text"}
        and finding.severity == "major" and finding.confidence >= .85
        and len(set(finding.frames)) >= 2
        and all(0 <= frame < frame_count for frame in finding.frames)
        and bool(finding.observation.strip())
        and (not cuts or not any(min(times[f] for f in finding.frames) < cut <=
                                 max(times[f] for f in finding.frames) for cut in cuts))
    ]


def inspect_sheet(endpoint, sheet, instruction, target, phase="overview"):
    prompt = (
        "Review the supplied indexed frames. " + REGRESSION_NOTES +
        " Only report major defects that are obvious at normal playback in this take. "
        "Identify frame numbers in the sheet, do not speculate about mesh, hidden frames or machine state. "
        "If evidence is insufficient use uncertain. Return only structured JSON, with at most two "
        "findings and one short sentence each for observation and fix. "
        f"Phase: {phase}. Intended visual: {target}. {instruction}"
    )
    payload = {
        "model": "qwen3.8:27b-q4_K_M", "stream": False, "think": False, "keep_alive": 0,
        "format": Review.model_json_schema(),
        "options": {"num_ctx": 8192, "num_predict": 1400, "temperature": 0},
        "messages": [{"role": "user", "content": prompt,
                      "images": [base64.b64encode(Path(sheet).read_bytes()).decode("ascii")]}],
    }
    sheet = Path(sheet)
    for attempt in (1, 2):
        for number in range(1, 1000):
            log = sheet.with_name(f"{sheet.stem}_{phase}_response_{number:03d}.json")
            if not log.exists():
                break
        response = request(endpoint, "/api/chat", payload, timeout=300)
        with log.open("x", encoding="utf-8") as stream:
            json.dump(response, stream, ensure_ascii=False, indent=2)
        try:
            return Review.model_validate_json(response["message"]["content"])
        except ValidationError:
            if attempt == 2:
                raise
            payload["messages"][0]["content"] = prompt + " Report only the single clearest finding."


def contact_sheet(ffmpeg, video, times, path):
    sheet = Image.new("RGB", (960, ((len(times) + 2) // 3) * 204), "#15151a")
    draw = ImageDraw.Draw(sheet)
    for index, t in enumerate(times):
        data = subprocess.run([
            ffmpeg, "-v", "error", "-ss", f"{t:.3f}", "-i", str(video), "-frames:v", "1",
            "-vf", "scale=320:180:force_original_aspect_ratio=decrease,pad=320:180:(ow-iw)/2:(oh-ih)/2",
            "-f", "image2pipe", "-vcodec", "mjpeg", "-",
        ], capture_output=True, check=True, timeout=30).stdout
        from io import BytesIO
        with Image.open(BytesIO(data)) as frame:
            x, y = 320 * (index % 3), 204 * (index // 3)
            sheet.paste(frame, (x, y))
            draw.text((x + 6, y + 183), f"Frame {index} | {t:.2f}s", fill="white")
    sheet.save(path, quality=86)


def review_shot(endpoint, ffmpeg, video, shot, folder, duration, cuts=()):
    folder.mkdir(parents=True, exist_ok=True)
    tag = Path(video).stem
    audit = folder / f"{tag}_review.json"
    if audit.exists():
        return json.loads(audit.read_text(encoding="utf-8"))
    times = [duration * i / 10 for i in range(1, 10)]
    target = f"{shot.subject}. {shot.action_start} → {shot.action_end}. Camera: {shot.camera}. {shot.continuity}"
    overview = folder / f"{tag}_overview.jpg"
    contact_sheet(ffmpeg, video, times, overview)
    intentional = f" Intentional internal edits occur at: {', '.join(map(str, cuts))} s." if cuts else ""
    first = inspect_sheet(endpoint, overview, "Do not compare frame pairs across an intentional cut." + intentional, target)
    candidates = material_findings(first, len(times), times, cuts)
    confirmed = []
    second = None
    if candidates:
        finding = candidates[0]
        # Verify the claimed defect near its evidence within this shot. Do not pass the
        # first review's verdict, so the second pass can disagree independently.
        focus = times[sorted(set(finding.frames))[len(set(finding.frames)) // 2]]
        dense = sorted({round(max(.03, min(duration - .06, focus + i * .12)), 3) for i in range(-4, 5)})
        detail_sheet = folder / f"{tag}_detail.jpg"
        contact_sheet(ffmpeg, video, dense, detail_sheet)
        second = inspect_sheet(endpoint, detail_sheet, "Inspect this close temporal sample independently." + intentional, target, "detail")
        confirmed = [
            item.model_dump() for item in material_findings(second, len(dense), dense, cuts)
            if item.category in {candidate.category for candidate in candidates}
            and any(frame + 1 in item.frames for frame in item.frames)
        ]
    result = {"score_advisory": first.score, "overview": first.model_dump(),
              "detail": second.model_dump() if second else None, "confirmed": confirmed}
    temp = audit.with_suffix(".tmp")
    temp.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(audit)
    return result

"""Use the Mago cut as video master. All sound and type stay local."""
from __future__ import annotations

import json
import math
import re
import subprocess
import wave
from array import array
from fractions import Fraction
from pathlib import Path

from PIL import Image

from adapters import StageBlocked
from autonomous import command, draw_caption
from remote_worker import sha

HZ = 48000


def timeline(pipeline, media_seconds, scenes):
    total = round(pipeline.duration * pipeline.brief.fps)
    requested = total / pipeline.brief.fps
    if abs(media_seconds - requested) > max(.4, requested * .10):
        raise StageBlocked(f"Длина мастера Mago {media_seconds:.2f} с существенно отличается от плана {requested:.2f} с")
    source = sum(x["duration"] for x in scenes)
    if abs(source - media_seconds) > max(.5, media_seconds * .05):
        raise StageBlocked("Длительности отдельных дублей не совпадают с экспортом Mago")
    position = 0.0
    bounds = [0]
    for scene in scenes:
        position += scene["duration"]
        bounds.append(round(total * position / source))
    bounds[-1] = total
    if any(a >= b for a, b in zip(bounds, bounds[1:])):
        raise StageBlocked("Mago: найден пустой интервал сцены")
    return requested, [value / pipeline.brief.fps for value in bounds]


class SpeechTooLong(StageBlocked):
    def __init__(self, measurements, max_tempo=1.25):
        self.measurements = measurements
        indices = ", ".join(map(str, measurements))
        super().__init__(f"Речь не помещается без обрезки при темпе до {max_tempo}. Сцены: {indices}")


def speech_timeline(ff, destination, narration, edges, max_tempo=1.25):
    chunks = []
    overflow = {}
    samples = bytearray(round(edges[-1] * HZ) * 2)
    for index, source in narration.items():
        # A shot-relative voice segment makes the duration measurable without guessing
        # word timestamps from a single long recording.
        start_s, end_s = edges[index - 1:index + 1]
        start = round((start_s + .09) * HZ)
        limit = round((end_s - .08) * HZ) - start
        args = [ff, "-v", "error", "-i", source, "-ac", "1", "-ar", HZ]
        result = command([*args, "-f", "s16le", "-"])
        raw = result.stdout
        speed = 1.0
        if not raw:
            raise StageBlocked(f"Drama 3 вернула пустую сцену {index}")
        shortened = 0
        if len(raw) // 2 > limit:
            silence = command([ff, "-hide_banner", "-nostdin", "-i", source, "-af",
                               "silencedetect=n=-42dB:d=0.32", "-f", "null", "-"])
            boundaries = re.findall(r"silence_start: ([\d.]+).*?silence_end: ([\d.]+)",
                                    silence.stderr.decode("utf-8", "replace"), re.DOTALL)
            edits = []
            for left, right in boundaries:
                begin = round((float(left) + .09) * HZ)
                end = min(len(raw) // 2, round((float(right) - .09) * HZ))
                if end > begin:
                    edits.append((begin, end))
            for begin, end in reversed(edits):
                raw = raw[:begin * 2] + raw[end * 2:]
                shortened += end - begin
        if len(raw) // 2 > limit:
            measured = (len(raw) // 2) / HZ
            speed = min(max_tempo, (len(raw) // 2) / limit * 1.015)
            if measured <= max_tempo * limit / HZ:
                raw = subprocess.run([str(ff), "-v", "error", "-f", "s16le", "-ac", "1",
                                      "-ar", str(HZ), "-i", "-", "-af", f"atempo={speed:.6f}",
                                      "-f", "s16le", "-"], input=raw, capture_output=True,
                                     check=True, timeout=120).stdout
        if len(raw) // 2 > limit:
            overflow[index] = {"measured_s": measured, "available_s": limit / HZ}
            continue
        samples[start*2:start*2+len(raw)] = raw
        chunks.append({"scene": index, "start_s": start/HZ, "end_s": (start+len(raw)/2)/HZ,
                       "tempo": speed, "silence_shortened_s": shortened/HZ})
    if overflow:
        raise SpeechTooLong(overflow, max_tempo)
    with wave.open(str(destination), "wb") as stream:
        stream.setparams((1, 2, HZ, 0, "NONE", "not compressed"))
        stream.writeframes(samples)
    return chunks


def loudness(ff, source):
    result = command([ff, "-hide_banner", "-nostdin", "-i", source, "-af",
                      "loudnorm=I=-16:TP=-1.9:LRA=11:print_format=json", "-vn", "-f", "null", "-"])
    log = result.stderr.decode("utf-8", "replace")
    matches = re.findall(r"\{[^{}]+\}", log, re.DOTALL)
    if not matches:
        raise StageBlocked("FFmpeg не вернул измерение LUFS")
    levels = json.loads(matches[-1])
    if not all(math.isfinite(float(levels[k])) for k in ("input_i", "input_tp", "input_lra", "input_thresh", "target_offset")):
        raise StageBlocked("Измерение звука пустое или неполное")
    return levels


def music_under_speech(ff, voice, bed, baseline, segments):
    def samples(path):
        return array("f", command([ff, "-v", "error", "-i", path, "-ac", "1", "-ar", HZ,
                                   "-f", "f32le", "-"]).stdout)

    spoken, music, unducked = samples(voice), samples(bed), samples(baseline)
    report = []
    window = HZ // 20
    for segment in segments:
        lo, hi = (round(segment[tag] * HZ) for tag in ("start_s", "end_s"))
        speech_energy = music_energy = baseline_energy = 0.0
        count = 0
        for start in range(lo, min(hi, len(music)), window):
            stop = min(start + window, hi, len(music))
            speech_power = math.fsum(value * value for value in spoken[start:stop])
            if speech_power <= (stop - start) * 10 ** (-42 / 10):
                continue
            count += stop - start
            speech_energy += speech_power
            music_energy += math.fsum(value * value for value in music[start:stop])
            baseline_energy += math.fsum(value * value for value in unducked[start:stop])
        report.append({"scene": segment["scene"], "active_s": count / HZ,
                       "post_duck_music_relative_db": round(10 * math.log10(music_energy / speech_energy), 2)
                       if music_energy and speech_energy else None,
                       "duck_db": round(10 * math.log10(music_energy / baseline_energy), 2)
                       if music_energy and baseline_energy else None})
    return report


def prepare_music(ff, source, audio, duration):
    raw = command([ff, "-v", "error", "-i", source, "-ac", "1", "-ar", HZ,
                   "-f", "f32le", "-"]).stdout
    samples = array("f", raw)
    levels = [math.fsum(value * value for value in samples[i:i + HZ]) / HZ
              for i in range(0, len(samples), HZ)]
    peak = max(levels, default=0.0)
    audible_seconds = max((i + 1 for i, level in enumerate(levels) if level >= peak / 1000 and peak), default=0)
    if audible_seconds >= duration - 1.5 or audible_seconds < 4:
        return source, None
    fade = .4
    count = math.ceil((duration - fade) / (audible_seconds - fade))
    parts = "".join(f"[part{i}]" for i in range(count))
    graph = [f"[0:a]atrim=end={audible_seconds},asetpts=PTS-STARTPTS,asplit={count}{parts}"]
    previous = "part0"
    for i in range(1, count):
        name = f"loop{i}"
        graph.append(f"[{previous}][part{i}]acrossfade=d={fade}:c1=tri:c2=tri[{name}]")
        previous = name
    bed = audio / "music_prepared.wav"
    command([ff, "-v", "error", "-y", "-i", source, "-filter_complex", ";".join(graph),
             "-map", f"[{previous}]", "-t", duration, "-c:a", "pcm_f32le", bed])
    return bed, {"original_audible_seconds": audible_seconds, "repetitions": count, "crossfade_s": fade}


def assemble(pipeline, master, music, narration, details):
    root, brief, ff = pipeline.root, pipeline.brief, pipeline.ffmpeg
    media_seconds = float(pipeline.media_info(master)["format"]["duration"])
    duration, edges = timeline(pipeline, media_seconds, details)
    audio = root / "audio"
    audio.mkdir(exist_ok=True)
    voice = audio / "narration.wav"
    premix = audio / "premix.wav"
    ducked = audio / "music_ducked.wav"
    unducked = audio / "music_unducked.wav"
    mix = audio / "mix.wav"
    segments = speech_timeline(ff, voice, narration, edges, 1.5 if brief.speech_format == "clean_v1" else 1.25)
    music, bed_preparation = prepare_music(ff, music, audio, duration) if brief.speech_format == "clean_v1" else (music, None)
    fade = min(1.2, duration / 6)
    graph = (f"[0:a]volume=0.16,apad,afade=t=in:d=0.4,afade=t=out:st={duration-fade}:d={fade},"
             "asplit=2[music][original_bed];"
             "[1:a]asplit=2[side][dry];[music][side]sidechaincompress=threshold=0.025:ratio=6:attack=10:release=300,"
             "asplit=2[duck][duck_meter];"
             "[dry][duck]amix=inputs=2:duration=first:normalize=0:dropout_transition=0[mix]")
    command([ff, "-v", "error", "-nostdin", "-y", "-i", music, "-i", voice, "-filter_complex", graph,
             "-map", "[mix]", "-t", duration, "-ar", HZ, "-c:a", "pcm_f32le", premix,
             "-map", "[duck_meter]", "-t", duration, "-ar", HZ, "-c:a", "pcm_f32le", ducked,
             "-map", "[original_bed]", "-t", duration, "-ar", HZ, "-c:a", "pcm_f32le", unducked])
    levels = loudness(ff, premix)
    normalize = ("loudnorm=I=-16:TP=-1.9:LRA=11:measured_I={input_i}:measured_TP={input_tp}:"
                 "measured_LRA={input_lra}:measured_thresh={input_thresh}:offset={target_offset}:linear=true").format(**levels)
    command([ff, "-v", "error", "-nostdin", "-y", "-i", premix, "-af", normalize, "-ar", HZ, "-c:a", "pcm_s24le", mix])
    level_corrections = []
    for _ in range(3):
        measured = loudness(ff, mix)
        adjustment = -16 - float(measured["input_i"])
        if abs(adjustment) <= .45 and float(measured["input_tp"]) <= -1.75:
            break
        corrected = audio / "mix_corrected.wav"
        # Oversample the limiter to leave room for intersample and AAC peaks.
        correction = (f"volume={adjustment:.2f}dB,aresample=192000,"
                      "alimiter=limit=0.794328:attack=5:release=50:level=0:latency=1,aresample=48000")
        command([ff, "-v", "error", "-nostdin", "-y", "-i", mix, "-af", correction,
                 "-c:a", "pcm_s24le", corrected])
        corrected.replace(mix)
        level_corrections.append({"input_i": measured["input_i"], "input_tp": measured["input_tp"],
                                  "gain_db": adjustment})
    part = root / "unverified.mp4"
    out = root / "video.mp4"
    base = (f"[0:v]setpts=(PTS-STARTPTS)*{duration/media_seconds:.9f},"
            f"scale={brief.width}:{brief.height}:force_original_aspect_ratio=decrease,"
            f"pad={brief.width}:{brief.height}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={brief.fps},"
            f"tpad=stop_mode=clone:stop_duration=0.25,trim=duration={duration}[base]")
    inputs = []
    filters = [base]
    last = "base"
    for idx, shot in enumerate(pipeline.script.shots):
        if not shot.screen_text:
            continue
        overlay = root / f"text_{shot.id}.png"
        canvas = Image.new("RGBA", (brief.width, brief.height), (0,0,0,0))
        draw_caption(canvas, shot.screen_text, transparent=True)
        canvas.save(overlay)
        inputs.extend(["-i", overlay])
        track = 1 + len(inputs)//2
        name = f"sub{track}"
        # The PNG's only frame is repeated by overlay under FFmpeg's default framesync.
        filters.append(f"[{last}][{track}:v]overlay=enable='gte(t,{edges[idx]:.6f})*lt(t,{edges[idx+1]:.6f})'[{name}]")
        last = name
    command([ff, "-v", "error", "-nostdin", "-y", "-i", master, "-i", mix, *inputs,
             "-filter_complex", ";".join(filters), "-map", f"[{last}]", "-map", "1:a:0",
             "-c:v", "libx264", "-preset", "medium", "-crf", 18, "-pix_fmt", "yuv420p",
             "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709",
             "-c:a", "aac", "-b:a", "256k", "-ar", HZ, "-movflags", "+faststart",
             "-t", duration, "-map_metadata", "-1", part])
    command([ff, "-v", "error", "-xerror", "-i", part, "-f", "null", "-"])
    result = pipeline.media_info(part)
    streams = {stream["codec_type"]: stream for stream in result["streams"]}
    expected_frames = round(duration * brief.fps)
    if (set(streams) != {"video", "audio"} or int(streams["video"]["nb_frames"]) != expected_frames
            or any(abs(float(info["duration"]) - duration) > 1 / brief.fps + .002 for info in streams.values())):
        raise StageBlocked("Финальный MP4 не прошёл проверку длительности, числа кадров или дорожек")
    probe = json.loads(command([pipeline.ffprobe, "-v", "error", "-select_streams", "v:0",
                                "-show_frames", "-show_entries", "frame=best_effort_timestamp",
                                "-of", "json", part]).stdout)
    timestamps = [int(frame["best_effort_timestamp"]) for frame in probe["frames"]]
    time_base = Fraction(streams["video"]["time_base"])
    if len(timestamps) != expected_frames or any(
        abs(stamp * time_base - Fraction(index, brief.fps)) > time_base
        for index, stamp in enumerate(timestamps)
    ):
        raise StageBlocked("Финальный MP4 содержит разрыв или смещение PTS видео")
    probe = json.loads(command([pipeline.ffprobe, "-v", "error", "-select_streams", "a:0",
                                "-show_packets", "-show_entries", "packet=pts,duration",
                                "-of", "json", part]).stdout)
    packets = [(int(packet["pts"]), int(packet["duration"])) for packet in probe["packets"]]
    audio_time_base = Fraction(streams["audio"]["time_base"])
    if (not packets or packets[0][0] > 0
            or any(start + length != following for (start, length), (following, _) in zip(packets, packets[1:]))
            or abs(sum(packets[-1]) * audio_time_base - Fraction(expected_frames, brief.fps)) > audio_time_base):
        raise StageBlocked("Финальный MP4 содержит разрыв или смещение временных меток аудио")
    final_loudness = loudness(ff, part)
    if abs(float(final_loudness["input_i"]) + 16) > .9 or float(final_loudness["input_tp"]) > -1.5:
        raise StageBlocked("Финальный аудиомикс не прошёл проверку громкости")
    part.replace(out)
    return {"file": str(out), "sha256": sha(out), "technical_pass": True, "duration": duration,
            "frames": expected_frames, "video_pts_contiguous": True, "audio_pts_contiguous": True, "decoded": True,
            "assembly": "Mago Timeline" if brief.assembly == "mago" else "ComfyUI / FFmpeg", "qa": details, "speech": segments,
            "audio_loudness": final_loudness, "audio_level_corrections": level_corrections,
            "music_under_speech": music_under_speech(ff, voice, ducked, unducked, segments),
            "music_preparation": bed_preparation,
            "remaining_warnings": [x["id"] for x in details if x["qa"]["confirmed"] or x["qa"].get("status")]}

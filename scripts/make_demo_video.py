"""Records the narrated demo video (about 55 seconds) from the live frontend.

What it does, in order:
  1. Turns each voiceover line into speech (Microsoft's online voices, via edge-tts).
  2. Measures every line, so each scene stays on screen exactly as long as its line plus a short pause.
  3. Opens the frontend in video mode (Chrome, invisible), which runs both invoices through the real pipeline.
  4. Plays the scenes on that schedule while capturing every painted frame.
  5. Joins the frames and the voice into data/demo_video/demo_<voice>.mp4.

Needs the backend on :8000, the frontend on :3100, Google Chrome, and:
    pip install edge-tts playwright imageio-ffmpeg

Usage:
    python -m scripts.make_demo_video                       # default voice
    python -m scripts.make_demo_video --voice en-US-AvaMultilingualNeural
    python -m scripts.make_demo_video --samples             # only the intro line in a few voices, to choose one
"""

import argparse
import asyncio
import base64
import hashlib
import shutil
import subprocess
import time
import wave
from pathlib import Path

import edge_tts
import imageio_ffmpeg
from playwright.async_api import async_playwright

OUT = Path("data/demo_video")
FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()
FRONTEND = "http://localhost:3100/?video=clean_auto,price_issue"

RATE = 24000  # edge-tts speaks at 24 kHz; everything is mixed as 16-bit mono at this rate
BYTES_PER_MS = RATE * 2 // 1000

LEAD_MS = 250  # silence at the start of each scene, so the picture changes just before the voice
GAP_MS = 300  # pause between two lines inside one scene
TAIL_MS = 450  # pause after the last line of a scene
SPEECH_RATE = "+5%"  # a touch quicker than the default, still calm
SILENCE_LEVEL = 400  # samples quieter than this (out of 32767) count as silence when trimming
EDGE_KEEP_MS = 60  # keep a little room before the first and after the last sound of a line
VIEWPORT = {"width": 1920, "height": 1080}
# Chrome's frame capture ignores device scale, so render at full 1080p and enlarge the page with CSS zoom instead,
# keeping the same layout as a 1280x720 window. The dev-mode "N" badge is hidden as well.
ZOOM = 1.5
PAGE_STYLE = f"body {{ zoom: {ZOOM}; }} main.h-dvh {{ height: calc(100dvh / {ZOOM}); }} nextjs-portal {{ display: none !important; }}"

DEFAULT_VOICE = "en-US-AndrewMultilingualNeural"
SAMPLE_VOICES = [
    "en-US-AndrewMultilingualNeural",
    "en-US-BrianMultilingualNeural",
    "en-US-AvaMultilingualNeural",
    "en-US-EmmaMultilingualNeural",
]

INTRO = (
    "Checking supplier invoices manually takes an employee around ten minutes each. "
    "This system does it in under 5 seconds: AI reads and understands the invoice, "
    "the company's own rules check the money, and every step is recorded."
)
# The intro screen reveals one item when the voice reaches each of these words, in this order.
INTRO_CUE_WORDS = ["This", "AI", "company's", "every"]
INTRO_TAIL_MS = 400

# (scenario, first scene shown, [(scene, [lines], extra hold ms)])
RUNS = [
    ("clean_auto", "extract", [
        ("extract", ["First, AI reads the invoice and picks out the key details."], 0),
        ("resolve_vendor", ["It confirms this is a supplier we know."], 0),
        ("validate", ["Then it checks the invoice against our order and the delivery.", "Everything matches."], 0),
        ("gl_code", ["AI picks the right account, based on past bookings."], 0),
        ("approval", ["The amount is under the approval limit, so no manager is needed."], 0),
        ("post", ["And it's booked straight into SAP."], 0),
        ("result", ["No person involved."], 1200),  # time to see the time and cost comparison
    ]),
    ("price_issue", "validate", [
        ("validate", ["Now, an invoice with a problem.", "The supplier charged more than the agreed price, so the check fails."], 300),
        ("explain", ["AI writes a clear note explaining exactly what's wrong."], 900),  # the note is still typing
        ("result", ["Held for review, with the problem already explained."], 1200),
    ]),
]


# ---------- voice ----------

async def speak(text: str, voice: str, folder: Path) -> tuple[bytes, list[tuple[str, int]]]:
    """Returns the line as raw 16-bit mono PCM plus (word, start ms) pairs. Cached per voice and text."""
    folder.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha1(f"{voice}|{SPEECH_RATE}|{text}".encode()).hexdigest()[:16]
    mp3, words_file = folder / f"{key}.mp3", folder / f"{key}.words"
    if not mp3.exists():
        for attempt in range(1, 5):  # the free voice service sometimes returns nothing; just ask again
            words, audio = [], bytearray()
            try:
                async for chunk in edge_tts.Communicate(text, voice, rate=SPEECH_RATE, boundary="WordBoundary").stream():
                    if chunk["type"] == "audio":
                        audio += chunk["data"]
                    elif chunk["type"] == "WordBoundary":
                        words.append(f"{chunk['text']}\t{chunk['offset'] // 10_000}")  # offset is in 100 ns units
            except edge_tts.exceptions.NoAudioReceived:
                pass
            if audio:
                break
            print(f"  no audio for {text[:40]!r}, retry {attempt}")
            await asyncio.sleep(2 * attempt)
        if not audio:
            raise RuntimeError(f"No audio came back for: {text}")
        mp3.write_bytes(audio)
        words_file.write_text("\n".join(words), encoding="utf-8")
    pcm = subprocess.run(
        [FFMPEG, "-v", "error", "-i", str(mp3), "-f", "s16le", "-ac", "1", "-ar", str(RATE), "-"],
        capture_output=True, check=True,
    ).stdout
    words = [(w, int(ms)) for w, ms in (line.split("\t") for line in words_file.read_text(encoding="utf-8").splitlines())]
    # The service pads each line with silence; cut it so the pauses are only the ones chosen above.
    samples = memoryview(pcm).cast("h")
    loud = [i for i in range(0, len(samples), 48) if abs(samples[i]) > SILENCE_LEVEL]
    if loud:
        first = max(0, loud[0] - EDGE_KEEP_MS * RATE // 1000)
        last = min(len(samples), loud[-1] + EDGE_KEEP_MS * RATE // 1000)
        pcm = pcm[first * 2:last * 2]
        words = [(w, ms - first * 1000 // RATE) for w, ms in words]
    return pcm, words


def length_ms(pcm: bytes) -> int:
    return len(pcm) // BYTES_PER_MS


async def build_voiceover(voice: str):
    """Returns (timeline for the page, [(start ms, pcm)], total ms)."""
    cache = OUT / "tts" / voice
    clips: list[tuple[int, bytes]] = []

    intro_pcm, intro_words = await speak(INTRO, voice, cache)
    cues, search_from = [], 0
    for cue in INTRO_CUE_WORDS:
        index = next(i for i in range(search_from, len(intro_words)) if intro_words[i][0] == cue)
        cues.append(LEAD_MS + intro_words[index][1])
        search_from = index + 1
    clips.append((LEAD_MS, intro_pcm))
    intro_ms = LEAD_MS + length_ms(intro_pcm) + INTRO_TAIL_MS

    clock = intro_ms
    runs = []
    for scenario, first_scene, scenes in RUNS:
        durations = {}
        for scene, lines, extra in scenes:
            at = clock + LEAD_MS
            for i, line in enumerate(lines):
                pcm, _ = await speak(line, voice, cache)
                clips.append((at, pcm))
                at += length_ms(pcm) + (GAP_MS if i < len(lines) - 1 else 0)
            durations[scene] = at + TAIL_MS + extra - clock
            clock += durations[scene]
        runs.append({"scenario": scenario, "firstScene": first_scene, "durations": durations})

    timeline = {"introMs": intro_ms, "introCues": cues, "runs": runs}
    return timeline, clips, clock


def write_audio(clips: list[tuple[int, bytes]], total_ms: int, path: Path) -> None:
    track = bytearray(total_ms * BYTES_PER_MS)
    for start_ms, pcm in clips:
        offset = start_ms * BYTES_PER_MS
        if offset + len(pcm) > len(track):
            raise RuntimeError("A voice line runs past the end of the video")
        track[offset:offset + len(pcm)] = pcm
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(RATE)
        out.writeframes(bytes(track))


# ---------- picture ----------

async def record(timeline: dict, total_ms: int, frames_dir: Path) -> tuple[list[tuple[float, Path]], float]:
    """Plays the timeline in the page and captures every frame. Returns (frames with times in s, start time in s)."""
    shutil.rmtree(frames_dir, ignore_errors=True)
    frames_dir.mkdir(parents=True)
    frames: list[tuple[float, Path]] = []

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(channel="chrome", headless=True)
        context = await browser.new_context(viewport=VIEWPORT, color_scheme="light")
        page = await context.new_page()
        await page.goto(FRONTEND)
        await page.add_style_tag(content=PAGE_STYLE)
        print("Running both invoices through the pipeline...")
        await page.wait_for_function("window.__demo && (window.__demo.ready || window.__demo.error)", timeout=180_000)
        demo = await page.evaluate("({ error: window.__demo.error, nodes: window.__demo.nodes })")
        if demo["error"]:
            raise RuntimeError(f"Video mode failed: {demo['error']}")
        for run in timeline["runs"]:
            went_through = set(demo["nodes"][run["scenario"]]) | {"result"}
            missing = set(run["durations"]) - went_through
            if missing:
                raise RuntimeError(f"{run['scenario']} did not go through {missing}; it went {demo['nodes'][run['scenario']]}")
        print("Routing as expected:", demo["nodes"])

        cdp = await context.new_cdp_session(page)

        async def on_frame(event):
            path = frames_dir / f"{len(frames):05d}.jpg"
            path.write_bytes(base64.b64decode(event["data"]))
            frames.append((event["metadata"]["timestamp"], path))
            await cdp.send("Page.screencastFrameAck", {"sessionId": event["sessionId"]})

        cdp.on("Page.screencastFrame", on_frame)
        await cdp.send("Page.startScreencast", {"format": "jpeg", "quality": 92, "maxWidth": VIEWPORT["width"], "maxHeight": VIEWPORT["height"]})
        await asyncio.sleep(1)  # make sure a first frame exists before the video starts
        started_ms = await page.evaluate("t => window.__demo.start(t)", timeline)
        print(f"Recording {total_ms / 1000:.1f} s...")
        await asyncio.sleep(total_ms / 1000 + 1)
        await cdp.send("Page.stopScreencast")
        await browser.close()
    return frames, started_ms / 1000


def write_video(frames, started: float, total_ms: int, audio: Path, out: Path, work: Path) -> None:
    end = started + total_ms / 1000
    # The last frame painted before the start becomes the first picture; later frames follow at their real times.
    before = [f for f in frames if f[0] <= started]
    timed = ([(started, before[-1][1])] if before else []) + [f for f in frames if started < f[0] < end]
    if not timed:
        raise RuntimeError("No frames were captured")
    lines = []
    for (at, path), nxt in zip(timed, timed[1:] + [(end, None)]):
        lines += [f"file '{path.resolve().as_posix()}'", f"duration {max(nxt[0] - at, 0.001):.4f}"]
    lines.append(f"file '{timed[-1][1].resolve().as_posix()}'")
    concat = work / "frames.txt"
    concat.write_text("\n".join(lines), encoding="utf-8")
    subprocess.run(
        [FFMPEG, "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(concat), "-i", str(audio),
         "-vf", "fps=30,scale=in_range=full:out_range=tv,format=yuv420p", "-c:v", "libx264", "-crf", "18", "-preset", "slow",
         "-c:a", "aac", "-b:a", "192k", "-t", f"{total_ms / 1000:.3f}", "-movflags", "+faststart", str(out)],
        check=True,
    )


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--voice", default=DEFAULT_VOICE)
    parser.add_argument("--samples", action="store_true", help="only write the intro in a few voices")
    args = parser.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)

    if args.samples:
        for voice in SAMPLE_VOICES:
            pcm, _ = await speak(INTRO, voice, OUT / "tts" / voice)
            write_audio([(0, pcm)], length_ms(pcm) + 300, OUT / f"sample_{voice}.wav")
            print("wrote", OUT / f"sample_{voice}.wav")
        return

    timeline, clips, total_ms = await build_voiceover(args.voice)
    print(f"Voiceover: {total_ms / 1000:.1f} s")
    work = OUT / "work"
    audio = work / "voice.wav"
    work.mkdir(parents=True, exist_ok=True)
    write_audio(clips, total_ms, audio)

    frames, started = await record(timeline, total_ms, work / "frames")
    print(f"Captured {len(frames)} frames")
    out = OUT / f"demo_{args.voice}.mp4"
    write_video(frames, started, total_ms, audio, out, work)
    print("Done:", out.resolve())


if __name__ == "__main__":
    start = time.time()
    asyncio.run(main())
    print(f"Took {time.time() - start:.0f} s")

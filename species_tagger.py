"""AI species tagger (proof of concept).

For each Canon CR3 or DNG (e.g. from DxO PureRAW):
  1. pull the largest embedded JPEG and the AF points out of the raw
  2. crop around the in-focus AF point(s)
  3. identify the species with the chosen --backend:
       api         Claude via an Anthropic API key (default)
       claude-cli  Claude Code, billed to your claude.ai subscription
       gemini      Google Gemini (GEMINI_API_KEY)
       bioclip     BioCLIP 2 run locally on this PC: no key, nothing uploaded.
                   --species-list limits it to a region's species; --fallback sends
                   photos it's unsure of to one of the AI backends above
  4. save the result:
       - the crop, and the answer as JSON, in the --out folder (only the crop with --no-ai)
       - from the Lightroom plugin (--jobs), a result file per photo that the plugin writes
         into the catalog; frames of a burst reuse the first High-confidence ID
       - for a CR3, an XMP sidecar next to the raw (not with --dry-run). DNGs get no
         sidecar, as Lightroom reads their metadata from inside the file; use the plugin

Usage:
  python species_tagger.py 1J2A3101.CR3
  python species_tagger.py D:\\Photos\\2026-01-26 --out output
  python species_tagger.py 1J2A3101.CR3 --no-ai      # crop only, no API call, no sidecar
  python species_tagger.py 1J2A3101.CR3 --backend gemini   # Google Gemini (GEMINI_API_KEY)
  python species_tagger.py 1J2A3101.CR3 --backend bioclip --species-list costa_rica.csv   # local
  python species_tagger.py D:\\Photos --backend bioclip --fallback claude-cli   # local, Claude when unsure
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import os
import shutil
import subprocess
import sys
import textwrap
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image, ImageDraw

import cr2
import cr3
import dng
import species_groups
import xmp_sidecar

# Raw formats this script reads, by extension. DNG AF points come from Canon maker notes the
# converter kept; other cameras' DNGs fall back to a centre crop.
READERS = {".cr3": cr3.read_cr3, ".cr2": cr2.read_cr2, ".dng": dng.read_dng}

MODEL = "claude-opus-5-5"
# Claude Code's short model names, so the same --model works with the api backend.
API_MODEL_ALIASES = {"opus": "claude-opus-5-5", "sonnet": "claude-sonnet-5-5", "haiku": "claude-haiku-5-5"}
# Tried in order; a model that is overloaded (503), times out (504) or is gone (404) is skipped for
# the next. On a free-tier key in Nov 2026, 3.6 Flash answered reliably while the newest Flash
# models (3.7, 3.8) were often overloaded, so it goes first. Google may retire 3.6 before 3.8.
# No Flash-Lite fallback: 3.5 Flash-Lite called a Crimson-collared Tanager a Flame-rumped
# Tanager at 0.95, and a failed photo (re-run later) beats a confident wrong tag.
# --model replaces the list with one model.
GEMINI_MODELS = ["gemini-3.6-flash", "gemini-3.8-flash"]
GEMINI_TIMEOUT_MS = 90_000
MAX_API_EDGE = 1568  # longest edge sent to the API; larger images are downscaled server-side anyway

SYSTEM_PROMPT = """You are an expert field naturalist identifying wildlife in photographs.

You get two images of the same photo: first a crop around the camera's focus point \
(usually the subject's eye or head, at full resolution), then the whole frame downscaled \
for context. Identify the main subject to the most specific taxon the evidence supports.

Rules:
- Use the current accepted English common name and scientific name (for birds, follow the \
IOC World Bird List).
- If you can't separate two similar species from what is visible, give the lowest rank you are \
sure of (e.g. genus) and list the candidates in alternatives.
- class, order and family: the scientific names of the taxon's class, order and family \
(e.g. Aves, Strigiformes, Tytonidae), for birds as in the IOC list. A genus or family ID still \
has these; leave one empty only when you named something above it.
- confidence is your probability (0 to 1) that the named taxon is correct.
- notes: one or two sentences naming the field marks you used. If the subject is visibly \
pooping (e.g. a bird caught mid-dropping), say so in notes too. Don't guess: only when it's \
clearly in the frame.
- If there is no animal or plant subject, set is_wildlife to false and leave names empty.
- If a location or date is given, use range and season to separate look-alike species. \
Treat the location as reliable, but don't let it outweigh clear field marks: vagrants happen, \
and you should say so in notes if you think this is one."""


def context_line(location: str | None, date_taken: str | None) -> str:
    """'Photo taken in Costa Rica on 2026-01-26.' or '' when nothing is known."""
    parts = []
    if location:
        parts.append(f"in {location}")
    if date_taken:
        parts.append(f"on {date_taken[:10].replace(':', '-')}")
    return f"Photo taken {' '.join(parts)}." if parts else ""

RESULT_SCHEMA = {
    "type": "object",
    "properties": {
        "is_wildlife": {"type": "boolean"},
        "common_name": {"type": "string"},
        "scientific_name": {"type": "string"},
        "rank": {"type": "string", "enum": ["subspecies", "species", "genus", "family", "order", "unknown"]},
        # Scientific names, for the everyday group (species_groups.py).
        "class": {"type": "string"},
        "order": {"type": "string"},
        "family": {"type": "string"},
        "confidence": {"type": "number"},
        "notes": {"type": "string"},
        "alternatives": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "common_name": {"type": "string"},
                    "scientific_name": {"type": "string"},
                },
                "required": ["common_name", "scientific_name"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["is_wildlife", "common_name", "scientific_name", "rank", "class", "order", "family",
                 "confidence", "notes", "alternatives"],
    "additionalProperties": False,
}

# EXIF orientation -> Pillow transpose (applied after cropping, since AF coords are in sensor space)
ORIENTATION_OPS = {
    3: Image.Transpose.ROTATE_180,
    6: Image.Transpose.ROTATE_270,  # camera rotated 90 CW -> rotate image 90 CW
    8: Image.Transpose.ROTATE_90,
}


# ---------------------------------------------------------------- cropping

def focus_box(data: cr3.CR3Data, img_w: int, img_h: int):
    """Bounding box (l, t, r, b) of the in-focus AF points in JPEG pixels, or None."""
    if not data.af:
        return None
    pts = data.af.focus_points()
    if not pts:
        return None
    sx, sy = img_w / data.af.image_width, img_h / data.af.image_height
    left = min((p.x - p.w / 2) * sx for p in pts)
    top = min((p.y - p.h / 2) * sy for p in pts)
    right = max((p.x + p.w / 2) * sx for p in pts)
    bottom = max((p.y + p.h / 2) * sy for p in pts)
    return left, top, right, bottom


def crop_rect(box, img_w: int, img_h: int, scale: float):
    """Square crop centred on the focus box, `scale` x the short edge, clamped to the frame."""
    if box is None:
        cx, cy, box_side = img_w / 2, img_h / 2, 0
    else:
        cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
        box_side = max(box[2] - box[0], box[3] - box[1])
    side = min(max(scale * min(img_w, img_h), 3 * box_side), min(img_w, img_h))
    left = min(max(cx - side / 2, 0), img_w - side)
    top = min(max(cy - side / 2, 0), img_h - side)
    return int(left), int(top), int(left + side), int(top + side)


def orient(img: Image.Image, orientation: int) -> Image.Image:
    op = ORIENTATION_OPS.get(orientation)
    return img.transpose(op) if op else img


def api_jpeg_bytes(img: Image.Image) -> bytes:
    img = img.copy()
    img.thumbnail((MAX_API_EDGE, MAX_API_EDGE), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=90)
    return buf.getvalue()


def to_api_jpeg(img: Image.Image) -> str:
    return base64.standard_b64encode(api_jpeg_bytes(img)).decode("ascii")


def save_overlay(img: Image.Image, box, rect, orientation: int, path: Path) -> None:
    """Downscaled full frame with the AF box (red) and the crop (yellow) drawn on it."""
    small = img.copy()
    small.thumbnail((1600, 1600))
    s = small.width / img.width
    d = ImageDraw.Draw(small)
    d.rectangle([v * s for v in rect], outline="yellow", width=3)
    if box:
        d.rectangle([v * s for v in box], outline="red", width=3)
    orient(small, orientation).save(path, quality=85)


# ---------------------------------------------------------------- Claude

def find_claude_cli(explicit: str | None) -> str:
    """claude on PATH, else the newest copy bundled with the VS Code extension."""
    if explicit:
        return explicit
    found = shutil.which("claude")
    if found:
        return found
    bundled = sorted(
        Path.home().glob(".vscode/extensions/anthropic.claude-code-*/resources/native-binary/claude*.exe"),
        key=lambda p: p.stat().st_mtime,
    )
    if bundled:
        return str(bundled[-1])
    raise FileNotFoundError("Can't find the claude CLI; pass --claude-path")


def identify_cli(claude: str, crop_path: Path, frame_path: Path, model: str, context: str = ""):
    """Identify via Claude Code in print mode, billed to the signed-in Claude subscription."""
    prompt = (
        f"{SYSTEM_PROMPT}\n\n"
        f"Image 1, the crop around the focus point: {crop_path.name}\n"
        f"Image 2, the whole frame: {frame_path.name}\n"
        + (f"{context}\n" if context else "") +
        "Read both images with the Read tool, then identify the subject. "
        "Return only the structured result."
    )
    cmd = [
        claude, "-p",
        "--model", model,
        "--output-format", "json",
        "--json-schema", json.dumps(RESULT_SCHEMA),
        "--tools", "Read",
        "--allowedTools", "Read",
        "--no-session-persistence",
    ]
    # Claude Code prefers ANTHROPIC_API_KEY over the signed-in claude.ai login, so with the key set
    # (e.g. for the api backend) this would bill the key, and fail once it's out of credit. This
    # backend is meant to use the subscription, so the key is left out.
    env = {k: v for k, v in os.environ.items() if k not in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")}
    # Run inside the output folder so the Read tool is confined to the two images' folder.
    proc = subprocess.run(cmd, input=prompt, capture_output=True, text=True, encoding="utf-8",
                          cwd=crop_path.parent, timeout=600, env=env)
    if proc.returncode != 0:
        # The reason is in the JSON result; stderr may hold only an unrelated warning.
        try:
            reason = json.loads(proc.stdout).get("result")
        except (json.JSONDecodeError, AttributeError):
            reason = None
        raise RuntimeError(f"claude exited {proc.returncode}: "
                           f"{(reason or proc.stderr or proc.stdout).strip()[:500]}")
    out = json.loads(proc.stdout)
    if out.get("is_error"):
        raise RuntimeError(f"claude reported an error: {out.get('result')}")
    result = out.get("structured_output")
    if result is None:
        result = json.loads(out["result"])
    served_by = ",".join(out.get("modelUsage", {}).keys()) or model
    return result, f"claude-cli:{served_by}"


def identify(client, crop_b64: str, frame_b64: str, model: str, context: str = ""):
    response = client.beta.messages.create(
        model=model,
        max_tokens=16000,
        # If a safety classifier declines, the API retries on a fallback model in the same call.
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        output_config={
            "effort": "medium",
            "format": {"type": "json_schema", "schema": RESULT_SCHEMA},
        },
        system=SYSTEM_PROMPT,
        messages=[{
            "role": "user",
            "content": [
                {"type": "text", "text": "Image 1: crop around the focus point."},
                {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": crop_b64}},
                {"type": "text", "text": "Image 2: the whole frame."},
                {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": frame_b64}},
                {"type": "text", "text": f"{context}\nIdentify the subject.".strip()},
            ],
        }],
    )
    if response.stop_reason == "refusal":
        raise RuntimeError("The model declined to answer this image")
    if response.stop_reason == "max_tokens":
        raise RuntimeError("Response was cut off (max_tokens)")
    text = next(b.text for b in response.content if b.type == "text")
    return json.loads(text), response.model


# ---------------------------------------------------------------- Gemini

def gemini_client():
    """Client for the Gemini API; the key comes from GEMINI_API_KEY (or GOOGLE_API_KEY)."""
    from google import genai
    from google.genai import types
    # Free-tier limits are per minute as well as per day: wait out a 429 (10 + 20 + 40 s), which
    # covers the per-minute window. Overload (503/504) isn't retried here: identify_gemini moves
    # on to the next model instead, which is much faster than waiting for a busy one.
    retry = types.HttpRetryOptions(attempts=4, initial_delay=10.0, max_delay=60.0,
                                   http_status_codes=[429])
    return genai.Client(http_options=types.HttpOptions(retry_options=retry, timeout=GEMINI_TIMEOUT_MS))


# Models whose quota ran out (429 after the client's retries) earlier in this run. Free-tier
# quotas are per model, so later photos go straight to the next model instead of waiting out
# the retries again. A model is still tried if it's the last one left.
_gemini_exhausted: set[str] = set()


def identify_gemini(client, crop_jpeg: bytes, frame_jpeg: bytes, models: list[str], context: str = ""):
    """Try each model in turn; skip one that is overloaded, timed out, out of quota or not available."""
    from google.genai import errors
    timeouts = _http_timeout_errors()
    todo = [m for m in models if m not in _gemini_exhausted] or models[-1:]
    for i, model in enumerate(todo):
        try:
            return _identify_gemini_once(client, crop_jpeg, frame_jpeg, model, context)
        except (errors.APIError, *timeouts) as e:
            timed_out = isinstance(e, timeouts)
            if not timed_out and e.code == 429:
                _gemini_exhausted.add(model)
            if not (timed_out or e.code in (404, 429, 500, 502, 503, 504)) or i == len(todo) - 1:
                raise
            why = "timed out" if timed_out else f"{e.code} {e.status}"
            log(f"   {model}: {why}, trying {todo[i + 1]}")


def gemini_error_stops_run(e: Exception) -> bool:
    """True for a Gemini error every later photo would also get: a bad or unauthorised key, the
    quota still exhausted after the retries (on the last model), or the model not existing. Other
    4xx errors (e.g. 400 INVALID_ARGUMENT for one odd image) only fail that photo."""
    try:
        from google.genai import errors
    except ImportError:
        return False
    if not isinstance(e, errors.ClientError):
        return False
    if e.code in (401, 403, 404, 429):
        return True
    return e.code == 400 and "api key" in str(e).lower()


def _http_timeout_errors() -> tuple[type[Exception], ...]:
    """The client-side timeout exceptions google-genai can raise (it uses httpx or httpx2)."""
    found = []
    for name in ("httpx2", "httpx"):
        try:
            found.append(__import__(name).TimeoutException)
        except ImportError:
            pass
    return tuple(found)


def _identify_gemini_once(client, crop_jpeg: bytes, frame_jpeg: bytes, model: str, context: str):
    """Streams the answer so the model's thought summaries can be shown as they arrive."""
    from google.genai import errors, types
    contents = [
        "Image 1: crop around the focus point.",
        types.Part.from_bytes(data=crop_jpeg, mime_type="image/jpeg"),
        "Image 2: the whole frame.",
        types.Part.from_bytes(data=frame_jpeg, mime_type="image/jpeg"),
        f"{context}\nIdentify the subject.".strip(),
    ]

    def config(thoughts: bool):
        return types.GenerateContentConfig(
            system_instruction=SYSTEM_PROMPT,
            response_mime_type="application/json",
            response_json_schema=RESULT_SCHEMA,
            thinking_config=types.ThinkingConfig(include_thoughts=True) if thoughts else None,
        )

    log(f"   asking {model}")
    try:
        answer, finish, version = _stream_gemini(client, model, contents, config(True))
    except errors.ClientError as e:
        if e.code != 400 or "think" not in str(e).lower():
            raise
        # A model that doesn't do thought summaries: ask again without them.
        log(f"   {model} doesn't give thought summaries; asking without them")
        answer, finish, version = _stream_gemini(client, model, contents, config(False))
    if not answer:
        raise RuntimeError(f"Gemini returned no answer ({finish or 'no candidates'})")
    return json.loads(answer), f"gemini:{version or model}"


def _stream_gemini(client, model, contents, config):
    """(answer text, finish reason, model version), printing thought summaries as they arrive."""
    answer, finish, version = [], None, None
    for chunk in client.models.generate_content_stream(model=model, contents=contents, config=config):
        feedback = chunk.prompt_feedback
        if feedback and feedback.block_reason:
            raise RuntimeError(f"Gemini blocked the request: {feedback.block_reason}")
        version = chunk.model_version or version
        for cand in chunk.candidates or []:
            finish = cand.finish_reason or finish
            for part in (cand.content.parts if cand.content and cand.content.parts else []):
                if part.thought and part.text:
                    show_thought(part.text)
                elif part.text:
                    answer.append(part.text)
    return "".join(answer), finish, version


# Per worker thread: `prefix` tags each indented line with the photo's name when several photos
# run at once, so their lines can be told apart in the log; `last` holds time.monotonic() of the
# photo's last progress line, so heartbeat() stays quiet while thoughts are arriving.
_tls = threading.local()
_print_lock = threading.Lock()
_run_started = time.monotonic()   # reset by main(); the clock for elapsed() in the log


def elapsed() -> str:
    """Time since the run started, as [m:ss] (or [h:mm:ss]), for the photo headings in the log."""
    s = int(time.monotonic() - _run_started)
    h, m = divmod(s // 60, 60)
    return f"[{h}:{m:02d}:{s % 60:02d}]" if h else f"[{m}:{s % 60:02d}]"


def log(text: str = "", prefix: str | None = None) -> None:
    """print, with the photo's tag after the indent of each indented line when one is set."""
    prefix = getattr(_tls, "prefix", "") if prefix is None else prefix
    lines = [f"   {prefix}{line[3:]}" if prefix and line.startswith("   ") else line
             for line in str(text).split("\n")]
    with _print_lock:
        print("\n".join(lines))


def show_thought(text: str) -> None:
    """A model's thought summary, indented under the photo in the log."""
    last = getattr(_tls, "last", None)
    if last:
        last[0] = time.monotonic()
    for para in text.strip().splitlines():
        para = para.strip().replace("**", "")
        if para:
            log(textwrap.fill(para, width=100, initial_indent="   | ", subsequent_indent="   | "))


@contextmanager
def heartbeat(label: str, every: float = 10.0):
    """While the block runs, print '... still waiting' after each `every` seconds of silence."""
    stop = threading.Event()
    started = time.monotonic()
    last = _tls.last = [started]
    prefix = getattr(_tls, "prefix", "")   # the tick thread has no _tls of its own

    def tick():
        while not stop.wait(1.0):
            now = time.monotonic()
            if now - last[0] >= every:
                last[0] = now
                log(f"   ... still waiting for {label} ({now - started:.0f} s)", prefix)

    thread = threading.Thread(target=tick, daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join()


# ---------------------------------------------------------------- asking a backend

def model_for_backend(backend: str, fallback: str | None, model: str | None) -> str | None:
    """`model`, or None (the backend's default) when it's meant for the other company's AI. The
    plugin has one Model field for every backend, so after switching backend it can still hold,
    say, "sonnet" while Gemini is picked, which Gemini answers with 404 for every photo."""
    ai = fallback if backend == "bioclip" else backend
    if not model or not ai:
        return model
    is_gemini = model.strip().lower().startswith("gemini")
    if is_gemini == (ai == "gemini"):
        return model
    default = ", then ".join(GEMINI_MODELS) if ai == "gemini" else (
        "opus" if ai == "claude-cli" else MODEL)
    print(f"Model {model!r} is for {'Gemini' if is_gemini else 'Claude'}, not the {ai} backend; "
          f"using the default ({default}) instead.")
    return None


def ask_ai(backend: str, client, crop: Image.Image, crop_path: Path, frame: Image.Image, args,
           context: str, out_file) -> tuple[dict, str]:
    """Identify with one of the AI backends (api, claude-cli, gemini)."""
    if backend == "claude-cli":
        frame_path = out_file("_frame.jpg")
        small = frame.copy()
        small.thumbnail((MAX_API_EDGE, MAX_API_EDGE), Image.Resampling.LANCZOS)
        small.save(frame_path, quality=90)
        model = args.model or "opus"
        log(f"   asking Claude ({model}) via Claude Code")
        with heartbeat(f"Claude ({model})"):
            return identify_cli(client, crop_path.resolve(), frame_path.resolve(), model, context)
    if backend == "gemini":
        with heartbeat("Gemini"):
            return identify_gemini(client, api_jpeg_bytes(crop), api_jpeg_bytes(frame),
                                   [args.model] if args.model else GEMINI_MODELS, context)
    model = args.model or MODEL
    model = API_MODEL_ALIASES.get(model.lower(), model)
    log(f"   asking Claude ({model}) via the API")
    with heartbeat(f"Claude ({model})"):
        return identify(client, to_api_jpeg(crop), to_api_jpeg(frame), model, context)


# Set when the AI fallback hits an error every later photo would also get (bad key, quota gone);
# the rest of the run then keeps BioCLIP's answers instead of failing the same way each time.
_fallback_off = threading.Event()


def fallback_error_stops(e: Exception) -> bool:
    if type(e).__name__ in ("AuthenticationError", "PermissionDeniedError"):
        return True
    return gemini_error_stops_run(e)


# Highest confidence kept for a BioCLIP answer in a look-alike group when no AI checks it: under
# the plugin's Low band (0.7 by default), like a genus-only answer.
LOOKALIKE_MAX = 0.49


def identify_bioclip(identifier, crop: Image.Image, crop_path: Path, frame: Image.Image, args,
                     context: str, out_file) -> tuple[dict, str]:
    """BioCLIP 2's answer, or, when it's below --fallback-below, not down to species or one of a
    look-alike group in the species list, the --fallback AI's answer, given BioCLIP's top
    candidates as a hint."""
    log("   asking BioCLIP 2 (local)")
    # The model sees 224 px either way; shrinking the full frame here first is just quicker.
    small = frame.copy()
    small.thumbnail((MAX_API_EDGE, MAX_API_EDGE), Image.Resampling.LANCZOS)
    result, served_by, candidates, lookalikes = identifier.identify(crop, small)
    conf = float(result.get("confidence") or 0)
    log(f"   BioCLIP 2: {result['common_name'] or 'nothing'}, {result['rank']}, {conf:.2f}")
    if lookalikes:
        log(f"   look-alikes BioCLIP mixes up: {' / '.join(lookalikes)}")
    sure = result["rank"] == "species" and conf >= args.fallback_below and not lookalikes

    def keep_bioclip() -> tuple[dict, str]:
        if lookalikes:
            # BioCLIP can be confidently wrong between these, so its score means little: keep
            # the confidence under LOOKALIKE_MAX, so the photo is flagged Low (_check) and its
            # answer isn't reused across a burst.
            result["confidence"] = round(min(conf, LOOKALIKE_MAX), 3)
            result["notes"] += (f" One of the look-alikes {' / '.join(lookalikes)}, which BioCLIP "
                                f"mixes up: check it (BioCLIP's score was {conf:.2f}).")
        return result, served_by

    if not args.fallback or sure:
        return keep_bioclip()
    if _fallback_off.is_set():
        log("   AI fallback is off for the rest of this run (see the error above)")
        return keep_bioclip()

    hint = "A local image classifier (BioCLIP 2) wasn't sure. Its top guesses: " + "; ".join(
        f"{c['common_name']} ({c['scientific_name']}) {c['score']:.2f}" for c in candidates) + (
        ". It often confuses look-alikes and can miss the right species entirely: treat these as "
        "hints only, and go by the field marks you can see.") + (
        f" It is often wrong between {' and '.join(lookalikes)}; decide between them (or any "
        "other species) from the field marks." if lookalikes else "")
    why = (f"only to {result['rank']}" if result["rank"] != "species"
           else "on a look-alike" if lookalikes and conf >= args.fallback_below
           else f"below {args.fallback_below:.2f}")
    log(f"   BioCLIP is {why}: asking the AI fallback ({args.fallback})")
    try:
        ai_result, ai_by = ask_ai(args.fallback, args.fallback_client, crop, crop_path, frame, args,
                                  f"{context}\n{hint}".strip(), out_file)
    except Exception as e:
        # BioCLIP's answer is still a usable tag; failing the photo would lose it.
        log(f"   AI fallback FAILED ({type(e).__name__}: {e}); keeping BioCLIP's answer")
        if fallback_error_stops(e) and not _fallback_off.is_set():
            _fallback_off.set()
            log("   Turning the AI fallback off for the rest of this run.")
        result["notes"] += f" AI fallback failed: {type(e).__name__}."
        return keep_bioclip()
    bio = f"{result['common_name'] or 'nothing'} {conf:.2f}"
    ai_result["notes"] = f"{ai_result.get('notes', '')} [BioCLIP 2 said {bio}.]".strip()
    return ai_result, f"{served_by} -> {ai_by}"


def location_used(args, served_by: str | None, location: str | None) -> str | None:
    """What to record as the "Location used". BioCLIP ignores the location; what narrows its
    answer is the species list, so record that file's name instead. An answer from the AI
    fallback (model "bioclip... -> ...") did use the location."""
    if args.backend != "bioclip" or not served_by or "->" in served_by:
        return location
    return args.species_list.name if args.species_list else None


# ---------------------------------------------------------------- main

def process(path: Path, out_dir: Path, args, client, location: str | None,
            name: str | None = None) -> dict:
    """Crop, identify and (unless --dry-run) write the sidecar. Returns what was found.

    `name` is the base for this photo's files in out_dir (default: the file name without its
    extension); it must be unique within the run, since photos run in parallel."""
    name = name or path.stem
    log(f"\n== {elapsed()} {path.name}")
    reader = READERS.get(path.suffix.lower())
    if reader is None:
        raise ValueError(f"Unsupported file type {path.suffix}; supported: {', '.join(READERS)}")
    data = reader(path)
    img = Image.open(io.BytesIO(data.jpeg))
    img.load()
    log(f"   {data.make} {data.model}, JPEG {img.width}x{img.height}, orientation {data.orientation}")

    box = focus_box(data, img.width, img.height)
    if box:
        pts = data.af.focus_points()
        log(f"   AF: {len(pts)} point(s), box {[int(v) for v in box]}")
    else:
        log("   AF: no in-focus point recorded; cropping the centre")
    rect = crop_rect(box, img.width, img.height, args.crop_scale)
    found = {"focus_source": "af-point" if box else "centre", "location": location,
             "date_taken": data.date_taken, "result": None, "model": None, "tagged_at": None,
             "files": []}   # what this photo wrote to out_dir, so the plugin can clean up exactly

    def out_file(suffix: str) -> Path:
        p = out_dir / f"{name}{suffix}"
        found["files"].append(str(p.resolve()))
        return p

    crop = orient(img.crop(rect), data.orientation)
    crop_path = out_file("_crop.jpg")
    crop.save(crop_path, quality=92)
    save_overlay(img, box, rect, data.orientation, out_file("_af.jpg"))
    log(f"   crop {crop.width}x{crop.height} -> {crop_path}")

    if args.no_ai:
        return found

    frame = orient(img, data.orientation)
    context = context_line(location, data.date_taken)
    if context:
        log(f"   context: {context}")
    if args.backend == "bioclip":
        result, served_by = identify_bioclip(client, crop, crop_path, frame, args, context, out_file)
    else:
        result, served_by = ask_ai(args.backend, client, crop, crop_path, frame, args, context, out_file)
    result["group"] = species_groups.group_for(result)
    out_file(".json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    found.update(result=result, model=served_by, location=location_used(args, served_by, location),
                 tagged_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))

    if not result.get("is_wildlife"):
        log("   no wildlife subject found; sidecar not written")
        return found
    log(f"   {result['common_name']} ({result['scientific_name']}), "
          f"{result['rank']}, confidence {result['confidence']:.2f}")
    log(f"   {result['notes']}")

    if args.dry_run:
        return found
    if path.suffix.lower() == ".dng":
        # Lightroom reads a DNG's metadata from inside the file and ignores .xmp sidecars.
        log("   DNG: sidecar not written (Lightroom ignores sidecars for DNGs; use the plugin)")
        return found
    sidecar = xmp_sidecar.write_species(path, result, {
        "Model": served_by,
        "TaggedAt": found["tagged_at"],
        "FocusSource": found["focus_source"],
        "Location": found["location"],
    })
    log(f"   wrote {sidecar}")
    return found


def write_record(path: Path | None, record: dict) -> None:
    """One photo's outcome as JSON, for the Lightroom plugin, which can't see stdout. Written to
    a temporary name and renamed, so the plugin never reads a half-written file."""
    if path:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)


def photo_tag(path: Path) -> str:
    """Short label for a photo's lines in the log when several run at once."""
    stem = path.stem
    return f"[{stem if len(stem) <= 16 else stem[:16]}] "


class Runner:
    """Works through the photos with up to `workers` at a time.

    Photos are grouped into bursts (the plugin decides which frames are one burst). A burst's
    frames are asked one after another until one gets a High-confidence wildlife ID, which the
    rest of the burst then reuses with no AI call; different bursts run in parallel."""

    def __init__(self, args, client, workers: int, result_dir: Path | None = None,
                 cancel_file: Path | None = None, high: float | None = None):
        self.args, self.client, self.workers = args, client, workers
        self.result_dir, self.cancel_file, self.high = result_dir, cancel_file, high
        self.stop = threading.Event()   # a failure the rest of the run would repeat
        self.lock = threading.Lock()
        self.ok = self.failed = self.reused = self.none = 0
        self.species: Counter = Counter()   # photos per (common name, scientific name) found
        self.total = 0   # photos in the run, for the status line

    def print_species(self) -> None:
        """The species found in the run, with how many photos each, most photos first."""
        if not self.species:
            return
        print(f"\nSpecies found: {len(self.species)}, in {sum(self.species.values())} photo(s)")
        width = len(str(max(self.species.values())))
        for (common, sci), n in sorted(self.species.items(), key=lambda kv: (-kv[1], kv[0])):
            name = f"{common} ({sci})" if common and sci else common or sci or "(no name)"
            print(f"   {n:>{width}}  {name}")

    def stopping(self) -> bool:
        return self.stop.is_set() or bool(self.cancel_file and self.cancel_file.exists())

    def status(self) -> None:
        """For the plugin's console, which hides this line and shows it pinned at the top. Only
        in a plugin run (--jobs), so the command line's output stays as it was."""
        if not self.result_dir:
            return
        with self.lock:
            counts = (self.ok + self.failed + self.reused, self.total, self.ok, self.reused,
                      self.failed, self.none)
        log("#status t={:.1f} done={} total={} ok={} reused={} failed={} none={}".format(
            time.monotonic() - _run_started, *counts), "")

    def emit(self, job: dict, record: dict) -> None:
        if self.result_dir:
            write_record(self.result_dir / f"{job['id']}.json", record)
        elif self.args.result_json:
            write_record(self.args.result_json, record)
        r = record.get("result")
        with self.lock:
            if record["ok"] and r and r.get("is_wildlife"):
                self.species[(r.get("common_name") or "", r.get("scientific_name") or "")] += 1
            if record.get("reused"):
                self.reused += 1
            elif record["ok"]:
                self.ok += 1
                if record.get("result") is not None and not record["result"].get("is_wildlife"):
                    self.none += 1
            else:
                self.failed += 1
        self.status()

    def run_one(self, job: dict) -> dict:
        path = job["path"]
        _tls.prefix = photo_tag(path) if self.workers > 1 else ""
        record = {"ok": False, "id": job["id"], "path": str(path.resolve()), "error": None}
        exc = None
        try:
            record.update(process(path, self.args.out, self.args, self.client, job.get("location"),
                                  job.get("name")))
            record["ok"] = True
        except Exception as e:  # keep going through the rest; report each failure
            exc = e
            record["error"] = f"{type(e).__name__}: {e}"
        # Record first, print second: if stdout is broken (e.g. the log can't be written), the
        # plugin still gets the reason from the result file.
        self.emit(job, record)
        error = record["error"]
        if error:
            log(f"   FAILED: {error}")
            if self.client is not None and error.startswith("AuthenticationError"):
                self.halt("Set ANTHROPIC_API_KEY (or run `ant auth login`) and try again.")
            elif self.args.backend == "gemini" and gemini_error_stops_run(exc):
                # The rest of the run would fail the same way.
                self.halt("Check GEMINI_API_KEY, the model name, or the free-tier quota (it resets daily).")
        return record

    def halt(self, advice: str) -> None:
        with self.lock:
            first = not self.stop.is_set()
            self.stop.set()
        if first:
            log(f"\nStopping: no more photos will be started. {advice}", "")

    def is_high(self, record: dict) -> bool:
        r = record.get("result")
        return (self.high is not None and record["ok"] and bool(r) and bool(r.get("is_wildlife"))
                and float(r.get("confidence") or 0) >= self.high)

    def run_burst(self, burst: list[dict]) -> None:
        for k, job in enumerate(burst):
            if self.stopping():
                return
            record = self.run_one(job)
            if self.is_high(record) and k + 1 < len(burst):
                name = record["result"]["common_name"]
                for other in burst[k + 1:]:
                    # The ID is shared; the per-photo fields are this frame's own. It was never
                    # read or cropped, so it has no focus source, date or output files.
                    copy = dict(record, id=other["id"], path=str(other["path"].resolve()), reused=True,
                                identified_from=f"{job['path'].name} (same burst)",
                                location=location_used(self.args, record.get("model"),
                                                       other.get("location")),
                                focus_source=None,
                                date_taken=None, files=[])
                    self.emit(other, copy)
                    log(f"\n== {elapsed()} {other['path'].name}: {name}, reused from {job['path'].name} (same burst)", "")
                return

    def run(self, jobs: list[dict]) -> None:
        # Bursts in order of their first frame; a photo with no burst is a burst of its own.
        bursts: dict = {}
        for job in jobs:
            key = job.get("burst")
            bursts.setdefault(("b", key) if key is not None else ("p", job["id"]), []).append(job)
        print(f"{len(jobs)} photo(s), up to {self.workers} at a time")
        self.status()
        with ThreadPoolExecutor(max_workers=self.workers) as pool:
            futures = [pool.submit(self.run_burst, b) for b in bursts.values()]
            try:
                for f in futures:
                    f.result()
            except KeyboardInterrupt:
                self.stop.set()   # photos in progress finish; no new ones start
                raise


def load_jobs(path: Path) -> dict:
    """The plugin's job file: {"results": dir, "cancel_file": path, "high_threshold": 0.9 or null,
    "photos": [{"id": "1", "path": "...", "location": "..." or null, "burst": 3 or null}, ...]}"""
    spec = json.loads(path.read_text(encoding="utf-8-sig"))
    for job in spec["photos"]:
        job["id"] = str(job["id"])
        job["path"] = Path(job["path"])
    return spec


def assign_output_names(jobs: list[dict]) -> None:
    """Give each job a unique base name for its output files. Photos run in parallel and share
    the output folder, so two with the same file name (e.g. X.CR3 and X.dng, or Canon's counter
    wrapping across folders) must not overwrite each other's crops. A name stays the plain file
    name when it's unique; clashes get the job id in front. Compared case-insensitively, as
    Windows file names are."""
    counts: dict[str, int] = {}
    for job in jobs:
        counts[job["path"].stem.lower()] = counts.get(job["path"].stem.lower(), 0) + 1
    used: set[str] = set()
    for job in jobs:
        stem = job["path"].stem
        name = stem if counts[stem.lower()] == 1 else f"{job['id']}_{stem}"
        n = 2
        while name.lower() in used or (name != stem and name.lower() in counts):
            name = f"{job['id']}_{n}_{stem}"
            n += 1
        used.add(name.lower())
        job["name"] = name


def make_client(args):
    """anthropic.Anthropic for api, the claude path for claude-cli, genai.Client for gemini."""
    if args.no_ai:
        return None
    if args.backend == "claude-cli":
        client = find_claude_cli(args.claude_path)
        print(f"Using Claude Code CLI: {client}")
        return client
    if args.backend == "gemini":
        return gemini_client()
    if args.backend == "bioclip":
        import bioclip_backend
        if args.fallback:
            print(f"AI fallback: {args.fallback}, for photos BioCLIP scores below "
                  f"{args.fallback_below:.2f}, can't name to species, or name as one of a look-alike group")
            # Made first, so a missing key or claude CLI shows up before the model loads.
            args.fallback_client = make_client(argparse.Namespace(**{**vars(args), "backend": args.fallback}))
        else:
            print("AI fallback: off. Photos BioCLIP isn't sure of keep its answer (flagged _check).")
        if not args.species_list:
            print("No species list: BioCLIP may suggest species from anywhere in the world.")
        return bioclip_backend.BioclipIdentifier(args.species_list)
    import anthropic
    # Several photos at once can briefly exceed a new account's rate limit; the SDK waits and
    # retries a 429 (honouring retry-after), so allow a few more tries than its default 2.
    return anthropic.Anthropic(max_retries=6)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("paths", nargs="*", type=Path, help="CR3/DNG files or folders")
    ap.add_argument("--out", type=Path, default=Path("output"), help="folder for crops and JSON (default: output)")
    ap.add_argument("--crop-scale", type=float, default=0.5,
                    help="crop side as a fraction of the image's short edge (default 0.5)")
    ap.add_argument("--backend", choices=["api", "claude-cli", "gemini", "bioclip"], default="api",
                    help="api: Anthropic API key (default). claude-cli: Claude Code, billed to your "
                         "subscription. gemini: Google Gemini API key (GEMINI_API_KEY), free tier available. "
                         "bioclip: BioCLIP 2 on this PC, no AI service (pip install -r requirements-bioclip.txt)")
    ap.add_argument("--species-list", type=Path,
                    help="bioclip backend: only predict species in this file (one scientific name per "
                         "line, or a CSV with a scientific_name column), e.g. from make_species_list.py. "
                         "Species sharing a value in an optional lookalike column always go to "
                         "--fallback, or are flagged _check without one")
    ap.add_argument("--fallback", choices=["api", "claude-cli", "gemini"],
                    help="bioclip backend: when BioCLIP isn't sure, ask this AI backend instead, giving "
                         "it BioCLIP's top guesses as a hint. --model then picks the fallback's model")
    ap.add_argument("--fallback-below", type=float, default=0.9,
                    help="bioclip backend: use the --fallback AI when BioCLIP's score is below this, "
                         "or when it can only name a genus or family, or names a look-alike (default 0.9)")
    ap.add_argument("--model", default=None,
                    help=f"model id (default {MODEL} for api, 'opus' for claude-cli; "
                         f"opus/sonnet/haiku work for both, "
                         f"{', then '.join(GEMINI_MODELS)} for gemini)")
    ap.add_argument("--location",
                    help='where the photos were taken, e.g. "Costa Rica" or "Costa Rica, Guanacaste"; '
                         "helps separate look-alike species")
    ap.add_argument("--claude-path", help="path to the claude executable (claude-cli backend)")
    ap.add_argument("--workers", type=int, default=4,
                    help="photos to work on at once (default 4); 1 for one at a time")
    ap.add_argument("--no-ai", action="store_true", help="only extract and crop")
    ap.add_argument("--dry-run", "--no-sidecar", dest="dry_run", action="store_true",
                    help="call the AI but don't write sidecars")
    ap.add_argument("--result-json", type=Path,
                    help="write the outcome for a single photo to this JSON file, even on failure")
    ap.add_argument("--jobs", type=Path,
                    help="JSON job file listing the photos, each with its own location and burst, and "
                         "a folder for one result file per photo (used by the Lightroom plugin)")
    args = ap.parse_args()
    global _run_started
    _run_started = time.monotonic()

    # Output may be redirected to a log file, where Windows defaults to cp1252 and would fail on
    # names like "Pūkeko".
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    args.model = model_for_backend(args.backend, args.fallback, args.model)

    spec = {}
    if args.jobs:
        if args.paths or args.result_json:
            ap.error("--jobs replaces the photo paths and --result-json")
        spec = load_jobs(args.jobs)
        jobs = spec["photos"]
    else:
        if not args.paths:
            ap.error("give CR3/DNG files or folders, or --jobs")
        files = []
        for p in args.paths:
            files += sorted(f for f in p.iterdir() if f.suffix.lower() in READERS) if p.is_dir() else [p]
        if args.result_json and len(files) != 1:
            ap.error("--result-json takes exactly one photo")
        jobs = [{"id": str(i), "path": f, "location": args.location, "burst": None}
                for i, f in enumerate(files, 1)]
    if not jobs:
        print("No CR3 or DNG files found.")
        return 1
    assign_output_names(jobs)
    args.out.mkdir(parents=True, exist_ok=True)
    result_dir = Path(spec["results"]) if spec.get("results") else None
    runner = Runner(args, None, max(1, min(args.workers, len(jobs))), result_dir,
                    Path(spec["cancel_file"]) if spec.get("cancel_file") else None,
                    spec.get("high_threshold"))
    runner.total = len(jobs)

    try:
        runner.client = make_client(args)
    except Exception as e:
        print(f"FAILED: {type(e).__name__}: {e}")
        for job in jobs:   # so the plugin can say why for each photo
            runner.emit(job, {"ok": False, "id": job["id"], "path": str(job["path"].resolve()),
                              "error": f"{type(e).__name__}: {e}"})
        return 1

    runner.run(jobs)
    not_run = len(jobs) - runner.ok - runner.failed - runner.reused
    print(f"\nDone: {runner.ok} ok, {runner.failed} failed"
          + (f", {runner.reused} reused from the same burst" if runner.reused else "")
          + (f", {not_run} not started" if not_run else "") + f". Total time {elapsed()[1:-1]}.")
    runner.print_species()
    return 1 if runner.failed or not_run else 0


if __name__ == "__main__":
    sys.exit(main())

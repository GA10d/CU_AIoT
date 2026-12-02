"""HTTP service for isolated ASL word recognition and sentence translation."""

import io
import json
import math
import os
import sys
from pathlib import Path
from threading import Lock
from urllib.error import URLError
from urllib.request import Request, urlopen

import numpy as np
from flask import Flask, jsonify, request

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mac demo"))
from word_model import SignWordModel


app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 8 * 1024 * 1024
model_lock = Lock()
model = None


def read_clip(raw):
    stream = io.BytesIO(raw)
    if np.lib.format.read_magic(stream) != (1, 0):
        raise ValueError("Expected NPY v1.0")
    shape, fortran, dtype = np.lib.format.read_array_header_1_0(stream)
    if len(shape) != 3 or shape[1:] != (543, 3) or not 1 <= shape[0] <= 1200:
        raise ValueError("Expected 1-1200 frames of 543 xyz landmarks")
    if dtype != np.dtype("<f4") or len(raw) - stream.tell() != math.prod(shape) * 4:
        raise ValueError("Expected complete little-endian float32 data")
    frames = np.frombuffer(raw, dtype=dtype, offset=stream.tell()).reshape(shape, order="F" if fortran else "C")
    if np.isinf(frames).any():
        raise ValueError("Missing landmarks must use NaN")
    return frames


@app.post("/recognize")
def recognize():
    global model
    file = request.files.get("file")
    sentence_id = request.form.get("sentence_id", "").strip()
    try:
        index = int(request.form.get("segment_index", ""))
        if file is None or not 1 <= len(sentence_id) <= 128 or index < 0:
            raise ValueError
        frames = read_clip(file.read())
    except (ValueError, EOFError, SyntaxError, TypeError):
        return jsonify(error="Expected a sentence_id, nonnegative segment_index and valid float32 landmark NPY file"), 400
    try:
        with model_lock:
            if model is None:
                model = SignWordModel()
            result = model.predict(frames, k=5)
    except (ImportError, OSError, ValueError, RuntimeError):
        app.logger.exception("Word recognition failed")
        return jsonify(error="Word model unavailable or inference failed"), 503
    return jsonify(sentence_id=sentence_id, segment_index=index, frames_received=len(frames),
                   frames_used=result.frames_used,
                   candidates=[{"word": w, "probability": p} for w, p in result.top])


@app.post("/translate")
def translate():
    body = request.get_json(silent=True)
    segments = body.get("segments") if isinstance(body, dict) else None
    if not isinstance(segments, list) or not 1 <= len(segments) <= 64:
        return jsonify(error="Expected 1-64 recognition results in segments"), 400
    try:
        sentence_id = segments[0]["sentence_id"]
        if not isinstance(sentence_id, str) or not sentence_id.strip():
            raise ValueError
        for seg in segments:
            if seg["sentence_id"] != sentence_id or type(seg["segment_index"]) is not int:
                raise ValueError
        ordered = sorted(segments, key=lambda s: s["segment_index"])
        words = []
        repeat = []
        for i, seg in enumerate(ordered):
            candidates = seg["candidates"]
            if seg["segment_index"] != i or not isinstance(candidates, list) or len(candidates) > 5:
                raise ValueError
            for candidate in candidates:
                word, p = candidate["word"], candidate["probability"]
                if not isinstance(word, str) or not 1 <= len(word.strip()) <= 64 or type(p) not in (int, float) or not 0 <= p <= 1:
                    raise ValueError
            if not candidates or candidates[0]["probability"] < 0.5:
                repeat.append(i)
            else:
                words.append(candidates[0]["word"])
    except (KeyError, TypeError, ValueError):
        return jsonify(error="Expected consecutive recognition results from one sentence, starting at index 0"), 400
    if repeat:
        return jsonify(sentence_id=sentence_id, status="needs_repeat", segment_indices=repeat, text=None)
    key, model_name = os.getenv("LLM_API_KEY"), os.getenv("LLM_MODEL")
    if not key or not model_name:
        return jsonify(error="Configure LLM_API_KEY and LLM_MODEL on the server"), 503
    messages = [
        {"role": "system", "content": "Render the supplied ASL recognition labels as a short English utterance. Preserve negation and meaning. Do not invent details. Return only the utterance, or UNKNOWN if ambiguous."},
        {"role": "user", "content": json.dumps(words)},
    ]
    base = os.getenv("LLM_BASE_URL", "https://api.openai.com/v1")
    try:
        req = Request(base.rstrip("/") + "/chat/completions",
                      data=json.dumps({"model": model_name, "messages": messages}).encode(),
                      headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
        with urlopen(req, timeout=15) as response:
            text = json.load(response)["choices"][0]["message"]["content"]
        if not isinstance(text, str) or not text.strip():
            raise ValueError
    except (URLError, OSError, ValueError, KeyError, TypeError, IndexError):
        return jsonify(error="Language model request failed"), 502
    if text.strip() == "UNKNOWN":
        return jsonify(sentence_id=sentence_id, status="needs_repeat", segment_indices=list(range(len(words))), text=None)
    return jsonify(sentence_id=sentence_id, status="translated", text=text.strip())


if __name__ == "__main__":
    app.run(port=8000)

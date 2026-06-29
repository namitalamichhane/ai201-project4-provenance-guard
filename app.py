import os
import uuid
import json
import math
from datetime import datetime, timezone
from flask import Flask, request, jsonify
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from groq import Groq
from dotenv import load_dotenv

load_dotenv()

app = Flask(__name__)
client = Groq(api_key=os.environ.get("GROQ_API_KEY"))

limiter = Limiter(
    get_remote_address,
    app=app,
    default_limits=[],
    storage_uri="memory://",
)

LOG_FILE = "audit_log.json"

# ── Audit log helpers ─────────────────────────────────────────────────────────

def read_log():
    if not os.path.exists(LOG_FILE):
        return []
    with open(LOG_FILE, "r") as f:
        return json.load(f)

def write_log(entries):
    with open(LOG_FILE, "w") as f:
        json.dump(entries, f, indent=2)

def append_log(entry):
    entries = read_log()
    entries.append(entry)
    write_log(entries)

# ── Signal 1: Groq LLM ────────────────────────────────────────────────────────

def groq_signal(text):
    """Ask the LLM how likely this text is AI-generated. Returns 0.0–1.0."""
    prompt = f"""You are an expert at detecting AI-generated text.

Analyze the following text and respond with ONLY a JSON object in this exact format:
{{"ai_probability": 0.85, "reasoning": "one sentence"}}

Where ai_probability is between 0.0 (definitely human) and 1.0 (definitely AI-generated).

Text to analyze:
{text}"""

    response = client.chat.completions.create(
        model="llama-3.3-70b-versatile",
        messages=[{"role": "user", "content": prompt}],
        max_tokens=100,
        temperature=0.1,
    )
    result_text = response.choices[0].message.content.strip()

    # Extract JSON safely
    start = result_text.find("{")
    end = result_text.rfind("}") + 1
    data = json.loads(result_text[start:end])
    return float(data["ai_probability"])

# ── Signal 2: Stylometric heuristics ─────────────────────────────────────────

def stylometric_signal(text):
    """Measure structural uniformity. Returns 0.0–1.0 (higher = more AI-like)."""
    import re
    sentences = re.split(r'[.!?]+', text)
    sentences = [s.strip() for s in sentences if len(s.strip()) > 5]

    if len(sentences) < 2:
        return 0.5  # not enough data

    # Metric 1: sentence length variance (low variance = AI-like)
    lengths = [len(s.split()) for s in sentences]
    mean_len = sum(lengths) / len(lengths)
    variance = sum((l - mean_len) ** 2 for l in lengths) / len(lengths)
    std_dev = math.sqrt(variance)
    # Normalize: std_dev < 3 is very uniform (AI), > 10 is very varied (human)
    uniformity_score = max(0.0, min(1.0, 1.0 - (std_dev / 10.0)))

    # Metric 2: type-token ratio (low diversity = AI-like)
    words = text.lower().split()
    words = [w.strip('.,!?";:') for w in words if w.isalpha()]
    if len(words) == 0:
        ttr_score = 0.5
    else:
        ttr = len(set(words)) / len(words)
        # TTR < 0.5 is AI-like, > 0.8 is very human
        ttr_score = max(0.0, min(1.0, 1.0 - ((ttr - 0.5) / 0.3)))

    # Metric 3: punctuation density (very low or formulaic = AI-like)
    punct_count = sum(1 for c in text if c in '—;:()…"\'')
    punct_density = punct_count / max(len(text), 1)
    # Low density (<0.01) is AI-like, high (>0.04) is human
    punct_score = max(0.0, min(1.0, 1.0 - (punct_density / 0.04)))

    return round((uniformity_score * 0.4) + (ttr_score * 0.4) + (punct_score * 0.2), 3)

# ── Confidence scorer ─────────────────────────────────────────────────────────

def combine_signals(llm_score, stylo_score):
    """Weighted combination. LLM gets more weight as it's more holistic."""
    return round((llm_score * 0.6) + (stylo_score * 0.4), 3)

# ── Transparency label ────────────────────────────────────────────────────────

def make_label(confidence, attribution):
    pct = round(confidence * 100)
    if confidence >= 0.70:
        return (
            f"⚠️ Likely AI-generated ({pct}% confidence). "
            "This content shows strong indicators of AI generation. "
            "Readers should be aware it may not reflect the original human voice of the creator. "
            "If this is incorrect, the creator may file an appeal."
        )
    elif confidence <= 0.35:
        return (
            f"✅ Likely human-written ({pct}% confidence). "
            "This content shows strong indicators of human authorship. "
            "It appears to be original work by the creator."
        )
    else:
        return (
            f"❓ Origin uncertain ({pct}% confidence). "
            "Our system could not confidently determine the origin of this content. "
            "The creator may appeal this classification if they believe it is inaccurate."
        )

# ── Routes ────────────────────────────────────────────────────────────────────

@app.route("/submit", methods=["POST"])
@limiter.limit("10 per minute;100 per day")
def submit():
    data = request.get_json()
    if not data or "text" not in data or "creator_id" not in data:
        return jsonify({"error": "Missing 'text' or 'creator_id'"}), 400

    text = data["text"]
    creator_id = data["creator_id"]
    content_id = str(uuid.uuid4())

    llm_score = groq_signal(text)
    stylo_score = stylometric_signal(text)
    confidence = combine_signals(llm_score, stylo_score)
    attribution = "likely_ai" if confidence >= 0.70 else ("likely_human" if confidence <= 0.35 else "uncertain")
    label = make_label(confidence, attribution)

    entry = {
        "content_id": content_id,
        "creator_id": creator_id,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "attribution": attribution,
        "confidence": confidence,
        "llm_score": llm_score,
        "stylometric_score": stylo_score,
        "status": "classified",
        "label": label,
        "appeal_reasoning": None,
    }
    append_log(entry)

    return jsonify({
        "content_id": content_id,
        "attribution": attribution,
        "confidence": confidence,
        "llm_score": llm_score,
        "stylometric_score": stylo_score,
        "label": label,
        "status": "classified",
    })


@app.route("/appeal", methods=["POST"])
def appeal():
    data = request.get_json()
    if not data or "content_id" not in data or "creator_reasoning" not in data:
        return jsonify({"error": "Missing 'content_id' or 'creator_reasoning'"}), 400

    content_id = data["content_id"]
    reasoning = data["creator_reasoning"]

    entries = read_log()
    updated = False
    for entry in entries:
        if entry["content_id"] == content_id:
            entry["status"] = "under_review"
            entry["appeal_reasoning"] = reasoning
            entry["appeal_timestamp"] = datetime.now(timezone.utc).isoformat()
            updated = True
            break

    if not updated:
        return jsonify({"error": "content_id not found"}), 404

    write_log(entries)
    return jsonify({
        "message": "Appeal received. Your content has been marked as under review.",
        "content_id": content_id,
        "status": "under_review",
    })


@app.route("/log", methods=["GET"])
def get_log():
    entries = read_log()
    return jsonify({"entries": entries[-20:]})  # return last 20


if __name__ == "__main__":
    app.run(debug=True)
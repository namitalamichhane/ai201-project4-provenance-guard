# Provenance Guard

A backend API that classifies submitted text as AI-generated or human-written,
returns a confidence score and transparency label, and handles creator appeals.

## Architecture Overview

A submitted piece of text flows through two independent detection signals —
a Groq LLM call (semantic analysis) and a set of stylometric heuristics
(structural analysis). The two signal scores are combined into a single
confidence score, which maps to one of three transparency labels. Every
decision is written to a structured audit log. Creators can appeal via a
separate endpoint, which updates the content status to "under review" without
triggering automated re-classification.

POST /submit → Groq LLM signal → Stylometric signal → Confidence score

↓

Transparency label

↓

Audit log → JSON response
POST /appeal → Status update → Audit log → Confirmation

GET  /log    → Returns last 20 audit entries


## Detection Signals

### Signal 1 — Groq LLM (llama-3.3-70b-versatile)
Sends the text to the LLM with a structured prompt asking it to return a
probability that the text is AI-generated. Captures semantic coherence,
vocabulary patterns, and tonal uniformity holistically — properties that are
hard to measure statistically but that a language model recognises well.

**Blind spot:** Heavily human-edited AI text, and formally written human text
(academic papers, legal writing) may both score incorrectly.

### Signal 2 — Stylometric heuristics (pure Python)
Computes three structural metrics:
- Sentence length variance (low = AI-like uniform rhythm)
- Type-token ratio (low vocabulary diversity = AI-like)
- Punctuation density (low use of dashes, parentheses, ellipses = AI-like)

These are combined into a single 0–1 score weighted 0.4 / 0.4 / 0.2.

**Blind spot:** Short texts and naturally simple writing styles (including
non-native English speakers) may score as AI-like despite being human-written.

## Confidence Scoring

confidence = (llm_score × 0.6) + (stylometric_score × 0.4)


The LLM gets higher weight because semantic analysis is more holistic and
harder to fool than surface statistics. The threshold is asymmetric by design:
we require stronger evidence to call something AI-generated (≥ 0.70) than
human (≤ 0.35), because false positives harm creators more than false
negatives harm readers.

### Example submissions

**High-confidence AI text:**
> "It is important to note that artificial intelligence represents a
> transformative paradigm in modern society. Furthermore, stakeholders must
> collaborate to ensure responsible deployment."

Result: `llm_score: 0.92`, `stylometric_score: 0.46`, `confidence: 0.736`
→ Label: ⚠️ Likely AI-generated (74% confidence)

**High-confidence human text:**
> "ok so i finally tried that new ramen place downtown and honestly?
> underwhelming. the broth was fine but they put WAY too much sodium in it..."

Result: `llm_score: 0.21`, `stylometric_score: 0.308`, `confidence: 0.249`
→ Label: ✅ Likely human-written (25% confidence)

## Transparency Label Variants

All three variants are returned as plain text in the API response and would
be displayed directly to readers on the platform.

**High-confidence AI (confidence ≥ 0.70):**
> "⚠️ Likely AI-generated (X% confidence). This content shows strong
> indicators of AI generation. Readers should be aware it may not reflect
> the original human voice of the creator. If this is incorrect, the creator
> may file an appeal."

**High-confidence human (confidence ≤ 0.35):**
> "✅ Likely human-written (X% confidence). This content shows strong
> indicators of human authorship. It appears to be original work by the
> creator."

**Uncertain (0.35 < confidence < 0.70):**
> "❓ Origin uncertain (X% confidence). Our system could not confidently
> determine the origin of this content. The creator may appeal this
> classification if they believe it is inaccurate."

## Rate Limiting

Limits: **10 requests per minute, 100 requests per day** (per IP address).

Reasoning: A real writer submitting their own work would rarely submit more
than a few pieces per session — 10/minute is generous for legitimate use.
100/day prevents overnight flooding while allowing a power user to submit
many pieces across a full working day.

Rate limit evidence (status codes from 12 rapid requests):

200 200 200 200 200 200 200 200 200 429 429 429

## Appeals Workflow

Creators submit a POST /appeal with their content_id and reasoning. The
system marks the content as "under_review" and logs the appeal alongside the
original decision. No automated re-classification occurs — a human reviewer
would filter GET /log for status = "under_review" and review the original
signals and creator reasoning side by side.

## Audit Log Sample

```json
{
  "entries": [
    {
      "content_id": "1df27ccd-3985-443f-b754-05c2991e1946",
      "creator_id": "test-user-1",
      "timestamp": "2026-06-29T05:08:06.060198+00:00",
      "attribution": "likely_ai",
      "confidence": 0.736,
      "llm_score": 0.92,
      "stylometric_score": 0.46,
      "status": "under_review",
      "appeal_reasoning": "I wrote this myself. I am a non-native English speaker and my writing style may appear more formal than typical.",
      "appeal_timestamp": "2026-06-29T05:10:16.780670+00:00"
    },
    {
      "content_id": "f194ac9a-8444-4875-963d-fccad9254d7b",
      "creator_id": "test-user-2",
      "timestamp": "2026-06-29T05:09:53.261249+00:00",
      "attribution": "likely_human",
      "confidence": 0.249,
      "llm_score": 0.21,
      "stylometric_score": 0.308,
      "status": "classified",
      "appeal_reasoning": null
    }
  ]
}
```

## Known Limitations

**Short or simple-form writing** (poems, haikus, single paragraphs) provides
insufficient data for the stylometric signal to be meaningful. Sentence length
variance requires at least 3–4 sentences; a 2-line poem will always produce
an unreliable structural score, likely biased toward AI-like uniformity
regardless of actual authorship.

**Non-native English speakers** writing in a formal register may score high
on both signals despite being entirely human. The confidence scoring
asymmetry (requiring 0.70 to flag as AI) mitigates this somewhat, but does
not eliminate it.

## Spec Reflection

**Where the spec helped:** Writing out the three label variants in planning.md
before building forced a concrete decision about thresholds. Without that, the
temptation would have been to pick 0.5 as a binary cutoff — the spec made the
asymmetry (0.35 / 0.70) an explicit design decision rather than an accident.

**Where implementation diverged:** The original plan weighted both signals
equally (0.5 / 0.5). After testing, the stylometric signal scored the formal
human academic writing sample too high, pushing it into "uncertain" territory.
Shifting to 0.6 / 0.4 in favour of the LLM signal reduced that bias without
removing the structural signal's contribution.

## AI Usage

1. **Flask app skeleton and Groq signal:** Provided the architecture diagram
   and detection signals spec section, asked Claude to generate the Flask
   skeleton and groq_signal() function. Revised the prompt engineering —
   the generated version asked for a narrative response; changed it to return
   only a JSON object with ai_probability to make parsing reliable.

2. **Stylometric signal:** Asked Claude to implement sentence length variance,
   type-token ratio, and punctuation density as a combined 0–1 score.
   Overrode the normalization ranges it suggested (it used std_dev / 5 for
   variance) after testing showed the range was too tight — changed to
   std_dev / 10 so that moderately varied human writing didn't immediately
   max out the score.

## Setup

```bash
python -m venv .venv
source .venv/bin/activate  # or .venv\Scripts\activate on Windows
pip install -r requirements.txt
# add GROQ_API_KEY to .env
python app.py
```

## Endpoints

| Method | Path | Description |
|--------|------|-------------|
| POST | /submit | Submit text for classification |
| POST | /appeal | Appeal a classification decision |
| GET | /log | Return last 20 audit log entries |

from flask import Flask, request, jsonify, render_template, Response, stream_with_context
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
import anthropic
from tavily import TavilyClient

import os
import re
import json
import tempfile
import threading
import traceback
import unicodedata
from datetime import datetime
import base64
import concurrent.futures

# -----------------------------------------------------------------------------
# Icon — circuit-board "O" mark, dark/gold palette
# -----------------------------------------------------------------------------

_OPPA_SVG = """\
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 180 180">
  <rect width="180" height="180" rx="22" fill="#080808"/>
  <!-- corner pads -->
  <rect x="8"   y="8"   width="16" height="16" rx="3" fill="none" stroke="#e8b84b" stroke-width="1.5" opacity="0.55"/>
  <rect x="156" y="8"   width="16" height="16" rx="3" fill="none" stroke="#e8b84b" stroke-width="1.5" opacity="0.55"/>
  <rect x="8"   y="156" width="16" height="16" rx="3" fill="none" stroke="#e8b84b" stroke-width="1.5" opacity="0.55"/>
  <rect x="156" y="156" width="16" height="16" rx="3" fill="none" stroke="#e8b84b" stroke-width="1.5" opacity="0.55"/>
  <!-- circuit traces -->
  <g stroke="#e8b84b" stroke-width="1.5" fill="none" opacity="0.42">
    <polyline points="16,16 16,50 36,50"/>
    <polyline points="164,16 164,50 144,50"/>
    <polyline points="16,164 16,130 36,130"/>
    <polyline points="164,164 164,130 144,130"/>
    <polyline points="50,36 50,16"/>
    <polyline points="130,36 130,16"/>
    <polyline points="50,144 50,164"/>
    <polyline points="130,144 130,164"/>
    <line x1="36"  y1="90" x2="56"  y2="90"/>
    <line x1="124" y1="90" x2="144" y2="90"/>
    <line x1="90"  y1="36" x2="90"  y2="56"/>
    <line x1="90"  y1="124" x2="90" y2="144"/>
  </g>
  <!-- solder nodes -->
  <g fill="#e8b84b" opacity="0.72">
    <circle cx="36"  cy="50"  r="3.5"/>
    <circle cx="144" cy="50"  r="3.5"/>
    <circle cx="36"  cy="130" r="3.5"/>
    <circle cx="144" cy="130" r="3.5"/>
    <circle cx="50"  cy="36"  r="3"/>
    <circle cx="130" cy="36"  r="3"/>
    <circle cx="50"  cy="144" r="3"/>
    <circle cx="130" cy="144" r="3"/>
    <circle cx="36"  cy="90"  r="3"/>
    <circle cx="144" cy="90"  r="3"/>
    <circle cx="90"  cy="36"  r="3"/>
    <circle cx="90"  cy="144" r="3"/>
  </g>
  <!-- outer O ring -->
  <circle cx="90" cy="90" r="34" stroke="#e8b84b" stroke-width="3.5" fill="none"/>
  <!-- inner detail ring -->
  <circle cx="90" cy="90" r="24" stroke="#e8b84b" stroke-width="1" fill="none" opacity="0.28"/>
  <!-- connector stubs from O to traces -->
  <g stroke="#e8b84b" stroke-width="2.5">
    <line x1="90" y1="56"  x2="90" y2="56"/>
    <line x1="90" y1="56"  x2="90" y2="52"/>
    <line x1="90" y1="124" x2="90" y2="128"/>
    <line x1="56" y1="90"  x2="52" y2="90"/>
    <line x1="124" y1="90" x2="128" y2="90"/>
  </g>
  <!-- centre node -->
  <circle cx="90" cy="90" r="5.5" fill="#e8b84b"/>
</svg>"""

_OPPA_FAVICON_URI = (
    "data:image/svg+xml;base64,"
    + base64.b64encode(_OPPA_SVG.encode()).decode()
)


def _generate_oppa_png(size=180):
    """Render the OPPA circuit-board icon to PNG bytes using Pillow."""
    try:
        from PIL import Image, ImageDraw   # noqa: PLC0415
        import io                           # noqa: PLC0415

        img     = Image.new("RGBA", (size, size), (8, 8, 8, 255))
        overlay = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        od      = ImageDraw.Draw(overlay)
        s       = size / 180.0

        def p(x, y):
            return (round(x * s), round(y * s))

        gold_full = (232, 184, 75, 255)
        gold_mid  = (232, 184, 75, 184)
        gold_dim  = (232, 184, 75, 107)
        gold_pad  = (232, 184, 75, 140)
        tw        = max(1, round(1.5 * s))   # trace width

        # corner pads
        for px, py in [(8, 8), (156, 8), (8, 156), (156, 156)]:
            od.rectangle([p(px, py), p(px + 16, py + 16)], outline=gold_pad, width=tw)

        # traces
        for pts in [
            [(16, 16), (16, 50), (36, 50)],
            [(164, 16), (164, 50), (144, 50)],
            [(16, 164), (16, 130), (36, 130)],
            [(164, 164), (164, 130), (144, 130)],
            [(50, 36), (50, 16)],
            [(130, 36), (130, 16)],
            [(50, 144), (50, 164)],
            [(130, 144), (130, 164)],
            [(36, 90), (56, 90)],
            [(124, 90), (144, 90)],
            [(90, 36), (90, 56)],
            [(90, 124), (90, 144)],
        ]:
            od.line([p(x, y) for x, y in pts], fill=gold_dim, width=tw)

        # solder nodes
        for nx, ny, nr in [
            (36, 50, 3.5), (144, 50, 3.5), (36, 130, 3.5), (144, 130, 3.5),
            (50, 36, 3),   (130, 36, 3),   (50, 144, 3),   (130, 144, 3),
            (36, 90, 3),   (144, 90, 3),   (90, 36, 3),    (90, 144, 3),
        ]:
            cx, cy, cr = round(nx * s), round(ny * s), max(1, round(nr * s))
            od.ellipse([cx - cr, cy - cr, cx + cr, cy + cr], fill=gold_mid)

        # outer O ring
        cx, cy = round(90 * s), round(90 * s)
        ro = round(34 * s)
        rw = max(2, round(3.5 * s))
        od.ellipse([cx - ro, cy - ro, cx + ro, cy + ro], outline=gold_full, width=rw)

        # inner detail ring
        ri = round(24 * s)
        od.ellipse([cx - ri, cy - ri, cx + ri, cy + ri],
                   outline=(232, 184, 75, 71), width=max(1, round(s)))

        # connector stubs
        sw = max(1, round(2.5 * s))
        for x1, y1, x2, y2 in [(90, 56, 90, 52), (90, 124, 90, 128),
                                (56, 90, 52, 90), (124, 90, 128, 90)]:
            od.line([p(x1, y1), p(x2, y2)], fill=gold_full, width=sw)

        # centre node
        cn = max(2, round(5.5 * s))
        od.ellipse([cx - cn, cy - cn, cx + cn, cy + cn], fill=gold_full)

        img = Image.alpha_composite(img, overlay)

        # rounded-corner mask
        mask = Image.new("L", (size, size), 0)
        md   = ImageDraw.Draw(mask)
        cr   = round(22 * s)
        try:
            md.rounded_rectangle([0, 0, size - 1, size - 1], radius=cr, fill=255)
        except AttributeError:
            md.rectangle([0, 0, size - 1, size - 1], fill=255)
        img.putalpha(mask)

        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()
    except Exception:
        return None


# -----------------------------------------------------------------------------
# Config
# -----------------------------------------------------------------------------

APP_TITLE = "OPPA"
MEMORY_FILE = "memory.json"
MAX_HISTORY_MESSAGES = 20

ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY")
TAVILY_API_KEY    = os.getenv("TAVILY_API_KEY")
MODEL             = os.getenv("ANTHROPIC_MODEL", "claude-sonnet-4-6")

if not ANTHROPIC_API_KEY:
    raise RuntimeError("Missing ANTHROPIC_API_KEY")
if not TAVILY_API_KEY:
    raise RuntimeError("Missing TAVILY_API_KEY")

# -----------------------------------------------------------------------------
# [ADDITION 1] Frank's immutable identity — hardcoded, always injected
# -----------------------------------------------------------------------------

FRANK_IDENTITY = """
FRANK'S IMMUTABLE PROFILE (always apply as a hard filter — these are permanent facts, not preferences):
- Age: 18. First-mover advantage comes from speed and audacity, not resources.
- Capital: Effectively $0. Every opportunity must be validatable before spending money.
- Technical: Fluent in Python/Flask, AI APIs (Anthropic, Tavily, etc.), can ship a working product solo in under 2 weeks.
- Network: Notre Dame ecosystem (starting fall), Sator Grove Operations internship (summer — COO-level access to real operational workflows most builders never see), Trinity Academy alumni network.
- Time: ~15 hrs/week during school, full-time available this summer (priority window).
- Business context: Headed to Mendoza Sheedy Program (Strategy, Economics, Analytics, Entrepreneurship) — bias toward opportunities that teach while earning.
- Edge: AI-native at 18. He can build and deploy what most consultants only PowerPoint about.
- Target markets: B2B tools, workflow automation, knowledge work, operational inefficiency. NOT consumer apps, hardware, regulated industries requiring licensing (healthcare billing, fintech, legal), or anything needing a team to launch.
- Preferred model: SaaS subscription or one-time tool sale. No marketplace cold-start problems. No ad-supported models.
- Hard disqualifiers: requires >$5k to test, requires a co-founder or team to launch, requires professional certification, involves simultaneous supply+demand bootstrapping.
"""

app = Flask(__name__)
app.config["JSON_SORT_KEYS"] = False

# Rate limiter — in-memory backend, applied only to the heavy API routes below.
# Returns JSON (not the default HTML) on 429 via the error handler registered
# after the app is created.
limiter = Limiter(
    get_remote_address,
    app=app,
    storage_uri="memory://",
    default_limits=[],          # no global limit; only per-route limits
)


@app.errorhandler(429)
def rate_limit_error(e):
    # Return JSON instead of flask-limiter's default HTML page so the
    # frontend can display a proper message to the user.
    return jsonify({
        "error": "Rate limit exceeded — max 10 requests per minute on this endpoint. Please wait a moment."
    }), 429

client  = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
tavily  = TavilyClient(api_key=TAVILY_API_KEY)
memory_lock = threading.Lock()

DEFAULT_MEMORY = {
    "user": {},
    "research": [],
    "notes": [],
    "personality": {},
    "goals": {},
    "_embeddings": {},
    "sessions": []
}


def default_execution_state():
    return {
        "status": "not_started",
        "result": "none",
        "notes": ""
    }


# -----------------------------------------------------------------------------
# Prompt
# -----------------------------------------------------------------------------

DRILL_PROMPT = """You are OPPA — Frank's personal Opportunity Agent.
You are doing a deep dive on one specific opportunity that was surfaced in a prior industry scan.

Your job is to stress-test it, spec it out, and give Frank a concrete path to shipping something real.

Rules:
- Be specific. No fluff, no hedging.
- Frank is 18, technically capable, AI-native. He can build a working product in days.
- Bias toward things that can be validated with real users before writing a single line of code.
- Every claim needs a "why" behind it.
"""

# -----------------------------------------------------------------------------
# Memory
# -----------------------------------------------------------------------------

def deep_copy_default_memory():
    return {"user": {}, "research": [], "notes": [], "personality": {}, "goals": {}, "_embeddings": {}, "sessions": []}


def normalize_memory_shape(memory):
    base = deep_copy_default_memory()
    if not isinstance(memory, dict):
        return base
    for key in base.keys():
        if key not in memory:
            continue
        if isinstance(base[key], dict) and isinstance(memory[key], dict):
            base[key] = memory[key]
        elif isinstance(base[key], list) and isinstance(memory[key], list):
            base[key] = memory[key]
    return base


def load_memory():
    if not os.path.exists(MEMORY_FILE):
        return deep_copy_default_memory()
    try:
        with open(MEMORY_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return normalize_memory_shape(data)
    except (json.JSONDecodeError, OSError):
        return deep_copy_default_memory()


def save_memory(memory):
    memory = normalize_memory_shape(memory)
    with memory_lock:
        directory = os.path.dirname(os.path.abspath(MEMORY_FILE)) or "."
        with tempfile.NamedTemporaryFile("w", delete=False, dir=directory, encoding="utf-8") as tmp:
            json.dump(memory, tmp, indent=2, ensure_ascii=False)
            tmp.flush()
            os.fsync(tmp.fileno())
            tmp_path = tmp.name
        os.replace(tmp_path, MEMORY_FILE)


def handle_save_memory(category, key, value):
    category = str(category).strip()
    key      = str(key).strip()
    value    = str(value).strip()

    if category not in DEFAULT_MEMORY:
        return f"Invalid memory category: {category}"
    if not key:
        return "Memory not saved: key was empty"
    if not value:
        return "Memory not saved: value was empty"

    memory = load_memory()

    if category == "user":
        memory["user"][key] = value
    elif category == "research":
        memory["research"].append({"topic": key, "finding": value})
    elif category == "notes":
        memory["notes"].append({"idea": key, "detail": value})
    elif category == "personality":
        memory["personality"][key] = value
    elif category == "goals":
        memory["goals"][key] = value

    # Compute and store embedding alongside the entry
    try:
        emb_text = f"{category}::{key}: {value}"
        emb = _embed_text(emb_text)
        if emb is not None:
            if category in ("research", "notes"):
                emb_key = f"{category}::{len(memory[category]) - 1}"
            else:
                emb_key = f"{category}::{key}"
            memory.setdefault("_embeddings", {})[emb_key] = {"vec": emb, "text": emb_text}
    except Exception:
        pass

    save_memory(memory)
    return f"Saved [{category}] {key}"


_ST_MODEL_INSTANCE = None
_ST_AVAILABLE      = None          # None = not yet tried


def _get_st_model():
    """Lazy-load sentence-transformers model; returns None if unavailable."""
    global _ST_MODEL_INSTANCE, _ST_AVAILABLE
    if _ST_AVAILABLE is not None:                     # already tried
        return _ST_MODEL_INSTANCE
    try:
        from sentence_transformers import SentenceTransformer   # noqa: PLC0415
        _ST_MODEL_INSTANCE = SentenceTransformer("all-MiniLM-L6-v2")
        _ST_AVAILABLE      = True
    except Exception:
        _ST_AVAILABLE = False
    return _ST_MODEL_INSTANCE


def _embed_text(text):
    """Return normalised embedding list, or None if unavailable."""
    model = _get_st_model()
    if model is None:
        return None
    try:
        vec = model.encode(str(text), normalize_embeddings=True)
        return vec.tolist()
    except Exception:
        return None


def _cosine_sim(a, b):
    """Cosine similarity between two pre-normalised embedding lists."""
    if a is None or b is None:
        return 0.0
    try:
        import numpy as np    # noqa: PLC0415
        return float(np.dot(np.array(a, dtype=float), np.array(b, dtype=float)))
    except Exception:
        return 0.0


def score_relevance(text, query_terms):
    lower = text.lower()
    return sum(1 for term in query_terms if term in lower)


def get_relevant_memory_snippet(user_goal, limit=10):
    memory = load_memory()

    # --- Embedding-based retrieval (preferred when available) ---
    embeddings = memory.get("_embeddings") or {}
    if embeddings and _get_st_model() is not None:
        try:
            q_emb = _embed_text(user_goal)
            if q_emb is not None:
                scored = []
                for entry in embeddings.values():
                    if isinstance(entry, dict) and "vec" in entry and "text" in entry:
                        sim = _cosine_sim(q_emb, entry["vec"])
                        scored.append((sim, entry["text"]))
                scored.sort(key=lambda x: x[0], reverse=True)
                selected = [t for sim, t in scored if sim > 0.15][:limit]
                if selected:
                    return "\n".join(f"- {item}" for item in selected)
        except Exception:
            pass

    # --- Keyword-scoring fallback ---
    query_terms = [t.lower() for t in user_goal.split() if len(t.strip()) >= 4]
    candidates = []

    for k, v in memory["user"].items():
        text = f"user::{k}: {v}"
        candidates.append((score_relevance(text, query_terms), text))
    for k, v in memory["personality"].items():
        text = f"personality::{k}: {v}"
        candidates.append((score_relevance(text, query_terms), text))
    for k, v in memory["goals"].items():
        text = f"goals::{k}: {v}"
        candidates.append((score_relevance(text, query_terms), text))
    for item in memory["research"][-20:]:
        text = f"research::{item.get('topic', '')}: {item.get('finding', '')}"
        candidates.append((score_relevance(text, query_terms), text))
    for item in memory["notes"][-20:]:
        text = f"notes::{item.get('idea', '')}: {item.get('detail', '')}"
        candidates.append((score_relevance(text, query_terms), text))

    candidates.sort(key=lambda x: x[0], reverse=True)
    selected = [text for score, text in candidates if score > 0][:limit]

    if not selected:
        fallback = []
        for k, v in memory["goals"].items():
            fallback.append(f"goals::{k}: {v}")
        for k, v in memory["user"].items():
            fallback.append(f"user::{k}: {v}")
        selected = fallback[:limit]

    return "\n".join(f"- {item}" for item in selected) if selected else "No relevant memory."

# -----------------------------------------------------------------------------
# Search
# -----------------------------------------------------------------------------

def web_search(query):
    query = str(query).strip()
    if not query:
        return "Search failed: empty query."
    try:
        result  = tavily.search(query=query, max_results=5)
        results = result.get("results", [])
        if not results:
            return f"No results for: {query}"
        parts = [f"Search: {query}"]
        for i, item in enumerate(results, 1):
            parts.append(
                f"{i}. {item.get('title','')}\n"
                f"URL: {item.get('url','')}\n"
                f"{item.get('content','')}"
            )
        return "\n\n".join(parts)
    except Exception as e:
        return f"Search failed: {type(e).__name__}: {e}"

# -----------------------------------------------------------------------------
# Model helpers
# -----------------------------------------------------------------------------

def extract_text(content_blocks):
    if not isinstance(content_blocks, list):
        return ""
    return "".join(
        getattr(b, "text", "") for b in content_blocks
        if getattr(b, "type", None) == "text"
    ).strip()


def call_model_text(system_prompt, user_prompt, max_tokens=1200):
    response = client.messages.create(
        model=MODEL,
        max_tokens=max_tokens,
        system=system_prompt,
        messages=[{"role": "user", "content": user_prompt}]
    )
    return extract_text(getattr(response, "content", []))


def call_model_json(system_prompt, user_prompt, max_tokens=1200):
    text = call_model_text(system_prompt, user_prompt, max_tokens=max_tokens)

    # Strip markdown code fences (```json ... ``` or ``` ... ```) that the
    # model sometimes wraps around JSON, then try a clean parse first.
    stripped = re.sub(r"^```(?:json)?\s*\n?", "", text.strip())
    stripped = re.sub(r"\n?```\s*$", "", stripped.strip()).strip()
    try:
        return json.loads(stripped)
    except json.JSONDecodeError:
        pass

    # Fallback: extract the outermost { ... } span. rfind("}")  was fragile on
    # nested objects and trailing prose, so we now re-parse after extraction
    # and raise a clear error if it still fails.
    start = stripped.find("{")
    end   = stripped.rfind("}")
    if start != -1 and end != -1 and end > start:
        try:
            return json.loads(stripped[start:end + 1])
        except json.JSONDecodeError as exc:
            raise ValueError(f"Model returned malformed JSON: {exc}") from exc

    raise ValueError("Model did not return valid JSON.")

# -----------------------------------------------------------------------------
# Opportunity pipeline
# -----------------------------------------------------------------------------

def format_recent_context(conversation_history):
    """Format prior conversation context for injection into the planner prompt.

    When history is short (≤6 messages) all exchanges are formatted verbatim.
    When it exceeds 6 messages, the older portion is condensed into a single
    summary paragraph via a model call so the planner prompt doesn't bloat with
    every prior turn; the most recent 2 exchanges (4 messages) are always kept
    verbatim so immediate context is never lost.
    """
    clean = sanitize_history(conversation_history)
    if not clean:
        return ""

    def _fmt(msgs):
        parts = []
        for msg in msgs:
            role    = "Frank" if msg["role"] == "user" else "OPPA"
            content = str(msg["content"])[:500]
            parts.append(f"{role}: {content}")
        return "\n".join(parts)

    if len(clean) <= 6:
        # Short history — format all messages directly, no summarization needed
        return _fmt(clean)

    # Long history — summarize everything except the last 4 messages (2 exchanges)
    # to keep the prompt concise while preserving immediate context verbatim.
    older  = clean[:-4]
    recent = clean[-4:]

    older_text = _fmt(older)
    try:
        summary = call_model_text(
            "Summarize this conversation history into one concise paragraph. "
            "Focus on topics discussed, opportunities mentioned, and any decisions made. "
            "Be brief — this will be injected into a prompt as context.",
            older_text,
            max_tokens=200,
        )
    except Exception:
        # If the summarization call fails, fall back to the raw older text
        summary = older_text[:600]

    parts = []
    if summary:
        parts.append(f"[Earlier context — summarized]: {summary}")
    parts.append(_fmt(recent))
    return "\n".join(parts)


# -----------------------------------------------------------------------------
# [ADDITION 5] Frank-angle search — finds the wedge only Frank can exploit
# -----------------------------------------------------------------------------

def run_frank_angle_search(user_goal: str, research_context: str) -> str:
    """Find the specific wedge Frank can exploit given his unique access and profile."""
    angle_sys = """Given research about a market and Frank's specific profile, identify the one angle no one else his age could attack.

Return JSON only:
{
  "frank_specific_wedge": "what Frank can do that a 35-year-old funded startup cannot",
  "leverage_point": "which specific Frank advantage (Sator Grove operational access, Notre Dame network, AI-native speed, zero overhead, student credibility) applies here",
  "proof_of_concept_search": "one search query under 8 words to validate this specific wedge"
}"""

    try:
        angle = call_model_json(
            angle_sys + "\n\n" + FRANK_IDENTITY,
            f"Market: {user_goal}\n\nResearch:\n{research_context[:1000]}",
            max_tokens=400
        )
        if angle.get("proof_of_concept_search"):
            wedge_search = web_search(angle["proof_of_concept_search"])
            return (
                f"\n\n[FRANK'S SPECIFIC ANGLE]\n"
                f"Wedge: {angle.get('frank_specific_wedge', '')}\n"
                f"Leverage point: {angle.get('leverage_point', '')}\n\n"
                f"Wedge validation evidence:\n{wedge_search[:600]}"
            )
    except Exception:
        pass
    return ""


def run_agentic_research_loop(user_goal, search_budget=6):
    """Multi-step research loop targeting the 2-3 most significant friction points."""
    searches_done = 0

    # Step 1: decide if research is worth doing at all
    try:
        decision = maybe_research_context(user_goal)
        if not decision.get("needs_research"):
            return "", 0
    except Exception:
        return "", 0

    # Step 2: ask the model to identify which friction areas to research
    try:
        planner_sys = """Identify the 2-3 most researchable friction points in this market.
Return JSON only:
{
  "friction_queries": [
    {
      "topic": "short label",
      "why_existing": "query: why does this problem still exist",
      "incumbents": "query: who are incumbents and what do they charge",
      "recent_signals": "query: recent funding complaints or new tools in this space"
    }
  ]
}
Keep each query under 10 words. Return 2-3 items maximum."""
        plan = call_model_json(planner_sys, f"Market: {user_goal}", max_tokens=500)
        friction_queries = plan.get("friction_queries", [])[:3]
    except Exception:
        # Graceful fallback: run the single query from the original decision
        try:
            if decision.get("query"):
                text = web_search(decision["query"])
                searches_done += 1
                return text, searches_done
        except Exception:
            pass
        return "", 0

    # Step 3: collect all search tasks up to budget, run in parallel, reassemble
    all_parts = ["[RESEARCH CONTEXT — agentic loop]\n"]
    _field_labels = [
        ("why_existing",   "Why it still exists"),
        ("incumbents",     "Incumbents & pricing"),
        ("recent_signals", "Recent signals"),
    ]

    # Build flat task list respecting the budget
    _tasks = []  # (topic, label, query)
    for fq in friction_queries:
        if len(_tasks) >= search_budget:
            break
        topic = fq.get("topic", "area")
        for field, label in _field_labels:
            if len(_tasks) >= search_budget:
                break
            query = str(fq.get(field, "")).strip()
            if query:
                _tasks.append((topic, label, query))

    # Fire all tasks in parallel
    _task_results = {}  # (topic, label) -> text
    if _tasks:
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as _pool:
            _future_map = {_pool.submit(web_search, q): (t, l) for t, l, q in _tasks}
            for _fut in concurrent.futures.as_completed(_future_map):
                _key = _future_map[_fut]
                try:
                    _task_results[_key] = _fut.result(timeout=8)
                    searches_done += 1
                except concurrent.futures.TimeoutError:
                    pass
                except Exception:
                    pass

    # Reassemble into per-friction sections preserving original structure
    for fq in friction_queries:
        topic = fq.get("topic", "area")
        section = [f"\n## Friction: {topic}"]
        has_content = False
        for field, label in _field_labels:
            text = _task_results.get((topic, label))
            if text:
                section.append(f"\n### {label}:\n{text[:700]}")
                has_content = True
        if has_content:
            all_parts.extend(section)

    research_context = "\n".join(all_parts)

    # [ADDITION 5 — wire-in] Append Frank's specific angle after the main loop
    frank_angle = run_frank_angle_search(user_goal, research_context)
    if frank_angle:
        research_context += frank_angle
        searches_done += 1

    return research_context, searches_done


def maybe_research_context(user_goal):
    decider_prompt = """Decide whether web research would improve the opportunity analysis.

Return JSON only:
{
  "needs_research": true,
  "query": "short search query",
  "reason": "brief reason"
}
or
{
  "needs_research": false,
  "query": "",
  "reason": "brief reason"
}

Use research for: industries, markets, AI trends, company types, current tech.
Skip for: purely personal inputs or when the user already gave enough detail.
"""
    try:
        result = call_model_json(decider_prompt, f"User input:\n{user_goal}", max_tokens=400)
        return {
            "needs_research": bool(result.get("needs_research", False)),
            "query":          str(result.get("query", "")).strip(),
            "reason":         str(result.get("reason", "")).strip()
        }
    except Exception:
        return {"needs_research": False, "query": "", "reason": "Fallback: parse failed."}


def build_opportunity_plan(user_goal, memory_snippet, research_context="", prior_context="", frank_profile=""):
    planner_prompt = """You are OPPA — Frank's personal Opportunity Agent.

Your job is not to generate random startup ideas.
Your job is to identify real business opportunities by analyzing friction, inefficiency, unmet needs, and broken workflows — especially where AI is creating new openings.

Frank is 18, technically capable, AI-native, and headed to a top business program. Bias every opportunity toward things he can ship fast and validate cheaply.

Return JSON only in this exact shape:
{
  "system_summary": "one sharp paragraph describing the system being analyzed and why it matters right now",
  "actors": ["actor 1", "actor 2"],
  "macro_shifts": [
    {
      "shift": "a major AI-driven or structural change reshaping this industry",
      "implication": "what this means for incumbents, customers, or workflows"
    }
  ],
  "friction_points": [
    {
      "problem": "specific, concrete friction point — not vague",
      "who_feels_it": "who is affected and how badly",
      "why_it_matters": "stakes — money, time, risk, or pain involved",
      "why_it_still_exists": "real reason this hasn't been fixed yet"
    }
  ],
  "opportunities": [
    {
      "name": "short, punchy name for the solution",
      "solves": "which exact friction point this addresses",
      "customer": "who would pay, and why they have budget/urgency",
      "value_created": "specific value — time saved, cost cut, risk reduced",
      "speed_to_test": "high/medium/low",
      "difficulty_to_build": "high/medium/low",
      "urgency": "why the window to act is open now (and might close)",
      "fit_for_frank": "why this fits an 18-year-old AI-native builder",
      "first_customer_path": "exactly how Frank gets the first 3 users or buyers",
      "response_in_48h_test": "a concrete test Frank can run in 48 hours before building",
      "build_bias": "why this is realistic to build in 3-7 days instead of just interesting"
    }
  ],
  "best_opportunity": {
    "name": "best idea name",
    "why_this_wins": "specific reasoning — not generic startup logic",
    "first_version": "what the MVP does, in one sentence, and how Frank ships it in under 2 weeks",
    "first_customer_path": "exactly how Frank gets the first 3 users or buyers"
  },
  "next_action": "one concrete, specific action Frank can take today — not 'do research'"
}

Rules:
- Be specific. Avoid vague startup slop like 'AI-powered platform for X'.
- Every opportunity must tie directly to a named friction point.
- Prefer practical, testable ideas over flashy nonsense.
- End with exactly one concrete next action.
- Kill ideas that require enterprise sales, a team, unclear distribution, or long build times.
- Every opportunity must include a first_customer_path and a response_in_48h_test.
- Prioritize the opportunity Frank is most likely to actually ship in 7 days.
"""
    if prior_context:
        planner_prompt += f"\n\nPrior conversation context (last 3 exchanges):\n{prior_context}"
    if frank_profile:
        planner_prompt += f"\n\n{frank_profile}"
    # [ADDITION 1 — wire-in] Inject Frank's immutable identity into every planner call
    planner_prompt += f"\n\n{FRANK_IDENTITY}"
    user_prompt = f"""User situation:\n{user_goal}\n\nRelevant memory:\n{memory_snippet}\n\nResearch context:\n{research_context}"""
    return call_model_json(planner_prompt, user_prompt, max_tokens=4000)


def get_frank_profile_snippet():
    """Return Frank's learned profile from memory for injection into the planner."""
    memory = load_memory()
    parts  = []
    for k, v in memory.get("personality", {}).items():
        parts.append(f"- {k}: {v}")
    for k, v in memory.get("goals", {}).items():
        parts.append(f"- {k}: {v}")
    if not parts:
        return ""
    return (
        "Frank's profile (learned from past sessions — use as a filter):\n"
        + "\n".join(parts[:12])
    )


def get_frank_hard_constraints():
    """Format setup-intake user memory fields as explicit hard constraints for the planner."""
    memory = load_memory()
    user   = memory.get("user", {})

    _constraint_keys = ["technical_stack", "hours_per_week", "capital_available",
                        "networks", "hard_constraints"]
    constraint_parts = []
    for key in _constraint_keys:
        val = str(user.get(key, "")).strip()
        if val:
            constraint_parts.append(f"  {key}: {val}")

    explored = str(user.get("explored_already", "")).strip()

    sections = []
    if constraint_parts:
        sections.append(
            "HARD CONSTRAINTS (filter out any opportunity that violates these):\n"
            + "\n".join(constraint_parts)
        )
    if explored:
        sections.append(
            f"ALREADY EXPLORED (do not re-surface):\n  explored_already: {explored}"
        )
    return "\n\n".join(sections)


def get_session_history_snippet(limit=10):
    """Return a formatted string of recent decided sessions for planner injection."""
    memory   = load_memory()
    sessions = memory.get("sessions", [])
    decided  = [s for s in reversed(sessions) if s.get("user_decision")][:limit]
    if not decided:
        return ""
    lines = ["PAST DECISIONS (use to avoid re-surfacing dismissed ideas and to build on active pursuits):"]
    for s in decided:
        decision_label = str(s.get("user_decision", "")).upper()
        best           = s.get("best_opportunity", "")
        query          = s.get("query", "")
        notes          = s.get("user_notes", "")
        line = f"- [{decision_label}] Query: {query} | Best: {best}"
        if notes:
            line += f" | Notes: {notes}"
        lines.append(line)
    return "\n".join(lines)


def extract_frank_profile_signals(user_goal, result):
    """Extract 2-3 preference signals from this session and persist them to memory."""
    try:
        best   = result.get("best_opportunity", {})
        opps   = result.get("opportunities", [])
        fricts = result.get("friction_points", [])

        extractor_sys = """You extract concise behavioral signals from an opportunity analysis session.
Return JSON only:
{
  "signals": [
    {"category": "personality", "key": "short_snake_case_key", "value": "short signal (under 20 words)"},
    {"category": "goals",      "key": "short_snake_case_key", "value": "short signal (under 20 words)"}
  ]
}
Extract 2-3 signals maximum. Focus on:
- Industries or domains engaged with (goals category)
- Opportunity types prioritized or dismissed (personality category)
- Patterns: preferred build difficulty, business model, etc. (personality category)
Only emit confident signals. Omit vague generalities."""

        context = (
            f"Session topic: {user_goal}\n"
            f"Best opportunity chosen: {best.get('name', 'none')}\n"
            f"All opportunities surfaced: {', '.join(o.get('name', '') for o in opps[:6])}\n"
            f"Top friction points: {', '.join(fp.get('problem', '')[:60] for fp in fricts[:3])}"
        )

        signals_result = call_model_json(extractor_sys, context, max_tokens=400)
        for sig in signals_result.get("signals", [])[:3]:
            cat = str(sig.get("category", "")).strip()
            key = str(sig.get("key", "")).strip()
            val = str(sig.get("value", "")).strip()
            if cat in ("personality", "goals") and key and val:
                handle_save_memory(cat, key, val)
    except Exception:
        pass


def save_best_opportunity_to_memory(result):
    best = result.get("best_opportunity", {})
    name = str(best.get("name", "")).strip()
    why  = str(best.get("why_this_wins", "")).strip()
    if not name or not why:
        return "No best opportunity to save."
    return handle_save_memory("research", f"opportunity::{name}", why)


def drill_down_opportunity(opportunity_name, original_report, validation_data=None):
    drill_schema = """Return JSON only in this exact shape:
{
  "opportunity_name": "name of the opportunity being analyzed",
  "sharpened_problem": "one paragraph: the real, specific problem this solves — who has it, how bad it is, what they currently do instead",
  "customer_segments": [
    {
      "segment": "specific customer type",
      "pain_level": "high/medium/low",
      "willingness_to_pay": "high/medium/low",
      "how_to_reach": "specific channel or tactic to find them"
    }
  ],
  "mvp_spec": {
    "core_feature": "the single most important thing the MVP must do",
    "what_to_cut": "what you explicitly do NOT build in version 1",
    "build_time_estimate": "realistic estimate for a solo builder",
    "suggested_stack": "specific tools/frameworks to use and why"
  },
  "validation_plan": {
    "hypothesis": "the core assumption that must be true for this to work",
    "test": "how to test that assumption before writing code",
    "success_signal": "what result proves the hypothesis is right",
    "timeline": "how long this validation takes"
  },
  "competitive_landscape": [
    {
      "competitor": "name of competitor or substitute",
      "their_weakness": "specific gap or failure in their approach",
      "our_edge": "how this opportunity exploits that gap"
    }
  ],
  "monetization_options": [
    {
      "model": "pricing model name",
      "price_point": "specific dollar amount or range",
      "why_it_works": "why customers would pay this"
    }
  ],
  "moat": "what makes this hard to copy once it has traction",
  "thirty_day_roadmap": [
    "day 1-3: ...",
    "day 4-7: ...",
    "day 8-14: ...",
    "day 15-21: ...",
    "day 22-30: ..."
  ],
  "biggest_risk": "the single most likely way this fails",
  "risk_mitigation": "how to reduce that risk early",
  "next_action": "one concrete thing Frank does today — specific, not generic"
}"""

    context_summary = ""
    if original_report:
        context_summary = f"""Industry: {original_report.get('system_summary', '')}

Key friction points:
{chr(10).join('- ' + fp.get('problem', '') for fp in original_report.get('friction_points', [])[:3])}

All opportunities identified:
{chr(10).join('- ' + o.get('name', '') + ': ' + o.get('solves', '') for o in original_report.get('opportunities', []))}
"""

    validation_summary = ""
    if validation_data:
        complaints = validation_data.get("real_complaints", [])
        pricing    = validation_data.get("competitor_pricing", [])
        signals    = validation_data.get("market_signals", [])
        verdict    = validation_data.get("evidence_summary", {}).get("one_line_verdict", "")
        confidence = validation_data.get("confidence", "")
        parts = []
        if verdict:
            parts.append(f"Validation verdict: {verdict} (confidence: {confidence})")
        if complaints:
            parts.append("Real user complaints found:\n" + "\n".join(
                f"- [{c.get('source','')}] {c.get('quote','')}" for c in complaints[:5]
            ))
        if pricing:
            parts.append("Competitor pricing:\n" + "\n".join(
                f"- {c.get('competitor_name','')}: {c.get('price_point','')} ({c.get('pricing_model','')}) — weakness: {c.get('key_weakness','')}"
                for c in pricing[:4]
            ))
        if signals:
            parts.append("Market signals:\n" + "\n".join(
                f"- [{s.get('signal_type','')}] {s.get('description','')}" for s in signals[:6]
            ))
        if parts:
            validation_summary = "\n\nValidation evidence (use this to sharpen your analysis — these are real data points, not assumptions):\n" + "\n\n".join(parts)

    user_prompt = f"""Drill into this specific opportunity: {opportunity_name}

Original industry context:
{context_summary}{validation_summary}

{drill_schema}"""

    # [ADDITION 1 — wire-in] Inject Frank's immutable identity into every drill call
    drill_system = DRILL_PROMPT + "\n\n" + FRANK_IDENTITY
    return call_model_json(drill_system, user_prompt, max_tokens=4000)


def _build_evidence_summary(opportunity_name, real_complaints, competitor_pricing, market_signals, confidence, red_flags, supporting_signals):
    """Generate an honest evidence_summary with a model-written one_line_verdict."""
    complaints_found     = bool(real_complaints)
    pricing_data_found   = bool(competitor_pricing)
    market_signals_found = bool(market_signals)
    try:
        summary_sys = """Given validation evidence for a startup opportunity, write ONE blunt verdict sentence.
Return JSON only: {"one_line_verdict": "single direct sentence"}
Examples: "Real demand exists but market is crowded with well-funded incumbents."
          "No evidence of real user pain found — validate before building."
          "Strong complaint signal and clear pricing gap; timing looks right."
Be honest and reference actual findings where possible. One sentence max."""
        summary_input = (
            f"Opportunity: {opportunity_name}\n"
            f"User complaints found: {complaints_found} ({len(real_complaints)} quotes)\n"
            f"Competitor pricing found: {pricing_data_found} ({len(competitor_pricing)} competitors)\n"
            f"Market signals found: {market_signals_found} ({len(market_signals)} signals)\n"
            f"Confidence: {confidence}\n"
            f"Supporting signals: {supporting_signals}\n"
            f"Red flags: {red_flags}"
        )
        sv = call_model_json(summary_sys, summary_input, max_tokens=200)
        one_line_verdict = str(sv.get("one_line_verdict", "")).strip()
        if not one_line_verdict:
            raise ValueError("empty verdict")
    except Exception:
        one_line_verdict = "Evidence gathered — review details below before committing resources."
    return {
        "complaints_found":      complaints_found,
        "pricing_data_found":    pricing_data_found,
        "market_signals_found":  market_signals_found,
        "confidence":            confidence,
        "one_line_verdict":      one_line_verdict,
    }


def research_competitor_pricing(opportunity_name, competitors):
    """Search for competitor pricing and return structured list (max 4)."""
    try:
        query = f"{opportunity_name} competitor pricing per month per seat cost"
        search_text = web_search(query)

        # Attempt to fetch pricing pages directly via Tavily extract
        extra_context = ""
        try:
            url_sys = """From these search results, extract up to 3 competitor pricing page URLs.
Return JSON only: {"pricing_urls": ["url1", "url2"]}
Only include URLs that plausibly lead to a pricing or plans page (contain /pricing, /plans, /cost, etc.)."""
            url_result = call_model_json(url_sys, f"Search results:\n{search_text[:800]}", max_tokens=200)
            for url in url_result.get("pricing_urls", [])[:3]:
                try:
                    ext = tavily.extract(urls=[url])
                    if isinstance(ext, dict):
                        items = ext.get("results", [])
                        if items:
                            content = str(items[0].get("raw_content", ""))[:600]
                            extra_context += f"\n\n[Pricing page: {url}]\n{content}"
                except Exception:
                    pass
        except Exception:
            pass

        pricing_sys = """Extract competitor pricing data from the search results.
Return JSON only:
{
  "competitors": [
    {
      "competitor_name": "name",
      "price_point": "e.g. $49/month or $299/seat/year",
      "pricing_model": "per seat|flat|usage|freemium|custom",
      "key_weakness": "specific gap or weakness visible from their positioning"
    }
  ]
}
Only include competitors for which actual pricing data was found. Cap at 4. Never fabricate prices."""

        pricing_input = (
            f"Opportunity: {opportunity_name}\n\n"
            f"Search results:\n{search_text[:800]}{extra_context}"
        )
        p_result = call_model_json(pricing_sys, pricing_input, max_tokens=700)
        return [
            {
                "competitor_name": str(c.get("competitor_name", "")),
                "price_point":     str(c.get("price_point", "")),
                "pricing_model":   str(c.get("pricing_model", "")),
                "key_weakness":    str(c.get("key_weakness", "")),
            }
            for c in p_result.get("competitors", [])[:4]
            if c.get("competitor_name") and c.get("price_point")
        ]
    except Exception:
        return []


def validate_opportunity(result):
    """Run 2-3 targeted searches on the best opportunity and return a validation dict."""
    best      = result.get("best_opportunity", {})
    best_name = str(best.get("name", "")).strip()
    if not best_name:
        return {
            "evidence_found": False, "supporting_signals": [], "red_flags": [], "confidence": "low",
            "real_complaints": [], "complaints_found": False, "competitor_pricing": [],
            "market_signals": [], "evidence_summary": {
                "complaints_found": False, "pricing_data_found": False,
                "market_signals_found": False, "confidence": "low",
                "one_line_verdict": "No opportunity name — cannot validate."
            }
        }

    raw_evidence = []
    real_complaints = []

    # Run all searches + competitor pricing in parallel (no inter-dependencies)
    def _s1():
        try:
            return web_search(f"{best_name} complaints frustrations problem site:reddit.com OR site:news.ycombinator.com OR site:g2.com OR site:capterra.com")
        except Exception:
            return None

    def _s2():
        try:
            return web_search(f"{best_name} competitors pricing alternatives")
        except Exception:
            return None

    def _s3():
        try:
            return web_search(f"{best_name} funding raised million 2024 2025 OR product launch OR startup acquired OR incumbent struggling")
        except Exception:
            return None

    r1 = r2 = r3 = None
    competitor_pricing = []

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as _pool:
        _f1 = _pool.submit(_s1)
        _f2 = _pool.submit(_s2)
        _f3 = _pool.submit(_s3)
        _fp = _pool.submit(research_competitor_pricing, best_name, [])

        try:
            r1 = _f1.result(timeout=8)
        except concurrent.futures.TimeoutError:
            pass
        except Exception:
            pass

        try:
            r2 = _f2.result(timeout=8)
        except concurrent.futures.TimeoutError:
            pass
        except Exception:
            pass

        try:
            r3 = _f3.result(timeout=8)
        except concurrent.futures.TimeoutError:
            pass
        except Exception:
            pass

        try:
            competitor_pricing = _fp.result(timeout=8) or []
        except concurrent.futures.TimeoutError:
            pass
        except Exception:
            pass

    # Search 1: process complaints result
    if r1:
        raw_evidence.append(("complaints", r1[:800]))
        # Extract real quotes with source URLs
        try:
            complaints_sys = """Extract 3-5 real user complaints or demand signals from the search results.
Return JSON only:
{
  "complaints_found": true,
  "complaints": [
    {"source": "Reddit / HN / G2 / etc", "url": "exact URL from results", "quote": "paraphrase under 30 words"}
  ]
}
If no real user complaints found, return {"complaints_found": false, "complaints": []}.
Never fabricate quotes. Only include complaints with a real URL present in the search results."""
            complaints_input = f"Opportunity: {best_name}\n\nSearch results:\n{r1[:1200]}"
            c_result = call_model_json(complaints_sys, complaints_input, max_tokens=700)
            if c_result.get("complaints_found") and c_result.get("complaints"):
                real_complaints = [
                    {
                        "source": str(c.get("source", "")),
                        "url":    str(c.get("url", "")),
                        "quote":  str(c.get("quote", ""))[:200],
                    }
                    for c in c_result.get("complaints", [])[:5]
                    if c.get("url") and c.get("quote")
                ]
        except Exception:
            pass

    # Search 2: process competitors result
    if r2:
        raw_evidence.append(("competitors", r2[:600]))

    # Search 3: process funding/signals result
    if r3:
        raw_evidence.append(("recent_activity", r3[:700]))

    if not raw_evidence:
        return {
            "evidence_found": False, "supporting_signals": [], "red_flags": [], "confidence": "low",
            "real_complaints": real_complaints, "complaints_found": bool(real_complaints),
            "competitor_pricing": competitor_pricing, "market_signals": [],
            "evidence_summary": {
                "complaints_found": bool(real_complaints), "pricing_data_found": bool(competitor_pricing),
                "market_signals_found": False, "confidence": "low",
                "one_line_verdict": "Insufficient search data — validate manually before building."
            }
        }

    try:
        validator_sys = """Analyse web research evidence for a startup opportunity.
Return JSON only:
{
  "evidence_found": true,
  "supporting_signals": ["signal 1", "signal 2"],
  "red_flags": ["risk 1"],
  "confidence": "high|medium|low",
  "market_signals": [
    {
      "signal_type": "funding|launch|incumbent_weakness|market_size",
      "description": "specific description with dollar amounts and names where available",
      "date": "YYYY-MM or YYYY if available, else null",
      "source_url": "URL from search results if available, else null"
    }
  ]
}
Be honest. Red flags: saturated markets, dominant incumbents, no clear user pain.
Supporting signals: real complaints, funding activity, underserved niches, willingness to pay.
For market_signals: only include specific, dated signals with real details. Omit vague generalities."""

        evidence_text = "\n\n".join(f"[{label}]\n{text}" for label, text in raw_evidence)
        validator_input = f"Opportunity: {best_name}\n\nSearch evidence:\n{evidence_text}"

        validation = call_model_json(validator_sys, validator_input, max_tokens=900)
        market_signals = [
            {
                "signal_type": str(s.get("signal_type", "")).strip(),
                "description": str(s.get("description", "")).strip(),
                "date":        s.get("date"),
                "source_url":  s.get("source_url"),
            }
            for s in validation.get("market_signals", [])[:6]
            if s.get("description")
        ]
        return {
            "evidence_found":     bool(validation.get("evidence_found", False)),
            "supporting_signals": [str(s) for s in validation.get("supporting_signals", [])[:5]],
            "red_flags":          [str(r) for r in validation.get("red_flags", [])[:5]],
            "confidence":         str(validation.get("confidence", "low")),
            "real_complaints":    real_complaints,
            "complaints_found":   bool(real_complaints),
            "competitor_pricing": competitor_pricing,
            "market_signals":     market_signals,
            "evidence_summary":   _build_evidence_summary(
                best_name, real_complaints, competitor_pricing, market_signals,
                str(validation.get("confidence", "low")),
                [str(r) for r in validation.get("red_flags", [])[:5]],
                [str(s) for s in validation.get("supporting_signals", [])[:5]],
            ),
        }
    except Exception:
        return {
            "evidence_found":     bool(raw_evidence),
            "supporting_signals": [],
            "red_flags":          [],
            "confidence":         "low",
            "real_complaints":    real_complaints,
            "complaints_found":   bool(real_complaints),
            "competitor_pricing": competitor_pricing,
            "market_signals":     [],
            "evidence_summary":   {
                "complaints_found": bool(real_complaints), "pricing_data_found": bool(competitor_pricing),
                "market_signals_found": False, "confidence": "low",
                "one_line_verdict": "Evidence retrieval incomplete — validate manually before building.",
            },
        }


def _auto_consolidate_memory(sessions):
    """Internal consolidation — same logic as the /consolidate-memory endpoint,
    called automatically every 10 sessions. Runs on the already-updated session
    list so no reload is needed. Silently swallowed by the caller on failure."""
    consolidation_sys = """Analyze Frank's decision history across multiple OPPA sessions and extract durable preference signals.
Return JSON only:
{
  "domain_interests": ["industry or domain Frank keeps returning to — be specific"],
  "dismissed_patterns": ["types of opportunities he consistently passes on or never picks"],
  "preferred_complexity": "low|medium|high",
  "preferred_business_model": "what business models he gravitates toward based on his picks",
  "emerging_thesis": "one concise paragraph summarizing Frank's investment thesis based on his actual decisions — what he's drawn to, what he avoids, and why"
}
Base every signal on actual session data. Do not invent patterns not present in the history."""

    session_summary = json.dumps([
        {
            "query":    s.get("query"),
            "best":     s.get("best_opportunity"),
            "all_opps": s.get("all_opportunities", []),
            "decision": s.get("user_decision"),
            "notes":    s.get("user_notes"),
        }
        for s in sessions[-30:]
    ], indent=2)

    result = call_model_json(consolidation_sys, session_summary, max_tokens=800)

    if result.get("emerging_thesis"):
        handle_save_memory("personality", "emerging_thesis", result["emerging_thesis"])
    for domain in result.get("domain_interests", [])[:5]:
        key = re.sub(r"[^\w]", "_", domain[:30]).lower()
        handle_save_memory("goals", f"domain_{key}", domain)
    for pattern in result.get("dismissed_patterns", [])[:3]:
        key = re.sub(r"[^\w]", "_", pattern[:30]).lower()
        handle_save_memory("personality", f"dismissed_{key}", pattern)
    if result.get("preferred_business_model"):
        handle_save_memory("personality", "preferred_biz_model", result["preferred_business_model"])
    if result.get("preferred_complexity"):
        handle_save_memory("personality", "preferred_build_complexity", result["preferred_complexity"])


def log_session(user_goal, result):
    """Create a session entry and append it to memory["sessions"]. Cap at 50."""
    session_id = datetime.utcnow().strftime("%Y%m%d%H%M%S%f")
    best = result.get("best_opportunity", {})
    all_opps = [o.get("name", "") for o in result.get("opportunities", [])]
    validation_confidence = result.get("validation", {}).get("confidence", "low")

    entry = {
        "id":                    session_id,
        "date":                  datetime.utcnow().isoformat() + "Z",
        "query":                 user_goal,
        "best_opportunity":      str(best.get("name", "")),
        "all_opportunities":     all_opps,
        "user_decision":         None,
        "user_notes":            None,
        "validation_confidence": validation_confidence,
        "execution":             default_execution_state(),
    }

    memory = load_memory()
    sessions = memory.get("sessions", [])
    sessions.append(entry)
    if len(sessions) > 50:
        sessions = sessions[-50:]
    memory["sessions"] = sessions
    save_memory(memory)

    # Auto-consolidate every 10 sessions — runs in a daemon thread so it never
    # blocks the request path or causes a latency spike on the 10th session.
    if len(sessions) % 10 == 0:
        _sessions_snapshot = list(sessions)
        t = threading.Thread(
            target=_auto_consolidate_memory,
            args=(_sessions_snapshot,),
            daemon=True
        )
        t.start()

    return session_id


def export_to_markdown(report_data, industry_query=""):
    lines = []
    ts = datetime.utcnow().strftime("%Y-%m-%d %H:%M UTC")

    lines.append(f"# OPPA Opportunity Report")
    if industry_query:
        lines.append(f"**Query:** {industry_query}")
    lines.append(f"**Generated:** {ts}")
    lines.append("")

    if report_data.get("system_summary"):
        lines.append("## Situation")
        lines.append(report_data["system_summary"])
        lines.append("")

    if report_data.get("actors"):
        lines.append("## Actors")
        for a in report_data["actors"]:
            lines.append(f"- {a}")
        lines.append("")

    if report_data.get("macro_shifts"):
        lines.append("## Macro Shifts")
        for s in report_data["macro_shifts"]:
            lines.append(f"### {s.get('shift', '')}")
            lines.append(s.get("implication", ""))
            lines.append("")

    if report_data.get("friction_points"):
        lines.append("## Friction Points")
        for fp in report_data["friction_points"]:
            lines.append(f"### {fp.get('problem', '')}")
            lines.append(f"**Who feels it:** {fp.get('who_feels_it', '')}")
            lines.append(f"**Why it matters:** {fp.get('why_it_matters', '')}")
            lines.append(f"**Why it still exists:** {fp.get('why_it_still_exists', '')}")
            lines.append("")

    if report_data.get("opportunities"):
        lines.append("## Opportunities")
        for o in report_data["opportunities"]:
            lines.append(f"### {o.get('name', '')}")
            if o.get("frank_score") is not None:
                lines.append(f"**Frank score:** {o.get('frank_score')}/100")
            lines.append(f"**Solves:** {o.get('solves', '')}")
            lines.append(f"**Customer:** {o.get('customer', '')}")
            lines.append(f"**Value created:** {o.get('value_created', '')}")
            lines.append(f"**Speed to test:** {o.get('speed_to_test', '')} | **Build difficulty:** {o.get('difficulty_to_build', '')}")
            if o.get("urgency"):
                lines.append(f"**Urgency:** {o.get('urgency', '')}")
            lines.append(f"**Fit for Frank:** {o.get('fit_for_frank', '')}")
            if o.get("first_customer_path"):
                lines.append(f"**First customer path:** {o.get('first_customer_path', '')}")
            if o.get("response_in_48h_test"):
                lines.append(f"**48h test:** {o.get('response_in_48h_test', '')}")
            if o.get("build_bias"):
                lines.append(f"**Build bias:** {o.get('build_bias', '')}")
            lines.append("")

    if report_data.get("best_opportunity"):
        b = report_data["best_opportunity"]
        lines.append("## Best Opportunity")
        lines.append(f"### {b.get('name', '')}")
        if b.get("frank_score") is not None:
            lines.append(f"**Frank score:** {b.get('frank_score')}/100")
        lines.append(f"**Why this wins:** {b.get('why_this_wins', '')}")
        lines.append(f"**First version:** {b.get('first_version', '')}")
        if b.get("first_customer_path"):
            lines.append(f"**First customer path:** {b.get('first_customer_path', '')}")
        lines.append("")

    if report_data.get("next_action"):
        lines.append("## Next Action")
        lines.append(f"> {report_data['next_action']}")
        lines.append("")

    return "\n".join(lines)


def export_drill_to_markdown(drill_data):
    lines = []
    ts = datetime.utcnow().strftime("%Y-%m-%d %H:%M UTC")

    lines.append(f"# OPPA Deep Dive: {drill_data.get('opportunity_name', 'Opportunity')}")
    lines.append(f"**Generated:** {ts}")
    lines.append("")

    if drill_data.get("sharpened_problem"):
        lines.append("## The Problem")
        lines.append(drill_data["sharpened_problem"])
        lines.append("")

    if drill_data.get("customer_segments"):
        lines.append("## Customer Segments")
        for seg in drill_data["customer_segments"]:
            lines.append(f"### {seg.get('segment', '')}")
            lines.append(f"- **Pain level:** {seg.get('pain_level', '')}")
            lines.append(f"- **Willingness to pay:** {seg.get('willingness_to_pay', '')}")
            lines.append(f"- **How to reach:** {seg.get('how_to_reach', '')}")
            lines.append("")

    if drill_data.get("mvp_spec"):
        m = drill_data["mvp_spec"]
        lines.append("## MVP Spec")
        lines.append(f"**Core feature:** {m.get('core_feature', '')}")
        lines.append(f"**What to cut:** {m.get('what_to_cut', '')}")
        lines.append(f"**Build time:** {m.get('build_time_estimate', '')}")
        lines.append(f"**Stack:** {m.get('suggested_stack', '')}")
        lines.append("")

    if drill_data.get("validation_plan"):
        v = drill_data["validation_plan"]
        lines.append("## Validation Plan")
        lines.append(f"**Hypothesis:** {v.get('hypothesis', '')}")
        lines.append(f"**Test:** {v.get('test', '')}")
        lines.append(f"**Success signal:** {v.get('success_signal', '')}")
        lines.append(f"**Timeline:** {v.get('timeline', '')}")
        lines.append("")

    if drill_data.get("competitive_landscape"):
        lines.append("## Competitive Landscape")
        for c in drill_data["competitive_landscape"]:
            lines.append(f"### {c.get('competitor', '')}")
            lines.append(f"- **Their weakness:** {c.get('their_weakness', '')}")
            lines.append(f"- **Our edge:** {c.get('our_edge', '')}")
            lines.append("")

    if drill_data.get("monetization_options"):
        lines.append("## Monetization")
        for mo in drill_data["monetization_options"]:
            lines.append(f"- **{mo.get('model', '')}** — {mo.get('price_point', '')}: {mo.get('why_it_works', '')}")
        lines.append("")

    if drill_data.get("moat"):
        lines.append("## Moat")
        lines.append(drill_data["moat"])
        lines.append("")

    if drill_data.get("thirty_day_roadmap"):
        lines.append("## 30-Day Roadmap")
        for step in drill_data["thirty_day_roadmap"]:
            lines.append(f"- {step}")
        lines.append("")

    if drill_data.get("biggest_risk"):
        lines.append("## Biggest Risk")
        lines.append(f"**Risk:** {drill_data['biggest_risk']}")
        if drill_data.get("risk_mitigation"):
            lines.append(f"**Mitigation:** {drill_data['risk_mitigation']}")
        lines.append("")

    if drill_data.get("next_action"):
        lines.append("## Next Action")
        lines.append(f"> {drill_data['next_action']}")
        lines.append("")

    return "\n".join(lines)

# -----------------------------------------------------------------------------
# History helpers
# -----------------------------------------------------------------------------

def sanitize_history(history):
    clean = []
    if not isinstance(history, list):
        return clean
    for msg in history[-MAX_HISTORY_MESSAGES:]:
        if not isinstance(msg, dict):
            continue
        role    = msg.get("role")
        content = msg.get("content")
        if role not in {"user", "assistant"}:
            continue
        if isinstance(content, str):
            clean.append({"role": role, "content": content})
    return clean

# -----------------------------------------------------------------------------
# [ADDITION 2] Score each opportunity against Frank's hard constraints
# -----------------------------------------------------------------------------

def deterministic_opportunity_score(opportunity: dict) -> dict:
    payload = json.dumps(opportunity).lower()
    score = 55

    # Hard disqualifiers — return immediately with score 0
    hard_disqualify_terms = ["marketplace", "licensed", "procurement", "rfp", "enterprise contract"]
    if any(term in payload for term in hard_disqualify_terms):
        return {"score": 0, "auto_disqualified": True, "disqualify_reason": "invalid model"}

    consumer_viral_terms = ["viral", "ad-supported", "ads revenue", "consumer app", "social network", "influencer"]
    if any(term in payload for term in consumer_viral_terms):
        return {"score": 0, "auto_disqualified": True, "disqualify_reason": "consumer/viral model — not viable for Frank"}

    long_sales_terms = ["sales cycle", "multi-month", "budget approval", "legal review", "procurement process"]
    if any(term in payload for term in long_sales_terms):
        return {"score": 0, "auto_disqualified": True, "disqualify_reason": "long sales cycle — incompatible with Frank's timeline"}

    # Soft penalties
    if "enterprise" in payload:
        score -= 15

    # Positive signals from new schema fields
    if opportunity.get("first_customer_path"):
        score += 10
    else:
        score -= 10

    if opportunity.get("response_in_48h_test"):
        score += 8
    else:
        score -= 5

    if opportunity.get("build_bias"):
        score += 5

    # Stack/approach signals
    if "flask" in payload or "automation" in payload:
        score += 10

    return {"score": max(0, min(100, score)), "auto_disqualified": False}


def brutal_filter_opportunity(opportunity: dict):
    if not opportunity.get("first_customer_path"):
        return False, "Missing first customer path"

    if not opportunity.get("response_in_48h_test"):
        return False, "Missing 48-hour validation test"

    text = str(opportunity).lower()
    enterprise_signals = [
        "multi-month sales cycle",
        "procurement",
        "legal review",
        "budget approval",
        "rfp",
        "enterprise contract",
    ]
    if any(term in text for term in enterprise_signals):
        return False, "Enterprise-heavy sales motion"

    return True, ""


def score_opportunity_for_frank(opportunity: dict) -> dict:
    """
    Score an opportunity 0-100 against Frank's hard constraints.
    Returns the opportunity dict with frank_score, frank_score_breakdown,
    and frank_verdict added in place.
    """
    # Deterministic pre-filter — catches obvious disqualifiers without burning tokens
    deterministic = deterministic_opportunity_score(opportunity)

    if deterministic.get("auto_disqualified"):
        opportunity["frank_score"] = 0
        opportunity["frank_score_breakdown"] = {
            "auto_disqualified": True,
            "disqualify_reason": deterministic.get("disqualify_reason", "")
        }
        opportunity["frank_verdict"] = deterministic.get(
            "disqualify_reason",
            "Auto disqualified"
        )
        return opportunity

    scoring_sys = """Score this startup opportunity for Frank specifically.
Return JSON only:
{
  "frank_score": 0,
  "breakdown": {
    "capital_required": "none|minimal|moderate|significant",
    "solo_buildable": true,
    "time_to_first_dollar": "days|weeks|months|quarters",
    "network_leverage": "high|medium|low|none",
    "learning_value": "high|medium|low",
    "auto_disqualified": false,
    "disqualify_reason": null
  },
  "frank_verdict": "one sentence: why this is or isn't right for Frank right now"
}
frank_score is 0-100. Auto-disqualify (frank_score = 0) if ANY of these are true:
- Requires more than $5k to test or validate
- Cannot be launched by a single person
- Requires professional licensing or certification
- Is a marketplace requiring simultaneous supply and demand
Score higher for: zero capital required, solo buildable in days, leverages Frank's network (Sator Grove/Notre Dame), teaches entrepreneurship fundamentals."""

    try:
        result = call_model_json(
            scoring_sys + "\n\n" + FRANK_IDENTITY,
            f"Opportunity to score:\n{json.dumps(opportunity)}",
            max_tokens=400
        )
        llm_score = int(result.get("frank_score", 50))
        combined  = int((deterministic["score"] * 0.6) + (llm_score * 0.4))
        opportunity["frank_score"]           = combined
        opportunity["frank_score_breakdown"] = result.get("breakdown", {})
        opportunity["frank_verdict"]         = str(result.get("frank_verdict", "")).strip()
    except Exception:
        opportunity["frank_score"]           = deterministic["score"]
        opportunity.setdefault("frank_score_breakdown", {})
        opportunity.setdefault("frank_verdict", "")

    # Brutal final filter — zero out anything that still fails hard gates
    passed, reason = brutal_filter_opportunity(opportunity)
    if not passed:
        opportunity["frank_score"]  = 0
        opportunity["frank_verdict"] = reason

    return opportunity


# -----------------------------------------------------------------------------
# [ADDITION 3] Build structured handoff payload for Agent 2
# -----------------------------------------------------------------------------

def build_agent_handoff(result: dict, user_goal: str) -> dict:
    """
    Package the minimum context Agent 2 (Validation Agent) needs to continue.
    Written as a clean, versioned contract so downstream agents never parse
    OPPA's full result blob ad hoc.
    """
    best       = result.get("best_opportunity", {})
    validation = result.get("validation", {})
    all_opps   = sorted(
        result.get("opportunities", []),
        key=lambda x: x.get("frank_score", 0),
        reverse=True
    )
    return {
        "schema_version":  "1.0",
        "source_agent":    "OPPA",
        "session_id":      result.get("session_id"),
        "industry_query":  user_goal,
        "industry_context": result.get("system_summary", ""),
        "execution":       default_execution_state(),
        "top_opportunity": {
            "name":                   best.get("name"),
            "problem_solved":         best.get("why_this_wins"),
            "mvp_description":        best.get("first_version"),
            "first_customer_path":    best.get("first_customer_path"),
            "frank_score":            best.get("frank_score"),
            "frank_verdict":          best.get("frank_verdict"),
            "validation_confidence":  validation.get("confidence"),
            "real_complaints":        validation.get("real_complaints", []),
            "competitor_pricing":     validation.get("competitor_pricing", []),
            "market_signals":         validation.get("market_signals", []),
        },
        "all_opportunities_ranked": [
            {
                "name":        o.get("name"),
                "frank_score": o.get("frank_score", 0),
                "frank_verdict": o.get("frank_verdict", ""),
                "solves":      o.get("solves"),
            }
            for o in all_opps
        ],
        "friction_points": result.get("friction_points", []),
        "next_action":     result.get("next_action"),
        "ready_for_agent_2": True,
    }


# -----------------------------------------------------------------------------
# Main agent runner — now returns structured JSON to the frontend
# -----------------------------------------------------------------------------

def run_opportunity_agent(user_goal, conversation_history):
    if not isinstance(user_goal, str) or not user_goal.strip():
        return {"error": "Please describe a workflow, market, or industry to analyze."}, []

    user_goal       = user_goal.strip()
    memory_snippet  = get_relevant_memory_snippet(user_goal)

    research_context, _searches = run_agentic_research_loop(user_goal)
    research_used = _searches > 0

    prior_context    = format_recent_context(conversation_history)
    frank_profile    = get_frank_profile_snippet()
    hard_constraints = get_frank_hard_constraints()
    session_history  = get_session_history_snippet()
    combined_profile = "\n\n".join(filter(None, [frank_profile, hard_constraints, session_history]))

    result = build_opportunity_plan(
        user_goal        = user_goal,
        memory_snippet   = memory_snippet,
        research_context = research_context,
        prior_context    = prior_context,
        frank_profile    = combined_profile,
    )

    # [ADDITION 2 — wire-in] Score every opportunity against Frank's constraints,
    # filter out auto-disqualified ones, then sort the survivors by frank_score
    scored_opportunities = [
        score_opportunity_for_frank(o) for o in result.get("opportunities", [])
    ]

    filtered = [o for o in scored_opportunities if o.get("frank_score", 0) > 0]

    if filtered:
        filtered.sort(key=lambda x: x.get("frank_score", 0), reverse=True)
        result["opportunities"] = filtered
    else:
        result["opportunities"] = scored_opportunities[:1]

    # After filtering and re-ranking, align best_opportunity to the actual top scorer.
    # Do not rely on the model's original name pick — it may no longer be top-ranked.
    surviving = result.get("opportunities", [])
    if surviving:
        top = surviving[0]
        result["best_opportunity"]["frank_score"]           = top.get("frank_score", 0)
        result["best_opportunity"]["frank_score_breakdown"] = top.get("frank_score_breakdown", {})
        result["best_opportunity"]["frank_verdict"]         = top.get("frank_verdict", "")
        # If the top survivor differs from the model's original pick, promote it fully
        if top.get("name") != result.get("best_opportunity", {}).get("name"):
            result["best_opportunity"] = {
                "name": top.get("name", ""),
                "why_this_wins": top.get(
                    "frank_verdict",
                    result.get("best_opportunity", {}).get("why_this_wins", "")
                ),
                "first_version": top.get(
                    "build_bias",
                    result.get("best_opportunity", {}).get("first_version", "")
                ),
                "first_customer_path": top.get("first_customer_path", ""),
                "frank_score": top.get("frank_score", 0),
                "frank_score_breakdown": top.get("frank_score_breakdown", {}),
                "frank_verdict": top.get("frank_verdict", ""),
            }

    extract_frank_profile_signals(user_goal, result)
    memory_note = save_best_opportunity_to_memory(result)
    result["memory_note"]    = memory_note
    result["research_used"]  = research_used
    result["validation"]     = validate_opportunity(result)

    session_id = log_session(user_goal, result)
    result["session_id"] = session_id

    # [ADDITION 3 — wire-in] Attach Agent 2 handoff payload
    result["agent_2_handoff"] = build_agent_handoff(result, user_goal)

    # Plain-text version for conversation history
    flat = json.dumps(result, indent=2)

    messages = sanitize_history(conversation_history)
    messages.append({"role": "user",      "content": user_goal})
    messages.append({"role": "assistant", "content": flat})

    return result, messages[-MAX_HISTORY_MESSAGES:]

# -----------------------------------------------------------------------------
# Routes
# -----------------------------------------------------------------------------

@app.route("/")
def home():
    # HTML moved to templates/index.html; favicon injected as a Jinja2 variable
    # instead of Python string replacement so the template stays clean HTML.
    return render_template("index.html", favicon_uri=_OPPA_FAVICON_URI)


@app.route("/analyze", methods=["POST"])
@limiter.limit("10 per minute")   # guards expensive model + search calls
def analyze():
    """Returns structured JSON report — frontend renders it."""
    data         = request.get_json(silent=True) or {}
    user_message = str(data.get("message", "")).strip()
    history      = data.get("history", [])

    result, updated_history = run_opportunity_agent(user_message, history)
    result["history"] = updated_history

    return jsonify(result)


@app.route("/health")
def health():
    return jsonify({
        "ok":    True,
        "app":   APP_TITLE,
        "model": MODEL,
        "time":  datetime.utcnow().isoformat() + "Z"
    })


@app.route("/drill", methods=["POST"])
@limiter.limit("10 per minute")   # guards expensive model calls
def drill():
    """Deep-dive on a specific opportunity from a prior scan."""
    data             = request.get_json(silent=True) or {}
    opportunity_name = str(data.get("opportunity", "")).strip()
    original_report  = data.get("report", {})
    validation_data  = data.get("validation", None)

    if not opportunity_name:
        return jsonify({"error": "No opportunity specified."}), 400

    try:
        result = drill_down_opportunity(opportunity_name, original_report, validation_data)
        result["_type"] = "drill"
        return jsonify(result)
    except Exception as e:
        return jsonify({"error": f"Drill failed: {e}"}), 500


def _safe_filename(s, max_len=50):
    """Strip non-ASCII and unsafe chars, collapse to a clean slug."""
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii")
    s = re.sub(r"[^\w\s-]", "", s).strip().lower()
    s = re.sub(r"[\s_-]+", "-", s)
    return s[:max_len]


@app.route("/export", methods=["POST"])
@limiter.limit("10 per minute")   # consistent with analyze and drill limits
def export():
    """Convert a report (scan or drill) to a markdown file download."""
    data        = request.get_json(silent=True) or {}
    report_data = data.get("report", {})
    query       = str(data.get("query", "")).strip()
    report_type = str(data.get("type", "scan")).strip()

    if not report_data:
        return jsonify({"error": "No report data provided."}), 400

    if report_type == "drill":
        md       = export_drill_to_markdown(report_data)
        slug     = _safe_filename(report_data.get("opportunity_name", "opportunity"))
        filename = f"oppa-drill-{slug}.md"
    else:
        md       = export_to_markdown(report_data, query)
        slug     = _safe_filename(query) if query else "report"
        filename = f"oppa-{slug}.md"

    return Response(
        md,
        mimetype="text/markdown",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'}
    )


@app.route("/icon-180.png")
def icon_180():
    """Serve the 180×180 OPPA icon as PNG (Pillow) or SVG fallback."""
    png = _generate_oppa_png(180)
    if png:
        return Response(png, mimetype="image/png",
                        headers={"Cache-Control": "public, max-age=86400"})
    return Response(_OPPA_SVG.encode(), mimetype="image/svg+xml",
                    headers={"Cache-Control": "public, max-age=86400"})


@app.route("/manifest.json")
def manifest():
    return jsonify({
        "name":             "OPPA — Opportunity Agent",
        "short_name":       "OPPA",
        "start_url":        "/",
        "display":          "standalone",
        "background_color": "#080808",
        "theme_color":      "#e8b84b",
        "icons": [
            {
                "src":   "/icon-180.png",
                "sizes": "180x180",
                "type":  "image/png",
                "purpose": "any maskable"
            }
        ]
    })


_SETUP_FIELDS = [
    "technical_stack",
    "hours_per_week",
    "capital_available",
    "networks",
    "explored_already",
    "hard_constraints",
]


@app.route("/setup", methods=["POST"])
def setup():
    """Accept Frank's personal context and persist each field to user memory."""
    data  = request.get_json(silent=True) or {}
    saved = []
    for field in _SETUP_FIELDS:
        value = str(data.get(field, "")).strip()
        if value:
            handle_save_memory("user", field, value)
            saved.append(field)
    return jsonify({"ok": True, "saved": saved})


_VALID_DECISIONS = {"pursuing", "exploring", "dismissed"}


@app.route("/session-decision", methods=["POST"])
def session_decision():
    """Update user_decision and user_notes on a logged session."""
    data       = request.get_json(silent=True) or {}
    session_id = str(data.get("session_id", "")).strip()
    decision   = str(data.get("decision", "")).strip()
    notes_raw  = data.get("notes", "")
    notes      = str(notes_raw).strip() if notes_raw else None

    # Reject unknown decision values before touching memory — prevents garbage
    # data and clarifies the contract to the caller.
    if decision not in _VALID_DECISIONS:
        return jsonify({
            "ok": False,
            "error": f"Invalid decision '{decision}'. Must be one of: pursuing, exploring, dismissed."
        }), 400

    if not session_id:
        return jsonify({"ok": False, "error": "session not found"}), 404

    memory   = load_memory()
    sessions = memory.get("sessions", [])
    for session in sessions:
        if session.get("id") == session_id:
            session["user_decision"] = decision
            session["user_notes"]    = notes or None
            memory["sessions"] = sessions
            save_memory(memory)
            return jsonify({"ok": True})

    return jsonify({"ok": False, "error": "session not found"}), 404


@app.route("/sessions")
def sessions_list():
    """Return all sessions, most recent first."""
    memory   = load_memory()
    sessions = list(reversed(memory.get("sessions", [])))
    return jsonify(sessions)


@app.route("/memory-status")
def memory_status():
    """Return whether any user profile keys exist in memory."""
    memory = load_memory()
    return jsonify({"has_profile": bool(memory.get("user"))})


# -----------------------------------------------------------------------------
# [ADDITION 4] Memory consolidation endpoint
# -----------------------------------------------------------------------------

@app.route("/consolidate-memory", methods=["POST"])
def consolidate_memory():
    """
    Read all logged sessions and synthesize durable preference signals back into
    memory. Run on demand or automatically every N sessions from the frontend.
    Requires at least 3 sessions to be meaningful.
    """
    memory   = load_memory()
    sessions = memory.get("sessions", [])

    if len(sessions) < 3:
        return jsonify({"ok": True, "message": "Not enough sessions to consolidate (need at least 3)."})

    consolidation_sys = """Analyze Frank's decision history across multiple OPPA sessions and extract durable preference signals.
Return JSON only:
{
  "domain_interests": ["industry or domain Frank keeps returning to — be specific"],
  "dismissed_patterns": ["types of opportunities he consistently passes on or never picks"],
  "preferred_complexity": "low|medium|high",
  "preferred_business_model": "what business models he gravitates toward based on his picks",
  "emerging_thesis": "one concise paragraph summarizing Frank's investment thesis based on his actual decisions — what he's drawn to, what he avoids, and why"
}
Base every signal on actual session data. Do not invent patterns not present in the history."""

    session_summary = json.dumps([
        {
            "query":    s.get("query"),
            "best":     s.get("best_opportunity"),
            "all_opps": s.get("all_opportunities", []),
            "decision": s.get("user_decision"),
            "notes":    s.get("user_notes"),
        }
        for s in sessions[-30:]
    ], indent=2)

    try:
        result = call_model_json(consolidation_sys, session_summary, max_tokens=800)

        if result.get("emerging_thesis"):
            handle_save_memory("personality", "emerging_thesis", result["emerging_thesis"])
        for domain in result.get("domain_interests", [])[:5]:
            key = re.sub(r"[^\w]", "_", domain[:30]).lower()
            handle_save_memory("goals", f"domain_{key}", domain)
        for pattern in result.get("dismissed_patterns", [])[:3]:
            key = re.sub(r"[^\w]", "_", pattern[:30]).lower()
            handle_save_memory("personality", f"dismissed_{key}", pattern)
        if result.get("preferred_business_model"):
            handle_save_memory("personality", "preferred_biz_model", result["preferred_business_model"])
        if result.get("preferred_complexity"):
            handle_save_memory("personality", "preferred_build_complexity", result["preferred_complexity"])

        return jsonify({"ok": True, "consolidated": result})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8080, debug=False)

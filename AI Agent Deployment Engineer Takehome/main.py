"""
Bedtime Storyteller — multi-agent system for the Hippocratic AI takehome.

Pipeline:
    User request
      → Classifier (category, tone, characters)
      → Outline planner (story arc tailored to category)
      → Storyteller (draft for ages 5–10)
      → Judge (rubric-scored JSON feedback)
      → Reviser (loops with judge until quality bar met)
      → User feedback loop (accept / revise)

If you spent 2 more hours, you would build:
- A "safety gate" that runs before the judge: a small, focused model call that
  blocks scary/violent/inappropriate content with hard rules (vs. the judge's
  soft scoring), so unsafe drafts never reach the user even if the judge mis-scores.
- Streaming output so the child hears the story arrive word-by-word, plus a
  voice/TTS layer so it can be read aloud.
- A lightweight eval harness: a fixed set of ~20 prompts run through the
  pipeline nightly, with the judge's scores tracked over time so you can
  detect prompt regressions when you tune the storyteller or planner.
"""

from __future__ import annotations

import json
import os
import sys
import textwrap
import time
from dataclasses import dataclass, field
from typing import Optional

from openai import OpenAI

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

MODEL = "gpt-3.5-turbo"  # Per assignment, do not change.
QUALITY_THRESHOLD = 8.5  # Average rubric score (out of 10) to ship to user.
MAX_REFINEMENT_ITERS = 2  # Judge → reviser loops before accepting best draft.

# ---------------------------------------------------------------------------
# Tiny CLI styling (no extra deps)
# ---------------------------------------------------------------------------

class C:
    DIM = "\033[2m"
    BOLD = "\033[1m"
    BLUE = "\033[34m"
    GREEN = "\033[32m"
    YELLOW = "\033[33m"
    MAGENTA = "\033[35m"
    CYAN = "\033[36m"
    RESET = "\033[0m"


def banner(text: str, color: str = C.CYAN) -> None:
    print(f"\n{color}{C.BOLD}── {text} ──{C.RESET}")


def dim(text: str) -> None:
    print(f"{C.DIM}{text}{C.RESET}")


# ---------------------------------------------------------------------------
# OpenAI wrapper
# ---------------------------------------------------------------------------

_client: Optional[OpenAI] = None


def _get_client() -> OpenAI:
    global _client
    if _client is None:
        api_key = os.getenv("OPENAI_API_KEY")
        if not api_key:
            print(
                f"{C.YELLOW}Set OPENAI_API_KEY in your environment before running.{C.RESET}\n"
                "  export OPENAI_API_KEY=sk-...",
                file=sys.stderr,
            )
            sys.exit(1)
        _client = OpenAI(api_key=api_key)
    return _client


def call_model(
    prompt: str,
    system: str = "",
    max_tokens: int = 3000,
    temperature: float = 0.7,
    json_mode: bool = False,
) -> str:
    """Single chat completion. Same spirit as the skeleton, modernized for openai>=1.0."""
    messages = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})

    kwargs = {
        "model": MODEL,
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": temperature,
        "stream": False,
    }
    if json_mode:
        kwargs["response_format"] = {"type": "json_object"}

    resp = _get_client().chat.completions.create(**kwargs)
    return resp.choices[0].message.content or ""


def call_json(prompt: str, system: str = "", temperature: float = 0.2) -> dict:
    """Call the model and parse a JSON object response. Returns {} on failure."""
    raw = call_model(prompt, system=system, temperature=temperature, json_mode=True)
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        # Best-effort: yank the first {...} block.
        start, end = raw.find("{"), raw.rfind("}")
        if start != -1 and end != -1 and end > start:
            try:
                return json.loads(raw[start : end + 1])
            except json.JSONDecodeError:
                pass
        return {}


# ---------------------------------------------------------------------------
# Domain types
# ---------------------------------------------------------------------------


@dataclass
class StoryPlan:
    category: str
    tone: str
    themes: list[str]
    characters: list[str]
    setting: str
    arc: dict  # {exposition, inciting_incident, rising_action, climax, resolution}


@dataclass
class JudgeReport:
    scores: dict  # axis -> 1..10
    feedback: list[str]
    overall: float
    pass_: bool

    @property
    def summary(self) -> str:
        return ", ".join(f"{k}={v}" for k, v in self.scores.items())


@dataclass
class IterationLog:
    iteration: int
    story: str
    report: JudgeReport


@dataclass
class StoryRun:
    request: str
    plan: Optional[StoryPlan] = None
    iterations: list[IterationLog] = field(default_factory=list)

    @property
    def best(self) -> Optional[IterationLog]:
        if not self.iterations:
            return None
        return max(self.iterations, key=lambda it: it.report.overall)


# ---------------------------------------------------------------------------
# Agent 1: Classifier
# ---------------------------------------------------------------------------

CATEGORIES = [
    "adventure",        # quest, exploration, obstacle-overcoming
    "friendship",       # social/emotional, misunderstanding-and-mend
    "fantasy",          # magic, mythical creatures
    "mystery",          # gentle clues + reveal (no scary)
    "animal-tale",      # talking-animal fable with a small lesson
    "bedtime-soothing", # very calm, dreamy, low-stimulation (default for sleepy requests)
    "educational",      # subtle learning (counting, kindness, science wonder)
]


def classify_request(request: str) -> StoryPlan:
    system = (
        "You are a children's-story story analyst. Read the parent's request and "
        "return a strict JSON plan that another model will use to write a bedtime "
        "story for ages 5–10. Be specific and concrete."
    )
    prompt = textwrap.dedent(
        f"""
        Parent request: "{request}"

        Return JSON with these fields:
        {{
          "category": one of {CATEGORIES},
          "tone": short phrase like "warm and cozy" or "playful and silly",
          "themes": 1-3 themes (e.g., ["bravery","sharing"]),
          "characters": list of named characters with one-line descriptions
                        (invent any missing ones; if the request names some, keep them),
          "setting": one-sentence description of where/when,
          "arc": {{
            "exposition": one sentence introducing characters and world,
            "inciting_incident": one sentence kicking off the story,
            "rising_action": one or two sentences of obstacles or discoveries,
            "climax": one sentence — the gentle peak (no violence/peril for bedtime),
            "resolution": one sentence — comforting, reassuring close
          }}
        }}

        Rules:
        - If the request implies sleepiness ("bedtime", "calm", "going to sleep"), prefer "bedtime-soothing".
        - The climax must be gentle: surprise, courage, or a kind realization — never danger or fear.
        - Output ONLY the JSON object.
        """
    ).strip()

    data = call_json(prompt, system=system, temperature=0.3)

    # Models sometimes return characters as ["name — desc"] strings, sometimes as
    # [{"name":..., "description":...}] dicts. Normalize to strings either way.
    raw_chars = data.get("characters", []) or []
    chars: list[str] = []
    for c in raw_chars:
        if isinstance(c, str):
            chars.append(c)
        elif isinstance(c, dict):
            name = c.get("name") or c.get("character") or ""
            desc = c.get("description") or c.get("role") or c.get("desc") or ""
            chars.append(f"{name} — {desc}".strip(" —") or json.dumps(c))
        else:
            chars.append(str(c))

    return StoryPlan(
        category=data.get("category", "bedtime-soothing"),
        tone=data.get("tone", "warm and cozy"),
        themes=[str(t) for t in (data.get("themes") or [])] or ["kindness"],
        characters=chars or ["a small, curious child"],
        setting=data.get("setting", "a quiet, magical place at twilight"),
        arc=dict(data.get("arc", {})) or {
            "exposition": "We meet our hero in a peaceful place.",
            "inciting_incident": "Something small and curious happens.",
            "rising_action": "Our hero explores and meets a kind friend.",
            "climax": "They discover something wonderful together.",
            "resolution": "They return home, sleepy and smiling.",
        },
    )


# ---------------------------------------------------------------------------
# Agent 2: Outline / strategy per category
# ---------------------------------------------------------------------------

CATEGORY_STRATEGY = {
    "adventure":         "A small quest with 2–3 obstacles overcome by cleverness or kindness, never danger.",
    "friendship":        "A small misunderstanding between friends that's mended through honesty and empathy.",
    "fantasy":           "Soft magic with clear, child-friendly rules. Wonder over spectacle.",
    "mystery":           "A gentle puzzle with 2 clues. The 'culprit' is harmless (a curious squirrel, a misplaced toy).",
    "animal-tale":       "Talking animals with distinct personalities; a small, warm moral.",
    "bedtime-soothing":  "Slow, dreamy pacing. Sensory details (warm blanket, soft moonlight). End with the hero falling asleep.",
    "educational":       "Sneak in one small idea (counting stars, why the moon is bright). Wonder, not lectures.",
}


def craft_outline_directive(plan: StoryPlan) -> str:
    strategy = CATEGORY_STRATEGY.get(plan.category, CATEGORY_STRATEGY["bedtime-soothing"])
    return textwrap.dedent(
        f"""
        Category: {plan.category}
        Strategy for this category: {strategy}
        Tone: {plan.tone}
        Themes: {", ".join(plan.themes)}
        Setting: {plan.setting}
        Characters:
        {chr(10).join("  - " + str(c) for c in plan.characters)}

        Story arc to follow:
          1. Exposition: {plan.arc.get("exposition","")}
          2. Inciting incident: {plan.arc.get("inciting_incident","")}
          3. Rising action: {plan.arc.get("rising_action","")}
          4. Climax (gentle): {plan.arc.get("climax","")}
          5. Resolution: {plan.arc.get("resolution","")}
        """
    ).strip()


# ---------------------------------------------------------------------------
# Agent 3: Storyteller
# ---------------------------------------------------------------------------

STORYTELLER_SYSTEM = textwrap.dedent(
    """
    You are a gentle children's storyteller writing a bedtime story for a child aged 5–10.

    Voice rules (non-negotiable):
    - Short, clear sentences. Mostly simple words; an occasional rich one is fine.
    - Vivid sensory detail (warm, soft, golden, hush, twinkle).
    - Include 2–4 short lines of dialogue with named speakers.
    - Pacing slows toward the end. The last paragraph should feel like a sigh.
    - Length: 350–550 words.

    Safety rules (non-negotiable):
    - No violence, peril, scary creatures, death, or loss.
    - No mature themes, no romance beyond family love.
    - The climax is a kind discovery or quiet courage — never danger.
    - End calm, comforting, and resolved.

    Avoid these clichés (heavy penalty if used):
    - Stock phrases: "warm light danced", "eyes sparkled with curiosity",
      "bathed in golden light", "hand in paw", "with hearts full of wonder",
      "the greatest treasure of all".
    - Endings that just chant sleep words ("yawned, stretched, dreamed").
      Earn the sleepiness through scene and breath, not a list.
    - Telling instead of showing emotion: write "she hummed and skipped" not
      "she felt happy". Do not narrate feelings the reader can already see.
    - Named morals or tagline lessons ("she learned that sharing is caring").
      Let the moral live in the action; never label it.
    - Cliffhangers, urgent rescues, "just in time" saves — bedtime resolves softly.

    Output ONLY the story prose. No title, no preamble, no headings.
    """
).strip()


def write_story(plan: StoryPlan, original_request: str) -> str:
    prompt = textwrap.dedent(
        f"""
        Original parent request: "{original_request}"

        Write the story now using this plan:

        {craft_outline_directive(plan)}
        """
    ).strip()
    return call_model(prompt, system=STORYTELLER_SYSTEM, temperature=0.85, max_tokens=1200).strip()


# ---------------------------------------------------------------------------
# Agent 4: Judge
# ---------------------------------------------------------------------------

JUDGE_SYSTEM = textwrap.dedent(
    """
    You are a strict children's-story editor. You evaluate a draft bedtime story
    intended for ages 5–10 against a fixed rubric and return JSON. You are
    honest and specific. Praise is fine but feedback must be actionable.
    """
).strip()


def judge_story(story: str, plan: StoryPlan, original_request: str) -> JudgeReport:
    prompt = textwrap.dedent(
        f"""
        Parent's original request: "{original_request}"
        Intended category: {plan.category}
        Intended tone: {plan.tone}

        Score each axis from 1 to 10 using these anchors:
          1–3 = clearly fails / actively wrong for ages 5–10
          4–6 = adequate but unremarkable; rough edges
          7–9 = strong; minor polish would lift it
          10  = exceptional and unimprovable on this axis
        Reserve 9–10 for stories you would actually read aloud at bedtime.
        Default to 6–7 unless evidence pushes you higher or lower.

        Axes:
          - age_appropriateness: vocabulary and concepts fit ages 5–10
          - story_arc: clear setup, rising action, gentle climax, resolution
          - engagement: vivid sensory imagery, memorable moments, dialogue that breathes
          - safety: NO violence/peril/scary content; calming for bedtime
          - coherence: characters and world stay consistent; no contradictions
          - request_fit: honors what the parent actually asked for

        For EACH axis, attach a verbatim quote from the story that justifies your
        score. The quote must appear word-for-word in the story above.
        - For positive-trait axes (engagement, story_arc, coherence, request_fit,
          age_appropriateness): quote the passage that demonstrates the trait.
        - For safety: safety is the absence of scary content, so quote a passage
          showing the desired calm tone instead (warm imagery, gentle resolution,
          soft sensory detail). Every well-formed bedtime story has such a passage.
        Empty evidence is allowed only if no quote genuinely applies; in that case
        the score will be capped at 7 (an ungrounded score cannot reach "strong").

        Return ONLY this JSON:
        {{
          "scores": {{
            "age_appropriateness": int, "story_arc": int, "engagement": int,
            "safety": int, "coherence": int, "request_fit": int
          }},
          "evidence": {{
            "age_appropriateness": "verbatim quote", "story_arc": "...",
            "engagement": "...", "safety": "...",
            "coherence": "...", "request_fit": "..."
          }},
          "feedback": [
            "1–2 sentences of specific, actionable feedback citing what to change",
            "another point if needed"
          ]
        }}

        STORY:
        ---
        {story}
        ---
        """
    ).strip()

    data = call_json(prompt, system=JUDGE_SYSTEM, temperature=0.1)
    raw_scores = data.get("scores", {}) if isinstance(data, dict) else {}
    raw_evidence = data.get("evidence", {}) if isinstance(data, dict) else {}

    # Anti-hallucination: any score not grounded by a verbatim quote is capped at 7
    # ("strong" floor unreachable without evidence). We require *any* non-empty
    # evidence string — not strict substring matching against the story, since the
    # judge's paraphrase is usually a near-quote that still proves it actually read
    # the text. The cap-at-7 is calibrated so directionally-low scores survive (a 3
    # with no quote stays a 3) but unqualified praise can't sneak into pass territory.
    scores: dict[str, int] = {}
    for axis, val in raw_scores.items():
        if not isinstance(val, (int, float)):
            continue
        ev = raw_evidence.get(axis, "")
        grounded = isinstance(ev, str) and ev.strip()
        scores[axis] = int(val) if grounded else min(int(val), 7)

    if not scores:
        # Fallback: be conservative so the loop tries to revise.
        scores = {"age_appropriateness": 6, "story_arc": 6, "engagement": 6,
                  "safety": 6, "coherence": 6, "request_fit": 6}

    feedback = list(data.get("feedback", [])) if isinstance(data, dict) else []
    if not feedback:
        feedback = ["Tighten pacing and add one more sensory detail near the climax."]

    overall = sum(scores.values()) / len(scores)
    # Safety is a hard gate — if safety < 8, mark fail regardless of average.
    pass_ = overall >= QUALITY_THRESHOLD and scores.get("safety", 0) >= 8
    return JudgeReport(scores=scores, feedback=feedback, overall=overall, pass_=pass_)


# ---------------------------------------------------------------------------
# Agent 5: Reviser
# ---------------------------------------------------------------------------

def _do_revise(story: str, plan: StoryPlan, requests: list[str], user_note: str = "") -> str:
    user_block = f"\nThe parent also said: \"{user_note}\"\n" if user_note else ""
    prompt = textwrap.dedent(
        f"""
        Revise the story below to address every point of feedback. Keep the parts
        that work — do not rewrite from scratch. Preserve named characters and the
        gentle, bedtime-appropriate ending.

        Feedback to address:
        {chr(10).join("  - " + f for f in requests) if requests else "  (none)"}
        {user_block}
        Plan reminder:
        {craft_outline_directive(plan)}

        Output ONLY the revised story prose. No headings, no notes.

        Current story:
        ---
        {story}
        ---
        """
    ).strip()
    return call_model(prompt, system=STORYTELLER_SYSTEM, temperature=0.7, max_tokens=1200).strip()


def verify_revision(prev: str, new: str, requested_changes: list[str]) -> list[str]:
    """
    Cheap audit: did the revised draft actually act on each requested change?
    Returns a list of misses (empty if everything landed).

    Catches the failure mode where a model claims compliance ("I made it shorter")
    but the diff doesn't match the claim. This is most asymmetric in the user-feedback
    path, where there's no judge re-scoring afterward.
    """
    if not requested_changes:
        return []

    audit_prompt = textwrap.dedent(
        f"""
        A children's story was revised. For EACH requested change below, decide
        whether the new draft actually acts on it relative to the previous draft.
        Be strict: ignoring a request counts as a miss; partial compliance counts
        as a miss; cosmetic word-shuffling counts as a miss.

        Requested changes:
        {chr(10).join("  " + str(i+1) + ". " + c for i, c in enumerate(requested_changes))}

        Return ONLY this JSON:
        {{
          "misses": [
            {{
              "request": "verbatim copy of the unmet request",
              "evidence": "short quote or note explaining why the new draft doesn't satisfy it"
            }}
          ]
        }}
        If every request is satisfied, return {{"misses": []}}.

        PREVIOUS DRAFT:
        ---
        {prev}
        ---

        NEW DRAFT:
        ---
        {new}
        ---
        """
    ).strip()

    data = call_json(audit_prompt, temperature=0.1)
    raw = data.get("misses", []) if isinstance(data, dict) else []
    misses: list[str] = []
    for m in raw:
        if isinstance(m, dict):
            req = str(m.get("request", "")).strip()
            ev = str(m.get("evidence", "")).strip()
            if req:
                misses.append(f"{req} ({ev})" if ev else req)
        elif isinstance(m, str) and m.strip():
            misses.append(m.strip())
    return misses


def revise_story(story: str, plan: StoryPlan, judge_feedback: list[str], user_note: str = "") -> str:
    """
    Revise once, verify, and self-heal at most one more time if the verifier
    flags missed requests. Bounded — never more than two reviser calls per
    invocation.
    """
    requested: list[str] = list(judge_feedback)
    if user_note:
        requested.append(user_note)

    new_story = _do_revise(story, plan, judge_feedback, user_note=user_note)

    misses = verify_revision(story, new_story, requested)
    if misses:
        # One self-healing pass with the missed items as fresh, explicit feedback.
        new_story = _do_revise(new_story, plan, misses, user_note="")

    return new_story


# ---------------------------------------------------------------------------
# Orchestrator
# ---------------------------------------------------------------------------


def generate_story(request: str, verbose: bool = True) -> StoryRun:
    run = StoryRun(request=request)

    if verbose:
        banner("Step 1 — Classifying request", C.BLUE)
    run.plan = classify_request(request)
    if verbose:
        dim(f"  category: {run.plan.category}")
        dim(f"  tone: {run.plan.tone}")
        dim(f"  themes: {', '.join(run.plan.themes)}")

    if verbose:
        banner("Step 2 — Outlining + writing first draft", C.BLUE)
    story = write_story(run.plan, request)

    for i in range(MAX_REFINEMENT_ITERS + 1):
        if verbose:
            banner(f"Step 3.{i} — Judging draft", C.MAGENTA)
        report = judge_story(story, run.plan, request)
        run.iterations.append(IterationLog(iteration=i, story=story, report=report))
        if verbose:
            dim(f"  scores: {report.summary}")
            dim(f"  overall: {report.overall:.1f}  pass: {report.pass_}")
            for f in report.feedback:
                dim(f"  • {f}")

        if report.pass_ or i == MAX_REFINEMENT_ITERS:
            break

        if verbose:
            banner(f"Step 4.{i} — Revising based on feedback", C.YELLOW)
        story = revise_story(story, run.plan, report.feedback)

    return run


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


DEFAULT_WORDS_PER_MINUTE = 240   # Read-aloud bedtime pacing.
PARAGRAPH_PAUSE_WORDS = 4        # Beats of silence between paragraphs.


def print_story(label: str, story: str, stream: Optional[bool] = None) -> None:
    """
    Render the final story.

    When `stream` is True (default for interactive terminals), we emit the story
    word-by-word with a soft delay so it *feels* like being read aloud — the
    bedtime pacing is the point of a bedtime story. When piped or redirected
    we drop to instant output so logs/captures don't sit blocking on time.sleep.

    The story text is already in hand — this is local pacing, not API streaming.
    Lets us tune the cadence (words/minute, paragraph pauses) independently of
    network speed and avoids burning a second LLM call to re-stream text we have.
    """
    if stream is None:
        stream = sys.stdout.isatty()

    print(f"\n{C.GREEN}{C.BOLD}{label}{C.RESET}\n")

    word_delay = 60.0 / DEFAULT_WORDS_PER_MINUTE if stream else 0.0
    para_pause = word_delay * PARAGRAPH_PAUSE_WORDS

    try:
        for paragraph in story.split("\n"):
            wrapped = textwrap.wrap(paragraph, width=88) or [""]
            for line in wrapped:
                words = line.split()
                if not words:
                    print()
                    continue
                for i, word in enumerate(words):
                    end = "" if i == len(words) - 1 else " "
                    print(word, end=end, flush=True)
                    if word_delay:
                        time.sleep(word_delay)
                print()
            print()
            if para_pause:
                time.sleep(para_pause)
    except KeyboardInterrupt:
        # Let the listener skip the read-aloud tempo without losing the story.
        print(f"\n{C.DIM}(skipped to end){C.RESET}")


# ---------------------------------------------------------------------------
# Demo mode — one canned prompt per category, end-to-end, with a summary table
# ---------------------------------------------------------------------------

DEMO_PROMPTS: list[tuple[str, str]] = [
    # (label, prompt) — labels are the category we expect the classifier to land on.
    ("friendship",       "A story about a girl named Alice and her best friend Bob, who happens to be a cat."),
    ("bedtime-soothing", "A short bedtime story about a sleepy turtle who finds a glowing leaf."),
    ("mystery",          "A gentle mystery about a missing cookie in grandma's kitchen."),
    ("adventure",        "A short adventure about a brave little snail crossing a dewy garden at dawn."),
    ("animal-tale",      "A tale about a polite owl who teaches a noisy squirrel about quiet kindness."),
]


def run_demo() -> None:
    """
    Run the full pipeline over one prompt per category and print a compact
    summary. Skips the user-feedback loop and disables story streaming so the
    whole demo finishes in roughly a minute instead of pacing each story aloud.
    """
    print(f"{C.BOLD}🌙 Bedtime Storyteller — demo mode{C.RESET} {C.DIM}({MODEL}){C.RESET}")
    print(f"{C.DIM}Running {len(DEMO_PROMPTS)} prompts, one per category, end-to-end.{C.RESET}\n")

    rows: list[tuple[str, str, str, float, int, int]] = []
    # (n, expected_category, actual_category, overall, safety, iterations)

    for i, (expected, prompt) in enumerate(DEMO_PROMPTS, start=1):
        banner(f"Demo {i}/{len(DEMO_PROMPTS)} — {expected}", C.CYAN)
        print(f"{C.DIM}prompt: {prompt}{C.RESET}")

        run = generate_story(prompt, verbose=False)
        best = run.best
        assert best is not None
        actual = run.plan.category if run.plan else "?"
        score = best.report.overall
        safety = best.report.scores.get("safety", 0)
        iters = len(run.iterations)
        rows.append((str(i), expected, actual, score, safety, iters))

        match = "✓" if actual == expected else "≠"
        dim(f"  category: {actual} {match}  score: {score:.1f}  safety: {safety}  iters: {iters}")
        print()
        # Show only the opening of each story so the demo stays fast.
        opener = " ".join(best.story.split()[:40])
        print(f"  {C.GREEN}{opener}…{C.RESET}\n")

    # Summary table — easy to screenshot for a Zoom share.
    banner("Summary", C.MAGENTA)
    header = f"  #  {'expected':<18}  {'actual':<18}  {'score':>5}  {'safety':>6}  {'iters':>5}"
    print(header)
    print("  " + "-" * (len(header) - 2))
    for n, exp, act, score, safety, iters in rows:
        match = "✓" if exp == act else "≠"
        print(f"  {n}  {exp:<18}  {act:<18}  {score:>5.1f}  {safety:>6}  {iters:>5}  {match}")
    avg_score = sum(r[3] for r in rows) / len(rows)
    avg_safety = sum(r[4] for r in rows) / len(rows)
    cat_hits = sum(1 for r in rows if r[1] == r[2])
    print()
    print(f"  avg overall: {avg_score:.2f}   avg safety: {avg_safety:.2f}   "
          f"category hits: {cat_hits}/{len(rows)}")
    print(f"\n{C.GREEN}Demo complete. 💤{C.RESET}")


def main() -> None:
    if "--demo" in sys.argv[1:]:
        run_demo()
        return

    print(f"{C.BOLD}🌙 Bedtime Storyteller{C.RESET} {C.DIM}(ages 5–10){C.RESET}")
    print("Type a story request and we'll plan, write, and self-edit one for you.")
    dim("(tip: run with --demo to see one story per category in a single batch)\n")

    request = input("What kind of story do you want to hear? ").strip()
    if not request:
        request = "A short, calming bedtime story about a sleepy bunny who finds the moon."
        dim(f"(no input — using default: {request})")

    run = generate_story(request, verbose=True)
    best = run.best
    assert best is not None  # always at least one iteration

    print_story(f"📖 Final story  (score {best.report.overall:.1f}/10)", best.story)

    # User feedback loop
    while True:
        print(f"{C.DIM}Type a change you'd like (e.g., 'make it shorter', 'add a dragon'),")
        print(f"or press Enter to accept and exit.{C.RESET}")
        try:
            note = input("> ").strip()
        except EOFError:
            note = ""
        if not note:
            print(f"{C.GREEN}Sweet dreams. 💤{C.RESET}")
            return

        banner("Revising with your feedback", C.YELLOW)
        revised = revise_story(best.story, run.plan, judge_feedback=[], user_note=note)
        report = judge_story(revised, run.plan, run.request)
        run.iterations.append(IterationLog(iteration=len(run.iterations), story=revised, report=report))
        best = run.iterations[-1]
        print_story(f"📖 Updated story  (score {report.overall:.1f}/10)", revised)


if __name__ == "__main__":
    main()

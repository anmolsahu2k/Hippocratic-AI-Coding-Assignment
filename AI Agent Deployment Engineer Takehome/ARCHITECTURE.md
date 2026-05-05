# Bedtime Storyteller — Architecture

A small multi-agent pipeline. Each box is a single `gpt-3.5-turbo` call with a
purpose-built prompt. Arrows are the data flow.

```
                   ┌─────────────────────────────┐
                   │   USER (parent / child)     │
                   │   "Tell me a story about…"  │
                   └──────────────┬──────────────┘
                                  ▼
                   ┌─────────────────────────────┐
                   │  1. CLASSIFIER              │   ── JSON ──▶  StoryPlan
                   │  • picks category           │      {category, tone,
                   │    (adventure, friendship,  │       themes, characters,
                   │     mystery, soothing, …)   │       setting, arc}
                   │  • extracts characters,     │
                   │    themes, setting          │
                   │  • drafts a 5-beat arc      │
                   └──────────────┬──────────────┘
                                  ▼
                   ┌─────────────────────────────┐
                   │  2. OUTLINE STRATEGIST      │
                   │  • injects category-specific│   (deterministic; lookup
                   │    writing strategy         │    table keyed by category)
                   │    e.g. mystery → 2 clues,  │
                   │    soothing → slow pacing   │
                   └──────────────┬──────────────┘
                                  ▼
                   ┌─────────────────────────────┐
              ┌──▶ │  3. STORYTELLER             │
              │    │  • voice rules: ages 5–10   │
              │    │  • safety rules: no peril   │
              │    │  • 350–550 words            │
              │    └──────────────┬──────────────┘
              │                   ▼
              │    ┌─────────────────────────────┐
              │    │  4. JUDGE  (rubric, JSON)   │
              │    │     scores 1–10 on:         │
              │    │       age_appropriateness   │
              │    │       story_arc             │
              │    │       engagement            │
              │    │       safety  ◀── hard gate │
              │    │       coherence             │
              │    │       request_fit           │
              │    │     + actionable feedback   │
              │    └──────────────┬──────────────┘
              │                   │
              │       overall ≥ 8.5 AND safety ≥ 8 ?
              │                   │
              │            no  ◀──┴──▶  yes
              │             │            │
              │             ▼            │
              │    ┌─────────────────┐   │
              └────│  5. REVISER     │   │
                   │  • patches the  │   │
                   │    weakest axes │   │
                   │  • keeps what   │   │
                   │    already      │   │
                   │    works        │   │
                   └─────────────────┘   │
                                         ▼
                   ┌─────────────────────────────┐
                   │   PRESENT STORY TO USER     │
                   └──────────────┬──────────────┘
                                  ▼
                   ┌─────────────────────────────┐
                   │   USER FEEDBACK LOOP        │
                   │   accept ──▶ done (💤)      │
                   │   "make it shorter" / etc.  │
                   │       │                     │
                   │       ▼                     │
                   │   REVISER (with user note)  │
                   │       │                     │
                   │       ▼                     │
                   │   JUDGE (re-score) ─┐       │
                   │       │             │       │
                   │       └────────────▶│       │
                   └──────────────────────┴──────┘
                                  ▲
                                  │   (loop until user accepts)
                                  └────────────────
```

## Why each piece exists

- **Classifier first.** A bare prompt → story conflates "what kind of story
  is this?" with "how do I write it?" Splitting them lets the storyteller
  receive a concrete plan instead of guessing intent.
- **Category-specific strategies.** A mystery needs clues; a bedtime-soothing
  story needs slow pacing and a falling-asleep ending. One prompt can't carry
  all of those. The strategy table is deterministic Python — the model only
  has to *follow* a strategy, not *choose* it.
- **Judge as a structured rubric, not a thumbs-up.** Asking "is this good?"
  gets vague answers. Asking for six numeric axes plus actionable notes makes
  the model's evaluation legible *and* gives the reviser something specific
  to act on.
- **Hard safety gate.** Safety is bedtime-content's most asymmetric risk —
  a single scary draft is much worse than a slightly-dull one. So safety < 8
  fails the iteration regardless of the average score.
- **Bounded refinement loop.** Up to 2 reviser passes. Empirically this
  catches almost all fixable issues; more iterations yield diminishing
  returns and risk introducing new ones (model drift).
- **User loop after.** Even a "perfect" story isn't perfect for *this* child.
  The user can request changes; the reviser handles them with the same
  prompt machinery (no separate code path).

## Determinism / robustness notes

- Judge replies in JSON mode; on parse failure we fall back to mid-range
  scores so the loop does *another* revision rather than shipping junk.
- Best-iteration tracking: if the third draft scores worse than the second,
  we ship the second (`StoryRun.best`).
- All temperatures tuned per role: low for classify/judge (decision tasks),
  high for storyteller (creative), medium for reviser (targeted edits).

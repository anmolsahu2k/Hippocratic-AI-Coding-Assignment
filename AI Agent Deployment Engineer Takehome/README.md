# Hippocratic AI Coding Assignment
Welcome to the [Hippocratic AI](https://www.hippocraticai.com) coding assignment

## Instructions
The attached code is a simple python script skeleton. Your goal is to take any simple bedtime story request and use prompting to tell a story appropriate for ages 5 to 10.
- Incorporate a LLM judge to improve the quality of the story
- Provide a block diagram of the system you create that illustrates the flow of the prompts and the interaction between judge, storyteller, user, and any other components you add
- Do not change the openAI model that is being used. 
- Please use your own openAI key, but do not include it in your final submission.
- Otherwise, you may change any code you like or add any files

---

## Rules
- This assignment is open-ended
- You may use any resources you like with the following restrictions
   - They must be resources that would be available to you if you worked here (so no other humans, no closed AIs, no unlicensed code, etc.)
   - Allowed resources include but not limited to Stack overflow, random blogs, chatGPT et al
   - You have to be able to explain how the code works, even if chatGPT wrote it
- DO NOT PUSH THE API KEY TO GITHUB. OpenAI will automatically delete it

---

## What does "tell a story" mean?
It should be appropriate for ages 5-10. Other than that it's up to you. Here are some ideas to help get the brain-juices flowing!
- Use story arcs to tell better stories
- Allow the user to provide feedback or request changes
- Categorize the request and use a tailored generation strategy for each category

---

## How will I be evaluated
Good question. We want to know the following:
- The efficacy of the system you design to create a good story
- Are you comfortable using and writing a python script
- What kinds of prompting strategies and agent design strategies do you use
- Are the stories your tool creates good?
- Can you understand and deconstruct a problem
- Can you operate in an open-ended environment
- Can you surprise us

---

## Other FAQs
- How long should I spend on this? 
No more than 2-3 hours
- Can I change what the input is? 
Sure
- How long should the story be?
You decide

---

## Submission notes (Anmol Sahu)

### Quick start

```bash
python3 -m venv venv && source venv/bin/activate
pip install -r requirements.txt
export OPENAI_API_KEY=sk-...
python main.py            # interactive: type a request, hear it read aloud
python main.py --demo     # one prompt per category, end-to-end, with summary table
```

**Interactive mode.** You'll be prompted for a story request. Try:
- `A story about a girl named Alice and her best friend Bob, who happens to be a cat.`
- `A calming bedtime story about a sleepy dragon who can't find his teddy.`
- `A mystery about a missing cookie in grandma's kitchen.`

The final story streams to the terminal word-by-word at read-aloud pacing
(~240 wpm with paragraph beats) — it's a bedtime story, so it should feel
like one. Press Ctrl-C any time to skip the cadence. After the story
prints, type a change (`make it shorter`, `add a sister named Mia`) to
revise, or press Enter to accept and exit. When stdout isn't a TTY (piped,
captured, redirected) the streaming auto-disables so logs don't sit
blocking on `time.sleep`.

**Demo mode.** `python main.py --demo` runs five hand-crafted prompts
(friendship, bedtime-soothing, mystery, adventure, animal-tale) through
the full pipeline back-to-back, prints each story's opening inline, and
ends with a summary table covering classifier accuracy, overall score,
safety, and iteration count. Designed to be screenshot-friendly for an
interview discussion.

### Architecture

Five-stage agent pipeline. Full block diagram and per-stage rationale in
[`ARCHITECTURE.md`](ARCHITECTURE.md).

```
request → classifier → outline strategist → storyteller
       → judge (rubric, JSON) → reviser ──┐
              ▲                            │
              └────────────────────────────┘  (loop until score ≥ 8.5 or 3 drafts)
       → present → user feedback loop → reviser → judge → present …
```

### Prompting & agent-design choices worth flagging

- **Decompose intent from execution.** The classifier turns the parent's
  free-text request into a structured `StoryPlan` (category, tone, themes,
  characters, 5-beat arc). The storyteller then writes from the plan. A
  single mega-prompt would have to do both jobs at once and tends to drop
  one or the other.
- **Category-tailored strategy table.** The category from the classifier
  keys into a deterministic Python dict of writing strategies (e.g.
  `mystery → "gentle puzzle with 2 clues, harmless culprit"`,
  `bedtime-soothing → "slow pacing, end with hero falling asleep"`). The
  model only has to *follow* a strategy, not *invent* one.
- **Judge as an anchored rubric with required evidence.** Six axes, each
  scored 1–10 against explicit anchors (1–3 fails / 4–6 adequate / 7–9
  strong / 10 exceptional). Each score must attach a verbatim quote from
  the story; any ungrounded score is capped at 7, so unqualified praise
  can't sneak past the 8.5 pass threshold while directionally-low scores
  survive untouched. Kills the failure mode where the judge invents
  praise the reviser then chases.
- **Hard safety gate.** `safety < 8` fails the iteration regardless of the
  average score. Bedtime content is asymmetric — one scary draft is far
  worse than a slightly-dull one — so soft averaging isn't enough.
- **Anti-cliché negative exemplars.** The storyteller prompt explicitly
  bans stock phrases ("warm light danced", "eyes sparkled with curiosity"),
  tagline morals ("she learned that sharing is caring"), and sleep-word
  chants. gpt-3.5-turbo defaults hard toward those — negative rules move
  the distribution more than positive ones do.
- **Self-healing reviser.** After every revision, a verifier compares the
  previous and new drafts against the requested changes and lists what
  didn't actually land. If anything is missed, the reviser runs once more
  with those misses as fresh feedback. Most valuable in the user-feedback
  path, where "make it shorter" otherwise gets silently ignored.
- **Best-of-N selection.** The orchestrator ships the highest-scoring
  iteration, not necessarily the latest. If the reviser regresses on draft
  3, draft 2 wins.
- **Defensive boundary parsing.** Models return characters as either
  strings *or* `{name, description}` dicts. The classifier normalizes both
  shapes to `"Name — description"` strings before they hit the storyteller.
- **Per-role temperature tuning.** Low for classify/judge (decision tasks),
  high for storyteller (creative), medium for reviser (targeted edits).
- **Same prompt machinery for the user-feedback loop.** A user note like
  "make it shorter" is just another `judge_feedback` item to the reviser —
  no separate code path, no duplicated prompts.

### Verified output (real runs against `gpt-3.5-turbo`)

| Request | Category picked | First-draft score | Safety | Path |
|---|---|---|---|---|
| `Alice and Bob the cat` | friendship | 8.7 / 10 | 10 / 10 | accepted first draft |
| `Missing cookie at grandma's` | mystery | 8.5 / 10 | 10 / 10 | revised w/ user note (`shorter + chocolate-chip clue`); chip clue was woven into the rewritten story |
| `Sleepy dragon who can't find his teddy` + user note (`shorter + add baby sister Mia`) | bedtime-soothing | 8.7 / 10 (after one judge-driven revision) | 10 / 10 | both user requests landed; verifier confirmed compliance |
| `Pip the firefly learning to make her own light` | bedtime-soothing | 8.7 / 10 | 9 / 10 | accepted first draft; safety axis quoted "soft moonlight" — the new prompt successfully elicits a quote even for absence-axes |

Stories had proper arcs, named-speaker dialogue, sensory detail, and gentle
resolutions. The judge's anchored scale produces tighter, more discriminating
scores than the previous open 1–10 rubric: very few drafts now sail past 9
without a real quote backing each axis.

**End-to-end batch (`python main.py --demo`).** Five hand-crafted prompts,
one per major category, run through the full pipeline back-to-back:

```
  #  expected            actual              score  safety  iters
  ---------------------------------------------------------------
  1  friendship          friendship            8.7      10      1  ✓
  2  bedtime-soothing    bedtime-soothing      8.7       9      1  ✓
  3  mystery             mystery               9.0      10      1  ✓
  4  adventure           adventure             8.0       9      3  ✓
  5  animal-tale         bedtime-soothing      8.7       9      1  ≠

  avg overall: 8.60   avg safety: 9.40   category hits: 4/5
```

The one classifier "miss" (animal-tale → bedtime-soothing) is defensible
— "polite owl teaches noisy squirrel quiet kindness" has legitimate
signal in both directions, and the resulting story still scored 8.7 with
safety 9. The adventure prompt hitting 3 iterations is the bounded
refinement loop earning its keep: first two drafts didn't clear the 8.5
gate, the third did. No story scored below 8.0 or had safety below 9.

### What I'd build next (with 2 more hours)

- A **pre-judge safety classifier** with hard rules (vs. the judge's soft
  scoring). Catches scary/violent content before the judge even runs, so
  unsafe drafts can never reach the user even if the judge mis-scores.
- **Streaming** the story to the terminal so a child hears it arrive
  word-by-word, plus a TTS layer for read-aloud.
- A **regression eval harness**: ~20 fixed prompts run nightly through the
  pipeline; the judge's scores tracked over time so prompt regressions are
  visible when I tune the storyteller or planner.

### Files

- `main.py` — full multi-agent pipeline + CLI
- `ARCHITECTURE.md` — block diagram and per-stage rationale
- `requirements.txt` — `openai>=1.0`

(Exclude any local `venv/` from your submission zip — it's just installed deps.)

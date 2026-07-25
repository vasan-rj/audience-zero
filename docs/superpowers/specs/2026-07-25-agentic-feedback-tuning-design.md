# Agentic Feedback → Project Tuning Loop

**Date:** 2026-07-25
**Status:** approved design, ready for implementation plan

## Problem

Audience Zero proposes a fix for the weakest beat (or the ending), rewrites one
scene and produces audio for it. Today the operator's only verdict on that
output is a three-state status (`proposed` / `accepted` / `rejected`) plus a
free-text `notes` field that nothing reads.

So when a Pocket FM operator says *"the background audio generated doesn't match
the original audio"*, that judgment dies in a string column. The next revision in
the same project repeats the same mistake, because:

- `RevisionService.revise` builds its prompt only from panel critiques.
- `AudioProductionService.produce_scene` has no tunable audio surface at all —
  `AudioMixer.mix` exposes `music: bool` and `sfx: bool`, nothing else.

## Goal

Operator feedback becomes durable, project-scoped instruction that changes how
the revision and audio agents behave on subsequent generations — with a
deterministic quality gate and full rollback, so "self-improving" never means
"silently self-changing".

## Non-goals

- Tuning persona judgments, scores, or evidence extraction. Personas and the
  Verdict Engine are untouched; only the *remediation* agents learn.
- Global / cross-project learning. Directives are project-scoped, full stop.
- Any new number computed outside `services/verdict_engine.py`.
- Automatic tuning. Learning only ever happens on an explicit operator click.

## Flow

```
Revision Lab: variant vN (revised text + produced audio)
  └─ Reject ▸ feedback "background bed doesn't match the original"
       └─ stored as a pending FeedbackNote.
          The variant's text and audio are NEVER regenerated here. Artifacts frozen.

Project view: "3 pending notes  [⚡ Improve agents]"
  └─ click ▸ Pipeline.tune_project(project_id)
       1. interpreter (openai) reads every pending note + the active directive
       2. → candidate TuningDirective v(n+1): text_rules[] + AudioKnobs
       3. eval gate: regenerate the last rejected variant under the candidate,
          re-run the panel, diff with verdict_engine.before_after
       4. pass ▸ candidate becomes active, predecessor becomes superseded
          fail ▸ candidate stored as rejected, predecessor stays active

Every later revise_run in that project applies the active directive.
```

Two properties this flow buys:

- **Artifact immutability.** Feedback never mutates what the operator is looking
  at. The improvement is visible only in the *next* generation, which is what
  makes the before/after comparison honest.
- **Explicit spend.** Tuning costs one revision plus one full panel re-run on the
  openai provider. It happens on a click, never on a page load.

## Contracts (`app/contracts.py`, additive)

```python
class FeedbackNote(BaseModel):
    id: str
    project_id: str
    run_id: str
    variant_id: str
    target: Literal["text", "audio", "both"] = "both"
    body: str
    created_at: str
    applied_in_directive: str | None = None   # set when consumed by a tuning round


class AudioKnobs(BaseModel):
    """The tunable audio surface. Did not exist before this feature — this is
    what makes 'the background audio is wrong' actionable."""
    music_preset: Literal["warm", "tense", "sparse", "none"] = "warm"
    music_gain: float = Field(default=1.0, ge=0.0, le=2.0)
    line_gap_s: float = Field(default=0.15, ge=0.0, le=1.0)
    sfx_density: Literal["none", "sparse", "rich"] = "sparse"
    voice_overrides: dict[str, str] = Field(default_factory=dict)  # SPEAKER -> voice id


class DirectiveEval(BaseModel):
    probe_run_id: str = ""
    probe_variant_id: str = ""
    before_after: BeforeAfter | None = None
    prior_lift_pct: float = 0.0
    candidate_lift_pct: float = 0.0
    passed: bool = False
    note: str = ""


class TuningDirective(BaseModel):
    id: str
    project_id: str
    version: int
    status: Literal["candidate", "active", "rejected", "superseded"] = "candidate"
    text_rules: list[str] = Field(default_factory=list)
    audio: AudioKnobs = Field(default_factory=AudioKnobs)
    source_feedback_ids: list[str] = Field(default_factory=list)
    rationale: str = ""
    eval: DirectiveEval | None = None
    created_at: str = Field(default_factory=_now)
```

`DirectiveEval` references `BeforeAfter`, which is declared further down
`contracts.py`, so `TuningDirective.model_rebuild()` is called at the bottom of
the module alongside the existing `RevisionVariant.model_rebuild()`.

`AudioKnobs.music_gain` is clamped to `0.0–2.0` and `line_gap_s` to `0.0–1.0` at
validation time, so an interpreter hallucination cannot produce an unplayable
mix. `text_rules` is capped at 12 entries, each ≤ 200 chars, so the directive
cannot grow without bound across tuning rounds.

`frontend/src/types.ts` mirrors all four models in the same change (design
invariant 1: widening a contract means touching both sides).

## Storage (`services/session_store.py`)

Two new tables appended to `_SCHEMA`. Existing tables are untouched, so old rows
still validate against the current contracts and no migration is needed.

```sql
CREATE TABLE IF NOT EXISTS feedback (
    id TEXT PRIMARY KEY, project_id TEXT, run_id TEXT, variant_id TEXT,
    applied_in_directive TEXT, created_at TEXT, data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS directives (
    id TEXT PRIMARY KEY, project_id TEXT, version INTEGER, status TEXT,
    created_at TEXT, data TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_feedback_project ON feedback(project_id);
CREATE INDEX IF NOT EXISTS idx_directives_project ON directives(project_id);
```

New methods, following the existing JSON-blob pattern:

- `save_feedback(note)` / `list_feedback(project_id, pending_only=False)`
- `save_directive(d)` / `list_directives(project_id)` — newest version first
- `get_active_directive(project_id)` — highest `version` with `status='active'`,
  or `None`

## Provider layer

`providers/base.py` gains a fifth Protocol:

```python
@runtime_checkable
class FeedbackInterpreter(Protocol):
    async def interpret(
        self,
        notes: list[FeedbackNote],
        active: TuningDirective | None,
        context: str,
    ) -> tuple[list[str], AudioKnobs, str]:
        """Return (text_rules, audio_knobs, rationale) for the next directive."""
```

- `OpenAIFeedbackInterpreter` — `gpt-4o`, JSON mode, temperature 0.3. Prompt
  carries the active directive so each round *edits* the accumulated rules rather
  than restarting from nothing.
- `MockFeedbackInterpreter.interpret` raises `FeedbackUnavailable`. The route maps
  that to **503 `"feedback interpretation requires the openai provider"`**.

This is a deliberate, documented break from the "every provider method degrades
to a heuristic" invariant, per the product decision that interpretation is
openai-only. It is a *hard, visible* failure — never a silent fake directive.
`Providers` gains an `interpreter` field; `build_providers` wires both variants.

Consequence to keep in view: the interpreter is the only part of this feature
that cannot run offline. Everything else — directive persistence, knob
application, the eval gate, regeneration — is pure and covered by tests under
`AZ_PROVIDER=mock`.

## Applying a directive

**Text.** `LLMJudge.revise` gains a fourth parameter:

```python
async def revise(self, beat, critiques, speakers, rules: list[str] = []) -> RevisedScene
```

`rules` is rendered as its own `STYLE RULES LEARNED FROM THE PRODUCER` block in
the system prompt. It is **never merged into `critiques`** — `MockLLM.revise`
detects ending-mode by substring-matching the critique list, and polluting that
list would silently break the strengthen-ending path guarded by
`test_strengthen_ending_never_lowers_binge_probability`.

**Audio.** The knobs reach the mixer:

- `AudioMixer.mix(line_clips, out_path, music=True, sfx=False, knobs=None)`
- `wavtools.music_bed(dur, preset="warm", gain=1.0)` with a preset table:
  - `warm` — current root (110 Hz) + fifth (164.81 Hz). The existing sound.
  - `tense` — low root + minor second, lower volume, slow tremolo.
  - `sparse` — single 82.4 Hz tone at ~⅓ the warm gain.
  - `none` — no bed mixed at all.
- `wavtools.compose_scene(line_samples, music, sfx, knobs)` honours `line_gap_s`
  and `sfx_density` (`none` → no blip; `sparse` → current behaviour, first line
  only; `rich` → a blip before every other line).
- `AudioProductionService.produce_scene(scene, voices, knobs=None)` applies
  `voice_overrides` ahead of the scene's own casting and the default pool.

All of this is stdlib arithmetic — deterministic, free, and testable offline.

## Eval gate (`services/tuning.py`, new)

A small pure module, LLM-free, in the spirit of `verdict_engine`:

```python
def next_version(existing: list[TuningDirective]) -> int
def gate(prior_lift_pct: float, candidate_lift_pct: float, tolerance: float = 0.5) -> bool
def lift_of(ba: BeforeAfter | None) -> float   # binge_lift_pct for 'ending', else lift_pct
def build_candidate(project_id, version, rules, knobs, rationale, note_ids) -> TuningDirective
```

`Pipeline.tune_project(project_id)` orchestrates:

1. `notes = store.list_feedback(project_id, pending_only=True)` — empty → raise.
2. `active = store.get_active_directive(project_id)`.
3. `rules, knobs, rationale = providers.interpreter.interpret(notes, active, ctx)`
   where `ctx` carries the rejected variants' original beat text, proposed text
   and current knobs, so the interpreter is grounded in what was actually
   rejected.
4. Persist the candidate with `status="candidate"`.
5. Probe: take the most recently rejected variant, `revise_run` its run under the
   candidate for the same `target`, then `rerun_with_fix` on the new variant.
6. `prior = lift_of(rejected_variant.before_after)` (0.0 when the rejected
   variant was never re-run), `candidate = lift_of(probe.before_after)`.
7. `gate(prior, candidate)` → pass: candidate `active`, predecessor
   `superseded`, every consumed note stamped with `applied_in_directive`.
   Fail: candidate `rejected`, predecessor untouched, notes stay pending so the
   next attempt can use them again.

The gate reuses `verdict_engine.before_after` exclusively. No new metric is
invented, and no LLM judges quality — consistent with invariant 3.

## Events / streaming

None added. `event_bus` keys history by `run_id`; tuning is project-scoped, so
forcing it onto that bus would mean either a fake run id or a second history
model. Instead the UI polls `GET /projects/{pid}/tuning`, and the gate's probe
run streams normally under its own run id (so the operator can watch the probe
panel if they want). `events.py`'s closed `EventType` Literal and the mirrored
`EVENTS` array in `useRun.ts` are untouched.

Tuning progress is exposed as a `TuningState` (`idle | interpreting | probing |
done | failed`, plus `error`) held in memory on the Pipeline, keyed by
project id, and returned by the GET.

## API (`app/main.py`)

| Route | Behaviour |
| --- | --- |
| `POST /runs/{run_id}/variants/{variant_id}/feedback` | body `{target, body}` → stores a `FeedbackNote`. Artifacts unchanged. 404 on unknown run/variant, 400 on empty body. |
| `GET /projects/{pid}/tuning` | `{pending_feedback, directives, active, state}` |
| `POST /projects/{pid}/tuning/improve` | starts a background tuning round; 409 if one is already running for that project, 400 if no pending notes, 503 under the mock provider |
| `POST /projects/{pid}/tuning/rollback/{directive_id}` | re-activates an earlier directive; current active → `superseded` |

Routes stay thin — all logic lives in `Pipeline` / `services/tuning.py`.

## Frontend

- `components/RevisionLab.tsx` — **Reject** opens a feedback composer: textarea
  plus a text / audio / both selector. On submit the variant shows
  *"feedback recorded — run Improve at project level"*. The variant's audio and
  text are untouched.
- `components/AgentTuningPanel.tsx` (new) rendered in `ProjectView`:
  - pending notes with their target chips
  - `⚡ Improve agents (N)` — disabled at 0 notes or while a round is running
  - directive version timeline: version, status badge, rationale, learned rules,
    audio knob table, eval verdict (`prior → candidate lift`)
  - rollback button on any superseded/rejected version
  - explicit note when the backend answers 503, telling the operator tuning
    needs the openai provider
- `api.ts` gains `variantFeedback`, `getTuning`, `improveProject`,
  `rollbackDirective`. It stays the only module that talks HTTP.

## Tests (`backend/tests/test_tuning.py`, all `AZ_PROVIDER=mock`)

1. `gate` passes when candidate ≥ prior, fails when it regresses beyond
   tolerance; `lift_of` picks `binge_lift_pct` for `ending` and `lift_pct`
   otherwise.
2. `next_version` increments across an existing history.
3. Directive persistence: `get_active_directive` returns the highest active
   version; rollback flips statuses correctly.
4. `AudioKnobs` clamping rejects/limits out-of-range gain and gap.
5. `wavtools`: `music_preset="none"` yields no bed (peak equals the dry lines);
   `music_gain=0.5` halves bed contribution; `line_gap_s=0.5` lengthens the
   composed track; `sfx_density="rich"` adds more blips than `"sparse"`.
6. `produce_scene` honours `voice_overrides` in the returned `casting`.
7. `POST .../feedback` stores a pending note and leaves
   `variant.produced_audio` / `new_text` byte-identical.
8. `POST /projects/{pid}/tuning/improve` under the mock provider returns 503 with
   the documented message — locking in the openai-only decision.
9. `revise` with `rules` does not disturb ending-mode detection (the existing
   strengthen-ending guard still passes with rules present).

## Files touched

**New**
- `backend/app/services/tuning.py`
- `backend/tests/test_tuning.py`
- `frontend/src/components/AgentTuningPanel.tsx`
- this spec

**Modified**
- `backend/app/contracts.py` — four new models
- `backend/app/services/session_store.py` — two tables, five methods
- `backend/app/providers/base.py` — `FeedbackInterpreter`, `revise(rules=)`,
  `mix(knobs=)`
- `backend/app/providers/factory.py` — `Providers.interpreter`
- `backend/app/providers/openai_provider.py` — `OpenAIFeedbackInterpreter`,
  rules block in `revise`
- `backend/app/providers/mock.py` — `MockFeedbackInterpreter`, `revise(rules=)`
  signature, `MockMixer.mix(knobs=)`
- `backend/app/providers/wavtools.py` — presets, gap, sfx density
- `backend/app/services/revision.py` — thread `rules` through
- `backend/app/services/audio_production.py` — thread `knobs` through
- `backend/app/pipeline.py` — `add_feedback`, `tune_project`,
  `rollback_directive`, directive lookup inside `revise_run`
- `backend/app/main.py` — four routes
- `frontend/src/types.ts`, `api.ts`, `components/RevisionLab.tsx`,
  `components/ProjectView.tsx`

## Risks

| Risk | Mitigation |
| --- | --- |
| Interpreter emits rules that degrade the rewrite | Eval gate rejects the version; predecessor stays active; notes stay pending |
| Directive text grows every round | Rules capped at 12 × 200 chars; interpreter is asked to edit, not append |
| Tuning cost per click (revise + full panel re-run) | Explicit operator action only; surfaced in the panel copy |
| Rules leaking into `critiques` breaks ending mode | Separate parameter, separate prompt block, plus a regression test |
| Tuning unavailable offline | Documented 503; every other part of the loop is mock-testable |

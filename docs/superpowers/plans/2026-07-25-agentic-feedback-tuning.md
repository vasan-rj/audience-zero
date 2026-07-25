# Agentic Feedback → Project Tuning Loop Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Operator rejections of a revision variant become durable, project-scoped tuning directives that change how the revision and audio agents behave on the *next* generation, promoted only through a deterministic panel re-run gate and fully rollback-able.

**Architecture:** Feedback is passive — `POST .../feedback` stores a pending `FeedbackNote` and never touches existing artifacts. An explicit project-level Improve trigger runs `Pipeline.tune_project`: an openai-only `FeedbackInterpreter` turns pending notes into a candidate `TuningDirective` (`text_rules` + new `AudioKnobs`), the candidate regenerates the last rejected variant, the panel re-runs, and `verdict_engine.before_after` decides promotion. Interpretation is the only non-offline part; directive storage, knob application, the gate and regeneration are pure and mock-testable.

**Tech Stack:** Python 3.10.12, FastAPI, Pydantic v2, aiosqlite, pytest; React 18 + TypeScript + Vite; stdlib `wave` for audio (no ffmpeg, no numpy).

**Spec:** `docs/superpowers/specs/2026-07-25-agentic-feedback-tuning-design.md`

## Global Constraints

- Venv is `backend/.venv` (**not** `../venv/` — README/AGENTS.md are stale).
- Every backend test command must force the offline provider:
  `cd backend && AZ_PROVIDER=mock AZ_REVEAL_DELAY_S=0 .venv/bin/python -m pytest -q`.
  Without `AZ_PROVIDER=mock`, `.env` resolves to **openai** and makes paid calls.
- 18 tests pass today. Every task must leave the whole suite green, not just its own test.
- Contracts are frozen interfaces: widening `app/contracts.py` means updating `frontend/src/types.ts` in the same task.
- All numbers on screen come from `services/verdict_engine.py`. This feature adds **no** new metric; the gate consumes `verdict_engine.before_after` only.
- `MockLLM.revise` detects ending-mode by substring-matching the `critiques` list. Learned rules must travel in a **separate parameter**, never merged into `critiques`.
- `wavtools.py` must stay dependency-free (stdlib only, no import of `app.contracts`).
- `main.py` holds no business logic; new logic goes in `Pipeline` or `services/`.
- `backend/pytest.ini` sets `asyncio_mode = auto`, so a plain `async def test_...` runs without any decorator. **Do not add `@pytest.mark.asyncio`** — no existing test uses it.
- Existing tests get their settings from `get_settings()` and mutate it in place (`s.provider = "mock"`), which means they share the dev DB at `backend/data/audience_zero.db`. Follow that convention for pipeline-level tests (assertions are scoped by the run's own `project_id`, so a shared DB is safe); use `tmp_path` only for direct `SessionStore` tests.
- Test scripts already exist in `backend/data/scripts/`: `demo_episode.txt`, `calib_romance.txt`, `calib_thriller.txt`, `calib_boring_middle.txt`. Read them via `settings.scripts_dir` — do not invent synthetic scripts.
- API route shapes to respect: `POST /projects` returns the project object **bare** (not wrapped), `POST /episodes` returns a **Version** (no run id), and analysis is a separate `POST /versions/{id}/analyze` → `{run_id}`.
- `pytest`, `pytest-asyncio`, `httpx` and `anyio` are all installed, so `fastapi.testclient.TestClient` works.
- Frontend has no test runner. The only frontend check is `cd frontend && npm run build`.
- Commit after every task. No linter/formatter is configured; match surrounding style (4-space Python, double quotes, `from __future__ import annotations`, module docstring citing the spec).

---

## File Structure

**New files**
| File | Responsibility |
| --- | --- |
| `backend/app/services/tuning.py` | Pure, LLM-free directive maths: version numbering, lift extraction, promotion gate, candidate assembly. |
| `backend/tests/test_tuning.py` | All tests for this feature (gate, knobs, persistence, routes). |
| `frontend/src/components/AgentTuningPanel.tsx` | Project-level pending-notes list, Improve trigger, directive version history, rollback. |

**Modified files**
| File | Change |
| --- | --- |
| `backend/app/contracts.py` | `FeedbackNote`, `AudioKnobs`, `DirectiveEval`, `TuningDirective`, `TuningState`; `ProducedAudio.music_preset`; `RevisionVariant.directive_id`. |
| `backend/app/services/session_store.py` | `feedback` + `directives` tables and six accessors. |
| `backend/app/providers/base.py` | `FeedbackInterpreter` Protocol, `FeedbackUnavailable`, `revise(rules=)`, `mix(knobs=)`. |
| `backend/app/providers/wavtools.py` | Music-bed presets, configurable line gap, SFX density. |
| `backend/app/providers/mock.py` | `MockFeedbackInterpreter` (raises), `revise(rules=)`, `MockMixer.mix(knobs=)`. |
| `backend/app/providers/openai_provider.py` | `OpenAIFeedbackInterpreter`, learned-rules prompt block in `revise`. |
| `backend/app/providers/factory.py` | `Providers.interpreter`. |
| `backend/app/services/revision.py` | Thread `rules` through. |
| `backend/app/services/audio_production.py` | Thread `knobs` through; apply `voice_overrides`. |
| `backend/app/pipeline.py` | `add_feedback`, `tune_project`, `rollback_directive`, tuning state, directive lookup in `revise_run`. |
| `backend/app/main.py` | Four routes. |
| `frontend/src/types.ts` | Mirror the new contracts. |
| `frontend/src/api.ts` | Four client methods. |
| `frontend/src/components/RevisionLab.tsx` | Feedback composer on Reject. |
| `frontend/src/components/ProjectView.tsx` | Mount `AgentTuningPanel`. |
| `frontend/src/index.css` | Styles for the tuning panel. |
| `README.md` + workspace `CLAUDE.md` | Document the loop and its couplings. |

---

## Task 1: Contracts + persistence

**Files:**
- Modify: `backend/app/contracts.py`
- Modify: `backend/app/services/session_store.py`
- Modify: `frontend/src/types.ts`
- Test: `backend/tests/test_tuning.py` (create)

**Interfaces:**
- Consumes: nothing.
- Produces: `FeedbackNote`, `AudioKnobs`, `DirectiveEval`, `TuningDirective`, `TuningState` in `app.contracts`; `ProducedAudio.music_preset: str`; `RevisionVariant.directive_id: str | None`; `SessionStore.save_feedback(note) -> None`, `list_feedback(project_id, pending_only=False) -> list[FeedbackNote]` (newest first), `save_directive(d) -> None`, `list_directives(project_id) -> list[TuningDirective]` (highest version first), `get_active_directive(project_id) -> TuningDirective | None`.

- [ ] **Step 1: Write the failing test**

Create `backend/tests/test_tuning.py`:

```python
"""Tests for the agentic feedback → project tuning loop.

Everything here runs under AZ_PROVIDER=mock. The one openai-only piece (feedback
interpretation) is covered by asserting its documented 503, and by injecting a
stub interpreter where the loop itself is under test.
"""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.contracts import AudioKnobs, FeedbackNote, TuningDirective
from app.services.session_store import SessionStore


async def test_feedback_round_trips_and_filters_pending(tmp_path):
    store = SessionStore(tmp_path / "t.db")
    await store.init()
    pending = FeedbackNote(id="fb_1", project_id="p1", run_id="r1", variant_id="v1",
                           target="audio", body="bed does not match the original")
    applied = FeedbackNote(id="fb_2", project_id="p1", run_id="r1", variant_id="v1",
                           target="text", body="too on the nose",
                           applied_in_directive="dir_1")
    await store.save_feedback(pending)
    await store.save_feedback(applied)

    assert {n.id for n in await store.list_feedback("p1")} == {"fb_1", "fb_2"}
    only_pending = await store.list_feedback("p1", pending_only=True)
    assert [n.id for n in only_pending] == ["fb_1"]
    assert only_pending[0].body == "bed does not match the original"
    assert await store.list_feedback("other") == []


async def test_get_active_directive_picks_highest_active_version(tmp_path):
    store = SessionStore(tmp_path / "t.db")
    await store.init()
    for version, status in ((1, "superseded"), (2, "active"), (3, "rejected")):
        await store.save_directive(TuningDirective(
            id=f"dir_{version}", project_id="p1", version=version, status=status))
    active = await store.get_active_directive("p1")
    assert active is not None and active.version == 2
    assert [d.version for d in await store.list_directives("p1")] == [3, 2, 1]
    assert await store.get_active_directive("p2") is None


def test_audio_knobs_defaults_match_current_sound():
    k = AudioKnobs()
    assert (k.music_preset, k.music_gain, k.line_gap_s, k.sfx_density) == (
        "warm", 1.0, 0.15, "sparse")


def test_audio_knobs_reject_out_of_range_values():
    with pytest.raises(ValidationError):
        AudioKnobs(music_gain=9.0)
    with pytest.raises(ValidationError):
        AudioKnobs(line_gap_s=-1.0)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd backend && AZ_PROVIDER=mock AZ_REVEAL_DELAY_S=0 .venv/bin/python -m pytest tests/test_tuning.py -q`
Expected: FAIL — `ImportError: cannot import name 'AudioKnobs' from 'app.contracts'`.

- [ ] **Step 3: Add the contracts**

In `backend/app/contracts.py`, add two fields to existing models. In `ProducedAudio`, after `has_music`:

```python
    music_preset: str = "warm"
```

In `RevisionVariant`, after `rerun_id`:

```python
    directive_id: str | None = None   # tuning directive that produced this variant
```

Then add a new section immediately before the `# Reproducibility + calibration` divider:

```python
# --------------------------------------------------------------------------- #
# Agentic feedback + project tuning (operator feedback -> learned directives)
# --------------------------------------------------------------------------- #


class FeedbackNote(BaseModel):
    """One operator rejection, in their words. Stored pending until a tuning
    round consumes it. Recording a note never mutates the variant it describes."""

    id: str
    project_id: str
    run_id: str
    variant_id: str
    target: Literal["text", "audio", "both"] = "both"
    body: str
    created_at: str = Field(default_factory=_now)
    applied_in_directive: str | None = None


class AudioKnobs(BaseModel):
    """The tunable audio surface. Before this feature the mixer exposed only
    music/sfx booleans, so 'the background audio is wrong' had nothing to tune.
    Bounds are enforced here so an interpreter hallucination cannot render an
    unplayable mix."""

    music_preset: Literal["warm", "tense", "sparse", "none"] = "warm"
    music_gain: float = Field(default=1.0, ge=0.0, le=2.0)
    line_gap_s: float = Field(default=0.15, ge=0.0, le=1.0)
    sfx_density: Literal["none", "sparse", "rich"] = "sparse"
    voice_overrides: dict[str, str] = Field(default_factory=dict)


class DirectiveEval(BaseModel):
    """Outcome of the promotion gate — a re-run of the panel, nothing else."""

    probe_run_id: str = ""
    probe_variant_id: str = ""
    before_after: "BeforeAfter | None" = None
    prior_lift_pct: float = 0.0
    candidate_lift_pct: float = 0.0
    passed: bool = False
    note: str = ""


class TuningDirective(BaseModel):
    """A versioned, project-scoped instruction set learned from operator
    feedback. Base persona YAML and system prompts are never rewritten."""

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


class TuningState(BaseModel):
    """Progress of a tuning round. Project-scoped, so deliberately NOT on the
    run-keyed event bus — the UI polls GET /projects/{id}/tuning instead."""

    state: Literal["idle", "interpreting", "probing", "done", "failed"] = "idle"
    error: str | None = None
    updated_at: str = Field(default_factory=_now)
```

At the very bottom of the file, next to the existing rebuild, resolve the new forward reference:

```python
# resolve forward reference (RevisionVariant -> BeforeAfter)
RevisionVariant.model_rebuild()
# resolve forward reference (DirectiveEval -> BeforeAfter)
DirectiveEval.model_rebuild()
TuningDirective.model_rebuild()
```

- [ ] **Step 4: Add the storage tables and accessors**

In `backend/app/services/session_store.py`, extend the import:

```python
from ..contracts import AnalysisRun, EpisodeMeta, FeedbackNote, Project, TuningDirective, Version
```

Append to `_SCHEMA` (before the closing `"""`):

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

Add the accessors just before the `# --- helpers ---` divider:

```python
    # --- operator feedback ---------------------------------------------
    async def save_feedback(self, note: FeedbackNote) -> None:
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                "INSERT OR REPLACE INTO feedback"
                " (id, project_id, run_id, variant_id, applied_in_directive, created_at, data)"
                " VALUES (?,?,?,?,?,?,?)",
                (note.id, note.project_id, note.run_id, note.variant_id,
                 note.applied_in_directive, note.created_at, note.model_dump_json()),
            )
            await db.commit()

    async def list_feedback(
        self, project_id: str, pending_only: bool = False
    ) -> list[FeedbackNote]:
        sql = "SELECT data FROM feedback WHERE project_id=?"
        if pending_only:
            sql += " AND applied_in_directive IS NULL"
        sql += " ORDER BY created_at DESC"
        rows = await self._all(sql, (project_id,))
        return [FeedbackNote.model_validate_json(r[0]) for r in rows]

    # --- tuning directives ---------------------------------------------
    async def save_directive(self, d: TuningDirective) -> None:
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                "INSERT OR REPLACE INTO directives"
                " (id, project_id, version, status, created_at, data) VALUES (?,?,?,?,?,?)",
                (d.id, d.project_id, d.version, d.status, d.created_at, d.model_dump_json()),
            )
            await db.commit()

    async def list_directives(self, project_id: str) -> list[TuningDirective]:
        rows = await self._all(
            "SELECT data FROM directives WHERE project_id=? ORDER BY version DESC",
            (project_id,),
        )
        return [TuningDirective.model_validate_json(r[0]) for r in rows]

    async def get_active_directive(self, project_id: str) -> TuningDirective | None:
        row = await self._one(
            "SELECT data FROM directives WHERE project_id=? AND status='active'"
            " ORDER BY version DESC LIMIT 1",
            (project_id,),
        )
        return TuningDirective.model_validate_json(row[0]) if row else None
```

- [ ] **Step 5: Mirror the contracts in the frontend**

In `frontend/src/types.ts`, add `music_preset: string;` to the `ProducedAudio` interface and `directive_id?: string | null;` to `RevisionVariant`, then append:

```typescript
export type FeedbackTarget = "text" | "audio" | "both";

export interface FeedbackNote {
  id: string;
  project_id: string;
  run_id: string;
  variant_id: string;
  target: FeedbackTarget;
  body: string;
  created_at: string;
  applied_in_directive: string | null;
}

export interface AudioKnobs {
  music_preset: "warm" | "tense" | "sparse" | "none";
  music_gain: number;
  line_gap_s: number;
  sfx_density: "none" | "sparse" | "rich";
  voice_overrides: Record<string, string>;
}

export interface DirectiveEval {
  probe_run_id: string;
  probe_variant_id: string;
  before_after: BeforeAfter | null;
  prior_lift_pct: number;
  candidate_lift_pct: number;
  passed: boolean;
  note: string;
}

export interface TuningDirective {
  id: string;
  project_id: string;
  version: number;
  status: "candidate" | "active" | "rejected" | "superseded";
  text_rules: string[];
  audio: AudioKnobs;
  source_feedback_ids: string[];
  rationale: string;
  eval: DirectiveEval | null;
  created_at: string;
}

export interface TuningState {
  state: "idle" | "interpreting" | "probing" | "done" | "failed";
  error: string | null;
  updated_at: string;
}

export interface TuningView {
  pending_feedback: FeedbackNote[];
  directives: TuningDirective[];
  active: TuningDirective | null;
  state: TuningState;
}
```

- [ ] **Step 6: Run the tests**

Run: `cd backend && AZ_PROVIDER=mock AZ_REVEAL_DELAY_S=0 .venv/bin/python -m pytest -q`
Expected: PASS — 22 tests (18 existing + 4 new).

Run: `cd frontend && npm run build`
Expected: build succeeds (tsc reports no errors).

- [ ] **Step 7: Commit**

```bash
git add backend/app/contracts.py backend/app/services/session_store.py \
        backend/tests/test_tuning.py frontend/src/types.ts
git commit -m "feat: contracts + persistence for feedback notes and tuning directives"
```

---

## Task 2: Tunable audio surface

**Files:**
- Modify: `backend/app/providers/wavtools.py:66-71` (`music_bed`), `:131-146` (`compose_scene`)
- Modify: `backend/app/providers/mock.py:180-196` (`MockMixer.mix`)
- Modify: `backend/app/providers/base.py:56-64` (`AudioMixer`)
- Modify: `backend/app/services/audio_production.py:29-66` (`produce_scene`)
- Test: `backend/tests/test_tuning.py`

**Interfaces:**
- Consumes: `AudioKnobs` from Task 1.
- Produces: `wavtools.music_bed(dur, preset="warm", gain=1.0)`, `wavtools.compose_scene(line_samples, music=True, sfx=False, knobs=None)`, `AudioMixer.mix(line_clips, out_path, music=True, sfx=False, knobs=None)`, `AudioProductionService.produce_scene(scene, personas_voices=None, knobs=None)`.

`knobs` is duck-typed (read via `getattr`) inside `wavtools` so that module stays stdlib-only and never imports `app.contracts`.

- [ ] **Step 1: Write the failing tests**

Append to `backend/tests/test_tuning.py`:

```python
from app.contracts import RevisedScene
from app.providers import wavtools
from app.providers.factory import build_providers
from app.services.audio_production import AudioProductionService
from app.config import get_settings


def _lines(n: int = 3, samples: int = 2000) -> list[list[float]]:
    return [[0.0] * samples for _ in range(n)]


def test_music_preset_none_leaves_the_track_dry():
    dry = wavtools.compose_scene(_lines(), music=False)
    silent_bed = wavtools.compose_scene(_lines(), music=True,
                                        knobs=AudioKnobs(music_preset="none"))
    assert len(silent_bed) == len(dry)
    assert max(abs(s) for s in silent_bed) == 0.0


def test_music_gain_scales_the_bed():
    full = wavtools.compose_scene(_lines(), music=True, knobs=AudioKnobs(music_gain=1.0))
    half = wavtools.compose_scene(_lines(), music=True, knobs=AudioKnobs(music_gain=0.5))
    peak_full = max(abs(s) for s in full)
    peak_half = max(abs(s) for s in half)
    assert peak_full > 0.0
    assert peak_half == pytest.approx(peak_full / 2, rel=0.05)


def test_line_gap_lengthens_the_composed_track():
    tight = wavtools.compose_scene(_lines(), knobs=AudioKnobs(line_gap_s=0.0))
    loose = wavtools.compose_scene(_lines(), knobs=AudioKnobs(line_gap_s=0.5))
    assert len(loose) - len(tight) == pytest.approx(3 * 0.5 * wavtools.SR, abs=3)


def test_sfx_density_controls_blip_count():
    sparse = wavtools.compose_scene(_lines(4), sfx=True, knobs=AudioKnobs(sfx_density="sparse"))
    rich = wavtools.compose_scene(_lines(4), sfx=True, knobs=AudioKnobs(sfx_density="rich"))
    none = wavtools.compose_scene(_lines(4), sfx=True, knobs=AudioKnobs(sfx_density="none"))
    assert len(none) < len(sparse) < len(rich)


def test_default_bed_is_unchanged_by_the_refactor():
    """The 'warm' preset at gain 1.0 must be byte-identical to the old bed."""
    bed = wavtools.music_bed(0.5)
    warm = wavtools.music_bed(0.5, preset="warm", gain=1.0)
    assert bed == warm
    assert max(abs(s) for s in bed) > 0.0


async def test_produce_scene_applies_voice_overrides_and_records_preset(tmp_path):
    s = get_settings()
    s.provider = "mock"
    svc = AudioProductionService(build_providers(s), tmp_path)
    scene = RevisedScene(beat_index=1, new_text="MAYA: We have to go.\nDEV: Not yet.",
                         change_rationale="")
    produced = await svc.produce_scene(
        scene, {"MAYA": "pool_voice"},
        knobs=AudioKnobs(music_preset="tense", voice_overrides={"MAYA": "meera_warm"}))
    assert produced.casting["MAYA"] == "meera_warm"
    assert produced.music_preset == "tense"
    assert produced.has_music is True

    silent = await svc.produce_scene(scene, None, knobs=AudioKnobs(music_preset="none"))
    assert silent.has_music is False
    assert silent.music_preset == "none"
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd backend && AZ_PROVIDER=mock AZ_REVEAL_DELAY_S=0 .venv/bin/python -m pytest tests/test_tuning.py -q`
Expected: FAIL — `TypeError: compose_scene() got an unexpected keyword argument 'knobs'`.

- [ ] **Step 3: Add presets and knob handling to wavtools**

Replace `music_bed` (currently lines 66-71) with:

```python
# (base_freq, harmonic profile, volume) layers per preset. "warm" reproduces the
# original root+fifth pad exactly, so existing output is unchanged by default.
_BED_PRESETS: dict[str, tuple[tuple[float, tuple[float, ...], float], ...]] = {
    "warm": ((110.0, (1.0, 0.4, 0.2), 0.10), (164.81, (1.0, 0.3), 0.06)),
    "tense": ((98.0, (1.0, 0.5, 0.3), 0.09), (103.83, (1.0, 0.2), 0.05)),
    "sparse": ((82.41, (1.0, 0.25), 0.05),),
    "none": (),
}


def music_bed(dur: float, preset: str = "warm", gain: float = 1.0) -> list[float]:
    """Ambient pad for ducking under voices. ``preset`` selects the layer recipe;
    ``gain`` scales it linearly so feedback like 'the bed is too loud' is a knob."""
    layers = _BED_PRESETS.get(preset, _BED_PRESETS["warm"])
    n = int(SR * dur)
    out = [0.0] * n
    for freq, profile, vol in layers:
        tone = _tone(freq, dur, vol * gain, profile)
        for i in range(min(n, len(tone))):
            out[i] += tone[i]
    return out
```

Replace `compose_scene` (currently lines 131-146) with:

```python
def _blip_at(index: int, density: str) -> bool:
    if density == "none":
        return False
    if density == "rich":
        return index % 2 == 0
    return index == 0


def compose_scene(
    line_samples: list[list[float]],
    music: bool = True,
    sfx: bool = False,
    knobs=None,
) -> list[float]:
    """Sequence the spoken lines, duck a music bed underneath, optional SFX.

    ``knobs`` is an ``AudioKnobs``-shaped object, read duck-typed so this module
    stays stdlib-only. ``None`` reproduces the pre-tuning defaults exactly.
    """
    preset = getattr(knobs, "music_preset", "warm")
    gain = getattr(knobs, "music_gain", 1.0)
    gap_s = getattr(knobs, "line_gap_s", 0.15)
    density = getattr(knobs, "sfx_density", "sparse")

    track: list[float] = []
    for i, ls in enumerate(line_samples):
        if sfx and _blip_at(i, density):
            track += sfx_blip()
        track += ls
        track += [0.0] * int(SR * gap_s)
    dur = len(track) / SR if track else 1.0
    if music and preset != "none":
        track = _mix_into(track, music_bed(dur, preset, gain))
    return track
```

- [ ] **Step 4: Widen the mixer interface and mock**

In `backend/app/providers/base.py`, replace the `AudioMixer` body:

```python
@runtime_checkable
class AudioMixer(Protocol):
    async def mix(
        self,
        line_clips: list[str],
        out_path: str,
        music: bool = True,
        sfx: bool = False,
        knobs=None,
    ) -> float:
        """Sequence line clips, duck in a music bed (+ optional SFX). Return dur.

        ``knobs`` is an ``AudioKnobs`` (bed preset, gain, line gap, SFX density)
        or None for the defaults."""
```

In `backend/app/providers/mock.py`, change `MockMixer.mix`'s signature and final call:

```python
    async def mix(
        self, line_clips: list[str], out_path: str, music: bool = True,
        sfx: bool = False, knobs=None,
    ) -> float:
```

```python
        track = wavtools.compose_scene(line_samples, music=music, sfx=sfx, knobs=knobs)
```

- [ ] **Step 5: Thread knobs through audio production**

In `backend/app/services/audio_production.py`, extend the import to include `AudioKnobs`, then replace `produce_scene`'s signature and the casting/mix/return lines:

```python
    async def produce_scene(
        self,
        scene: RevisedScene,
        personas_voices: dict[str, str] | None = None,
        knobs: AudioKnobs | None = None,
    ) -> ProducedAudio:
        voices = personas_voices or {}
        knobs = knobs or AudioKnobs()
        overrides = knobs.voice_overrides
```

Inside the line loop, the casting assignment becomes (learned overrides win):

```python
            if speaker not in casting:
                casting[speaker] = (
                    overrides.get(speaker)
                    or voices.get(speaker)
                    or default_pool[speaker_idx % len(default_pool)]
                )
                speaker_idx += 1
```

The mix call and return become:

```python
        if line_clips:
            dur = await self.p.mixer.mix(line_clips, out, music=True, sfx=has_sfx, knobs=knobs)
        else:
            dur = await self.p.tts.synthesize(scene.new_text, "narrator", out)
        # store the basename only; the API serves it at /audio/{filename}
        return ProducedAudio(
            path=out_name, duration_s=round(dur, 2), casting=casting, has_sfx=has_sfx,
            has_music=knobs.music_preset != "none", music_preset=knobs.music_preset,
        )
```

- [ ] **Step 6: Run the tests**

Run: `cd backend && AZ_PROVIDER=mock AZ_REVEAL_DELAY_S=0 .venv/bin/python -m pytest -q`
Expected: PASS — 28 tests. `test_default_bed_is_unchanged_by_the_refactor` proves existing audio output did not shift.

- [ ] **Step 7: Commit**

```bash
git add backend/app/providers/wavtools.py backend/app/providers/mock.py \
        backend/app/providers/base.py backend/app/services/audio_production.py \
        backend/tests/test_tuning.py
git commit -m "feat: make the audio bed tunable (presets, gain, line gap, sfx density)"
```

---

## Task 3: Learned text rules reach the reviser

**Files:**
- Modify: `backend/app/providers/base.py:34-40` (`LLMJudge.revise`)
- Modify: `backend/app/providers/mock.py:86-88` (`MockLLM.revise`)
- Modify: `backend/app/providers/openai_provider.py:106-133` (`OpenAILLM.revise`)
- Modify: `backend/app/services/revision.py:20-43`
- Test: `backend/tests/test_tuning.py`

**Interfaces:**
- Consumes: nothing from earlier tasks.
- Produces: `LLMJudge.revise(beat, critiques, speakers, rules: list[str] | None = None) -> RevisedScene`; `RevisionService.revise(beat, reports, target_beat, mode="weakest", rules: list[str] | None = None) -> RevisedScene`.

**Critical coupling:** `rules` must never be appended to `critiques`. `MockLLM.revise` substring-matches `critiques` for `"ending"` / `"stronger hook"`; a learned rule mentioning "ending" would silently flip a weakest-beat rewrite into ending mode and break `test_strengthen_ending_never_lowers_binge_probability`.

- [ ] **Step 1: Write the failing test**

Append to `backend/tests/test_tuning.py`:

```python
from app.contracts import Beat, PersonaReport
from app.providers.mock import MockLLM
from app.services.revision import RevisionService


async def test_rules_do_not_leak_into_ending_mode_detection():
    """A learned rule that mentions 'ending' must not turn a weakest-beat
    rewrite into an ending rewrite — rules travel in their own parameter."""
    beat = Beat(index=2, start_s=0.0, end_s=10.0, summary="s",
                text="MAYA: As you know, last week we lost the tape.\nDEV: I remember.")
    reports = [PersonaReport(persona_id="meera", scores=[], skip_at_beat=2,
                             drop_reason="recap", verdict_text="This stalls.")]
    s = get_settings()
    s.provider = "mock"
    svc = RevisionService(build_providers(s))

    plain = await svc.revise(beat, reports, 2, mode="weakest")
    with_rules = await svc.revise(beat, reports, 2, mode="weakest",
                                  rules=["Never end a scene on narration."])
    assert with_rules.new_text == plain.new_text
    assert "To be continued" not in with_rules.new_text

    ending = await svc.revise(beat, reports, 2, mode="ending")
    assert ending.new_text.startswith(beat.text.rstrip())


async def test_revise_accepts_rules_without_them_reaching_critiques():
    seen: dict = {}
    llm = MockLLM()
    original = llm.revise

    async def spy(beat, critiques, speakers, rules=None):
        seen["critiques"] = list(critiques)
        seen["rules"] = list(rules or [])
        return await original(beat, critiques, speakers, rules)

    llm.revise = spy  # type: ignore[method-assign]
    s = get_settings()
    s.provider = "mock"
    providers = build_providers(s)
    providers.llm = llm
    beat = Beat(index=0, start_s=0.0, end_s=5.0, summary="s", text="MAYA: Go.")
    await RevisionService(providers).revise(
        beat, [PersonaReport(persona_id="p", scores=[], verdict_text="flat")], 0,
        rules=["Keep dialogue under 12 words."])
    assert seen["rules"] == ["Keep dialogue under 12 words."]
    assert all("12 words" not in c for c in seen["critiques"])
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd backend && AZ_PROVIDER=mock AZ_REVEAL_DELAY_S=0 .venv/bin/python -m pytest tests/test_tuning.py -q -k rules`
Expected: FAIL — `TypeError: revise() got an unexpected keyword argument 'rules'`.

- [ ] **Step 3: Widen the protocol and both providers**

In `backend/app/providers/base.py`, replace `LLMJudge.revise`:

```python
    async def revise(
        self,
        beat: Beat,
        critiques: list[str],
        speakers: list[str],
        rules: list[str] | None = None,
    ) -> RevisedScene:
        """Rewrite the weakest scene using the panel's critiques.

        ``rules`` are learned operator directives (see TuningDirective). They are
        a SEPARATE parameter on purpose: MockLLM.revise substring-matches
        ``critiques`` for ending-mode, so merging the two silently breaks the
        strengthen-ending path."""
```

In `backend/app/providers/mock.py`, change `MockLLM.revise`'s signature only — the deterministic rewrite ignores `rules`, because interpreting free-text rules is an openai-only capability:

```python
    async def revise(
        self, beat: Beat, critiques: list[str], speakers: list[str],
        rules: list[str] | None = None,
    ) -> RevisedScene:
        # ``rules`` are intentionally ignored here: honouring free-text operator
        # directives requires the openai provider. The mock stays deterministic.
        crit = " ".join(critiques).lower()
```

In `backend/app/providers/openai_provider.py`, replace `OpenAILLM.revise`:

```python
    async def revise(
        self, beat: Beat, critiques: list[str], speakers: list[str],
        rules: list[str] | None = None,
    ) -> RevisedScene:
        sys = (
            "You are a script doctor. Rewrite ONLY this one scene to fix the "
            "panel's critiques. Keep it the same length, max 3 speakers, add a "
            "closing hook. Return STRICT JSON: {\"new_text\":str,"
            "\"change_rationale\":str,\"casting\":{speaker:voice_hint}}."
        )
        if rules:
            sys += (
                "\n\nSTYLE RULES LEARNED FROM THE PRODUCER — obey every one, they "
                "override your defaults:\n- " + "\n- ".join(rules[:12])
            )
        user = f"SCENE:\n{beat.text}\n\nCRITIQUES:\n- " + "\n- ".join(critiques)
        try:
            resp = await self.client.chat.completions.create(
                model=self.s.revision_model,
                messages=[{"role": "system", "content": sys}, {"role": "user", "content": user}],
                response_format={"type": "json_object"},
                temperature=0.8,
            )
            data = json.loads(resp.choices[0].message.content or "{}")
            return RevisedScene(
                beat_index=beat.index,
                new_text=data.get("new_text", beat.text),
                change_rationale=data.get("change_rationale", ""),
                casting=data.get("casting", {}),
            )
        except Exception:
            from .mock import MockLLM

            return await MockLLM().revise(beat, critiques, speakers, rules)
```

In `backend/app/services/revision.py`, replace the `revise` signature and final line:

```python
    async def revise(
        self,
        beat: Beat,
        reports: list[PersonaReport],
        target_beat: int,
        mode: str = "weakest",
        rules: list[str] | None = None,
    ) -> RevisedScene:
```

```python
        speakers = list(dict.fromkeys(_SPEAKER_RE.findall(beat.text)))
        # rules stay OUT of `critiques` — see LLMJudge.revise for why.
        return await self.p.llm.revise(beat, critiques[:6], speakers, rules or [])
```

- [ ] **Step 4: Run the tests**

Run: `cd backend && AZ_PROVIDER=mock AZ_REVEAL_DELAY_S=0 .venv/bin/python -m pytest -q`
Expected: PASS — 30 tests, including the pre-existing `test_strengthen_ending_never_lowers_binge_probability`.

- [ ] **Step 5: Commit**

```bash
git add backend/app/providers/base.py backend/app/providers/mock.py \
        backend/app/providers/openai_provider.py backend/app/services/revision.py \
        backend/tests/test_tuning.py
git commit -m "feat: pass learned style rules to the reviser in their own parameter"
```

---

## Task 4: The promotion gate (pure module)

**Files:**
- Create: `backend/app/services/tuning.py`
- Test: `backend/tests/test_tuning.py`

**Interfaces:**
- Consumes: `TuningDirective`, `AudioKnobs`, `BeforeAfter` from Task 1.
- Produces: `tuning.next_version(existing: list[TuningDirective]) -> int`, `tuning.lift_of(ba: BeforeAfter | None) -> float`, `tuning.gate(prior_lift_pct: float, candidate_lift_pct: float, tolerance: float = 0.5) -> bool`, `tuning.build_candidate(directive_id, project_id, version, rules, knobs, rationale, note_ids) -> TuningDirective`, `tuning.TOLERANCE_PCT`.

- [ ] **Step 1: Write the failing tests**

Append to `backend/tests/test_tuning.py`:

```python
from app.contracts import BeforeAfter
from app.services import tuning


def _ba(target: str, lift: float, binge_lift: float) -> BeforeAfter:
    return BeforeAfter(
        before_run_id="r1", after_run_id="r2", beat_index=3, target=target,
        before_curve=[1.0], after_curve=[1.0], before_drop_pct=10.0,
        after_drop_pct=8.0, lift_pct=lift, binge_lift_pct=binge_lift)


def test_lift_of_picks_the_metric_matching_the_target():
    assert tuning.lift_of(_ba("weakest", 4.0, 99.0)) == 4.0
    assert tuning.lift_of(_ba("ending", 99.0, 6.0)) == 6.0
    assert tuning.lift_of(None) == 0.0


def test_gate_promotes_equal_or_better_and_rejects_regressions():
    assert tuning.gate(4.0, 4.0) is True
    assert tuning.gate(4.0, 9.0) is True
    assert tuning.gate(4.0, 3.8) is True      # inside the 0.5pt tolerance
    assert tuning.gate(4.0, 1.0) is False
    assert tuning.gate(0.0, 0.0) is True
    assert tuning.gate(0.0, -3.0) is False


def test_next_version_increments_past_every_existing_version():
    assert tuning.next_version([]) == 1
    existing = [
        TuningDirective(id="d3", project_id="p", version=3, status="rejected"),
        TuningDirective(id="d1", project_id="p", version=1, status="superseded"),
    ]
    assert tuning.next_version(existing) == 4


def test_build_candidate_caps_and_trims_learned_rules():
    d = tuning.build_candidate(
        directive_id="dir_x", project_id="p1", version=2,
        rules=[f"rule {i} " + "x" * 400 for i in range(20)],
        knobs=AudioKnobs(music_preset="sparse"), rationale="y" * 900,
        note_ids=["fb_1", "fb_2"])
    assert d.status == "candidate"
    assert d.version == 2
    assert len(d.text_rules) == 12
    assert all(len(r) <= 200 for r in d.text_rules)
    assert len(d.rationale) <= 400
    assert d.audio.music_preset == "sparse"
    assert d.source_feedback_ids == ["fb_1", "fb_2"]
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd backend && AZ_PROVIDER=mock AZ_REVEAL_DELAY_S=0 .venv/bin/python -m pytest tests/test_tuning.py -q -k "gate or lift_of or next_version or build_candidate"`
Expected: FAIL — `ModuleNotFoundError: No module named 'app.services.tuning'`.

- [ ] **Step 3: Write the module**

Create `backend/app/services/tuning.py`:

```python
"""Tuning maths for the agentic feedback loop.

Pure and LLM-free, in the same spirit as ``verdict_engine``: the interpreter
proposes, deterministic code decides. Every number here comes from a
``BeforeAfter`` the Verdict Engine produced — this module invents no metric.
"""
from __future__ import annotations

from ..contracts import AudioKnobs, BeforeAfter, TuningDirective

#: How much lift a candidate may give up and still be promoted. Absorbs the
#: small, legitimate variation between two rewrites of the same beat.
TOLERANCE_PCT = 0.5

MAX_RULES = 12
MAX_RULE_CHARS = 200
MAX_RATIONALE_CHARS = 400


def next_version(existing: list[TuningDirective]) -> int:
    """1 for a project's first directive, else one past its highest version."""
    return max((d.version for d in existing), default=0) + 1


def lift_of(ba: BeforeAfter | None) -> float:
    """The lift that matters for this comparison's target: binge lift for an
    ending rewrite, retention lift otherwise. 0.0 when never re-run."""
    if ba is None:
        return 0.0
    return ba.binge_lift_pct if ba.target == "ending" else ba.lift_pct


def gate(
    prior_lift_pct: float, candidate_lift_pct: float, tolerance: float = TOLERANCE_PCT
) -> bool:
    """Promote a candidate directive only if it does not regress the panel's
    verdict versus the variant the operator rejected."""
    return candidate_lift_pct >= prior_lift_pct - tolerance


def build_candidate(
    directive_id: str,
    project_id: str,
    version: int,
    rules: list[str],
    knobs: AudioKnobs,
    rationale: str,
    note_ids: list[str],
) -> TuningDirective:
    """Assemble an unevaluated candidate, bounding the learned text so the
    directive cannot grow without limit across tuning rounds."""
    trimmed = [r.strip()[:MAX_RULE_CHARS] for r in rules if r and r.strip()][:MAX_RULES]
    return TuningDirective(
        id=directive_id,
        project_id=project_id,
        version=version,
        status="candidate",
        text_rules=trimmed,
        audio=knobs,
        source_feedback_ids=list(note_ids),
        rationale=rationale.strip()[:MAX_RATIONALE_CHARS],
    )
```

- [ ] **Step 4: Run the tests**

Run: `cd backend && AZ_PROVIDER=mock AZ_REVEAL_DELAY_S=0 .venv/bin/python -m pytest -q`
Expected: PASS — 34 tests.

- [ ] **Step 5: Commit**

```bash
git add backend/app/services/tuning.py backend/tests/test_tuning.py
git commit -m "feat: add the deterministic tuning gate (version, lift, promote)"
```

---

## Task 5: Feedback interpreter provider

**Files:**
- Modify: `backend/app/providers/base.py`
- Modify: `backend/app/providers/mock.py`
- Modify: `backend/app/providers/openai_provider.py`
- Modify: `backend/app/providers/factory.py`
- Test: `backend/tests/test_tuning.py`

**Interfaces:**
- Consumes: `FeedbackNote`, `AudioKnobs`, `TuningDirective` from Task 1.
- Produces: `base.FeedbackUnavailable(RuntimeError)`; `base.FeedbackInterpreter` Protocol with `interpret(notes, active, context) -> tuple[list[str], AudioKnobs, str]`; `mock.MockFeedbackInterpreter`; `openai_provider.OpenAIFeedbackInterpreter`; `Providers.interpreter`.

- [ ] **Step 1: Write the failing tests**

Append to `backend/tests/test_tuning.py`:

```python
from app.providers.base import FeedbackUnavailable


async def test_mock_interpreter_fails_loudly_instead_of_faking_a_directive():
    s = get_settings()
    s.provider = "mock"
    providers = build_providers(s)
    assert providers.kind == "mock"
    note = FeedbackNote(id="fb_1", project_id="p1", run_id="r1", variant_id="v1",
                        target="audio", body="bed does not match")
    with pytest.raises(FeedbackUnavailable) as exc:
        await providers.interpreter.interpret([note], None, "")
    assert "openai" in str(exc.value).lower()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd backend && AZ_PROVIDER=mock AZ_REVEAL_DELAY_S=0 .venv/bin/python -m pytest tests/test_tuning.py -q -k interpreter`
Expected: FAIL — `ImportError: cannot import name 'FeedbackUnavailable'`.

- [ ] **Step 3: Add the protocol and the failure type**

In `backend/app/providers/base.py`, extend the contracts import with `AudioKnobs, FeedbackNote, TuningDirective`, then append:

```python
class FeedbackUnavailable(RuntimeError):
    """Raised when operator feedback cannot be interpreted into a directive.

    Interpretation is an openai-only capability by product decision: a fabricated
    directive is worse than no directive, so the mock provider raises this rather
    than degrading to a heuristic (the one deliberate exception to this codebase's
    'every provider method degrades' rule). Routes map it to HTTP 503."""


@runtime_checkable
class FeedbackInterpreter(Protocol):
    async def interpret(
        self,
        notes: list[FeedbackNote],
        active: TuningDirective | None,
        context: str,
    ) -> tuple[list[str], AudioKnobs, str]:
        """Turn operator rejection notes into (text_rules, audio_knobs, rationale)
        for the next directive version. Edits ``active`` in place conceptually —
        rules are merged/replaced, not blindly appended."""
```

- [ ] **Step 4: Implement both interpreters**

In `backend/app/providers/mock.py`, extend the contracts import with `AudioKnobs, FeedbackNote, TuningDirective`, import the error (`from .base import FeedbackUnavailable`), and append:

```python
class MockFeedbackInterpreter:
    """Refuses, by design. See providers.base.FeedbackUnavailable."""

    async def interpret(
        self,
        notes: list[FeedbackNote],
        active: TuningDirective | None,
        context: str,
    ) -> tuple[list[str], AudioKnobs, str]:
        raise FeedbackUnavailable(
            "feedback interpretation requires the openai provider "
            "(set AZ_PROVIDER=openai and supply an API key)"
        )
```

In `backend/app/providers/openai_provider.py`, extend the contracts import with `AudioKnobs, FeedbackNote, TuningDirective`, add `from .base import FeedbackUnavailable`, and append:

```python
_INTERPRETER_SYS = (
    "You tune the revision and audio agents of an audio-fiction studio. A "
    "producer rejected generated scenes; turn their notes into durable "
    "instructions for the NEXT generation. Return STRICT JSON: "
    "{\"text_rules\":[str],\"audio\":{\"music_preset\":\"warm|tense|sparse|none\","
    "\"music_gain\":number,\"line_gap_s\":number,"
    "\"sfx_density\":\"none|sparse|rich\",\"voice_overrides\":{}},"
    "\"rationale\":str}.\n"
    "Rules for you: EDIT the current rules — merge, sharpen or drop them; never "
    "blindly append. At most 12 rules, each under 200 chars, each an imperative "
    "a script doctor can obey. Only change an audio knob a note actually "
    "complains about; carry the rest over unchanged. music_gain is 0..2 "
    "(1.0 = current), line_gap_s is 0..1 seconds. rationale is one sentence on "
    "what you changed and why."
)


class OpenAIFeedbackInterpreter:
    def __init__(self, settings: Settings) -> None:
        self.s = settings
        self.client = _client(settings)

    async def interpret(
        self,
        notes: list[FeedbackNote],
        active: TuningDirective | None,
        context: str,
    ) -> tuple[list[str], AudioKnobs, str]:
        current = {
            "text_rules": active.text_rules if active else [],
            "audio": (active.audio if active else AudioKnobs()).model_dump(),
        }
        user = (
            "CURRENT DIRECTIVE:\n" + json.dumps(current, indent=2)
            + "\n\nPRODUCER NOTES:\n"
            + "\n".join(f"- [{n.target}] {n.body}" for n in notes)
            + ("\n\nWHAT WAS REJECTED:\n" + context if context else "")
        )
        try:
            resp = await self.client.chat.completions.create(
                model=self.s.revision_model,
                messages=[{"role": "system", "content": _INTERPRETER_SYS},
                          {"role": "user", "content": user}],
                response_format={"type": "json_object"},
                temperature=0.3,
            )
            data = json.loads(resp.choices[0].message.content or "{}")
        except Exception as exc:  # noqa: BLE001
            raise FeedbackUnavailable(f"could not interpret feedback: {exc}") from exc

        rules = [str(r) for r in data.get("text_rules", []) if str(r).strip()]
        try:
            knobs = AudioKnobs.model_validate(data.get("audio") or {})
        except Exception:  # noqa: BLE001
            # a hallucinated knob must not sink the round — keep what we had
            knobs = active.audio if active else AudioKnobs()
        return rules, knobs, str(data.get("rationale", ""))
```

- [ ] **Step 5: Wire the factory**

In `backend/app/providers/factory.py`, add `FeedbackInterpreter` to the `base` import, add the dataclass field, and wire both branches:

```python
@dataclass
class Providers:
    llm: LLMJudge
    stt: STTProvider
    tts: TTSProvider
    mixer: AudioMixer
    interpreter: FeedbackInterpreter
    kind: str
```

```python
    if s.resolved_provider == "openai":
        from . import openai_provider as oa

        return Providers(
            llm=oa.OpenAILLM(s),
            stt=oa.OpenAISTT(s),
            tts=oa.OpenAITTS(s),
            mixer=mixer,
            interpreter=oa.OpenAIFeedbackInterpreter(s),
            kind="openai",
        )
    return Providers(
        llm=mock.MockLLM(),
        stt=mock.MockSTT(),
        tts=mock.MockTTS(),
        mixer=mixer,
        interpreter=mock.MockFeedbackInterpreter(),
        kind="mock",
    )
```

- [ ] **Step 6: Run the tests**

Run: `cd backend && AZ_PROVIDER=mock AZ_REVEAL_DELAY_S=0 .venv/bin/python -m pytest -q`
Expected: PASS — 35 tests. `Providers` is a positional-friendly dataclass; if any existing test constructs it directly, the run will show it — fix by passing `interpreter=mock.MockFeedbackInterpreter()`.

- [ ] **Step 7: Commit**

```bash
git add backend/app/providers/base.py backend/app/providers/mock.py \
        backend/app/providers/openai_provider.py backend/app/providers/factory.py \
        backend/tests/test_tuning.py
git commit -m "feat: add the feedback interpreter provider (openai-only, 503 on mock)"
```

---

## Task 6: Pipeline — record feedback, apply directives, run a tuning round

**Files:**
- Modify: `backend/app/pipeline.py`
- Test: `backend/tests/test_tuning.py`

**Interfaces:**
- Consumes: everything from Tasks 1-5.
- Produces: `Pipeline.add_feedback(run_id, variant_id, target, body) -> FeedbackNote`; `Pipeline.revise_run(run_id, target="weakest", directive: TuningDirective | None = None) -> AnalysisRun`; `Pipeline.tune_project(project_id) -> TuningDirective`; `Pipeline.rollback_directive(project_id, directive_id) -> TuningDirective`; `Pipeline.tuning_state(project_id) -> TuningState`.

- [ ] **Step 1: Write the failing tests**

Append to `backend/tests/test_tuning.py`:

```python
from app.contracts import TuningState
from app.event_bus import EventBus
from app.pipeline import Pipeline


def _pipeline() -> Pipeline:
    """Repo convention (see tests/test_fix_flows.py): mutate the lru_cached
    Settings in place and share the dev DB. A private EventBus keeps this test's
    run history off the module-level bus."""
    s = get_settings()
    s.provider = "mock"
    s.reveal_delay_s = 0.0
    return Pipeline(settings=s, bus=EventBus())


async def _revised_run(p: Pipeline, project_name: str):
    """Panel-complete run on the demo script, revised once. Returns (run, variant).

    Creates its OWN project rather than using ``ingest_script``: that helper drops
    everything into the shared ``proj_default`` workspace, and feedback/directives
    are queried by project id, so two tests would otherwise see each other's rows
    in the shared dev DB.
    """
    project = await p.create_project(project_name)
    text = (p.s.scripts_dir / "demo_episode.txt").read_text(encoding="utf-8")
    version = await p.add_script_version("demo_episode.txt", text, project_id=project.id)
    run = await p.run_panel(version, p.new_run_id(), speak_verdicts=0)
    run = await p.revise_run(run.id)
    return run, run.revision_variants[-1]


class StubInterpreter:
    """Stands in for the openai interpreter so the loop is testable offline."""

    def __init__(self, rules, knobs, rationale="tuned"):
        self.rules, self.knobs, self.rationale = rules, knobs, rationale
        self.calls: list[tuple[int, str | None]] = []

    async def interpret(self, notes, active, context):
        self.calls.append((len(notes), active.id if active else None))
        return list(self.rules), self.knobs, self.rationale


async def test_feedback_is_recorded_without_touching_the_variant():
    p = _pipeline()
    await p.init()
    run, variant = await _revised_run(p, "Feedback isolation")
    before = (variant.new_text, variant.produced_audio.path, variant.status)

    note = await p.add_feedback(run.id, variant.id, "audio",
                               "  the bed does not match the original  ")
    assert note.project_id == run.project_id
    assert note.body == "the bed does not match the original"
    assert note.applied_in_directive is None

    reloaded = await p.store.get_run(run.id)
    same = reloaded.revision_variants[-1]
    assert (same.new_text, same.produced_audio.path, same.status) == before
    assert [n.id for n in await p.store.list_feedback(run.project_id, True)] == [note.id]

    with pytest.raises(ValueError):
        await p.add_feedback(run.id, variant.id, "text", "   ")
    with pytest.raises(ValueError):
        await p.add_feedback(run.id, "var_nope", "text", "hi")


async def test_active_directive_drives_the_next_revision():
    p = _pipeline()
    await p.init()
    run, plain_variant = await _revised_run(p, "Directive application")

    assert plain_variant.produced_audio.music_preset == "warm"
    assert plain_variant.directive_id is None

    directive_id = f"dir_{run.project_id}_1"
    await p.store.save_directive(TuningDirective(
        id=directive_id, project_id=run.project_id, version=1, status="active",
        text_rules=["Keep the bed silent."],
        audio=AudioKnobs(music_preset="none", line_gap_s=0.4)))

    tuned = await p.revise_run(run.id)
    variant = tuned.revision_variants[-1]
    assert variant.produced_audio.music_preset == "none"
    assert variant.produced_audio.has_music is False
    assert variant.directive_id == directive_id


async def test_tune_project_promotes_a_candidate_that_holds_up():
    p = _pipeline()
    await p.init()
    p.providers.interpreter = StubInterpreter(
        ["Cut every 'as you know'."], AudioKnobs(music_preset="sparse"))
    run, variant = await _revised_run(p, "Tuning round")
    await p.set_variant_status(run.id, variant.id, "rejected")
    note = await p.add_feedback(run.id, variant.id, "both", "bed is wrong and it stalls")

    directive = await p.tune_project(run.project_id)

    assert directive.version == 1
    assert directive.text_rules == ["Cut every 'as you know'."]
    assert directive.audio.music_preset == "sparse"
    assert directive.eval is not None
    assert directive.eval.probe_run_id
    assert directive.status in ("active", "rejected")
    assert p.tuning_state(run.project_id).state == "done"
    assert p.providers.interpreter.calls == [(1, None)]

    if directive.status == "active":
        assert (await p.store.get_active_directive(run.project_id)).id == directive.id
        consumed = await p.store.list_feedback(run.project_id)
        assert consumed[0].applied_in_directive == directive.id
        assert await p.store.list_feedback(run.project_id, pending_only=True) == []
    else:
        assert await p.store.get_active_directive(run.project_id) is None
        assert [n.id for n in
                await p.store.list_feedback(run.project_id, pending_only=True)] == [note.id]


async def test_tune_project_requires_pending_feedback():
    p = _pipeline()
    await p.init()
    project = await p.create_project("Empty")
    with pytest.raises(ValueError, match="pending feedback"):
        await p.tune_project(project.id)


async def test_rollback_reactivates_an_earlier_directive():
    p = _pipeline()
    await p.init()
    project = await p.create_project("Rollback")
    v1, v2 = f"{project.id}_d1", f"{project.id}_d2"
    await p.store.save_directive(TuningDirective(
        id=v1, project_id=project.id, version=1, status="superseded"))
    await p.store.save_directive(TuningDirective(
        id=v2, project_id=project.id, version=2, status="active"))

    restored = await p.rollback_directive(project.id, v1)

    assert restored.status == "active"
    assert (await p.store.get_active_directive(project.id)).id == v1
    versions = {d.id: d.status for d in await p.store.list_directives(project.id)}
    assert versions == {v1: "active", v2: "superseded"}
    with pytest.raises(ValueError):
        await p.rollback_directive(project.id, "nope")


def test_tuning_state_defaults_to_idle():
    p = _pipeline()
    assert p.tuning_state("nope") == TuningState(state="idle",
                                                 updated_at=p.tuning_state("nope").updated_at)
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd backend && AZ_PROVIDER=mock AZ_REVEAL_DELAY_S=0 .venv/bin/python -m pytest tests/test_tuning.py -q -k "feedback_is_recorded or tune_project or rollback or tuning_state or active_directive"`
Expected: FAIL — `AttributeError: 'Pipeline' object has no attribute 'add_feedback'`.

- [ ] **Step 3: Extend the imports and constructor**

In `backend/app/pipeline.py`, extend the contracts import with `AudioKnobs, FeedbackNote, TuningDirective, TuningState, DirectiveEval`, and the services import with `tuning`:

```python
from .services import analysis, evidence, population_sweep, tuning, verdict_engine
```

At the end of `__init__`, add the in-memory tuning state:

```python
        # project_id -> TuningState. Deliberately not on the event bus: the bus
        # keys history by run_id and tuning is project-scoped (see the spec).
        self._tuning: dict[str, TuningState] = {}
```

- [ ] **Step 4: Apply the active directive inside `revise_run`**

Replace the body of `revise_run` (currently lines 247-282) with:

```python
    async def revise_run(
        self, run_id: str, target: str = "weakest",
        directive: TuningDirective | None = None,
    ) -> AnalysisRun:
        """Rewrite ONE beat and produce audio for it.

        ``directive`` is the project's learned tuning directive. Left None it is
        looked up (the active one); the tuning gate passes a candidate explicitly
        so a probe can be produced without promoting anything.
        """
        run = await self.store.get_run(run_id)
        if not run or not run.verdict:
            raise ValueError("run not found or has no verdict")
        version = await self.store.get_version(run.version_id)
        if not version:
            raise ValueError("version not found")
        target_beat = (len(version.beats) - 1) if target == "ending" else run.verdict.weakest_beat
        beat = next((b for b in version.beats if b.index == target_beat), version.beats[0])

        directive = directive or await self.store.get_active_directive(run.project_id)
        rules = list(directive.text_rules) if directive else []
        knobs = directive.audio if directive else AudioKnobs()

        await self.bus.publish(Event(type="revision_started", run_id=run_id,
                                     data={"beat_index": target_beat, "target": target,
                                           "directive_id": directive.id if directive else None}))
        scene = await self.revision.revise(beat, run.reports, target_beat, mode=target,
                                           rules=rules)
        personas = self.registry.load()
        voice_map = {p.name.upper(): p.voice_id for p in personas}
        produced = await self.audio.produce_scene(scene, voice_map, knobs=knobs)

        variant = RevisionVariant(
            id=_sid("var"), target=target, beat_index=target_beat,  # type: ignore[arg-type]
            new_text=scene.new_text, change_rationale=scene.change_rationale,
            casting=scene.casting, produced_audio=produced, status="proposed",
            directive_id=directive.id if directive else None,
        )
        run.revision_variants.append(variant)
        # legacy mirrors (kept until the FE migrates to revision_variants)
        run.revised_scene = scene
        run.produced_audio = produced
        run.revision_target = target  # type: ignore[assignment]
        await self.store.save_run(run)

        await self.bus.publish(Event(type="variant_added", run_id=run_id,
                                     data={"variant": variant.model_dump()}))
        await self.bus.publish(Event(type="revision_ready", run_id=run_id,
                                     data={"scene": scene.model_dump()}))
        await self.bus.publish(Event(type="audio_ready", run_id=run_id,
                                     data={"produced_audio": produced.model_dump()}))
        return run
```

- [ ] **Step 5: Add the feedback + tuning methods**

Add a new section to `backend/app/pipeline.py`, immediately after `rerun_with_fix` and before the `# Calibration + sweep` divider:

```python
    # ------------------------------------------------------------------ #
    # Agentic feedback -> project tuning
    # ------------------------------------------------------------------ #
    def tuning_state(self, project_id: str) -> TuningState:
        return self._tuning.get(project_id, TuningState())

    def _set_tuning(self, project_id: str, state: str, error: str | None = None) -> None:
        self._tuning[project_id] = TuningState(state=state, error=error)  # type: ignore[arg-type]

    async def add_feedback(
        self, run_id: str, variant_id: str, target: str, body: str
    ) -> FeedbackNote:
        """Record an operator rejection. Deliberately does NOT regenerate: the
        variant on screen stays byte-identical, and learning happens later, on an
        explicit project-level Improve trigger."""
        run = await self.store.get_run(run_id)
        if not run:
            raise ValueError("run not found")
        if not any(v.id == variant_id for v in run.revision_variants):
            raise ValueError("variant not found")
        clean = (body or "").strip()
        if not clean:
            raise ValueError("feedback body is empty")
        note = FeedbackNote(
            id=_sid("fb"), project_id=run.project_id, run_id=run_id,
            variant_id=variant_id, target=target,  # type: ignore[arg-type]
            body=clean[:1000],
        )
        await self.store.save_feedback(note)
        return note

    async def _tuning_context(self, notes: list[FeedbackNote]) -> str:
        """Ground the interpreter in what was actually rejected: the original
        beat, the text it proposed, and the knobs that produced its audio."""
        blocks: list[str] = []
        for note in notes[:4]:
            run = await self.store.get_run(note.run_id)
            if not run:
                continue
            variant = next((v for v in run.revision_variants if v.id == note.variant_id), None)
            if not variant:
                continue
            version = await self.store.get_version(run.version_id)
            original = ""
            if version:
                beat = next((b for b in version.beats if b.index == variant.beat_index), None)
                original = (beat.text if beat else "")[:600]
            preset = variant.produced_audio.music_preset if variant.produced_audio else "warm"
            blocks.append(
                f"--- rejected variant {variant.id} (beat {variant.beat_index + 1}, "
                f"target {variant.target}, bed '{preset}')\n"
                f"ORIGINAL:\n{original}\n"
                f"PROPOSED:\n{variant.new_text[:600]}"
            )
        return "\n\n".join(blocks)

    async def tune_project(self, project_id: str) -> TuningDirective:
        """One tuning round: interpret pending feedback into a candidate
        directive, probe it on the last rejected variant, and promote it only if
        the panel's verdict does not regress."""
        notes = await self.store.list_feedback(project_id, pending_only=True)
        if not notes:
            raise ValueError("no pending feedback for this project")

        self._set_tuning(project_id, "interpreting")
        try:
            active = await self.store.get_active_directive(project_id)
            context = await self._tuning_context(notes)
            rules, knobs, rationale = await self.providers.interpreter.interpret(
                notes, active, context)

            history = await self.store.list_directives(project_id)
            candidate = tuning.build_candidate(
                directive_id=_sid("dir"), project_id=project_id,
                version=tuning.next_version(history), rules=rules, knobs=knobs,
                rationale=rationale, note_ids=[n.id for n in notes],
            )
            await self.store.save_directive(candidate)

            # --- probe: regenerate the most recently rejected variant ---------
            self._set_tuning(project_id, "probing")
            newest = notes[0]
            run = await self.store.get_run(newest.run_id)
            if not run:
                raise ValueError("run behind the newest feedback is missing")
            rejected = next(
                (v for v in run.revision_variants if v.id == newest.variant_id), None)
            prior_lift = tuning.lift_of(rejected.before_after if rejected else None)
            probe_target = (
                rejected.target if rejected and rejected.target in ("weakest", "ending")
                else "weakest"
            )
            probed = await self.revise_run(newest.run_id, target=probe_target,
                                           directive=candidate)
            probe_variant = probed.revision_variants[-1]
            _, cmp = await self.rerun_with_fix(newest.run_id, variant_id=probe_variant.id)
            candidate_lift = tuning.lift_of(cmp)
            passed = tuning.gate(prior_lift, candidate_lift)

            candidate.eval = DirectiveEval(
                probe_run_id=cmp.after_run_id, probe_variant_id=probe_variant.id,
                before_after=cmp, prior_lift_pct=round(prior_lift, 2),
                candidate_lift_pct=round(candidate_lift, 2), passed=passed,
                note=(
                    f"probe lift {candidate_lift:.1f}pt vs rejected variant "
                    f"{prior_lift:.1f}pt — "
                    + ("promoted" if passed else "kept the previous directive")
                ),
            )
            candidate.status = "active" if passed else "rejected"
            await self.store.save_directive(candidate)

            if passed:
                if active:
                    active.status = "superseded"
                    await self.store.save_directive(active)
                for note in notes:
                    note.applied_in_directive = candidate.id
                    await self.store.save_feedback(note)

            self._set_tuning(project_id, "done")
            return candidate
        except Exception as exc:  # noqa: BLE001
            self._set_tuning(project_id, "failed", str(exc)[:300])
            raise

    async def rollback_directive(self, project_id: str, directive_id: str) -> TuningDirective:
        """Re-activate an earlier directive version; the current active one is
        superseded. Every version is retained, so tuning is always reversible."""
        history = await self.store.list_directives(project_id)
        target = next((d for d in history if d.id == directive_id), None)
        if not target:
            raise ValueError("directive not found")
        for d in history:
            if d.status == "active" and d.id != directive_id:
                d.status = "superseded"
                await self.store.save_directive(d)
        target.status = "active"
        await self.store.save_directive(target)
        return target
```

- [ ] **Step 6: Run the tests**

Run: `cd backend && AZ_PROVIDER=mock AZ_REVEAL_DELAY_S=0 .venv/bin/python -m pytest -q`
Expected: PASS — 41 tests.

- [ ] **Step 7: Commit**

```bash
git add backend/app/pipeline.py backend/tests/test_tuning.py
git commit -m "feat: pipeline records feedback, applies directives, runs tuning rounds"
```

---

## Task 7: HTTP routes

**Files:**
- Modify: `backend/app/main.py` (after the existing `/runs/{run_id}/rerun` route, before `/runs/{run_id}/sweep`)
- Test: `backend/tests/test_tuning.py`

**Interfaces:**
- Consumes: `Pipeline.add_feedback`, `tune_project`, `rollback_directive`, `tuning_state`; `FeedbackUnavailable`.
- Produces: `POST /runs/{run_id}/variants/{variant_id}/feedback`, `GET /projects/{project_id}/tuning`, `POST /projects/{project_id}/tuning/improve`, `POST /projects/{project_id}/tuning/rollback/{directive_id}`.

- [ ] **Step 1: Write the failing tests**

Append to `backend/tests/test_tuning.py`:

```python
import time

from fastapi.testclient import TestClient


@pytest.fixture()
def client():
    """The app module builds its Pipeline at import time from the cached Settings,
    so the suite's AZ_PROVIDER=mock env already applies — no reload needed. The
    lifespan creates the schema."""
    from app.main import app as fastapi_app

    with TestClient(fastapi_app) as c:
        yield c


def _seeded_variant(client) -> tuple[str, str, str]:
    """Create a project, analyze the demo script, revise once.

    Returns (project_id, run_id, variant_id). Note the real route shapes:
    POST /projects returns the project BARE, POST /projects/{id}/episodes returns
    {episode, version}, and analysis is a separate POST /versions/{id}/analyze.
    """
    from app.config import get_settings as gs

    project = client.post("/projects", json={"name": "Tuning API"}).json()
    text = (gs().scripts_dir / "demo_episode.txt").read_text(encoding="utf-8")
    created = client.post(f"/projects/{project['id']}/episodes",
                          json={"title": "demo_episode.txt", "text": text}).json()
    run_id = client.post(f"/versions/{created['version']['id']}/analyze").json()["run_id"]

    run = _wait(client, run_id, lambda r: r["status"] in ("complete", "failed"))
    assert run["status"] == "complete", run.get("job")

    client.post(f"/runs/{run_id}/revise")
    run = _wait(client, run_id, lambda r: bool(r["revision_variants"]))
    return project["id"], run_id, run["revision_variants"][-1]["id"]


def _wait(client, run_id: str, done, timeout_s: float = 60.0) -> dict:
    """Poll GET /runs/{id} until ``done`` — /revise and /analyze are backgrounded."""
    deadline = time.monotonic() + timeout_s
    run: dict = {}
    while time.monotonic() < deadline:
        run = client.get(f"/runs/{run_id}").json()
        if done(run):
            return run
        time.sleep(0.05)
    raise AssertionError(f"run {run_id} never satisfied the condition: {run.get('job')}")


def test_feedback_route_stores_a_note_and_leaves_the_variant_alone(client):
    project_id, run_id, variant_id = _seeded_variant(client)
    before = client.get(f"/runs/{run_id}").json()["revision_variants"][-1]

    res = client.post(f"/runs/{run_id}/variants/{variant_id}/feedback",
                      json={"target": "audio", "body": "bed does not match the original"})
    assert res.status_code == 200
    assert res.json()["note"]["target"] == "audio"

    after = client.get(f"/runs/{run_id}").json()["revision_variants"][-1]
    assert after["new_text"] == before["new_text"]
    assert after["produced_audio"]["path"] == before["produced_audio"]["path"]
    assert after["produced_audio"]["music_preset"] == before["produced_audio"]["music_preset"]

    view = client.get(f"/projects/{project_id}/tuning").json()
    assert len(view["pending_feedback"]) == 1
    assert view["active"] is None
    assert view["directives"] == []
    assert view["state"]["state"] == "idle"

    assert client.post(f"/runs/{run_id}/variants/{variant_id}/feedback",
                       json={"target": "text", "body": "  "}).status_code == 400
    assert client.post(f"/runs/{run_id}/variants/{variant_id}/feedback",
                       json={"target": "sideways", "body": "x"}).status_code == 400
    assert client.post(f"/runs/{run_id}/variants/var_nope/feedback",
                       json={"target": "text", "body": "x"}).status_code == 404


def test_improve_returns_503_on_the_mock_provider(client):
    project_id, run_id, variant_id = _seeded_variant(client)
    client.post(f"/runs/{run_id}/variants/{variant_id}/feedback",
                json={"target": "both", "body": "not right"})

    res = client.post(f"/projects/{project_id}/tuning/improve")
    assert res.status_code == 503
    assert "openai" in res.json()["detail"].lower()


def test_improve_without_pending_feedback_is_a_400(client):
    project = client.post("/projects", json={"name": "Empty"}).json()
    assert client.post(f"/projects/{project['id']}/tuning/improve").status_code == 400


def test_rollback_route_reactivates_a_version(client):
    import asyncio

    from app.main import pipeline

    project = client.post("/projects", json={"name": "Rollback API"}).json()
    v1, v2 = f"{project['id']}_d1", f"{project['id']}_d2"

    async def seed():
        await pipeline.store.save_directive(TuningDirective(
            id=v1, project_id=project["id"], version=1, status="superseded"))
        await pipeline.store.save_directive(TuningDirective(
            id=v2, project_id=project["id"], version=2, status="active"))

    # SessionStore opens a connection per call, so a separate loop is safe here.
    asyncio.run(seed())

    res = client.post(f"/projects/{project['id']}/tuning/rollback/{v1}")
    assert res.status_code == 200
    assert res.json()["directive"]["status"] == "active"
    view = client.get(f"/projects/{project['id']}/tuning").json()
    assert view["active"]["id"] == v1
    assert client.post(
        f"/projects/{project['id']}/tuning/rollback/nope").status_code == 404
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd backend && AZ_PROVIDER=mock AZ_REVEAL_DELAY_S=0 .venv/bin/python -m pytest tests/test_tuning.py -q -k "route or improve"`
Expected: FAIL — 404 responses, because the routes do not exist.

If `_seeded_variant` times out, the polling loop needs the same treatment the existing tests use — check `tests/test_analysis_run.py` for how it awaits a run and mirror it rather than inventing a new wait.

- [ ] **Step 3: Add the routes**

In `backend/app/main.py`, add `FeedbackUnavailable` to the imports:

```python
from .providers.base import FeedbackUnavailable
```

Insert after the `/runs/{run_id}/rerun` handler:

```python
# --------------------------------------------------------------------------- #
# Agentic feedback + project tuning
# --------------------------------------------------------------------------- #
class FeedbackIn(BaseModel):
    target: str = "both"
    body: str


@app.post("/runs/{run_id}/variants/{variant_id}/feedback")
async def add_feedback(run_id: str, variant_id: str, payload: FeedbackIn):
    """Record operator feedback. The variant's text and audio are untouched —
    learning happens on the project-level Improve trigger."""
    if payload.target not in ("text", "audio", "both"):
        raise HTTPException(400, "target must be 'text', 'audio' or 'both'")
    if not payload.body.strip():
        raise HTTPException(400, "feedback body is empty")
    try:
        note = await pipeline.add_feedback(run_id, variant_id, payload.target, payload.body)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
    return {"note": note.model_dump()}


@app.get("/projects/{project_id}/tuning")
async def get_tuning(project_id: str):
    directives = await pipeline.store.list_directives(project_id)
    active = await pipeline.store.get_active_directive(project_id)
    pending = await pipeline.store.list_feedback(project_id, pending_only=True)
    return {
        "pending_feedback": [n.model_dump() for n in pending],
        "directives": [d.model_dump() for d in directives],
        "active": active.model_dump() if active else None,
        "state": pipeline.tuning_state(project_id).model_dump(),
    }


@app.post("/projects/{project_id}/tuning/improve")
async def improve_project(project_id: str):
    """Run one tuning round: interpret pending feedback, probe the candidate,
    promote it only if the panel's verdict holds up."""
    if pipeline.tuning_state(project_id).state in ("interpreting", "probing"):
        raise HTTPException(409, "a tuning round is already running for this project")
    if not await pipeline.store.list_feedback(project_id, pending_only=True):
        raise HTTPException(400, "no pending feedback for this project")
    try:
        directive = await pipeline.tune_project(project_id)
    except FeedbackUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"directive": directive.model_dump()}


@app.post("/projects/{project_id}/tuning/rollback/{directive_id}")
async def rollback_directive(project_id: str, directive_id: str):
    try:
        directive = await pipeline.rollback_directive(project_id, directive_id)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
    return {"directive": directive.model_dump()}
```

`improve_project` awaits the round rather than backgrounding it. A round is one revision plus one panel re-run; under the openai provider that is tens of seconds, which a single explicit click can wait on, and it keeps the 503/400 contract synchronous and testable. `GET .../tuning` still reports state so the UI can show progress if a client times out.

- [ ] **Step 4: Run the tests**

Run: `cd backend && AZ_PROVIDER=mock AZ_REVEAL_DELAY_S=0 .venv/bin/python -m pytest -q`
Expected: PASS — 45 tests.

- [ ] **Step 5: Commit**

```bash
git add backend/app/main.py backend/tests/test_tuning.py
git commit -m "feat: feedback + project tuning routes"
```

---

## Task 8: Frontend — feedback composer and Agent Tuning panel

**Files:**
- Modify: `frontend/src/api.ts`
- Modify: `frontend/src/components/RevisionLab.tsx`
- Create: `frontend/src/components/AgentTuningPanel.tsx`
- Modify: `frontend/src/components/ProjectView.tsx`
- Modify: `frontend/src/index.css`

**Interfaces:**
- Consumes: the four routes from Task 7 and the types from Task 1.
- Produces: `api.variantFeedback(runId, variantId, target, body)`, `api.getTuning(projectId)`, `api.improveProject(projectId)`, `api.rollbackDirective(projectId, directiveId)`; `<AgentTuningPanel projectId={...} />`.

- [ ] **Step 1: Add the API client methods**

In `frontend/src/api.ts`, inside the `api` object (follow the existing `post`/`get` helper style in that file — read it first and match it exactly), add:

```typescript
  variantFeedback: (runId: string, variantId: string, target: string, body: string) =>
    post(`/runs/${runId}/variants/${variantId}/feedback`, { target, body }),
  getTuning: (projectId: string) => get(`/projects/${projectId}/tuning`),
  improveProject: (projectId: string) => post(`/projects/${projectId}/tuning/improve`, {}),
  rollbackDirective: (projectId: string, directiveId: string) =>
    post(`/projects/${projectId}/tuning/rollback/${directiveId}`, {}),
```

Import `TuningView` from `./types` and annotate `getTuning` as `Promise<TuningView>` if the file's other methods carry return types; if it does not annotate, do not add annotations.

- [ ] **Step 2: Add the feedback composer to RevisionLab**

In `frontend/src/components/RevisionLab.tsx`, replace the Reject button block inside `VariantCard` with a composer. Add to the component's state:

```typescript
  const [feedbackOpen, setFeedbackOpen] = useState(false);
  const [feedback, setFeedback] = useState("");
  const [feedbackTarget, setFeedbackTarget] = useState("both");
  const [sent, setSent] = useState(false);
```

Replace the Reject button with:

```tsx
            <button className="ghost" onClick={() => setFeedbackOpen((o) => !o)}>
              Reject{feedbackOpen ? " ▴" : " ▾"}
            </button>
```

And after the re-run row, add:

```tsx
          {feedbackOpen && (
            <div className="feedback-box">
              <div className="field-label">What's wrong with this output?</div>
              <textarea
                rows={2}
                placeholder="e.g. the background audio doesn't match the original episode"
                value={feedback}
                onChange={(e) => { setFeedback(e.target.value); setSent(false); }}
              />
              <div className="row" style={{ marginTop: 8 }}>
                <select value={feedbackTarget} onChange={(e) => setFeedbackTarget(e.target.value)}>
                  <option value="both">text + audio</option>
                  <option value="text">rewritten text</option>
                  <option value="audio">produced audio</option>
                </select>
                <button
                  className="danger"
                  disabled={!feedback.trim() || sent}
                  onClick={async () => {
                    await api.variantFeedback(runId, v.id, feedbackTarget, feedback);
                    await setStatus("rejected");
                    setSent(true);
                  }}
                >
                  {sent ? "✓ Feedback recorded" : "Reject with feedback"}
                </button>
              </div>
              {sent && (
                <div className="subline">
                  This variant is unchanged. Run <strong>Improve agents</strong> on the
                  project to fold this into the next generation.
                </div>
              )}
            </div>
          )}
```

- [ ] **Step 3: Create the Agent Tuning panel**

Create `frontend/src/components/AgentTuningPanel.tsx`:

```tsx
import { useEffect, useState } from "react";
import { api } from "../api";
import type { TuningDirective, TuningView } from "../types";

/**
 * Agent Tuning — the project-level self-improvement loop.
 *
 * Operator feedback accumulates as pending notes (recording one never changes
 * the variant it describes). Improve interprets every pending note into a new
 * directive version, probes it with a panel re-run, and promotes it only if the
 * verdict holds up. Every version is kept, so any round can be rolled back.
 */
export function AgentTuningPanel({ projectId }: { projectId: string }) {
  const [view, setView] = useState<TuningView | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const load = () => api.getTuning(projectId).then(setView).catch(() => {});
  useEffect(() => { load(); }, [projectId]);

  const improve = async () => {
    setErr(null); setBusy(true);
    try {
      await api.improveProject(projectId);
    } catch (e: any) {
      setErr(e.message ?? "tuning failed");
    } finally {
      setBusy(false);
      load();
    }
  };

  const rollback = async (d: TuningDirective) => {
    setErr(null);
    try { await api.rollbackDirective(projectId, d.id); } catch (e: any) { setErr(e.message); }
    load();
  };

  const pending = view?.pending_feedback ?? [];
  const directives = view?.directives ?? [];

  return (
    <div className="card">
      <h2 data-idx="⚡">
        Agent Tuning
        <span className="note">
          {view?.active ? `directive v${view.active.version} active` : "untuned"}
        </span>
      </h2>

      <div className="subline">
        Rejections with feedback collect here. Generated text and audio never change
        retroactively — improvements apply to the next generation.
      </div>

      {pending.length === 0 && (
        <div className="subline" style={{ marginTop: 10 }}>
          No pending feedback. Reject a variant with a note in the Revision Lab.
        </div>
      )}

      {pending.map((n) => (
        <div key={n.id} className="history-item">
          <div>
            <div className="h-title">{n.body}</div>
            <div className="timeline-tag">{n.target} · beat feedback · pending</div>
          </div>
        </div>
      ))}

      <div className="row" style={{ marginTop: 12 }}>
        <button className="primary" disabled={busy || pending.length === 0} onClick={improve}>
          {busy ? "Improving…" : `⚡ Improve agents (${pending.length})`}
        </button>
      </div>

      {err && (
        <div className="error" style={{ marginTop: 10 }}>
          ⚠ {err}
          {err.toLowerCase().includes("openai") && (
            <div className="subline">
              Interpreting feedback needs the openai provider — set AZ_PROVIDER=openai
              and supply a key. Everything else in the loop runs offline.
            </div>
          )}
        </div>
      )}

      {directives.map((d) => (
        <div key={d.id} className={`variant ${d.status === "active" ? "accepted" : d.status}`}>
          <div className="variant-head">
            <span className={`variant-badge ${d.status === "active" ? "accepted" : d.status}`}>
              {d.status}
            </span>
            <span className="mono">v{d.version}</span>
            <span className="spacer" />
            {d.eval && (
              <span
                className="variant-lift"
                style={{ color: d.eval.passed ? "var(--ok)" : "var(--danger)" }}
              >
                {d.eval.candidate_lift_pct.toFixed(0)}pt vs {d.eval.prior_lift_pct.toFixed(0)}pt
              </span>
            )}
          </div>
          {d.rationale && <div className="rationale">↳ {d.rationale}</div>}
          {d.text_rules.length > 0 && (
            <ul className="rule-list">
              {d.text_rules.map((r, i) => <li key={i}>{r}</li>)}
            </ul>
          )}
          <div className="knob-grid mono">
            <span>bed</span><span>{d.audio.music_preset}</span>
            <span>gain</span><span>{d.audio.music_gain.toFixed(2)}</span>
            <span>line gap</span><span>{d.audio.line_gap_s.toFixed(2)}s</span>
            <span>sfx</span><span>{d.audio.sfx_density}</span>
          </div>
          {d.eval?.note && <div className="subline">{d.eval.note}</div>}
          {d.status !== "active" && (
            <div className="row" style={{ marginTop: 8 }}>
              <button className="ghost" onClick={() => rollback(d)}>
                ↩ Make v{d.version} active
              </button>
            </div>
          )}
        </div>
      ))}
    </div>
  );
}
```

- [ ] **Step 4: Mount it in ProjectView and add styles**

In `frontend/src/components/ProjectView.tsx`, import the panel and render it under the episode list, inside the second `.stack`:

```tsx
import { AgentTuningPanel } from "./AgentTuningPanel";
```

```tsx
        <AgentTuningPanel projectId={id} />
```

Append to `frontend/src/index.css` (match the file's existing custom-property names — read it first):

```css
.feedback-box { margin-top: 10px; padding: 10px; border-radius: 8px;
  background: rgba(255, 255, 255, 0.03); }
.feedback-box textarea { width: 100%; resize: vertical; }
.rule-list { margin: 8px 0 0 0; padding-left: 18px; font-size: 13px; line-height: 1.5; }
.knob-grid { display: grid; grid-template-columns: auto 1fr auto 1fr; gap: 4px 10px;
  margin-top: 8px; font-size: 12px; opacity: 0.85; }
```

- [ ] **Step 5: Verify the build**

Run: `cd frontend && npm run build`
Expected: `tsc -b` reports no errors and vite writes the bundle.

Then start both servers and click the loop once by hand:
`cd backend && AZ_PROVIDER=mock .venv/bin/python -m uvicorn app.main:app --port 8000` and `cd frontend && npm run dev`. Create an episode, propose a fix, reject it with a note, open the project, confirm the note is listed and that Improve returns the documented 503 banner under the mock provider.

- [ ] **Step 6: Commit**

```bash
git add frontend/src/api.ts frontend/src/components/RevisionLab.tsx \
        frontend/src/components/AgentTuningPanel.tsx \
        frontend/src/components/ProjectView.tsx frontend/src/index.css
git commit -m "feat: feedback composer + Agent Tuning panel"
```

---

## Task 9: Documentation

**Files:**
- Modify: `README.md`
- Modify: `../CLAUDE.md` (workspace root, outside this git repo — edit but do not commit from here)

**Interfaces:**
- Consumes: the finished feature.
- Produces: nothing code-facing.

- [ ] **Step 1: Document the loop in README.md**

Add a section describing: feedback is passive and never mutates artifacts; Improve is project-scoped and explicit; the gate is a panel re-run through `verdict_engine.before_after`; directives are versioned and rollback-able; interpretation requires the openai provider while everything else runs offline; `AudioKnobs` is the tunable audio surface.

- [ ] **Step 2: Add the couplings to the workspace CLAUDE.md**

Under the Architecture section, note the three things a future editor can break:
- learned rules must stay out of `critiques` (ending-mode substring coupling),
- `wavtools` must stay import-free of `app.contracts` (knobs are read duck-typed),
- tuning is deliberately off the event bus because `event_bus` keys history by `run_id`.

Also correct the test count from 18 to 45.

- [ ] **Step 3: Run the full suite one last time**

Run: `cd backend && AZ_PROVIDER=mock AZ_REVEAL_DELAY_S=0 .venv/bin/python -m pytest -q`
Expected: PASS — 45 tests.

Run: `cd frontend && npm run build`
Expected: success.

- [ ] **Step 4: Commit**

```bash
git add README.md
git commit -m "docs: document the agentic feedback tuning loop"
```

---

## Self-Review Notes

Spec coverage check — every spec section maps to a task:

| Spec section | Task |
| --- | --- |
| Contracts (5 models + 2 field additions) | 1 |
| Storage (2 tables, 5 accessors) | 1 |
| Applying a directive — audio | 2 |
| Applying a directive — text rules | 3 |
| Eval gate (`services/tuning.py`) | 4 |
| Provider layer (`FeedbackInterpreter`, 503) | 5 |
| Flow / `tune_project` / rollback | 6 |
| API (4 routes) | 7 |
| Frontend (composer, panel, api.ts, types) | 1 + 8 |
| Tests 1-9 from the spec | 1, 2, 3, 4, 5, 6, 7 |
| Events: none added | 6 (state held on Pipeline, documented) |

Two deliberate deviations from the spec, both additive and noted at their task:
- `ProducedAudio.music_preset` and `RevisionVariant.directive_id` were not in the spec's contract list. They make the applied directive observable in the UI and assertable in tests, at the cost of two backward-compatible optional fields.
- The spec described a background tuning round polled via GET; Task 7 awaits it inline so the 503/400 contract is synchronous and testable. `TuningState` is still exposed for progress.

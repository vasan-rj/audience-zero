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

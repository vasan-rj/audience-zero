"""Session Store (§2.3 component 9) — v2 producer-workflow hierarchy.

Persists Project -> Episode -> Version -> AnalysisRun, plus read-only share
tokens and uploaded 'actual' retention, to SQLite. One file, zero ops, survives
restarts (cached demo replays instantly). Rich Pydantic objects are stored as
JSON blobs keyed by id; a few columns are denormalised for cheap listing.

The dev DB is disposable — this schema is created fresh; there is no migration
from the v1 (episodes+runs) shape. Re-seed with ``scripts/seed_demo.py``.
"""
from __future__ import annotations

import json
from pathlib import Path

import aiosqlite

from ..contracts import (
    AnalysisRun,
    EpisodeMeta,
    FeedbackNote,
    PersonaConfig, Project,
    TuningDirective,
    Version,
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY, name TEXT, created_at TEXT, data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS episodes (
    id TEXT PRIMARY KEY, project_id TEXT, title TEXT, created_at TEXT, data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS versions (
    id TEXT PRIMARY KEY, episode_id TEXT, project_id TEXT, label TEXT,
    parent_version_id TEXT, created_at TEXT, data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY, version_id TEXT, episode_id TEXT, project_id TEXT,
    parent_run_id TEXT, status TEXT, created_at TEXT, data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS shares (
    token TEXT PRIMARY KEY, run_id TEXT, created_at TEXT
);
CREATE TABLE IF NOT EXISTS actuals (
    episode_id TEXT PRIMARY KEY, data TEXT NOT NULL
);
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
CREATE INDEX IF NOT EXISTS idx_episodes_project ON episodes(project_id);
CREATE INDEX IF NOT EXISTS idx_versions_episode ON versions(episode_id);
CREATE INDEX IF NOT EXISTS idx_runs_version ON runs(version_id);
CREATE INDEX IF NOT EXISTS idx_runs_episode ON runs(episode_id);
"""


class SessionStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path

    async def init(self) -> None:
        async with aiosqlite.connect(self.db_path) as db:
            await db.executescript(_SCHEMA)
            await db.commit()

    # --- projects -------------------------------------------------------
    async def save_project(self, p: Project) -> None:
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                "INSERT OR REPLACE INTO projects (id, name, created_at, data) VALUES (?,?,?,?)",
                (p.id, p.name, p.created_at, p.model_dump_json()),
            )
            await db.commit()

    async def get_project(self, project_id: str) -> Project | None:
        row = await self._one("SELECT data FROM projects WHERE id=?", (project_id,))
        return Project.model_validate_json(row[0]) if row else None

    async def list_projects(self, limit: int = 100) -> list[Project]:
        rows = await self._all(
            "SELECT data FROM projects ORDER BY created_at DESC LIMIT ?", (limit,)
        )
        return [Project.model_validate_json(r[0]) for r in rows]

    # --- episodes (logical) --------------------------------------------
    async def save_episode(self, e: EpisodeMeta) -> None:
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                "INSERT OR REPLACE INTO episodes (id, project_id, title, created_at, data)"
                " VALUES (?,?,?,?,?)",
                (e.id, e.project_id, e.title, e.created_at, e.model_dump_json()),
            )
            await db.commit()

    async def get_episode(self, episode_id: str) -> EpisodeMeta | None:
        row = await self._one("SELECT data FROM episodes WHERE id=?", (episode_id,))
        return EpisodeMeta.model_validate_json(row[0]) if row else None

    async def list_episodes(self, project_id: str) -> list[EpisodeMeta]:
        rows = await self._all(
            "SELECT data FROM episodes WHERE project_id=? ORDER BY created_at DESC",
            (project_id,),
        )
        return [EpisodeMeta.model_validate_json(r[0]) for r in rows]

    # --- versions -------------------------------------------------------
    async def save_version(self, v: Version) -> None:
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                "INSERT OR REPLACE INTO versions"
                " (id, episode_id, project_id, label, parent_version_id, created_at, data)"
                " VALUES (?,?,?,?,?,?,?)",
                (v.id, v.episode_id, v.project_id, v.label, v.parent_version_id,
                 v.created_at, v.model_dump_json()),
            )
            await db.commit()

    async def get_version(self, version_id: str) -> Version | None:
        row = await self._one("SELECT data FROM versions WHERE id=?", (version_id,))
        return Version.model_validate_json(row[0]) if row else None

    async def list_versions(self, episode_id: str) -> list[Version]:
        rows = await self._all(
            "SELECT data FROM versions WHERE episode_id=? ORDER BY created_at ASC",
            (episode_id,),
        )
        return [Version.model_validate_json(r[0]) for r in rows]

    # --- runs -----------------------------------------------------------
    async def save_run(self, run: AnalysisRun) -> None:
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                "INSERT OR REPLACE INTO runs"
                " (id, version_id, episode_id, project_id, parent_run_id, status, created_at, data)"
                " VALUES (?,?,?,?,?,?,?,?)",
                (run.id, run.version_id, run.episode_id, run.project_id, run.parent_run_id,
                 run.status, run.created_at, run.model_dump_json()),
            )
            await db.commit()

    async def get_run(self, run_id: str) -> AnalysisRun | None:
        row = await self._one("SELECT data FROM runs WHERE id=?", (run_id,))
        return AnalysisRun.model_validate_json(row[0]) if row else None

    async def list_runs(self, limit: int = 50) -> list[AnalysisRun]:
        rows = await self._all(
            "SELECT data FROM runs ORDER BY created_at DESC LIMIT ?", (limit,)
        )
        return [AnalysisRun.model_validate_json(r[0]) for r in rows]

    async def list_runs_for_episode(self, episode_id: str) -> list[AnalysisRun]:
        rows = await self._all(
            "SELECT data FROM runs WHERE episode_id=? ORDER BY created_at DESC",
            (episode_id,),
        )
        return [AnalysisRun.model_validate_json(r[0]) for r in rows]

    # --- shares ---------------------------------------------------------
    async def save_share(self, token: str, run_id: str, created_at: str) -> None:
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                "INSERT OR REPLACE INTO shares (token, run_id, created_at) VALUES (?,?,?)",
                (token, run_id, created_at),
            )
            await db.commit()

    async def get_share(self, token: str) -> str | None:
        row = await self._one("SELECT run_id FROM shares WHERE token=?", (token,))
        return row[0] if row else None

    # --- actuals (real retention for calibration) ----------------------
    async def save_actual(self, episode_id: str, retention: list[float]) -> None:
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                "INSERT OR REPLACE INTO actuals (episode_id, data) VALUES (?,?)",
                (episode_id, json.dumps(retention)),
            )
            await db.commit()

    async def get_actual(self, episode_id: str) -> list[float] | None:
        row = await self._one("SELECT data FROM actuals WHERE episode_id=?", (episode_id,))
        return json.loads(row[0]) if row else None

    # --- operator feedback ----------------------------------------------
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

    # --- tuning directives ----------------------------------------------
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

    # --- custom personas -----------------------------------------------
    async def save_persona(self, p: PersonaConfig) -> None:
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                "INSERT OR REPLACE INTO custom_personas (id, name, created_at, data) VALUES (?,?,?,?)",
                (p.id, p.name, p.created_at, p.model_dump_json()),
            )
            await db.commit()

    async def list_personas(self) -> list[PersonaConfig]:
        rows = await self._all("SELECT data FROM custom_personas ORDER BY created_at ASC", ())
        return [PersonaConfig.model_validate_json(r[0]) for r in rows]

    async def get_persona(self, persona_id: str) -> PersonaConfig | None:
        row = await self._one("SELECT data FROM custom_personas WHERE id=?", (persona_id,))
        return PersonaConfig.model_validate_json(row[0]) if row else None

    async def delete_persona(self, persona_id: str) -> None:
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute("DELETE FROM custom_personas WHERE id=?", (persona_id,))
            await db.commit()

    # --- helpers --------------------------------------------------------
    async def _one(self, sql: str, args: tuple):
        async with aiosqlite.connect(self.db_path) as db:
            async with db.execute(sql, args) as cur:
                return await cur.fetchone()

    async def _all(self, sql: str, args: tuple):
        async with aiosqlite.connect(self.db_path) as db:
            async with db.execute(sql, args) as cur:
                return await cur.fetchall()

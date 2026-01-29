import json
import os
import sqlite3
import time
from typing import Dict, List, Optional, Literal

from pydantic import BaseModel, Field

JobStatus = Literal["queued", "running", "done", "failed"]

DB_PATH = os.path.join("data", "projects.db")

class Segment(BaseModel):
    index: int
    beat: Literal["hook", "solution", "proof", "cta"]
    duration_seconds: int
    seed: int
    prompt: str
    status: JobStatus = "queued"
    clip_path: Optional[str] = None
    last_error: Optional[str] = None

class Project(BaseModel):
    id: str
    created_at: float
    updated_at: float
    name: str
    duration_seconds: int
    base_seed: int

    company_name: str
    website: str
    phone: Optional[str] = None
    email: Optional[str] = None
    address: Optional[str] = None
    address_source: Optional[Literal["knowledge_graph"]] = None

    offer_headline: Optional[str] = None
    offer_benefits: Optional[str] = None
    offer_cta: Optional[str] = None
    visual_style: Optional[str] = None

    segments: List[Segment]
    jobs: Dict[str, JobStatus] = Field(default_factory=dict)


def _connect() -> sqlite3.Connection:
    os.makedirs("data", exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.execute("PRAGMA journal_mode=WAL;")
    return conn


def init_db() -> None:
    conn = _connect()
    try:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS projects (id TEXT PRIMARY KEY, data TEXT NOT NULL, updated_at REAL NOT NULL)"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, project_id TEXT NOT NULL, status TEXT NOT NULL, updated_at REAL NOT NULL)"
        )
        conn.commit()
    finally:
        conn.close()


def save_project(project: Project) -> None:
    init_db()
    project.updated_at = time.time()
    payload = json.dumps(project.model_dump())
    conn = _connect()
    try:
        conn.execute(
            "INSERT INTO projects (id, data, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET data=excluded.data, updated_at=excluded.updated_at",
            (project.id, payload, project.updated_at),
        )
        conn.commit()
    finally:
        conn.close()


def load_project(project_id: str) -> Project:
    init_db()
    conn = _connect()
    try:
        row = conn.execute("SELECT data FROM projects WHERE id = ?", (project_id,)).fetchone()
        if not row:
            raise FileNotFoundError(project_id)
        data = json.loads(row[0])
        return Project(**data)
    finally:
        conn.close()


def update_job_status(project: Project, job_id: str, status: JobStatus) -> None:
    project.jobs[job_id] = status
    save_project(project)

    conn = _connect()
    try:
        conn.execute(
            "INSERT INTO jobs (id, project_id, status, updated_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET status=excluded.status, updated_at=excluded.updated_at",
            (job_id, project.id, status, time.time()),
        )
        conn.commit()
    finally:
        conn.close()


def get_job_status(job_id: str) -> Optional[Dict[str, str]]:
    init_db()
    conn = _connect()
    try:
        row = conn.execute("SELECT project_id, status FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if not row:
            return None
        return {"project_id": row[0], "status": row[1]}
    finally:
        conn.close()

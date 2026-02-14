from typing import Optional, Literal, List
from pydantic import BaseModel, Field


JobStatus = Literal["queued", "running", "done", "failed"]


class SegmentOut(BaseModel):
    index: int
    beat: str
    duration_seconds: int
    seed: int
    prompt: str
    status: JobStatus
    segment_video_url: Optional[str] = None
    last_error: Optional[str] = None


class ProjectOut(BaseModel):
    id: str
    name: str
    duration_seconds: int
    base_seed: int
    company_name: str
    website: str
    phone: Optional[str] = None
    email: Optional[str] = None
    address: Optional[str] = None
    address_source: Optional[str] = None
    offer_headline: Optional[str] = None
    offer_benefits: Optional[str] = None
    offer_cta: Optional[str] = None
    visual_style: Optional[str] = None
    render_video_url: Optional[str] = None
    segments: List[SegmentOut]


class ProjectCreateRequest(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    duration_seconds: int = Field(ge=6, le=600)
    base_seed: Optional[int] = None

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


class ProjectCreateResponse(BaseModel):
    project_id: str
    segment_count: int


class GenerateRequest(BaseModel):
    force: Optional[bool] = False
    dry_run: Optional[bool] = False


class RefineRequest(BaseModel):
    prompt_delta: str = Field(min_length=3, max_length=500)
    dry_run: Optional[bool] = False


class VariationRequest(BaseModel):
    new_base_seed: Optional[int] = None
    dry_run: Optional[bool] = False


class RenderRequest(BaseModel):
    banner_headline: Optional[str] = None
    banner_cta: Optional[str] = None
    logo_path: Optional[str] = None
    crossfade_sec: Optional[float] = None
    keep_generated_audio: Optional[bool] = True
    music_path: Optional[str] = None
    voiceover_path: Optional[str] = None
    voiceover_text: Optional[str] = None
    dry_run: Optional[bool] = False


class JobResponse(BaseModel):
    id: str
    status: JobStatus
    progress: Optional[int] = None
    video_url: Optional[str] = None
    error: Optional[str] = None

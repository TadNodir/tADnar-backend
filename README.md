# tADnar backend

Enter a company name or domain and get a finished 16:9 video ad, with footage, voice-over and a branded end card. I designed and built this backend on my own.

## How it works

1. **Find the brand.** Looks the company up on Google through SearchAPI and collects its details.
2. **Plan the ad.** Splits the video into segments of about 7 seconds, each with a role: hook, solution, proof or call to action.
3. **Generate the clips.** Creates each segment with Google Veo 3 Fast through WaveSpeed. You can refine a single segment or generate a new variation of the whole ad.
4. **Render the video.** A background worker joins the clips with FFmpeg, adds an end card with the logo and contact details, writes a script with OpenAI, creates the voice-over with ElevenLabs and evens out the loudness. Music is optional.

If the end card or voice-over fails, the job still finishes with a simpler video.

## Built with

| Part | Technology |
|---|---|
| API | FastAPI |
| Background rendering | Redis, RQ, FFmpeg |
| Database | Postgres, SQLAlchemy 2 |
| Storage | Cloudflare R2, with local disk as fallback |

## Main endpoints

| Endpoint | What it does |
|---|---|
| `GET /resolve` | Finds the brand details |
| `POST /projects` | Creates a project and its segments |
| `POST /projects/{id}/generate` | Generates the clips |
| `POST /projects/{id}/render` | Starts the final render |
| `GET /jobs/{id}` | Shows the render progress |

## Code layout

The current app is in `app/`. The `main.py` in the root is an older single-process version.

## tADnar Backend

This backend now uses **Postgres + Redis (RQ)** for async rendering, so `POST /projects/{id}/render` returns quickly (202) and the worker builds the final video in the background.

### Existing V1/V2 (single clip)

Resolve a domain:
```
GET /resolve?q=apple.com
```

Resolve a business name:
```
GET /resolve?q=Porsche%20AG
```

Create a V2 job (query-based):
```
POST /jobs
{"query":"Nomad Agro LTD"}
```

---

## Project-based V2 (long ad generation)

### Create a project
```
POST /projects
{
  "name": "Spring Promo",
  "duration_seconds": 28,
  "base_seed": 123456,
  "company_name": "Luminovo",
  "website": "https://luminovo.ai",
  "phone": "+49 89 123 456",
  "email": "hello@luminovo.ai",
  "address": null,
  "address_source": null,
  "offer_headline": "Smarter manufacturing starts here",
  "offer_benefits": "Reduce sourcing time and improve margins",
  "offer_cta": "Book a demo",
  "visual_style": "premium, cinematic"
}
```

### Generate all segments
```
POST /projects/{project_id}/generate
{"force": false, "dry_run": false}
```

### Refine one segment
```
POST /projects/{project_id}/segments/{segment_index}/refine
{"prompt_delta":"Make it feel more premium and futuristic", "dry_run": false}
```

### New variation
```
POST /projects/{project_id}/variation
{"new_base_seed": 987654, "dry_run": false}
```

### Render final video
```
POST /projects/{project_id}/render
{
  "banner_headline": "Smarter manufacturing starts here",
  "banner_cta": "Book a demo",
  "logo_path": "data/assets/logo.png",
  "crossfade_sec": 0.4,
  "keep_generated_audio": true,
  "music_path": "data/assets/music.mp3",
  "voiceover_path": "data/assets/vo.mp3",
  "voiceover_text": "Optional custom voiceover script",
  "dry_run": false
}
```

### Upload assets (logo/music/voiceover)
```
POST /assets/upload (multipart/form-data)
file=@/path/to/logo.png
kind=logo
```

### List segments
```
GET /projects/{project_id}/segments
```

### List uploaded assets
```
GET /assets/list
GET /assets/list?kind=logo
```

### Check job status
```
GET /jobs/{job_id}
```

### Get project state
```
GET /projects/{project_id}
```

---

## Railway deployment

Create two services:

1) **API**
```
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

2) **Worker**
```
python -m app.worker
```

Required env vars:
- `DATABASE_URL` (Postgres)
- `REDIS_URL` (Redis)
- `CORS_ORIGINS` (e.g. `https://tadnar-ai.vercel.app`)
- `WAVESPEED_API_KEY`
- `SEARCHAPI_API_KEY`
- `SEARCHAPI_BASE_URL`

Optional:
- `R2_ENDPOINT` (e.g. `https://<accountid>.r2.cloudflarestorage.com`)
- `R2_ACCESS_KEY_ID`
- `R2_SECRET_ACCESS_KEY`
- `R2_BUCKET`
- `R2_PUBLIC_BASE_URL` (if bucket is public, e.g. `https://pub-<hash>.r2.dev`)
- `R2_PREFIX` (default `renders`)
- `R2_PRESIGN_TTL` (seconds, default 604800)
- `STORAGE_PUBLIC_BASE_URL` (if you serve files from a public base URL)
- `ENDCARD_DURATION` (seconds, default 2.5)
- `ENDCARD_FONT_PATH` (override font path for end-card text)
- `LOGODEV_PUBLISHABLE_KEY` (for logo image fetch)
- `LOGODEV_SECRET_KEY` (for brand search; keep server-only)
- `OPENAI_API_KEY` (script generation)
- `OPENAI_SCRIPT_MODEL` (optional, default gpt-4o-mini)
- `ELEVENLABS_API_KEY` (voiceover)
- `ELEVENLABS_VOICE_ID` (optional)
- `ELEVENLABS_MODEL_ID` (optional)
- `ELEVENLABS_VOICE_SETTINGS_JSON` (optional JSON string)
- `ENABLE_VOICEOVER` (true/false, default true)
- `ENABLE_MUSIC_BED` (true/false)
- `MUSIC_LIBRARY_DIR` (path to mp3/wav tracks)
- `TARGET_LOUDNESS_LUFS` (default -16)
- `DUCKING_DB` (default 10)
- `MUSIC_GAIN_DB` (default -18)

## Notes
- 16:9 only. Other aspect ratios are rejected.
- Address is shown only if `address_source == "knowledge_graph"`.
- Overlays (text/banner/logo/QR) are added in FFmpeg only.
- Rendering happens in the worker queue (Redis RQ) to avoid request timeouts.
- Projects, segments, and jobs are stored in Postgres.

## Backfill existing segments to R2

If you have old projects whose `segment_video_url` points to local files,
you can upload them to R2 and update the database:

```
python -m app.scripts.backfill_segments
```

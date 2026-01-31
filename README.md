## tADnar Backend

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

## Notes
- 16:9 only. Other aspect ratios are rejected.
- Address is shown only if `address_source == "knowledge_graph"`.
- Overlays (text/banner/logo/QR) are added in FFmpeg only.
- FFmpeg is required for rendering. Set `FFMPEG_PATH` or install ffmpeg on the server.
- Set `REQUIRE_FFMPEG=false` only if you want to allow segment generation when ffmpeg is missing.
- Projects and job status are stored as JSON files under `data/projects/` (MVP).
- TODO: replace in-memory jobs with a persistent queue.
- Optional admin auth: set `ADMIN_API_KEY` and pass `X-API-Key` header for project/upload routes.
- Upload rate limit: `UPLOAD_RATE_LIMIT` per `UPLOAD_RATE_WINDOW` seconds.
- Startup cleanup removes old temp/render/upload files based on `CLEANUP_MAX_AGE_HOURS`.

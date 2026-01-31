import os
from sqlalchemy import select

from app.db import db_session
from app.models import Segment
from app.storage import is_r2_configured, upload_file


def main() -> None:
    if not is_r2_configured():
        raise SystemExit("R2 is not configured. Set R2_* env vars first.")

    updated = 0
    skipped = 0

    with db_session() as session:
        segments = list(session.scalars(select(Segment)))

    for seg in segments:
        url = seg.segment_video_url or ""
        if url.startswith("http://") or url.startswith("https://"):
            skipped += 1
            continue
        if not url:
            skipped += 1
            continue
        if not os.path.isfile(url):
            skipped += 1
            continue

        key = f"segments/{seg.project_id}_{seg.index}.mp4"
        uploaded_url = upload_file(url, key=key)

        with db_session() as session:
            db_seg = session.get(Segment, seg.id)
            if db_seg:
                db_seg.segment_video_url = uploaded_url
                session.add(db_seg)
                updated += 1

    print(f"Backfill complete. Updated: {updated}, Skipped: {skipped}")


if __name__ == "__main__":
    main()

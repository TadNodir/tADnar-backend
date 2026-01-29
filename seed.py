import hashlib

def derive_seed(project_id: str, base_seed: int, segment_index: int) -> int:
    raw = f"{project_id}:{base_seed}:{segment_index}".encode("utf-8")
    digest = hashlib.sha256(raw).hexdigest()
    value = int(digest, 16)
    return value % 2_000_000_000

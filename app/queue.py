import os
from redis import Redis
from rq import Queue


REDIS_URL = os.getenv("REDIS_URL", "")

if not REDIS_URL:
    raise RuntimeError("REDIS_URL is required for the render queue")


def get_redis() -> Redis:
    return Redis.from_url(REDIS_URL)


def get_queue() -> Queue:
    return Queue("render", connection=get_redis())

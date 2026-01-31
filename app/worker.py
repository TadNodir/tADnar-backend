import logging
from rq import Worker

from .queue import get_queue, get_redis
from .tasks import render_project_job

logging.basicConfig(level=logging.INFO)


def run_worker():
    queue = get_queue()
    worker = Worker([queue], connection=get_redis())
    worker.work()


if __name__ == "__main__":
    run_worker()

"""Cross-platform RQ worker launcher (SimpleWorker on Windows, Worker on Linux/Docker)."""
import sys

from rq import Queue, SimpleWorker, Worker

from app.core.logging import get_logger, setup_logging
from app.core.redis import get_redis_client


def main() -> None:
    setup_logging()
    logger = get_logger("worker")
    conn = get_redis_client(decode_responses=False)
    queue = Queue("ci-medic", connection=conn)
    # Windows lacks os.fork(), so SimpleWorker executes jobs in-process for local testing.
    worker_cls = SimpleWorker if sys.platform == "win32" else Worker
    logger.info("Starting RQ worker", extra={"worker_class": worker_cls.__name__, "queue": "ci-medic"})
    worker = worker_cls([queue], connection=conn)
    worker.work()


if __name__ == "__main__":
    main()

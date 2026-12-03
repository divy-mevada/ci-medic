"""Cross-platform RQ worker launcher (SimpleWorker on Windows, Worker on Linux/Docker)."""
import sys

from rq import Queue, SimpleWorker, Worker

from app.core.redis import get_redis_client


def main() -> None:
    conn = get_redis_client(decode_responses=False)
    queue = Queue("ci-medic", connection=conn)
    # Windows lacks os.fork(), so SimpleWorker executes jobs in-process for local testing.
    worker_cls = SimpleWorker if sys.platform == "win32" else Worker
    print(f"Starting {worker_cls.__name__} listening on queue 'ci-medic'...")
    worker = worker_cls([queue], connection=conn)
    worker.work()


if __name__ == "__main__":
    main()

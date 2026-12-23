"""The website-check process (container `site_checker`): queues due websites and works the queue.

    python -m app.site_checker
"""
import os
import threading
import time
import traceback

from app.crm import sitechecks
from app.db import SessionLocal, init_db
from app.sitecheck import browser, speed

THREADS = max(1, int(os.environ.get("SITE_CHECK_THREADS", 2)))
IDLE_SECONDS = 20
QUEUE_EVERY = 300


def run_one(session):
    """Claim and run one queued check. False when there was nothing to do."""
    check_id = sitechecks.claim(session)
    if check_id is None:
        return False
    status = sitechecks.run_check(session, check_id)
    print(f"site check {check_id}: {status}", flush=True)
    return True


def _work():
    while True:
        session = SessionLocal()
        busy = False
        try:
            busy = run_one(session)
        except Exception:  # noqa: BLE001
            session.rollback()
            print("site checker error:", traceback.format_exc(), flush=True)
        finally:
            session.close()
        if not busy:
            time.sleep(IDLE_SECONDS)


def main():
    init_db()
    print(f"site checker started: {THREADS} at a time; speed {'on' if speed.configured() else 'off (no API key)'}; "
          f"browser {'on' if browser.available() else 'off (no Playwright)'}", flush=True)
    for i in range(THREADS):
        threading.Thread(target=_work, daemon=True, name=f"site-check-{i}").start()
    while True:
        session = SessionLocal()
        try:
            queued = sitechecks.enqueue_due(session)
            if queued:
                print(f"queued {queued} website(s) for checking", flush=True)
        except Exception:  # noqa: BLE001
            session.rollback()
            print("site checker error:", traceback.format_exc(), flush=True)
        finally:
            session.close()
        time.sleep(QUEUE_EVERY)


if __name__ == "__main__":
    main()

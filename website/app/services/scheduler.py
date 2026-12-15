"""The background worker for lead timeouts and messages.

One small thread inside the website process (the one that is always running). Every
`lead_tick_seconds` it sends the customer's single reminder when due, expires reservations that ran
out, retries leads waiting for a provider, and delivers queued messages. Every step is a
compare-and-set on the database, so running it from two processes, or by hand with
`python3 -m website.tick`, can never send a second reminder or expire an approved lead. Pages also
settle the lead they show, so a missed tick is never visible to a customer or provider.
"""
import logging
import threading

from sqlalchemy.orm import Session

from website.app.services import distribution, messaging

log = logging.getLogger("website.scheduler")


def run_once(app) -> int:
    settings = app.config["SETTINGS"]
    engine = app.extensions["engine"]
    with Session(engine) as db:
        db.connection(execution_options={"immediate": True})
        looked_at = distribution.tick(db)
        db.commit()
    messaging.deliver_pending(engine, settings, app.extensions.get("messenger"), settings.secret_key)
    return looked_at


def start(app, interval: int) -> threading.Thread:
    stop = threading.Event()

    def loop():
        while not stop.wait(interval):
            try:
                with app.app_context():
                    run_once(app)
            except Exception as error:  # noqa: BLE001 - keep the worker alive; type only (no customer data)
                log.error("Lead worker error: %s", type(error).__name__)

    thread = threading.Thread(target=loop, name="lead-worker", daemon=True)
    thread.stop = stop.set
    thread.start()
    return thread

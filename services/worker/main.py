"""Worker process loop: poll → claim → execute → heartbeat.

SIGTERM/SIGINT cancel at the stage boundary: the run keeps its checkpoint
(recovery re-queues the run after its lease expires). Run with:

    uv run python -m services.worker.main
"""

from __future__ import annotations

import http.server
import logging
import os
import signal
import threading
import time

from services.api.config import Config
from services.api.storage import sweep_stale_tmp
from services.pipeline.worker import Worker

log = logging.getLogger("sheethappens.worker")

_POLL_SEC = 2.0
_LEASE_SECONDS = 120.0  # engine inference can take minutes on long audio
# periodic orphaned-tmp sweep: stage_upload temp files from
# a SIGKILLed upload have no in-process cleanup path left
_TMP_SWEEP_INTERVAL_SEC = 3600.0


def main(poll_sec: float = _POLL_SEC, once: bool = False, health_port: int | None = None) -> None:
    cfg = Config.from_env()
    if health_port:
        # tiny liveness endpoint; used by compose healthchecks and the e2e webServer
        class Health(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"ok": true}')

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", health_port), Health)
        threading.Thread(target=server.serve_forever, daemon=True).start()
    engine: object
    if os.environ.get("SHEETRIGHT_ENGINE") == "fake":
        from services.api.testing import FakeEngine

        engine = FakeEngine()
    else:
        from engines.adapters.basic_pitch_engine import BasicPitchEngine

        engine = BasicPitchEngine()
    worker = Worker(cfg, engine=engine, lease_seconds=_LEASE_SECONDS)
    stopping = threading.Event()

    def _stop(signum, _frame):
        log.info("signal %s: finishing current stage, then exiting", signum)
        stopping.set()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    log.info("worker %s ready (data dir %s)", worker.owner, cfg.data_dir)

    last_sweep = 0.0  # epoch: sweep once immediately, then once per interval
    while not stopping.is_set():
        now = time.time()
        if now - last_sweep >= _TMP_SWEEP_INTERVAL_SEC:
            swept = sweep_stale_tmp(cfg, cfg.tmp_ttl_sec)
            if swept:
                log.info("tmp sweep removed %d stale upload(s): %s", len(swept), ", ".join(swept))
            last_sweep = now
        claimed = worker.claim()
        if claimed is None:
            # recovery pass: a SIGKILLed worker leaves runs
            # claimed with expired leases; without this pass they would sit
            # there forever (no terminal event, UI reconnects indefinitely).
            recovered = worker.recover()
            if recovered:
                log.info("recovered expired leases: %s", ", ".join(recovered))
                continue  # re-claim immediately (also under --once)
            if once:
                return
            stopping.wait(poll_sec)
            continue
        log.info("claimed run %s", claimed)
        # heartbeat in the background while the pipeline runs
        hb_stop = threading.Event()

        def heartbeat(stop: threading.Event = hb_stop):
            while not stop.wait(_LEASE_SECONDS / 3):
                worker.heartbeat()

        hb = threading.Thread(target=heartbeat, daemon=True)
        hb.start()
        try:
            worker.execute()
        finally:
            hb_stop.set()
            hb.join(timeout=1)
        log.info("run %s finished in stage (see runs table)", claimed)
        if once:
            return
    # graceful: current run keeps its lease; recovery re-queues it after expiry
    log.info("worker stopped")


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(prog="services.worker.main")
    parser.add_argument("--poll-sec", type=float, default=_POLL_SEC)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--health-port", type=int, default=None)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    main(poll_sec=args.poll_sec, once=args.once, health_port=args.health_port)

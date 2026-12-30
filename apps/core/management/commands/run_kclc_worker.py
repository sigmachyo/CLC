from apps.core.system import heartbeat
import time
import signal
from django.core.management.base import BaseCommand
from django.db import DatabaseError, close_old_connections
from apps.core.jobs import require_worker_database,mark_unclaimable,claim_job,execute_claim,fail_claim

class Command(BaseCommand):
    help="Run the local maintenance worker. Real email and payment jobs are disabled."
    def add_arguments(self,parser):
        parser.add_argument("--once",action="store_true")
    def handle(self,*args,**options):
        require_worker_database()
        stopping=False
        next_pulse=0
        def stop(*_):
            nonlocal stopping
            stopping=True
        signal.signal(signal.SIGTERM,stop)
        signal.signal(signal.SIGINT,stop)
        while not stopping:
            claim=None
            try:
                close_old_connections()
                mark_unclaimable()
                if time.monotonic()>=next_pulse:
                    heartbeat("worker")
                    next_pulse=time.monotonic()+30
                claim=claim_job()
                if claim:
                    try:
                        execute_claim(claim)
                    except DatabaseError:
                        fail_claim(claim)
                        self.stderr.write("Internal maintenance DB operation failed")
            except DatabaseError:
                # An uncertain DB generation is reclaimed only after lease expiry.
                self.stderr.write("Database temporarily unavailable")
                if options["once"]: raise
                time.sleep(2)
            if options["once"]: break
            if not claim: time.sleep(1)

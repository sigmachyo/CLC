from apps.core.system import heartbeat
from django.core.management.base import BaseCommand
from apps.core.jobs import require_worker_database, schedule_auth_cleanup

class Command(BaseCommand):
    help="Schedule one deterministic hourly maintenance job; invoke from a separate scheduler."
    def handle(self,*args,**options):
        require_worker_database()
        schedule_auth_cleanup()
        heartbeat("scheduler")
        self.stdout.write("Scheduler tick completed")

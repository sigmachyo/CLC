"""A small output allowlist for Django diagnostics, including exceptions."""
from datetime import datetime,timezone
import json
import logging
from uuid import UUID,uuid4


class Correlation:
    def __init__(self,get_response):
        self.get_response=get_response

    def __call__(self,request):
        request.operation_id=uuid4()
        response=self.get_response(request)
        response["X-Request-ID"]=str(request.operation_id)
        return response


class DiagnosticFormatter(logging.Formatter):
    def format(self,record):
        request=getattr(record,"request",None)
        operation=getattr(request,"operation_id",None)
        status=getattr(record,"status_code",None)
        # Never pass request, format arguments, raw message, stack or exception text to output.
        source="framework"
        if record.name.startswith("django.security"):
            source="security"
        elif record.name.startswith("django.db"):
            source="database"
        elif record.name in {"django.request","django.server"}:
            source="http"
        entry={
            "at":datetime.fromtimestamp(record.created,timezone.utc).isoformat(timespec="milliseconds"),
            "source":source,
            "severity":{30:"warning",40:"error",50:"critical"}.get(record.levelno,"info"),
        }
        if isinstance(operation,UUID):
            entry["request_id"]=str(operation)
        if isinstance(status,int) and 100<=status<=599:
            entry["status"]=status
        if record.exc_info and record.exc_info[0]:
            entry["error_kind"]="exception"
        return json.dumps(entry,separators=(",",":"))

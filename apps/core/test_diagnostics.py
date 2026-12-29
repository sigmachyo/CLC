import io
import json
import logging
from uuid import UUID,uuid4

from django.test import TestCase,Client
from .diagnostics import DiagnosticFormatter


class LogPolicyTests(TestCase):
    def test_strict_formatter(self):
        sink=io.StringIO()
        handler=logging.StreamHandler(sink)
        handler.setFormatter(DiagnosticFormatter())
        logger=logging.Logger("django.db.backends")
        logger.addHandler(handler)
        try:
            raise ValueError("internal detail: demo@example.invalid")
        except ValueError:
            logger.exception("SQL parameters %s","test-only-value",stack_info=True)
        payload=json.loads(sink.getvalue())
        self.assertEqual(set(payload),{"at","source","severity","error_kind"})
        self.assertEqual(payload["source"],"database")
        self.assertNotIn("demo@example.invalid",sink.getvalue())
        self.assertNotIn("test-only-value",sink.getvalue())

    def test_private_redirect_and_error(self):
        trace=str(uuid4())
        path=f"/tickets/{trace}/?q=private-test-marker"
        client=Client()
        log=logging.getLogger("django.request")
        self.assertFalse(log.propagate)
        handler=log.handlers[0]
        self.assertIsInstance(handler.formatter,DiagnosticFormatter)
        sink=io.StringIO()
        previous=handler.setStream(sink)
        try:
            response=client.get(path,secure=True,HTTP_X_REQUEST_ID=trace,
                HTTP_AUTHORIZATION="Bearer private-auth-marker")
        finally:
            handler.setStream(previous)
        self.assertEqual(response.status_code,404)
        self.assertEqual(response["Cache-Control"],"no-store")
        self.assertEqual(response["X-Robots-Tag"],"noindex, nofollow")
        data=json.loads(sink.getvalue())
        self.assertEqual(data["status"],404)
        self.assertEqual(UUID(data["request_id"]).version,4)
        self.assertEqual(data["request_id"],response["X-Request-ID"])
        for sensitive in (trace,"private-test-marker","private-auth-marker","tickets"):
            self.assertNotIn(sensitive,sink.getvalue())

    def test_liveness(self):
        a=self.client.get("/livez/")
        b=self.client.get("/livez/")
        self.assertNotEqual(a["X-Request-ID"],b["X-Request-ID"])

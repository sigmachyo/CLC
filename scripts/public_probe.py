"""Small fixed public SSR baseline on an ephemeral local Gunicorn socket."""
import asyncio
import math
import os
import subprocess
import tempfile
import time
from pathlib import Path

from django.db import connection
from django.test import TransactionTestCase
from django.utils import timezone

from apps.events.services import create_one_off


async def probe(path):
    routes=("/", "/events/", "/events/probe/", "/live/")
    timings={url:[] for url in routes}
    start=time.monotonic()

    async def visit(i):
        url=routes[i%len(routes)]
        due=start+i/20
        await asyncio.sleep(max(0,due-time.monotonic()))
        sent=time.monotonic()
        reader,writer=await asyncio.open_unix_connection(path)
        try:
            writer.write(f"GET {url} HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n".encode())
            await writer.drain()
            header=await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"),5)
            first=time.monotonic()
            body=await asyncio.wait_for(reader.read(),5)
            end=time.monotonic()
            if b" 200 " not in header.splitlines()[0] or b"<h1" not in body:
                raise RuntimeError(f"Unexpected SSR response {url} {header.splitlines()[0]!r}")
            timings[url].append((sent-due,first-sent,end-sent,len(body)))
        finally:
            writer.close()
            await writer.wait_closed()

    await asyncio.gather(*(visit(i) for i in range(200)))
    print(f"elapsed={time.monotonic()-start:.3f}s")
    for url,rows in timings.items():
        def percentile(column,q):
            return round(1000*sorted(row[column] for row in rows)[math.ceil(len(rows)*q)-1],1)
        print(url,len(rows),"ms lag_max ttfb95 full50/95/99 bytes",
            percentile(0,1),percentile(1,.95),*[percentile(2,q) for q in (.5,.95,.99)],sum(x[3] for x in rows))


class PublicProbe(TransactionTestCase):
    scenario=staticmethod(probe)
    def prepare(self, root, env):
        pass

    def test_baseline(self):
        db=connection.settings_dict
        self.assertEqual(connection.vendor,"postgresql")
        self.assertTrue(db["NAME"].startswith("test_") and db["HOST"].startswith("/tmp/"))
        now=timezone.now()
        create_one_off(slug="probe",title="Тест",status="published",starts_at=now+timezone.timedelta(days=1),
            ends_at=now+timezone.timedelta(days=2))
        with tempfile.TemporaryDirectory(dir="/tmp") as directory:
            path=Path(directory)/"probe.sock"
            env=dict(PATH=os.environ["PATH"],DJANGO_SETTINGS_MODULE="kclc.settings.development",
                DB_HOST=db["HOST"],DB_USER=db["USER"],DB_PASSWORD="unused",DB_NAME=db["NAME"],DB_PORT=db["PORT"])
            self.prepare(Path(directory),env)
            server=subprocess.Popen(["gunicorn","--bind",f"unix:{path}","--workers","2","--preload",
                "--log-level","warning","kclc.wsgi:application"],env=env)
            try:
                for _ in range(100):
                    if path.exists():
                        break
                    time.sleep(.05)
                asyncio.run(self.scenario(path))
            finally:
                server.terminate()
                server.wait(timeout=15)

"""Loopback-free Unix socket probe. Run separately against disposable PostgreSQL."""
import asyncio
from hashlib import sha256
from io import BytesIO
import math
from pathlib import Path
import random
import time
from uuid import uuid4

from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from apps.content.covers import process
from apps.content.models import Announcement, EditorialImage
from apps.events.models import Event
from scripts import public_probe


class CoverProbe(public_probe.PublicProbe):
    def prepare(self, root, env):
        env.update(DJANGO_SETTINGS_MODULE="scripts.cover_probe_settings", PROBE_ROOT=str(root))
        stream = BytesIO()
        pixels = random.Random(61).randbytes(1280*720*3)
        Image.frombytes("RGB",(1280,720),pixels).save(stream,"PNG")
        size, data = process(SimpleUploadedFile("test.png",stream.getvalue(),"image/png"))
        self.digest = sha256(data).hexdigest()
        cover = EditorialImage.objects.create(width=size[0],height=size[1],size=len(data),
            digest=self.digest,creator=uuid4(),alt="Тест",rights_ref="TEST")
        (root/(cover.file_key.hex+".jpg")).write_bytes(data)
        Event.objects.filter(slug="probe").update(cover=cover)
        now = timezone.now()
        Announcement.objects.create(slug="image",kind="information",status="published",title="Тест",
            show_from=now,show_until=now+timezone.timedelta(hours=1),cover=cover)
        self.routes = ["/","/events/probe/",reverse("cover_public",args=["image",cover.public_id]),
                       reverse("event_cover_public",args=["probe",cover.public_id])]

    async def scenario(self, path):
        samples = {url:[] for url in self.routes}
        async def worker(offset):
            for i in range(32):
                route = (offset+i)%4
                url = self.routes[route]
                start = time.monotonic()
                reader, writer = await asyncio.open_unix_connection(path)
                try:
                    writer.write(f"GET {url} HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n".encode())
                    await writer.drain()
                    header = await reader.readuntil(b"\r\n\r\n")
                    body = await reader.read()
                    elapsed = time.monotonic()-start
                    self.assertIn(b" 200 ",header.splitlines()[0])
                    self.assertIn(b"no-store",header.lower())
                    if route < 2:
                        self.assertIn(self.routes[route+2].encode(),body)
                    else:
                        self.assertIn(b"image/jpeg",header.lower())
                        self.assertEqual(sha256(body).hexdigest(),self.digest)
                    samples[url].append((elapsed,len(body)))
                finally:
                    writer.close()
                    await writer.wait_closed()
        start = time.monotonic()
        await asyncio.wait_for(asyncio.gather(*(worker(i) for i in range(8))),60)
        print(f"elapsed={time.monotonic()-start:.3f}s")
        for name,rows in zip(("home","event","notice_image","event_image"),samples.values()):
            self.assertEqual(len(rows),64)
            print(name,len(rows),"p95_ms",round(1000*sorted(rows)[math.ceil(.95*len(rows))-1][0],2),
                  "bytes_per_response",rows[0][1])

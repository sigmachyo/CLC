"""Fixed-rate anonymous two-page journeys. Private disposable Gunicorn fixture only."""
import asyncio
import math
import time
from collections import Counter

from . import public_probe

USERS=10000
INTERVAL=150
ROUTES=("/", "/events/", "/events/probe/", "/live/")


async def journey_probe(path):
    start=time.monotonic()+1
    timings={url:[] for url in ROUTES}
    errors=Counter()
    peak=busy=first_pages=complete=0
    abort=asyncio.Event()

    async def get(url,due):
        nonlocal busy,peak
        if busy>=64:
            errors["inflight_limit"]+=1
            abort.set()
            return False
        busy+=1
        peak=max(busy,peak)
        sent=time.monotonic()
        writer=None
        try:
            async with asyncio.timeout(5):
                reader,writer=await asyncio.open_unix_connection(path)
                writer.write(f"GET {url} HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n".encode())
                await writer.drain()
                headers=await reader.readuntil(b"\r\n\r\n")
                first=time.monotonic()
                body=await reader.read()
                end=time.monotonic()
                if b" 200 " not in headers.splitlines()[0] or b"<h1" not in body or b"</html>" not in body:
                    errors["status_or_content"]+=1
                    return False
                timings[url].append((sent-due,first-sent,end-sent,end-due,len(body)))
                return True
        except (OSError,TimeoutError,asyncio.IncompleteReadError) as error:
            errors[type(error).__name__]+=1
            return False
        finally:
            busy-=1
            if writer:
                writer.close()
            if sum(errors.values())>=10:
                abort.set()

    async def journey(i):
        nonlocal first_pages,complete
        for step in (0,1):
            due=start+i*INTERVAL/USERS+step*INTERVAL
            await asyncio.sleep(max(0,due-time.monotonic()))
            if abort.is_set():
                return
            if not await get(ROUTES[(i+step)%len(ROUTES)],due):
                return
            if step==0:
                first_pages+=1
            else:
                complete+=1

    tasks=[asyncio.create_task(journey(i)) for i in range(USERS)]
    while not all(task.done() for task in tasks):
        if abort.is_set():
            for task in tasks:
                if not task.done():
                    task.cancel()
            break
        await asyncio.sleep(1)
        if int(time.monotonic()-start)%30==0:
            print("elapsed",int(time.monotonic()-start),"first",first_pages,"complete",complete,"peak",peak,flush=True)
    results=await asyncio.gather(*tasks,return_exceptions=True)
    elapsed=time.monotonic()-start
    print("seconds",round(elapsed,2),"first",first_pages,"complete",complete,"peak",peak,"errors",dict(errors))
    for url,rows in timings.items():
        if rows:
            def ms(column,q):
                return round(1000*sorted(row[column] for row in rows)[math.ceil(len(rows)*q)-1],1)
            print(url,len(rows),"lag99 ttfb95 full50/95/99 due99 bytes",ms(0,.99),ms(1,.95),
                *[ms(2,q) for q in (.5,.95,.99)],ms(3,.99),sum(row[4] for row in rows))
    for result in results:
        if isinstance(result,Exception):
            raise result
    if errors or complete!=USERS:
        raise AssertionError("Public profile incomplete")


class AnonymousJourneys(public_probe.PublicProbe):
    scenario=staticmethod(journey_probe)

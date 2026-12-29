"""Disposable PostgreSQL PITR drill. Never connects to an existing cluster."""
import os
import pwd
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path


def drill(root):
    files=root/"files"
    snapshot=root/"snapshot"
    restored=root/"restored"
    source=root/"primary"
    target=root/"backup"
    wal=root/"archive"
    wal.mkdir()
    user=pwd.getpwuid(os.getuid()).pw_name
    env=dict(PATH=os.environ["PATH"],LANG="C",PGHOST=str(root),PGUSER=user,
             PGDATABASE="postgres",DB_HOST=str(root),DB_USER=user,DB_NAME="postgres",
             DB_PASSWORD="unused",DJANGO_SETTINGS_MODULE="kclc.settings.development")

    def run(*cmd):
        return subprocess.run(cmd,env=env,check=True,timeout=90,stdout=subprocess.PIPE,
            cwd=Path(__file__).resolve().parents[1],text=True).stdout.strip()

    def sql(statement):
        return run("psql","-XAt","-v","ON_ERROR_STOP=1","-c",statement)

    def manage(*args):
        return run(sys.executable,"manage.py",*args)

    def start(data):
        run("pg_ctl","-D",data,"-l",root/"postgres.log","-w","start")

    def stop(data):
        run("pg_ctl","-D",data,"-m","fast","-w","stop")

    run("initdb","-D",source,"--auth-local=peer","--auth-host=reject","-E","UTF8","--data-checksums")
    with (source/"postgresql.conf").open("a") as f:
        f.write(f"""
listen_addresses=''
unix_socket_directories='{root}'
archive_mode=on
archive_command='test ! -f {wal}/%f && cp %p {wal}/%f'
""")
    start(source)
    try:
        manage("migrate","--noinput")
        count=sql("select count(*) from django_migrations")
        run("pg_basebackup","-D",target,"-X","stream","-c","fast")
        run("pg_verifybackup",target)
        marker=target/"PG_VERSION"
        original=marker.read_bytes()
        marker.write_bytes(b"X"+original[1:])
        try:
            run("pg_verifybackup",target)
        except subprocess.CalledProcessError:
            pass
        else:
            raise RuntimeError("corruption missed")
        marker.write_bytes(original)
        run("pg_verifybackup",target)
        manage("shell","-c","""from apps.events.services import create_one_off
from django.utils import timezone
now=timezone.now()
create_one_off(slug='drill',title='Drill',starts_at=now,ends_at=now+timezone.timedelta(days=1))""")
        # Two synthetic files at the recovery point, then a later rights withdrawal.
        setup = """from apps.content.models import EditorialImage
from apps.content.covers import readable, path
from django.conf import settings
from django.utils import timezone
from pathlib import Path
from uuid import uuid4
from hashlib import sha256
from io import BytesIO
from PIL import Image
"""
        manage("shell","-c",setup+f"""
settings.EDITORIAL_STORAGE=Path({str(files)!r})
settings.EDITORIAL_STORAGE.mkdir()
for name in ['valid','revoked']:
    out=BytesIO()
    Image.new('RGB',(16,12),'orange').save(out,'JPEG')
    data=out.getvalue()
    image=EditorialImage.objects.create(creator=uuid4(),size=len(data),width=16,height=12,
        digest=sha256(data).hexdigest(),alt=name,rights_ref='OWN')
    path(image).write_bytes(data)
""")
        shutil.copytree(files,snapshot)
        sql("select pg_create_restore_point('kclc_drill')")
        sql("update content_editorialimage set withdrawn_at=now(), withdrawn_by=creator where alt='revoked'")
        withdrawals=sql("select public_id,withdrawn_at,withdrawn_by from content_editorialimage where withdrawn_at is not null")
        if not withdrawals:
            raise RuntimeError("no withdrawal to replay")
        sql("update events_event set title='After'")
        if sql("select title from events_event where slug='drill'")!="After":
            raise RuntimeError("missing post-target write")
        segment=sql("select pg_walfile_name(pg_switch_wal())")
        for _ in range(150):
            if sql(f"select exists(select from pg_stat_archiver where last_archived_wal >= '{segment}')")=="t":
                break
            time.sleep(.1)
        else:
            raise RuntimeError("archive timeout")
    finally:
        stop(source)
    start_time=time.monotonic()
    with (target/"postgresql.conf").open("a") as f:
        f.write(f"""
archive_mode=off
restore_command='cp {wal}/%f %p'
recovery_target_name='kclc_drill'
recovery_target_action='promote'
""")
    (target/"recovery.signal").touch()
    start(target)
    try:
        for _ in range(100):
            if sql("select pg_is_in_recovery()")=="f":
                break
            time.sleep(.1)
        else:
            raise RuntimeError("recovery timeout")
        if sql("select title from events_event where slug='drill'")!="Drill":
            raise RuntimeError("target mismatch")
        if sql("select count(*) from django_migrations")!=count:
            raise RuntimeError("migration mismatch")
        shutil.copytree(snapshot,restored)
        manage("shell","-c",setup+f"""
settings.EDITORIAL_STORAGE=Path({str(restored)!r})
images=EditorialImage.objects.all()
if images.count()!=2 or not all(readable(i) for i in images):
    raise RuntimeError('snapshot mismatch')
valid=images.get(alt='valid')
file=path(valid)
original=file.read_bytes()
file.write_bytes(b'X'+original[1:])
if readable(valid):
    raise RuntimeError('corruption missed')
file.write_bytes(original)
for entry in {withdrawals!r}.splitlines():
    uid,stamp,actor=entry.split('|')
    if images.filter(public_id=uid,withdrawn_at=None).update(withdrawn_at=stamp,withdrawn_by=actor)!=1:
        raise RuntimeError('rights replay mismatch')
if readable(images.get(alt='revoked')) or not readable(valid):
    raise RuntimeError('wrong restored access')
""")
        manage("migrate","--check")
        manage("check")
        print(f"verified images=2 withdrawals=1 migrations={count} restore_and_checks={time.monotonic()-start_time:.3f}s")
    finally:
        stop(target)


if __name__=="__main__":
    with tempfile.TemporaryDirectory(dir="/tmp",prefix="kclc-drill-") as directory:
        drill(Path(directory))

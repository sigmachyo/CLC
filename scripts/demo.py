"""Run a single meeting rehearsal on a disposable private Unix socket."""
import argparse
import os
from pathlib import Path
import pwd
import subprocess
import sys
import tempfile


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--interactive", action="store_true")
    parser.add_argument("--shots", type=Path)
    args = parser.parse_args()
    env = {k: os.environ[k] for k in ("PATH","DISPLAY","XAUTHORITY","CHROMIUM_PATH","LANG") if k in os.environ}
    with tempfile.TemporaryDirectory(dir="/tmp") as root:
        env.update(HOME=root, DB_HOST=root, DB_NAME="postgres", DB_PASSWORD="unused",
                   DB_USER=pwd.getpwuid(os.getuid()).pw_name, LANG="C.UTF-8")
        if args.interactive:
            env["DEMO_INTERACTIVE"]="1"
        if args.shots:
            args.shots.mkdir(parents=True, exist_ok=False)
            env["DEMO_SHOTS"]=str(args.shots.resolve())
        def run(*cmd):
            subprocess.run(cmd, check=True, env=env, cwd=Path(__file__).resolve().parents[1])
        data=root+"/db"
        run("initdb","-D",data,"--auth-local=peer","--auth-host=reject","-E","UTF8")
        run("pg_ctl","-D",data,"-l",root+"/pg.log","-o",f"-k {root} -h ''","-w","start")
        try:
            run(sys.executable,"manage.py","test","scripts.conference_demo","--noinput")
        finally:
            run("pg_ctl","-D",data,"-m","fast","-w","stop")


if __name__=="__main__":
    main()

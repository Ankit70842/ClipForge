"""Bounded independent recovery; closing the UI does not terminate production."""
import subprocess
import sys
import time
from filelock import FileLock,Timeout
from app import config,db

def main():
    db.init()
    try:
        with FileLock(str(config.DATA/'supervisor.lock'),timeout=0):
            for attempt in range(3):
                worker=subprocess.Popen([sys.executable,'-m','app.worker'],cwd=config.ROOT,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
                # Bounded stall detection uses a six-hour stage ceiling; normal heartbeats are visible in the UI.
                while worker.poll() is None:
                    with db.connect() as c:
                        running=c.execute("SELECT min(available) FROM jobs WHERE status='running'").fetchone()[0]
                    if running and time.time()-running>10800:
                        db.event('A processing job exceeded three hours; restarting from checkpoints.','attention')
                        if sys.platform=='win32':subprocess.run(['taskkill','/PID',str(worker.pid),'/T','/F'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
                        else:worker.terminate()
                        worker.wait(timeout=15);break
                    time.sleep(5)
                if worker.returncode==0:return
                db.event(f'Worker exited; recovery attempt {attempt+1} of 3.','attention')
                time.sleep(5)
            db.event('Worker stopped after bounded recovery. Restart Clips after reviewing local worker.log.','attention')
    except Timeout:return

if __name__=='__main__':main()

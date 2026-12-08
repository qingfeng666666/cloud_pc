"""A single current-day host log; no dated backups or archive files."""
import logging
import os
from pathlib import Path
import sys
import time


class TodayOnlyFileHandler(logging.FileHandler):
    def __init__(self, filename, clock=None):
        self.clock = clock or time.time
        path = Path(filename)
        path.parent.mkdir(parents=True, exist_ok=True)
        today = time.strftime('%Y-%m-%d', time.localtime(self.clock()))
        previous = ''
        if path.exists():
            with path.open('r', encoding='utf-8', errors='replace') as source:
                previous = source.readline(512)[:10]
        self.day = today
        # Unknown legacy format is reset once; subsequent same-day starts append.
        if previous != today:
            with path.open('w', encoding='utf-8'):
                pass
        super().__init__(path, mode='a', encoding='utf-8')

    def emit(self, record):
        day = time.strftime('%Y-%m-%d', time.localtime(self.clock()))
        if day != self.day:
            if self.stream:
                self.stream.close()
            with open(self.baseFilename, 'w', encoding='utf-8'):
                pass
            self.stream = self._open()
            self.day = day
        # A thread can obtain the handler lock after midnight with an older
        # record. Never roll back and erase today's records in that case.
        if time.strftime('%Y-%m-%d', time.localtime(record.created)) != day:
            return
        super().emit(record)


def configure(level, filename):
    handler = TodayOnlyFileHandler(filename)
    formatter = logging.Formatter('%(asctime)s [%(levelname)s] %(name)s: %(message)s',
                                  datefmt='%Y-%m-%d %H:%M:%S')
    handler.setFormatter(formatter)
    root = logging.getLogger()
    for old in list(root.handlers):
        root.removeHandler(old)
        old.close()
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
    root.addHandler(handler)
    # Desktop scripts already redirect stderr to this same file: do not write
    # every record twice. A real terminal/journal still gets console output.
    same_file = False
    if sys.stderr is not None:
        try:
            target = os.stat(filename)
            stream = os.fstat(sys.stderr.fileno())
            same_file = (target.st_dev, target.st_ino) == (stream.st_dev, stream.st_ino)
        except (AttributeError, OSError, ValueError):
            pass
        if not same_file:
            console = logging.StreamHandler()
            console.setFormatter(formatter)
            root.addHandler(console)
    logging.getLogger('host').info('host_log path=%s retention=today_only', filename)

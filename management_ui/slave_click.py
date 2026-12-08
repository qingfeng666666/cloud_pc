"""First click connects immediately; second click opens without resending."""
import time


class SlaveClick:
    def __init__(self, interval=.5, clock=time.monotonic):
        self.interval, self.clock = interval, clock
        self.reset()

    def reset(self):
        self.key, self.at = None, None

    def click(self, key):
        now = self.clock()
        if key == self.key and self.at is not None and 0 <= now-self.at <= self.interval:
            self.reset()
            return 'open'
        self.key, self.at = key, now
        return 'connect'

"""Offscreen protocol example. BGRA frames on stdout, input JSON lines on stdin."""
import argparse
import json
import sys
import threading
import time


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--width', type=int, default=640)
    parser.add_argument('--height', type=int, default=360)
    parser.add_argument('--fps', type=int, default=30)
    args = parser.parse_args()
    if not 16 <= args.width <= 8192 or not 16 <= args.height <= 8192 or not 1 <= args.fps <= 120:
        parser.error('Invalid frame size or rate')
    if sys.platform == 'win32':
        import msvcrt
        import os
        msvcrt.setmode(sys.stdout.fileno(), os.O_BINARY)
    state = {'x': .5, 'y': .5, 'pressed': False}
    lock = threading.Lock()

    def inputs():
        for line in sys.stdin:
            try:
                body = json.loads(line)
                with lock:
                    for event in body.get('events', []):
                        if event.get('type') == 'move':
                            state['x'] = max(0, min(1, float(event['x'])))
                            state['y'] = max(0, min(1, float(event['y'])))
                        elif event.get('type') == 'button':
                            state['pressed'] = event.get('down') is True
                        elif event.get('type') == 'release':
                            state['pressed'] = False
            except (ValueError, KeyError, TypeError):
                continue

    threading.Thread(target=inputs, daemon=True).start()
    background = bytes([45, 30, 18, 255]) * args.width * args.height
    deadline = time.monotonic()
    while True:
        frame = bytearray(background)
        with lock:
            x, y = int(state['x'] * (args.width-1)), int(state['y'] * (args.height-1))
            color = bytes([40, 100, 240, 255]) if state['pressed'] else bytes([210, 170, 60, 255])
        for row in range(max(0, y-12), min(args.height, y+13)):
            left, right = max(0, x-12), min(args.width, x+13)
            offset = (row*args.width+left)*4
            frame[offset:offset+(right-left)*4] = color*(right-left)
        sys.stdout.buffer.write(frame)
        sys.stdout.buffer.flush()
        deadline = max(deadline+1/args.fps, time.monotonic())
        time.sleep(max(0, deadline-time.monotonic()))


if __name__ == '__main__':
    try:
        main()
    except (BrokenPipeError, OSError):
        pass

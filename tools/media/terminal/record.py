"""Record real commands into an asciinema cast (v2), for the GIFs make-real.sh renders with agg.

    python tools/media/terminal/record.py <steps.json> <out.cast> [cols rows]

steps.json is a list of {"show": "<the command line as it is printed>", "run": ["argv", ...], "title": "..."}.
For each step this prints "$ " and the command at once, runs it, and writes every byte the command prints, with the
time it arrived. Nothing is typed out, replayed or edited: what the GIF shows after each "$" line is the command's
own output. A step whose "run" starts with ["docker", "exec", "-t", ...] gets a terminal inside the container, so
progress bars draw as they do for a person. Standard library only.
"""
import codecs
import json
import subprocess
import sys
import threading
import time

steps = json.loads(open(sys.argv[1], encoding="utf-8").read())
out_path = sys.argv[2]
cols, rows = (int(sys.argv[3]), int(sys.argv[4])) if len(sys.argv) > 4 else (100, 28)
events: list[list] = []
lock = threading.Lock()
t0 = time.monotonic()


def emit(text: str) -> None:
    if text:
        with lock:
            events.append([round(time.monotonic() - t0, 4), "o", text])


def pump(stream, tty: bool) -> None:
    dec = codecs.getincrementaldecoder("utf-8")("replace")
    while True:
        chunk = stream.read1(4096)
        if not chunk:
            break
        text = dec.decode(chunk)
        emit(text if tty else text.replace("\r\n", "\n").replace("\n", "\r\n"))


for i, step in enumerate(steps):
    if step.get("title"):
        emit(f"\x1b]0;{step['title']}\x07")
    emit(f"\x1b[32m$\x1b[0m {step['show']}\r\n")
    time.sleep(0.6)                                     # a moment to read the command before its output starts
    tty = step["run"][:3] == ["docker", "exec", "-t"]
    proc = subprocess.Popen(step["run"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            cwd=step.get("cwd"))
    pump(proc.stdout, tty)
    code = proc.wait()
    print(f"step {i + 1}: exit {code}: {step['show'][:70]}", file=sys.stderr)
    if code != 0 and not step.get("may_fail"):
        sys.exit(f"step {i + 1} failed; nothing was written")
    time.sleep(step.get("pause", 1.2))
emit("\x1b[32m$\x1b[0m ")
with open(out_path, "w", encoding="utf-8", newline="\n") as f:
    f.write(json.dumps({"version": 2, "width": cols, "height": rows, "timestamp": int(time.time()),
                        "env": {"TERM": "xterm-256color", "SHELL": "/bin/sh"}}) + "\n")
    for e in events:
        f.write(json.dumps(e, ensure_ascii=False) + "\n")
print(f"wrote {out_path}: {len(events)} events, {events[-1][0]:.1f}s", file=sys.stderr)

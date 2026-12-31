"""Run a command that leaves pages in /tmp/pages, take a picture of each whole page and find where two pictures differ.

page_view.py BROWSER COMMAND... runs on its own, in a process without network. It writes `/tmp/.pictures/PAGE WIDTH.png`
and prints what the browser reports about each page, as JSON.
"""
import base64
import difflib
import functools
import http.server
import json
import os
import struct
import subprocess
import sys
import threading
import time
import zlib
from concurrent.futures import ThreadPoolExecutor
from itertools import takewhile
from pathlib import Path

WIDTHS, HEIGHT, LONGEST, PAGES = (500, 1024, 1440), 1400, 16_000, 4
AROUND = 120  # unchanged rows shown above and below a change
SHADE, NOISE = 2, 4000  # nobody sees a color two steps of 255 off, or a few pixels that the browser draws differently each time
# What the page does by itself is over, its pictures and fonts are there and nothing moves.
_SETTLED = """(async () => {
  const start = performance.now();
  let last = start;
  // An animation that never ends keeps writing styles. The pictures tell whether it still moves.
  new MutationObserver(all => { if (all.some(one => one.attributeName !== 'style')) last = performance.now() }).observe(document, {subtree: true, childList: true, attributes: true, characterData: true});
  while (performance.now() - last < 500 && performance.now() - start < 5000) await new Promise(done => setTimeout(done, 50));
  await Promise.allSettled([document.fonts.ready, ...[...document.images].map(image => { image.loading = 'eager'; return image.decode() })]);
  document.getAnimations().forEach(moving => { try { moving.finish() } catch { moving.cancel() } });
})()"""


class _Site(http.server.SimpleHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/favicon.ico" and not Path(self.directory, "favicon.ico").exists():
            self.send_response(204)  # the browser asks for it by itself
            return self.end_headers()
        super().do_GET()


class _Browser:
    """A browser driven through its debugging pipe."""

    def __init__(self, program: str, name: str):
        (reads, self.commands), (answers, writes) = os.pipe(), os.pipe()
        subprocess.Popen(
            ["bash", "-c", f'exec "$@" 3<&{reads} 4>&{writes}', "-", program, "--headless=new", "--no-sandbox", "--disable-gpu",
             "--hide-scrollbars", "--force-prefers-reduced-motion", f"--user-data-dir=/tmp/.browser-{name}", "--remote-debugging-pipe"],
            pass_fds=(reads, writes), stderr=subprocess.DEVNULL)
        os.close(reads)
        os.close(writes)
        self.messages, self.count, self.session, self.events = self._read(answers), 0, {}, []

    def _read(self, answers: int):
        rest = b""
        while data := os.read(answers, 1 << 20):
            *whole, rest = (rest + data).split(b"\0")
            yield from map(json.loads, whole)
        raise SystemExit("the browser ended")

    def call(self, method: str, **params) -> dict:
        self.count += 1
        os.write(self.commands, json.dumps({"id": self.count, "method": method, "params": params, **self.session}).encode() + b"\0")
        for message in self.messages:
            if message.get("id") == self.count:
                if "error" in message:
                    raise SystemExit(f"{method}: {message['error']}")
                return message["result"]
            self.events.append(message)

    def picture(self, address: str, width: int) -> tuple[bytes, bool]:
        """The whole page, and whether it never stops moving."""
        self.session = {}
        tab = self.call("Target.createTarget", url="about:blank")["targetId"]
        self.session = {"sessionId": self.call("Target.attachToTarget", targetId=tab, flatten=True)["sessionId"]}
        for domain in ("Page", "Runtime", "Log"):
            self.call(f"{domain}.enable")
        self.call("Page.setLifecycleEventsEnabled", enabled=True)
        self.call("Emulation.setDeviceMetricsOverride", width=width, height=HEIGHT, deviceScaleFactor=1, mobile=False)
        self.events.clear()
        opened = self.call("Page.navigate", url=address)
        if "errorText" in opened:
            raise SystemExit(f"{address}: {opened['errorText']}")
        loaded = {"name": "load", "loaderId": opened["loaderId"]}  # the tab's empty first page loads too
        while all(loaded.items() - event.get("params", {}).items() for event in self.events if event.get("method") == "Page.lifecycleEvent"):
            self.events.append(next(self.messages))
        self.call("Runtime.evaluate", expression=_SETTLED, awaitPromise=True)
        height = min(int(self.call("Page.getLayoutMetrics")["cssContentSize"]["height"]), LONGEST)
        last = b""
        for _ in range(6):
            shot = base64.b64decode(self.call("Page.captureScreenshot", format="png", captureBeyondViewport=True, optimizeForSpeed=True,
                                              clip={"x": 0, "y": 0, "width": width, "height": height, "scale": 1})["data"])
            if last and (shot == last or not _different(rows(last), rows(shot))):
                return shot, False
            last = shot
            time.sleep(.2)
        return shot, True

    def reports(self) -> list[str]:
        """Errors of the page and what it could not load."""
        found = []
        for event in self.events:
            params = event.get("params", {})
            if event.get("method") == "Runtime.exceptionThrown":
                details = params["exceptionDetails"]
                found.append(details.get("exception", {}).get("description") or details["text"])
            elif event.get("method") == "Runtime.consoleAPICalled" and params["type"] == "error":
                found.append(" ".join(str(part.get("value", part.get("description", ""))) for part in params["args"]))
            elif (event.get("method") == "Log.entryAdded" and params["entry"]["level"] == "error"
                  and "ERR_INTERNET_DISCONNECTED" not in params["entry"]["text"]):  # there is no network here
                found.append(f"{params['entry']['text']} {params['entry'].get('url', '')}")
        return found


def rows(picture: bytes) -> list[bytes]:
    """The pixels of each row of a PNG file, as the browser writes it for speed or as `png` does."""
    at, data, shape = 8, b"", ()
    while at < len(picture):
        size, kind = struct.unpack(">I4s", picture[at:at + 8])
        body = picture[at + 8:at + 8 + size]
        shape, data, at = struct.unpack(">IIBBBBB", body) if kind == b"IHDR" else shape, data + body * (kind == b"IDAT"), at + 12 + size
    width, _, *form = shape
    if form not in ([8, 6, 0, 0, 0], [8, 2, 0, 0, 0]):
        raise ValueError(f"a picture has the unknown form {form}")
    raw, size, found, above = zlib.decompress(data), width * (4 if form[1] == 6 else 3), [], 0
    low, high = (int.from_bytes(bytes([bits]) * size, "big") for bits in (0x7f, 0x80))
    for start in range(0, len(raw), size + 1):
        row = raw[start + 1:start + 1 + size]
        if raw[start] == 2:  # each byte is what to add to the one above it
            more = int.from_bytes(row, "big")
            above = (above & low) + (more & low) ^ (above ^ more) & high
            row = above.to_bytes(size, "big")
        elif raw[start]:
            raise ValueError(f"a picture has the unknown filter {raw[start]}")
        else:
            above = int.from_bytes(row, "big")
        if form[1] == 2:  # without the byte for transparency
            row, solid = bytearray(b"\xff") * (width * 4), row
            for color in range(3):
                row[color::4] = solid[color::3]
            row = bytes(row)
        found.append(row)
    return found


def png(width: int, pixels: list[bytes]) -> bytes:
    parts = ((b"IHDR", struct.pack(">IIBBBBB", width, len(pixels), 8, 6, 0, 0, 0)),
             (b"IDAT", zlib.compress(b"".join(b"\0" + row for row in pixels))), (b"IEND", b""))
    return b"\x89PNG\r\n\x1a\n" + b"".join(
        struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body)) for kind, body in parts)


def _different(old: list[bytes], new: list[bytes]) -> list[tuple[int, int, int, int]]:
    """The blocks of rows of two pictures that visibly differ. Rows that only moved do not."""
    top = sum(1 for _ in takewhile(lambda pair: pair[0] == pair[1], zip(old, new)))
    end = sum(1 for _ in takewhile(lambda pair: pair[0] == pair[1], zip(reversed(old[top:]), reversed(new[top:]))))
    blocks = difflib.SequenceMatcher(None, old[top:len(old) - end], new[top:len(new) - end]).get_opcodes()
    return [(a + top, b + top, c + top, d + top) for kind, a, b, c, d in blocks if kind != "equal" and (
        b - a != d - c or _visible(old[a + top:b + top], new[c + top:d + top]))]


def _visible(old: list[bytes], new: list[bytes]) -> bool:
    seen = 0
    for row, other in zip(old, new):
        seen += sum(step for step in (abs(m - n) for m, n in zip(row, other)) if step > SHADE)
        if seen > NOISE:
            return True
    return False


def changes(before: bytes, after: bytes) -> list[tuple[int, int, bytes, bytes]]:
    """Where two pictures of a page differ: from which row to which, and a picture of the start of it in each."""
    try:
        old, new = rows(before), rows(after)
    except (ValueError, zlib.error):  # not as this browser writes them, so both are shown whole
        return [(0, 0, before, after)] if before != after else []
    parts: list[list[int]] = []
    for a, b, c, d in _different(old, new):
        if parts and a - parts[-1][1] < 2 * AROUND:
            parts[-1][1::2] = b, d
        else:
            parts.append([a, b, c, d])
    width = len(new[0]) // 4
    found = []
    for a, b, c, d in parts:
        a, c = max(0, a - AROUND), max(0, c - AROUND)
        found.append((c, d, *(png(width, side[start:min(start + HEIGHT, stop + AROUND)]) for side, start, stop in ((old, a, b), (new, c, d)))))
    return found


def main(program: str, *command: str) -> None:
    if failed := subprocess.run(["env", *command], stdout=sys.stderr).returncode:
        raise SystemExit(failed)
    site, pictures = Path("/tmp/pages"), Path("/tmp/.pictures")
    pages = sorted(site.glob("*.html"))
    if not 0 < len(pages) <= PAGES:
        raise SystemExit(f"the command has to leave one to {PAGES} .html files in /tmp/pages and left {len(pages)}: "
                         + ", ".join(page.name for page in pages[:20]))
    pictures.mkdir()
    _Site.log_request = lambda *_: None  # it would bury the reason of a failure
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(_Site, directory=str(site)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    address, moving = f"http://127.0.0.1:{server.server_port}/", []

    def take(width: int) -> dict[str, list[str]]:
        browser, said = _Browser(program, str(width)), {}
        for page in pages:
            picture, moves = browser.picture(address + page.name, width)
            (pictures / f"{page.stem} {width}.png").write_bytes(picture)
            if moves:
                moving.append(f"{page.stem} {width}")
            said[page.stem] = [report.replace(address, "/").strip().partition("\n")[0][:300] for report in browser.reports()]
        browser.session = {}
        browser.call("Browser.close")
        return said

    with ThreadPoolExecutor(len(WIDTHS)) as pool:
        said = list(pool.map(take, WIDTHS))
    print(json.dumps([{page.stem: sorted({report for reports in said for report in reports[page.stem]}) for page in pages}, sorted(moving)]))


if __name__ == "__main__":
    main(*sys.argv[1:])

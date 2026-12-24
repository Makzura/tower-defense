"""Make the copy of jeu/ that is served over the network (the weevils pages preview).

WHY (2026-12-25). The game is ~220 classic <script> tags and ~71 MB of
JavaScript, most of it model tables. Opened from a file or on this PC that is
instant, but the pages server sends files as they are, uncompressed and with no
cache validator, so a browser on another machine downloads all 71 MB on every
visit before game.js can draw the title screen. Until then the frame is an
empty dark canvas -- which is what the owner saw from his Mac.

What this writes, from a clean jeu/ to OUT:
  - every file of jeu/ (the desktop launchers excepted), unchanged;
  - next to each script a gzip copy, `<name>.js.gz` (about 5x smaller);
  - index.html, sandbox.html and 3d.html with their scripts replaced by one
    small loader: it fetches the gzip copies in parallel, unpacks them with the
    browser's own DecompressionStream, runs them in the original order, shows a
    progress line over the board meanwhile, and finally replays the window
    `load` event game.js waits for. A browser without DecompressionStream gets
    the plain .js files through the same loader.

jeu/ itself is untouched: opening index.html from disk still works as before.

    python3 dev/tools/publish_web.py jeu /path/to/published
"""
import gzip
import html
import json
from pathlib import Path
import re
import shutil
import sys

PAGES = ("index.html", "sandbox.html", "3d.html")
SKIP = {"Play Tower Defense.app", "Play Tower Defense.exe", "windows (not needed on mac)"}
SCRIPT = re.compile(r"<script(?: src=\"([^\"]+)\")?>(.*?)</script>", re.S)

LOADER = """<div id="td-loading" style="position:fixed;left:0;right:0;bottom:12%;text-align:center;
font:600 15px/1.4 system-ui,sans-serif;color:#d9c9a8;letter-spacing:.04em;pointer-events:none;z-index:9">Loading the game…</div>
<script>
(function () {
  var steps = @STEPS@, sizes = @SIZES@;
  var total = sizes.reduce(function (a, b) { return a + b; }, 0), done = 0;
  var label = document.getElementById("td-loading");
  var unpack = typeof DecompressionStream === "function";
  function show() {
    label.textContent = "Loading the game… " + Math.round(done / 1e6) + " / " + Math.round(total / 1e6) + " MB";
  }
  function get(step, i) {
    if (step.inline !== undefined) return Promise.resolve(step.inline);
    var url = step.src + (unpack ? ".gz" : "");
    return fetch(url).then(function (r) {
      if (!r.ok) throw Error(url + " " + r.status);
      var body = unpack ? r.body.pipeThrough(new DecompressionStream("gzip")) : r.body;
      return new Response(body).text();
    }).then(function (text) { done += sizes[i]; show(); return text; });
  }
  show();
  var texts = steps.map(get);
  var chain = Promise.resolve();
  steps.forEach(function (step, i) {
    chain = chain.then(function () { return texts[i]; }).then(function (text) {
      var s = document.createElement("script");
      s.text = text + (step.src ? "\\n//# sourceURL=" + new URL(step.src, location.href).href : "");
      document.body.appendChild(s);
    });
  });
  chain.then(function () {
    label.remove();
    // game.js (and the sandbox) start on window "load", which fired while the
    // scripts were still downloading.
    if (document.readyState === "complete") window.dispatchEvent(new Event("load"));
  }, function (err) {
    label.textContent = "The game could not load (" + err.message + "). Reload the page.";
    label.style.color = "#ff8a80";
    console.error(err);
  });
})();
</script>"""


def rewrite(page, root):
    text = page.read_text(encoding="utf-8")
    steps, sizes = [], []
    first = None

    def take(match):
        nonlocal first
        if first is None:
            first = match.start()
        src, body = match.group(1), match.group(2)
        if src:
            steps.append({"src": html.unescape(src)})
            sizes.append(len(gzip.compress((root / src).read_bytes(), 6)))
        else:
            steps.append({"inline": body})
            sizes.append(0)
        return ""

    stripped = SCRIPT.sub(take, text)
    if not steps:
        return
    loader = LOADER.replace("@STEPS@", json.dumps(steps).replace("</", "<\\/")).replace("@SIZES@", json.dumps(sizes))
    end = stripped.rindex("</body>")
    page.write_text(stripped[:end] + loader + "\n" + stripped[end:], encoding="utf-8")


def main():
    jeu, out = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
    if out.exists():
        shutil.rmtree(out)
    shutil.copytree(jeu, out, ignore=lambda d, names: [n for n in names if n in SKIP])
    for script in out.rglob("*.js"):
        (script.parent / (script.name + ".gz")).write_bytes(gzip.compress(script.read_bytes(), 6))
    for name in PAGES:
        if (out / name).exists():
            rewrite(out / name, out)
    raw = sum(p.stat().st_size for p in out.rglob("*.js"))
    packed = sum(p.stat().st_size for p in out.rglob("*.js.gz"))
    print(f"{out}: scripts {raw / 1e6:.1f} MB, sent as {packed / 1e6:.1f} MB")


if __name__ == "__main__":
    main()

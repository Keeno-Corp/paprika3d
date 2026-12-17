#!/usr/bin/env python3
import argparse
import base64
import io
import json
import mimetypes
import re
import sys
import zipfile
from dataclasses import dataclass
from html import escape
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit


@dataclass(frozen=True)
class Profile:
    package: str
    cta: str
    sdk: str = ""
    mraid: int = 0
    limit: int = 5_000_000
    exclusive: bool = False


PROFILES = {
    "applovin": Profile("html", "mraid.open", mraid=2),
    "unity": Profile("html", "mraid.open", mraid=3, exclusive=True),
    "ironsource": Profile("html", "mraid.open", "mraid.js", mraid=2),
    "google": Profile("zip", "ExitApi.exit", "https://tpc.googlesyndication.com/pagead/gadgets/html5/api/exitapi.js"),
    "meta": Profile("html", "FbPlayableAd.onCTAClick"),
    "tiktok": Profile("zip", "window.openAppStore", "https://sf16-muse-va.ibytedtos.com/obj/union-fe-nc-i18n/Playable/sdk/Playable-sdk.js", exclusive=True),
    "mintegral": Profile("zip", "window.install"),
}
ORIENTATIONS = ("both", "portrait", "landscape")
CSS_COMMENT = re.compile(r"/\*.*?\*/", re.S)
CSS_URL = re.compile(r"""\burl\(\s*(?:"([^"]*)"|'([^']*)'|([^\s)'"]+))\s*\)""", re.I)
MODULE_IMPORT = re.compile(r"""\b(?:import\s*(?:\(|["'{*])|(?:import|export)\s+[^;\n]*?\bfrom\s*["'])""")
REQUEST = re.compile(r"""\b(?:(?:fetch|import|sendBeacon|WebSocket|EventSource)\s*\(\s*[`"'](?!data:|blob:)|\.open\(\s*["'](?:GET|POST|HEAD|PUT|PATCH|DELETE)["']\s*,\s*[`"'](?!data:|blob:))""", re.I)
DIRECT_EXIT = re.compile(r"\b(?:window\.open\s*\(|(?:(?:window\.)?location(?:\.href)?\s*=(?!=)|location\.(?:assign|replace)\s*\())")
SDK_CALL = re.compile(r"\b(?:mraid\.open|ExitApi\.exit|FbPlayableAd\.onCTAClick|window\.(?:openAppStore|install))\s*\(")
COMMENT_JS_LINE = re.compile(r"^\s*//[^\n]*", re.M)


def public_url(url):
    parsed = urlsplit(url)
    return parsed.scheme == "https" and parsed.hostname and not (parsed.username or parsed.password)


def embedded(url):
    return not url or url.lower().startswith("data:") or url.startswith("#")


def local_path(root, origin, url):
    parsed = urlsplit(url)
    if parsed.scheme or parsed.netloc or url.startswith(("/", "\\")):
        raise ValueError(f"not a relative build asset: {url}")
    path = (origin.parent / unquote(parsed.path)).resolve()
    if not path.is_relative_to(root):
        raise ValueError(f"asset is outside the build directory: {url}")
    return path


class Page(HTMLParser):
    def __init__(self, html, profile, entry=None, injection=""):
        super().__init__(convert_charrefs=False)
        self.html, self.profile, self.entry, self.injection = html, profile, entry, injection
        self.lines = [0] + [m.end() for m in re.finditer("\n", html)]
        self.edits, self.errors, self.scripts = [], [], []
        self.sdk_count = 0
        self.tags = set()
        self.charset = None
        self.orientation = None
        self.raw = None
        self.feed(html)
        self.close()

    def position(self):
        line, column = self.getpos()
        return self.lines[line - 1] + column

    def fail(self, message):
        if self.entry:
            raise ValueError(message)
        if message not in self.errors:
            self.errors.append(message)

    def asset(self, url, origin):
        if embedded(url):
            return url
        if not self.entry:
            self.fail(f"non-embedded resource: {url}")
            return url
        path = local_path(self.entry.parent, origin, url)
        mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        data = base64.b64encode(path.read_bytes()).decode("ascii")
        fragment = urlsplit(url).fragment
        return f"data:{mime};base64,{data}" + (f"#{fragment}" if fragment else "")

    def css(self, css, origin):
        css = CSS_COMMENT.sub("", css)
        if re.search(r"@import\b|\b(?:-webkit-)?image-set\s*\(", css, re.I):
            self.fail("bundle CSS @import and image-set references before packaging")

        def replace(match):
            url = next(group for group in match.groups() if group is not None)
            if "\\" in url:
                self.fail("use unescaped URLs in CSS")
            return f'url("{self.asset(url, origin)}")'

        return CSS_URL.sub(replace, css)

    def handle_startendtag(self, tag, attrs):
        if tag in ("script", "style", "head"):
            self.fail(f"<{tag}> needs an explicit closing tag")
        else:
            self.start(tag, attrs, "/>")

    def handle_starttag(self, tag, attrs):
        self.start(tag, attrs, ">")

    def start(self, tag, attrs, close):
        start, original = self.position(), self.get_starttag_text()
        end = start + len(original)
        a = dict(attrs)
        if tag == "head" and tag not in self.tags:
            self.head_end = end
        if tag == "meta" and "charset" in a and self.charset is None:
            self.charset = (start, end)
        if tag == "meta" and a.get("name") == "ad.orientation":
            self.orientation = a.get("content")
            if self.entry and "ad.orientation" in self.injection:
                self.edits.append((start, end, ""))
                return
        self.tags.add(tag)
        if tag in ("base", "iframe", "frame", "object", "embed", "form") or (
            tag == "meta" and (a.get("http-equiv") or "").lower() == "refresh"
        ):
            self.fail(f"unsupported in an offline playable: <{tag}>")
        if ("srcset" in a or "imagesrcset" in a or "ping" in a or "manifest" in a):
            self.fail(f"replace srcset, ping or manifest on <{tag}> with an embedded asset or CTA")
        if tag in ("script", "style"):
            self.raw = (tag, start, end, a)
            src = a.get("src")
            if tag == "script" and src and src == self.profile.sdk:
                self.sdk_count += 1
            elif tag == "script" and src and (
                not self.entry or urlsplit(src).path.lower().endswith("mraid.js")
            ):
                self.fail(f"unapproved script: {src}")
            return
        if tag == "link":
            rel = (a.get("rel") or "").lower().split()
            if self.entry and "stylesheet" in rel and a.get("href"):
                path = local_path(self.entry.parent, self.entry, a["href"])
                css = self.css(path.read_text(encoding="utf-8"), path)
                if re.search(r"</style", css, re.I):
                    self.fail("stylesheet contains a closing style tag")
                media = f' media="{escape(a["media"], quote=True)}"' if a.get("media") else ""
                self.edits.append((start, end, f"<style{media}>{css}</style>"))
                return
            if self.entry and rel and set(rel) <= {"preload", "modulepreload", "prefetch"}:
                self.edits.append((start, end, ""))
                return
            if not rel or not set(rel) <= {"icon", "shortcut", "apple-touch-icon"}:
                self.fail(f"unsupported link relation: {a.get('rel', '')}")
        for key, value in attrs:
            if value is None:
                continue
            if key == "style":
                a[key] = self.css(value, self.entry)
            if key.startswith("on"):
                self.scripts.append(value)
            if key in ("src", "poster", "background", "href", "xlink:href"):
                if tag in ("a", "area") and not (not value or value.startswith("#")):
                    self.fail("use a CTA button, not a navigation link")
                a[key] = self.asset(value, self.entry)
        if a != dict(attrs):
            props = "".join(f" {k}" if v is None else f' {k}="{escape(v, quote=True)}"' for k, v in a.items())
            self.edits.append((start, end, f"<{tag}{props}{close}"))

    def handle_endtag(self, tag):
        if not self.raw or self.raw[0] != tag:
            return
        _, start, end, attrs = self.raw
        self.raw = None
        contents = self.html[end:self.position()]
        if tag == "style":
            css = self.css(contents, self.entry)
            self.edits.append((end, self.position(), css))
        elif self.entry and (src := attrs.get("src")) and src != self.profile.sdk:
            module = attrs.get("type") == "module"
            if "async" in attrs or ("defer" in attrs and not module):
                self.fail("bundle asynchronous scripts or use a single type=module entry")
            path = local_path(self.entry.parent, self.entry, src)
            code = path.read_text(encoding="utf-8")
            if re.search(r"</script", code, re.I):
                self.fail("bundled JavaScript contains a closing script tag")
            opening = '<script type="module">' if module else "<script>"
            self.edits.append((start, self.position(), opening + code))
        elif not attrs.get("src") and (attrs.get("type") or "").lower() in (
            "", "module", "text/javascript", "application/javascript"
        ):
            self.scripts.append(contents)
            if MODULE_IMPORT.search(COMMENT_JS_LINE.sub("", contents)) and attrs.get("type") == "module":
                self.fail("bundle module imports into one script before packaging")

    def render(self):
        if "head" not in self.tags:
            self.fail("expected an explicit head for the SDK bridge")
        if self.charset:
            self.edits.append((*self.charset, ""))
        self.edits.append((self.head_end, self.head_end, '<meta charset="utf-8">' + self.injection))
        out, cursor = [], 0
        for start, end, contents in sorted(self.edits):
            out.extend((self.html[cursor:start], contents))
            cursor = end
        return "".join(out) + self.html[cursor:]


def inspect_html(html, network):
    profile = PROFILES[network]
    page = Page(html, profile)
    code = COMMENT_JS_LINE.sub("", "\n".join(page.scripts))
    if not {"html", "head", "body"} <= page.tags or page.raw:
        page.fail("expected explicit html, head, body and closed script/style tags")
    if network == "google" and page.orientation not in ("portrait", "landscape", "portrait,landscape", "landscape,portrait"):
        page.fail("Google needs a valid ad.orientation meta tag")
    if page.sdk_count != bool(profile.sdk):
        page.fail(f"expected exactly one SDK script: {profile.sdk}")
    if DIRECT_EXIT.search(code):
        page.fail("use the network CTA instead of window.open/location redirects")
    if REQUEST.search(code):
        page.fail("runtime requests are not supported; embed assets and remove tracking/network calls")
    calls = {m[0].rsplit("(", 1)[0].strip() for m in SDK_CALL.finditer(code)}
    if profile.cta not in calls:
        page.fail(f"missing {profile.cta}() CTA")
    if calls - {profile.cta}:
        page.fail("contains a CTA for another network")
    if profile.mraid:
        for event in ("ready", "viewableChange", *(("exposureChange",) if profile.mraid == 3 else ())):
            if not re.search(rf"""\baddEventListener\(\s*["']{event}["']""", code):
                page.fail(f"MRAID {profile.mraid}.0 profile needs a {event} listener")
    if network == "mintegral":
        for method in ("gameReady", "gameEnd"):
            if not re.search(rf"\bwindow\.{method}\s*\(", code):
                page.fail(f"missing window.{method}()")
    return page.errors


def inject(network, store_url, orientation):
    profile = PROFILES[network]
    bridge = Path(__file__).with_name("bridge.js").read_text(encoding="utf-8")
    sdk = f'<script src="{profile.sdk}"></script>' if profile.sdk else ""
    if profile.mraid:
        if not public_url(store_url):
            raise ValueError("this MRAID profile needs an HTTPS --store-url")
        bridge = bridge.replace("/* visibility */", Path(__file__).with_name("mraid-lifecycle.js").read_text(encoding="utf-8"))
        bridge = bridge.replace("/* exposure */", "mraid.addEventListener('exposureChange', percent => update(percent > 0));" if profile.mraid == 3 else "")
        click = "if (active && window.mraid) mraid.open(" + json.dumps(store_url).replace("<", "\\u003c") + ");"
    else:
        bridge = bridge.replace("/* visibility */", "update(!document.hidden);")
        target = profile.cta if profile.cta.startswith("window.") else f"window.{profile.cta}"
        host = target.rsplit(".", 1)[0]
        click = f"if (active && {host} && {target}) {profile.cta}();"
        if network == "mintegral":
            bridge = bridge.replace("update(!document.hidden);", """
        window.gameStart = () => update(!document.hidden);
        window.gameClose = () => update(false);
        if (window.gameReady) window.gameReady();
        else window.gameStart();""")
            bridge = bridge.replace("/* finish */", "if (window.gameEnd) window.gameEnd();")
    if network == "google":
        value = "portrait,landscape" if orientation == "both" else orientation
        sdk += f'<meta name="ad.orientation" content="{value}">'
    bridge = bridge.replace("/* click */", click)
    return f"{sdk}<script>{bridge}</script>"


def archive_entries(path, network):
    if network == "mintegral":
        if not re.fullmatch(r"[A-Za-z0-9_]+", path.stem):
            raise ValueError("Mintegral ZIP name must use only letters, numbers and underscores")
        return (f"{path.stem}/{path.stem}.html",)
    return ("index.html", "config.json") if network == "tiktok" else ("index.html",)


def check(path, data, network):
    profile = PROFILES[network]
    if len(data) > profile.limit or (profile.exclusive and len(data) == profile.limit):
        raise ValueError(f"{len(data):,} bytes exceeds the {network} limit ({'<' if profile.exclusive else '≤'} {profile.limit:,})")
    if path.suffix.lower() != "." + profile.package or (network == "unity" and path.name != "index.html"):
        raise ValueError("expected index.html" if network == "unity" else f"expected a .{profile.package} upload")
    html = data
    if profile.package == "zip":
        entries = archive_entries(path, network)
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if sorted(archive.namelist()) != sorted(entries):
                raise ValueError(f"expected only these ZIP entries: {', '.join(entries)}")
            if any(archive.getinfo(name).file_size > 20_000_000 for name in entries):
                raise ValueError("ZIP entry is too large for this checker")
            html = archive.read(entries[0])
            if network == "tiktok":
                config = json.loads(archive.read(entries[1]))
                if not isinstance(config, dict) or type(config.get("Playable_orientation")) is not int or config["Playable_orientation"] not in (0, 1, 2):
                    raise ValueError("TikTok config.json needs Playable_orientation of 0, 1 or 2")
    errors = inspect_html(html.decode("utf-8"), network)
    if errors:
        raise ValueError("\n".join(errors))


def pack(entry, output, network, store_url, orientation):
    if entry == output.resolve():
        raise ValueError("choose an output path separate from the source")
    page = Page(entry.read_text(encoding="utf-8"), PROFILES[network], entry, inject(network, store_url, orientation))
    data = page.render().encode("utf-8")
    if PROFILES[network].package == "zip":
        entries = archive_entries(output, network)
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr(entries[0], data)
            if network == "tiktok":
                archive.writestr(entries[1], json.dumps({"Playable_orientation": ORIENTATIONS.index(orientation)}))
        data = buffer.getvalue()
    check(output, data, network)
    output.write_bytes(data)
    return len(data)


def main():
    parser = argparse.ArgumentParser(description="Package and lint an offline HTML5 playable ad")
    sub = parser.add_subparsers(dest="command", required=True)
    for command in ("pack", "check"):
        cli = sub.add_parser(command)
        cli.add_argument("file", type=Path)
        cli.add_argument("--network", required=True, choices=(*PROFILES, "admob"))
        if command == "pack":
            cli.add_argument("--out", required=True, type=Path)
            cli.add_argument("--store-url", default="")
            cli.add_argument("--orientation", choices=ORIENTATIONS, default="both")
    args = parser.parse_args()
    network = "google" if args.network == "admob" else args.network
    try:
        if args.command == "pack":
            size = pack(args.file.resolve(), args.out, network, args.store_url, args.orientation)
            print(f"Packed {args.out}: {network}, {size:,} bytes")
        else:
            data = args.file.read_bytes()
            check(args.file, data, network)
            print(f"Passed static checks: {network}, {len(data):,} bytes")
    except (OSError, ValueError, zipfile.BadZipFile, RuntimeError) as err:
        print(err, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

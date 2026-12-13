"""Build a small XMLTV guide from the public EPGShare01 feed for this playlist."""
import collections
import datetime as dt
import gzip
import pathlib
import re
import sys
import tempfile
import unicodedata
import urllib.request
import xml.etree.ElementTree as ET

BASE = "https://epgshare01.online/epgshare01/epg_ripper_ALL_SOURCES1.xml.gz"
PLAYLIST = pathlib.Path("playlist.m3u")
OUTPUT = pathlib.Path("epg.xml")
STATUS = pathlib.Path("epg-status.txt")
GUIDE_URL = "https://raw.githubusercontent.com/mshamir7/entertain-TVPI/master/epg.xml"
UTC = dt.timezone.utc

def norm(value):
    # Preserve plus signs and region suffixes; ignore spacing and punctuation.
    return "".join(c for c in unicodedata.normalize("NFKC", value).casefold()
                   if c.isalnum() or c == "+")

def wanted_ids(text):
    ids = set()
    rows = 0
    for line in text.splitlines():
        if not line.startswith("#EXTINF:"):
            continue
        group = re.search(r'\bgroup-title="([^"]*)"', line)
        if group and re.search(r'\b(movies?|vod|films?|series)\b', group[1], re.I):
            # Movie channels with explicit live IDs are still eligible; film
            # titles without a conventional region-qualified live ID are not.
            candidate = re.search(r'\btvg-id="([^"]+)"', line)
            if not candidate or not re.search(r'\.[a-z]{2}$', candidate[1], re.I):
                continue
        match = re.search(r'\btvg-id="([^"]+)"', line)
        if match:
            ids.add(match[1])
            rows += 1
    return ids, rows

def date(value):
    try:
        return dt.datetime.strptime(value[:20], "%Y%m%d%H%M%S %z").astimezone(UTC)
    except (ValueError, TypeError):
        return None

def elements(stream):
    # XMLTV source is large; detach each finished direct child from the root.
    depth = 0
    root = None
    for event, element in ET.iterparse(stream, events=("start", "end")):
        if event == "start":
            depth += 1
            if depth == 1:
                root = element
        else:
            if depth == 2:
                yield element
                root.remove(element)
                element.clear()
            depth -= 1

def build(source, target, wanted, now):
    # First pass: collect only channel definitions. XMLTV normally lists
    # these before programmes, but a second pass allows any input ordering.
    by_normalized = collections.defaultdict(set)
    by_id = {}
    normalized_wanted = {norm(i) for i in wanted}
    with gzip.open(source, "rb") as stream:
        for node in elements(stream):
            if node.tag != "channel":
                if node.tag == "programme":
                    break
                continue
            i = node.get("id", "")
            if i and norm(i) in normalized_wanted:
                by_id[i] = [child.text for child in node.findall("display-name") if child.text]
                by_normalized[norm(i)].add(i)
    mapping = collections.defaultdict(list)
    for i in wanted:
        if i in by_id:
            mapping[i].append(i)
        else:
            choices = by_normalized.get(norm(i), set())
            if len(choices) == 1:
                mapping[next(iter(choices))].append(i)

    root = ET.Element("tv", {"generator-info-name":"Personal IPTV guide",
                              "source-info-url":"https://epgshare01.online/"})
    programmes = []
    seen = set()
    covered = set()
    start_window = now - dt.timedelta(hours=6)
    end_window = now + dt.timedelta(days=2)
    with gzip.open(source, "rb") as stream:
        for node in elements(stream):
            if node.tag != "programme" or node.get("channel") not in mapping:
                continue
            start = date(node.get("start", ""))
            stop = date(node.get("stop", ""))
            if not start or not stop or stop <= start or stop < start_window or start >= end_window:
                continue
            title = node.find("title")
            if title is None or not title.text:
                continue
            for ident in mapping[node.get("channel")]:
                key = (ident, start)
                if key in seen:
                    continue
                seen.add(key)
                covered.add(ident)
                prog = ET.Element("programme", {"channel":ident, "start":start.strftime("%Y%m%d%H%M%S +0000"),
                                                "stop":stop.strftime("%Y%m%d%H%M%S +0000")})
                # Keep only schedule facts and titles, not long descriptions.
                ET.SubElement(prog, "title", title.attrib).text = title.text
                programmes.append((ident, start, prog))
    if not programmes:
        raise ValueError("No matching upcoming programmes")
    for source_id, mapped in sorted(mapping.items()):
        for ident in sorted(mapped):
            if ident not in covered:
                continue
            ch = ET.SubElement(root, "channel", {"id":ident})
            names = by_id[source_id]
            ET.SubElement(ch, "display-name").text = names[0] if names else ident
    for _, _, prog in sorted(programmes, key=lambda x:(x[0], x[1])):
        root.append(prog)
    ET.ElementTree(root).write(target, encoding="utf-8", xml_declaration=True)
    return len(covered), len(programmes)

def main():
    now = dt.datetime.now(UTC)
    playlist_text = PLAYLIST.read_text(encoding="utf-8")
    wanted, rows = wanted_ids(playlist_text)
    try:
        with tempfile.TemporaryDirectory() as tempdir:
            source = pathlib.Path(tempdir) / "guide.xml.gz"
            req = urllib.request.Request(BASE, headers={"User-Agent":"PersonalPlaylist/1.0"})
            with urllib.request.urlopen(req, timeout=90) as response, source.open("wb") as out:
                total = 0
                while True:
                    chunk = response.read(1024 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > 350 * 1024 * 1024:
                        raise ValueError("Guide exceeds compressed size limit")
                    out.write(chunk)
            target = pathlib.Path(tempdir) / "epg.xml"
            covered, count = build(source, target, wanted, now)
            if target.stat().st_size > 45 * 1024 * 1024:
                raise ValueError("Filtered guide exceeds size limit")
            OUTPUT.write_bytes(target.read_bytes())
        STATUS.write_text(
            f"Last successful refresh (UTC): {now.isoformat()}\n"
            f"Matching live channel IDs with listings: {covered}\n"
            f"Unique eligible playlist IDs: {len(wanted)}\n"
            f"Programme entries: {count}\n"
            f"Guide size bytes: {OUTPUT.stat().st_size}\n"
            f"Source: {BASE}\n"
            "Guide covers approximately the next 48 hours.\n", encoding="utf-8")
    except Exception as exc:
        previous = STATUS.read_text(encoding="utf-8") if STATUS.exists() else ""
        # Drop prior failure notices to avoid growing the status indefinitely.
        previous = "\n".join(line for line in previous.splitlines() if not line.startswith("Refresh failed"))
        STATUS.write_text(previous + f"\nRefresh failed (UTC {now.isoformat()}): {type(exc).__name__}; previous guide preserved if available.\n", encoding="utf-8")
        print(f"Guide refresh failed: {type(exc).__name__}: {exc}", file=sys.stderr)
    if OUTPUT.exists():
        lines = playlist_text.splitlines()
        lines[0] = f'#EXTM3U x-tvg-url="{GUIDE_URL}" url-tvg="{GUIDE_URL}"'
        PLAYLIST.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(STATUS.read_text(encoding="utf-8"))

if __name__ == "__main__":
    main()

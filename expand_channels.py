"""Add targeted, publicly offered sports/news/entertainment streams."""
import collections
import json
import pathlib
import re
import urllib.parse
import urllib.request

SOURCES = [
    ("Publisher streams", "https://iptv.coldopen.dev/channels.m3u"),
    ("Broadcast Atlas official", "https://broadcastatlas.com/official.m3u"),
]
# These channels are promoted by their publishers as free to view. The
# playlist links are public stream candidates, not subscription endpoints.
CURATED = [
    ("CBSSportsGolazoNetwork.us", "CBS Sports Golazo Network", "Sports - Soccer",
     "https://proped3fhg87.airspace-cdn.cbsivideo.com/golazo-live-dai/master/golazo-live-dai.m3u8"),
    ("CBSSportsHQ.us", "CBS Sports HQ", "Sports - News and Talk",
     "https://propee33f9c2.airspace-cdn.cbsivideo.com/index.m3u8"),
    ("NBCSportsNOW.us", "NBC Sports NOW", "Sports - News and Talk",
     "https://d4whmvwm0rdvi.cloudfront.net/10007/99993008/hls/master.m3u8?ads.xumo_channelId=99993008"),
    ("48Hours.us", "48 Hours", "Entertainment",
     "https://dai.google.com/linear/hls/event/JUr94WL2QAiVpGNHY5n5dA/master.m3u8"),
]
PLAYLIST = pathlib.Path("playlist.m3u")
STATUS = pathlib.Path("playlist-status.txt")
CACHE = pathlib.Path(".extra-channels-cache.json")

def split_info(info):
    quoted = False
    for i,c in enumerate(info):
        if c == '"':
            quoted = not quoted
        elif c == "," and not quoted:
            return info[:i], info[i+1:]
    return info, ""

def parse(body):
    if not body.lstrip("\ufeff \r\n").startswith("#EXTM3U"):
        raise ValueError("Not an M3U playlist")
    info = None
    for raw in body.splitlines():
        line = raw.strip().lstrip("\ufeff")
        if line.startswith("#EXTINF:"):
            info = line
        elif info and line and not line.startswith("#"):
            yield info, line
            info = None

def safe_url(url):
    p = urllib.parse.urlsplit(url)
    if p.scheme != "https" or not p.hostname or p.username or p.password:
        return False
    if re.search(r'(?i)(?:^|[&;])(?:token|access_token|auth|authorization|sig|signature|key|password|session|jwt|X-Plex-Token)=', p.query):
        return False
    return True

def classify(info):
    prefix, name = split_info(info)
    group = (re.search(r'\bgroup-title="([^"]*)"', prefix) or ["",""])[1]
    text = (group+" "+name).casefold()
    if re.search(r'\b(geo.blocked|radio|adult|xxx)\b',text) or re.search(r'\bradio="true"',prefix, re.I):
        return None
    if re.search(r'\b(soccer|fifa|golazo|solocalcio)\b',text):
        return "Sports - Soccer"
    if re.search(r'\b(sports?|nfl|nba|basketball|motor[s ]?sport|red bull tv)\b',text):
        return "Sports - General"
    if re.search(r'\b(news|business|weather|finance|bloomberg|france 24|al jazeera|dw english)\b',text):
        return "News - USA" if re.search(r'\b(?:tvg-id="[^"]*\.us(?:@[^"]*)?"|tvg-country="US")', prefix,re.I) else "News - International"
    if re.search(r'\b(entertainment|comedy|classic|lifestyle|pbs|rtve|rai|tv5monde|trt)\b',group,re.I):
        return "Entertainment"
    return None

def with_group(info, group):
    prefix, name = split_info(info)
    prefix = re.sub(r'\s+group-title="[^"]*"', '', prefix)
    # @SD is a generic stream variant, not a distinct programme schedule.
    prefix = re.sub(r'(\btvg-id="[^"]+)@SD"', r'\1"', prefix)
    return prefix + f' group-title="{group}",' + name

def new_entries(body):
    for info,url in parse(body):
        group = classify(info)
        if group and safe_url(url):
            yield [with_group(info,group),url]

def fetch(url):
    req=urllib.request.Request(url,headers={"User-Agent":"PersonalPlaylist/1.0"})
    with urllib.request.urlopen(req,timeout=30) as response:
        data=response.read(16_000_001)
    if len(data)>16_000_000:
        raise ValueError("Source exceeds size limit")
    return data.decode("utf-8-sig")

def main():
    base=PLAYLIST.read_text(encoding="utf-8")
    existing=list(parse(base))
    seen={url for _,url in existing}
    cache=json.loads(CACHE.read_text()) if CACHE.exists() else {}
    current={}
    stats=[]
    # Add manually selected free channels and then public catalogue entries.
    additions=[]
    def add(info,url):
        if url in seen:
            return
        seen.add(url)
        additions.append((info,url))
    for ident,name,group,url in CURATED:
        add(f'#EXTINF:-1 tvg-id="{ident}" tvg-name="{name}" group-title="{group}",{name}',url)
    stats.append(f"Selected sports/entertainment candidates: {len(additions)}")
    for label,url in SOURCES:
        try:
            current[url]=list(new_entries(fetch(url)))
            if not current[url]:
                raise ValueError("No matching entries")
            state="retrieved"
        except Exception as exc:
            current[url]=cache.get(url,[])
            state=f"cached or unavailable ({type(exc).__name__})"
        before=len(additions)
        for info,stream in current[url]:
            add(info,stream)
        stats.append(f"{label}: {len(additions)-before} additional URLs ({state})")
    # Keep existing channel names/groups; put the new focused categories first.
    order={"Sports - Soccer":0,"Sports - News and Talk":1,"Sports - General":2,"Entertainment":3,"News - USA":4,"News - International":5}
    additions.sort(key=lambda row:order.get(re.search(r'\bgroup-title="([^"]*)"',row[0])[1],99))
    lines=[base.splitlines()[0]]
    for info,url in additions+existing:
        lines.extend([info,url])
    PLAYLIST.write_text("\n".join(lines)+"\n",encoding="utf-8")
    CACHE.write_text(json.dumps(current,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    previous=STATUS.read_text(encoding="utf-8")
    previous=re.sub(r'^Unique stream URLs: \d+$',f"Unique stream URLs: {len(seen)}",previous,flags=re.M)
    groups=collections.Counter(re.search(r'\bgroup-title="([^"]*)"',info)[1] for info,_ in additions)
    STATUS.write_text(previous+"\nTargeted additions: "+str(len(additions))+"\n"+"\n".join(stats+[f"{g}: {n}" for g,n in groups.items()])+"\n",encoding="utf-8")
    print(STATUS.read_text())

if __name__=="__main__":
    main()

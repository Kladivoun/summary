# © 2026 KeCl · v1.5
"""Kefův sumarizátor - zpracování zdrojů a tvorba souhrnů.

Spouští GitHub Actions (denně + ručně). Pro každé téma:
 1. načte RSS veřejných YouTube kanálů, podcastů a webů a najde nové položky,
 2. každou novou položku nechá shrnout Gemini API (video podle URL, podcasty a články viz sources.py),
 3. když je téma "na řadě" (denně / týdně / ručně), napíše z nových shrnutí souhrnný článek,
 4. článek uloží do docs/data a případně pošle e-mailem.

Proměnné prostředí: GEMINI_API_KEY (povinné), GMAIL_USER, GMAIL_APP_PASSWORD, EMAIL_TO (volitelné),
TOPIC (jen jedno téma), FORCE_DIGEST ("true" = vytvořit článek hned),
PODCAST_ONLY ("true" = jen vytvořit podcast k článku ARTICLE_ID, bez něj k poslednímu),
TRIAL ("true" = zkušební článek: neposune plán, videa zůstanou pro řádný článek, nejde e-mailem ani do RSS;
       s PODCAST_ONLY="true" vznikne i zkušební podcast, jen pro web),
DELETE_ID + DELETE_WHAT (smazání článku nebo jeho podcastu, viz DELETE_ACTIONS; vyžaduje TOPIC).
"""
import datetime as dt
import json
import os
import re
import smtplib
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path
from zoneinfo import ZoneInfo

sys.modules.setdefault("run", sys.modules[__name__])  # podcast.py importuje tento modul jako "run"
ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "docs" / "data"
TZ = ZoneInfo("Europe/Prague")
NOW = dt.datetime.now(dt.timezone.utc)
API = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
NS = {"a": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015"}
MAX_ITEMS = 400          # kolik shrnutí držet na téma
MAX_WEB_PER_RUN = 5      # kolik článků z jednoho webu za běh (zpravodajské weby jich vydávají desítky denně)
MAX_ATTEMPTS = 3         # kolikrát zkusit video, které selhává (premiéra, členské video...)
PAUSE = 6                # pauza mezi dotazy na Gemini (free tier má limit dotazů za minutu)
DELETE_ACTIONS = ("article_return", "article", "podcast")  # článek a videa vrátit / článek a videa nevracet / jen podcast
WEEKDAYS = ["", "pondělí", "úterý", "středa", "čtvrtek", "pátek", "sobota", "neděle"]


class QuotaError(RuntimeError):
    """Vyčerpaný denní limit free tieru - zbytek videí se zpracuje při dalším běhu."""


def log(*a):
    print(*a, flush=True)


def load(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def save(path, obj):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def http_open(url):
    url = urllib.parse.quote(url, safe="%/:=&?~#+!$,;'@()*[]")  # adresy s diakritikou nebo mezerou
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (KefovaSummary)", "Accept-Language": "cs,en", "Cookie": "CONSENT=YES+1"})
    return urllib.request.urlopen(req, timeout=60)


def http_get(url):
    with http_open(url) as r:
        return r.read()


# ---------------------------------------------------------------- Gemini

def gemini_raw(model, payload):
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        raise RuntimeError("Chybí GEMINI_API_KEY (GitHub Secret).")
    body = json.dumps(payload).encode()
    for attempt in range(4):
        req = urllib.request.Request(API.format(model=model), data=body, method="POST",
                                     headers={"Content-Type": "application/json", "x-goog-api-key": key})
        try:
            with urllib.request.urlopen(req, timeout=600) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            msg = e.read().decode("utf-8", "ignore")[:500]
            if e.code in (429, 500, 503) and attempt < 3:
                wait = 60 * (attempt + 1)
                log(f"  Gemini {e.code}, čekám {wait} s ...")
                time.sleep(wait)
                continue
            if e.code == 429:
                raise QuotaError(f"Gemini limit: {msg}")
            raise RuntimeError(f"Gemini HTTP {e.code}: {msg}")


def gemini(model, parts, json_mode=False, low_res=False):
    cfg = {"temperature": 0.4}
    if json_mode:
        cfg["responseMimeType"] = "application/json"
    if low_res:
        cfg["mediaResolution"] = "MEDIA_RESOLUTION_LOW"
    res = gemini_raw(model, {"contents": [{"role": "user", "parts": parts}], "generationConfig": cfg})
    cands = res.get("candidates") or []
    if not cands:
        raise RuntimeError("Gemini nevrátil odpověď: " + json.dumps(res.get("promptFeedback", {}))[:300])
    text = "".join(p.get("text", "") for p in cands[0].get("content", {}).get("parts", []))
    usage = res.get("usageMetadata", {})
    return text.strip(), usage


SOURCE_PROMPT = """Jsi analytik, který shrnuje {what}. Obsah je česky, slovensky nebo anglicky.
Odpovídej VŽDY česky. Vrať pouze JSON v tomto tvaru:
{
  "summary": "shrnutí v 3 až 6 větách",
  "key_points": ["nejdůležitější body, fakta a čísla, max. 8 bodů"],
  "tickers": [{"ticker": "AAPL", "company": "Apple", "view": "pozitivní|negativní|neutrální|nákup|prodej", "note": "proč, max. 1 věta"}],
  "takeaway": "co si z toho odnést, 1 věta"
}
Pokud nejsou zmíněné konkrétní akcie, vrať prázdný seznam tickers. Nevymýšlej nic, co v obsahu nezaznělo. Reklamy vynech."""
KINDS = {"youtube": ("Video", "video z YouTube"), "podcast": ("Podcast", "epizodu podcastu (zvuk)"), "web": ("Článek", "článek z webu")}


def kind_of(it):
    return it.get("kind", "youtube")


def source_prompt(kind):
    return SOURCE_PROMPT.replace("{what}", KINDS[kind][1])


DIGEST_PROMPT = """Jsi redaktor osobního zpravodaje. Níže jsou shrnutí videí, podcastů a článků za období {period} k tématu „{topic}“.
Napiš z nich česky souhrnný článek v Markdownu pro jednoho čtenáře, který zdroje neviděl, neslyšel ani nečetl. Struktura:
# výstižný titulek
krátký úvod (2-3 věty: co bylo hlavním tématem období)
## Hlavní témata
3-6 témat napříč zdroji, u každého kdo co tvrdí (jméno kanálu, podcastu nebo webu tučně)
## Zmíněné akcie
tabulka | Akcie | Zdroj | Názor | Poznámka | — jen akcie, které skutečně zazněly; když žádné nezazněly, celou tuto sekci vynech
## Kde se autoři shodují a kde ne
## Co si odnést
3-5 odrážek
Piš věcně, bez úvodních frází, nic si nevymýšlej. Na konci nepřidávej seznam zdrojů (doplní se automaticky).

SHRNUTÍ ZDROJŮ:
{items}"""


# ---------------------------------------------------------------- YouTube

def resolve_channel(src):
    if src.get("channel_id"):
        return src["channel_id"]
    handle = src.get("handle", "").strip()
    url = handle if handle.startswith("http") else "https://www.youtube.com/" + (handle if handle.startswith("@") else "@" + handle)
    html = http_get(url).decode("utf-8", "ignore")
    m = re.search(r'"externalId":"(UC[\w-]+)"', html) or re.search(r'channel/(UC[\w-]{22})', html)
    if not m:
        raise RuntimeError(f"Nenašel jsem ID kanálu pro {handle}")
    src["channel_id"] = m.group(1)
    if not src.get("name"):
        t = re.search(r'<meta property="og:title" content="([^"]+)"', html)
        src["name"] = t.group(1) if t else handle
    return src["channel_id"]


def channel_videos(src):
    cid = resolve_channel(src)
    root = ET.fromstring(http_get(f"https://www.youtube.com/feeds/videos.xml?channel_id={cid}"))
    out = []
    for e in root.findall("a:entry", NS):
        link = e.find("a:link", NS).get("href")
        if "/shorts/" in link:
            continue
        out.append({
            "id": e.find("yt:videoId", NS).text,
            "title": e.find("a:title", NS).text,
            "url": "https://www.youtube.com/watch?v=" + e.find("yt:videoId", NS).text,
            "published": e.find("a:published", NS).text,
            "source": src.get("name") or src.get("handle"),
        })
    return out


# ---------------------------------------------------------------- Zpracování

def parse_summary(text, usage):
    try:
        data = json.loads(text)
        if isinstance(data, list) and data and isinstance(data[0], dict):  # Gemini občas zabalí objekt do seznamu
            data = data[0]
        if not isinstance(data, dict):
            raise ValueError("Neočekávaný tvar JSON.")
    except ValueError:
        data = {"summary": text, "key_points": [], "tickers": [], "takeaway": ""}
    data["tokens"] = usage.get("totalTokenCount")
    return data


def summarize_item(model, v):
    if kind_of(v) != "youtube":
        import sources
        return sources.summarize(model, v)
    return parse_summary(*gemini(model, [{"file_data": {"file_uri": v["url"]}}, {"text": source_prompt("youtube")}],
                                 json_mode=True, low_res=True))


def source_items(src):
    if src.get("type") == "youtube":
        return channel_videos(src)
    import sources
    return sources.new_items(src)


def item_text(it):
    s = it.get("summary_data") or {}
    lines = [f"### {KINDS[kind_of(it)][0]} – {it['source']}: {it['title']} ({(it.get('original') or it['published'])[:10]})", s.get("summary", "")]
    lines += ["- " + p for p in s.get("key_points", [])]
    for t in s.get("tickers", []):
        lines.append(f"- Akcie {t.get('ticker')} ({t.get('company')}): {t.get('view')} – {t.get('note')}")
    if s.get("takeaway"):
        lines.append("Závěr: " + s["takeaway"])
    return "\n".join(lines)


def digest_due(topic, last_iso, force):
    """Je téma na řadě? Když plánovaný běh vypadne nebo se zpozdí, článek se dožene při dalším běhu."""
    if force:
        return True
    sch = topic.get("schedule", {})
    freq = sch.get("frequency", "weekly")
    today = NOW.astimezone(TZ).date()
    last = dt.datetime.fromisoformat(last_iso).astimezone(TZ).date() if last_iso else None
    if freq == "daily":
        return last is None or last < today
    if freq == "weekly":
        wd = int(sch.get("weekday", 7))
        due_day = today - dt.timedelta(days=(today.isoweekday() - wd) % 7)  # poslední plánovaný den <= dnes
        return last is None or last < due_day
    return False  # manual


def digest_path(topic_id, did):
    return DATA / "digests" / topic_id / f"{did}.json"


def index_path(topic_id):
    return digest_path(topic_id, "index")


def load_index(topic_id):
    """Seznam článků; starším záznamům doplní seznam použitých videí."""
    idx = load(index_path(topic_id), [])
    for d in idx:
        if "items" not in d:
            d["items"] = load(digest_path(topic_id, d["id"]), {}).get("items", [])
    return idx


def pick_items(cfg, idx, items, trial):
    """Videa do článku: ta, která ještě nejsou v žádném řádném článku a nebyla vyřazena."""
    used = {i for d in idx if not d.get("trial") for i in d["items"]}
    ok = [it for it in items if it.get("status") == "ok"]
    new = [it for it in ok if it["id"] not in used and not it.get("skip")]
    if not new and trial:  # hned po řádném článku nic nového není, ukázka se udělá z posledních dnů
        since = (NOW - dt.timedelta(days=int(cfg.get("initial_days", 7)))).isoformat()
        new = [it for it in ok if it["published"] >= since]
    return new


def make_digest(cfg, topic, items, trial=False):
    idx = load_index(topic["id"])
    new = pick_items(cfg, idx, items, trial)
    if not new:
        log("  Žádná nová shrnutí, článek nevzniká.")
        return None
    new.sort(key=lambda x: x["published"])
    d_from = new[0]["published"][:10]
    d_to = new[-1]["published"][:10]
    period = f"{d_from} až {d_to}"
    prompt = DIGEST_PROMPT.format(period=period, topic=topic["name"], items="\n\n".join(item_text(i) for i in new))
    md, usage = gemini(cfg.get("digest_model") or cfg["model"], [{"text": prompt}])
    md = re.sub(r"^```(?:markdown)?\s*|\s*```$", "", md.strip())
    md += "\n\n## Zdroje\n\n" + "\n".join(
        f"- **{i['source']}**: [{i['title'].replace('[', '(').replace(']', ')')}]({i['url'].replace('(', '%28').replace(')', '%29')})"
        for i in reversed(new))
    title = next((l[2:].strip() for l in md.splitlines() if l.startswith("# ")), f"{topic['name']} – souhrn")
    # Čas v ID: více článků za den se nepřepíše a po smazání se stejná adresa epizody nepoužije znovu.
    did = NOW.astimezone(TZ).strftime("%Y-%m-%d-%H%M%S")
    digest = {
        "id": did, "topic": topic["id"], "title": title, "created": NOW.isoformat(),
        "period_from": d_from, "period_to": d_to, "count": len(new),
        "items": [i["id"] for i in new], "markdown": md, "tokens": usage.get("totalTokenCount"),
    }
    if trial:
        digest["trial"] = True
    save(digest_path(topic["id"], did), digest)
    idx.insert(0, {k: digest[k] for k in ("id", "title", "created", "period_from", "period_to", "count", "items", "trial") if k in digest})
    save(index_path(topic["id"]), idx)
    log(f"  Článek {did}: {title} ({len(new)} zdrojů)")
    return digest


def md_to_html(md):
    try:
        import markdown
        return markdown.markdown(md, extensions=["tables"])
    except ImportError:
        return "<pre>" + md.replace("&", "&amp;").replace("<", "&lt;") + "</pre>"


def send_email(topic, digest):
    user, pwd = os.environ.get("GMAIL_USER"), os.environ.get("GMAIL_APP_PASSWORD")
    to = os.environ.get("EMAIL_TO") or user
    if not (user and pwd):
        log("  E-mail přeskočen (chybí GMAIL_USER / GMAIL_APP_PASSWORD).")
        return
    repo = os.environ.get("GITHUB_REPOSITORY", "")  # "vlastnik/repo", nastavuje GitHub Actions
    site = os.environ.get("SITE_URL") or (
        f"https://{repo.split('/')[0]}.github.io/{repo.split('/')[1]}/kefa_summary_index.html" if "/" in repo else "")
    link = f'<p><a href="{site}#{topic["id"]}/{digest["id"]}">Otevřít v Kefově sumarizátoru</a></p>' if site else ""
    msg = MIMEMultipart("alternative")
    msg["Subject"] = f"[{topic['name']}] {digest['title']}"
    msg["From"], msg["To"] = user, to
    msg.attach(MIMEText(digest["markdown"], "plain", "utf-8"))
    msg.attach(MIMEText(f"<div style='font-family:sans-serif;max-width:720px'>{link}{md_to_html(digest['markdown'])}</div>", "html", "utf-8"))
    with smtplib.SMTP_SSL("smtp.gmail.com", 465) as s:
        s.login(user, pwd)
        s.sendmail(user, [a.strip() for a in to.split(",")], msg.as_string())
    log(f"  E-mail odeslán na {to}.")


def process_topic(cfg, topic, state, force, trial=False, trial_podcast=False):
    log(f"== Téma {topic['name']}")
    items_path = DATA / "items" / f"{topic['id']}.json"
    items = load(items_path, [])
    by_id = {i["id"]: i for i in items}
    cutoff = (NOW - dt.timedelta(days=int(cfg.get("initial_days", 7)))).isoformat()

    quota_hit = False
    for src in topic.get("sources", []):
        if quota_hit:
            break
        if not src.get("enabled", True) or src.get("type") not in KINDS:
            continue
        try:
            vids = source_items(src)
            src.pop("error", None)
        except Exception as e:  # noqa: BLE001
            src["error"] = str(e)[:200]  # ukáže se v nastavení u zdroje
            log(f"  ! {src.get('handle') or src.get('url')}: {e}")
            continue
        web_done = 0
        for v in sorted(vids, key=lambda x: x["published"], reverse=True):
            if quota_hit or web_done >= MAX_WEB_PER_RUN:
                break
            old = by_id.get(v["id"])
            if old and old["status"] == "ok" and src.get("single"):
                src["done"] = True
            if old and (old["status"] == "ok" or old.get("attempts", 0) >= MAX_ATTEMPTS):
                continue
            if not old and not src.get("single") and v["published"] < cutoff:
                continue
            web_done += kind_of(v) == "web"
            it = old or {**{k: x for k, x in v.items() if not k.startswith("_")}, "status": "new", "attempts": 0}
            log(f"  {KINDS[kind_of(v)][0]}: {v['source']} – {v['title']}")
            try:
                it["summary_data"] = summarize_item(cfg["model"], v)
                it["status"], it["error"] = "ok", None
                if src.get("single"):
                    src["done"] = True
            except QuotaError as e:
                log(f"    ! {e} -> zbytek zpracuji při dalším běhu")
                quota_hit = True
                continue
            except Exception as e:  # noqa: BLE001
                it["attempts"] = it.get("attempts", 0) + 1
                it["status"], it["error"] = "error", str(e)[:300]
                if type(e).__name__ == "Unavailable":
                    it["attempts"] = MAX_ATTEMPTS
                if "Gemini HTTP 403" in it["error"] and kind_of(v) == "youtube":  # členské, soukromé nebo živé video: Gemini ho nenačte
                    it["attempts"] = MAX_ATTEMPTS
                    it["error"] = "Video není veřejně dostupné (členské, soukromé nebo živý přenos)."
                log(f"    ! {it['error']}")
            it["processed"] = NOW.isoformat()
            if not old:
                items.append(it)
                by_id[it["id"]] = it
            save(items_path, sorted(items, key=lambda x: x["published"], reverse=True)[:MAX_ITEMS])
            time.sleep(PAUSE)

    items.sort(key=lambda x: x["published"], reverse=True)
    save(items_path, items[:MAX_ITEMS])

    if trial:
        digest = make_digest(cfg, topic, items, trial=True)
        if digest and trial_podcast:
            build_podcast(cfg, topic, digest)
        return
    last = state.setdefault("last_digest", {}).get(topic["id"])
    if digest_due(topic, last, force):
        digest = make_digest(cfg, topic, items)
        if digest:
            state["last_digest"][topic["id"]] = NOW.isoformat()
            build_podcast(cfg, topic, digest)
            if topic.get("email"):
                try:
                    send_email(topic, digest)
                except Exception as e:  # noqa: BLE001
                    log(f"  ! E-mail se nepodařilo odeslat: {e}")


def build_podcast(cfg, topic, digest):
    try:
        import podcast
        podcast.make_podcast(cfg, topic, digest)
    except Exception as e:  # noqa: BLE001
        log(f"  ! Podcast se nepodařilo vytvořit: {type(e).__name__}: {str(e)[:500]}")
        text = "Bezplatný limit Gemini je vyčerpaný, zkus to později." if isinstance(e, QuotaError) else "Při vytváření nastala chyba, zkus to znovu."
        digest["audio_error"] = {"at": NOW.isoformat(), "text": text}  # web ukáže, proč podcast chybí
        save(digest_path(topic["id"], digest["id"]), digest)


def delete(topic, did, what):
    """Smaže článek (i s podcastem) nebo jen podcast. Plán dalšího článku se nemění."""
    if what not in DELETE_ACTIONS:
        sys.exit(f"Neznámý druh mazání: {what}")
    idx = load_index(topic["id"])
    entry = next((d for d in idx if d["id"] == did), None)
    if not entry:
        sys.exit(f"Článek {did} v tématu {topic['name']} není.")
    path = digest_path(topic["id"], did)
    import podcast
    digest = load(path, {"id": did})
    podcast.delete_episode(topic, digest)
    if what == "podcast":
        save(path, digest)
        log(f"  Podcast k článku {did} smazán.")
        return
    path.unlink(missing_ok=True)
    save(index_path(topic["id"]), [d for d in idx if d is not entry])
    if not entry.get("trial"):  # zkušební článek videa neblokoval, není co vracet ani vyřazovat
        items_path = DATA / "items" / f"{topic['id']}.json"
        items = load(items_path, [])
        for it in items:
            if it["id"] in entry["items"]:
                it.pop("skip", None)
                if what == "article":
                    it["skip"] = True
        save(items_path, items)
    log(f"  Článek {did} smazán ({what}).")


def podcast_for(cfg, topic, did=""):
    """Podcast k vybranému článku, bez ID k poslednímu."""
    idx = load(index_path(topic["id"]), [])
    if did:
        idx = [d for d in idx if d["id"] == did]
        if not idx:
            sys.exit(f"Článek {did} v tématu {topic['name']} není.")
    if not idx:
        log(f"  {topic['name']}: zatím žádný článek, podcast nevzniká.")
        return
    digest = load(DATA / "digests" / topic["id"] / f"{idx[0]['id']}.json", None)
    log(f"== Podcast k článku {digest['id']} ({topic['name']})")
    build_podcast(cfg, topic, digest)


def main():
    cfg = load(DATA / "config.json", None)
    if not cfg:
        sys.exit("Chybí docs/data/config.json")
    state = load(DATA / "state.json", {})
    only = (os.environ.get("TOPIC") or "").strip()
    force = os.environ.get("FORCE_DIGEST", "").lower() == "true"
    podcast_only = os.environ.get("PODCAST_ONLY", "").lower() == "true"
    trial = os.environ.get("TRIAL", "").lower() == "true"
    article_id = (os.environ.get("ARTICLE_ID") or "").strip()
    if article_id and not only:
        sys.exit("K ID článku chybí ID tématu.")
    delete_id = (os.environ.get("DELETE_ID") or "").strip()
    if delete_id:
        topic = next((t for t in cfg.get("topics", []) if t["id"] == only), None)
        if not topic:
            sys.exit(f"Neznámé téma: {only}")
        delete(topic, delete_id, os.environ.get("DELETE_WHAT", ""))
        return
    for topic in cfg.get("topics", []):
        if only and topic["id"] != only:
            continue
        if trial:
            process_topic(cfg, topic, state, force=False, trial=True, trial_podcast=podcast_only)
        elif podcast_only:
            podcast_for(cfg, topic, article_id)
        else:
            process_topic(cfg, topic, state, force)
    state["last_run"] = NOW.isoformat()
    save(DATA / "state.json", state)
    save(DATA / "config.json", cfg)  # doplněná ID kanálů, adresy RSS a chyby zdrojů


if __name__ == "__main__":
    main()

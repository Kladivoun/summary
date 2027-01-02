# © 2026 KeCl · v1.5
"""Kefův sumarizátor - audio podcast ze souhrnného článku.

1. Gemini napíše z článku scénář rozhovoru dvou moderátorů (česky).
2. Gemini TTS ho po částech namluví (dva hlasy).
3. Části se spojí a ffmpeg je převede do MP3.
4. MP3 se uloží do docs/podcast/audio (GitHub Pages ho servíruje jako audio/mpeg)
   a epizoda se přidá do RSS kanálu docs/podcast/<tema>.xml pro aplikaci Podcasty.
   Zkušební epizoda do RSS nejde, přehraje se jen na webu.
"""
import base64
import json
import os
import re
import subprocess
from email.utils import format_datetime
from xml.sax.saxutils import escape

import run  # sdílené funkce (gemini, load, save, log, cesty)

OUT = run.ROOT / "podcast_out"
FEEDS = run.ROOT / "docs" / "podcast"
AUDIO = FEEDS / "audio"
SPEAKERS = ("Adam", "Eva")
DEFAULT_VOICES = {"Adam": "Charon", "Eva": "Kore"}
WORDS_PER_MIN = 140
CHUNK_WORDS = 500          # cca 3,5 min audia na jeden dotaz (limit TTS je cca 11 min)
_tts_style = {"mode": None}

SCRIPT_PROMPT = """Napiš česky scénář podcastu „Kefův sumarizátor – {topic}“ za období {period}.
Moderují ho dva lidé: Adam a Eva. Mluví přirozeně, věcně a s lehkým nadhledem, střídají se, doplňují a občas si oponují.
Délka je důležitá: celkem MINIMÁLNĚ {words} slov (asi {minutes} minut poslechu), tedy zhruba {turns} replik po 3 až 6 větách.
Raději jdi do hloubky: u každého tématu a akcie vysvětli souvislosti a argumenty autorů z článku. Vycházej POUZE z článku níže, nic si nevymýšlej.
Struktura: krátké přivítání a o čem díl bude, hlavní témata týdne (u každého, který zdroj co tvrdí),
zmíněné akcie a názory autorů (jen pokud v článku jsou), kde se autoři shodují a kde ne, co si z týdne odnést, krátké rozloučení.
Piš pro poslech: žádné tabulky, odrážky, emoji ani zkratky; čísla a tickery piš tak, jak se vyslovují
(„Nvidia“, „dvacet šest procent“, „ticker M U, tedy Micron“). Kanály, podcasty a weby jmenuj jejich názvy.
Vrať pouze JSON: {{"title": "název dílu", "turns": [{{"speaker": "Adam", "text": "..."}}, {{"speaker": "Eva", "text": "..."}}]}}

ČLÁNEK:
{article}"""


def site_base():
    repo = os.environ.get("GITHUB_REPOSITORY", "kladivoun/summary")
    owner, name = repo.split("/")
    return f"https://{owner.lower()}.github.io/{name}/", repo


def count_words(data):
    return sum(len(t["text"].split()) for t in data["turns"])


def parse_script(text):
    """Gemini občas místo objektu vrátí seznam: buď zabalený objekt, nebo rovnou repliky."""
    data = json.loads(text)
    if isinstance(data, list):
        first = data[0] if data and isinstance(data[0], dict) else {}
        data = first if "turns" in first else {"turns": data}
    if not isinstance(data, dict):
        data = {}
    turns = data.get("turns")
    turns = [t for t in turns if isinstance(t, dict) and isinstance(t.get("text"), str)] if isinstance(turns, list) else []
    return {"title": data.get("title"), "turns": turns}


def write_script(cfg, topic, digest, minutes):
    target = minutes * WORDS_PER_MIN
    prompt = SCRIPT_PROMPT.format(topic=topic["name"], period=f"{digest['period_from']} až {digest['period_to']}",
                                  words=target, minutes=minutes, turns=round(target / 60), article=digest["markdown"])
    model = cfg.get("digest_model") or cfg["model"]
    text, _ = run.gemini(model, [{"text": prompt}], json_mode=True)
    data = parse_script(text)
    words = count_words(data)
    if words < 0.8 * target:  # model píše kratší scénáře, než má: jednou ho požádej o rozšíření
        run.log(f"    Scénář má jen {words} slov, prodlužuji ...")
        more = (f"Tento scénář má jen {words} slov, potřebuji alespoň {target}. Rozšiř ho: přidej repliky a jdi víc do hloubky "
                f"u každého tématu a akcie, stále jen podle článku. Vrať celý scénář ve stejném JSON formátu.\n\n"
                f"SCÉNÁŘ:\n{text}\n\nČLÁNEK:\n{digest['markdown']}")
        try:
            data2 = parse_script(run.gemini(model, [{"text": more}], json_mode=True)[0])
            if count_words(data2) > words:
                data = {"title": data2["title"] or data["title"], "turns": data2["turns"]}
        except (RuntimeError, ValueError) as e:  # kratší scénář je lepší než žádný podcast
            run.log(f"    Prodloužení se nepovedlo, použiju kratší scénář: {str(e)[:200]}")
    turns = [t for t in data.get("turns", []) if t.get("text") and t.get("speaker") in SPEAKERS]
    run.log(f"    Scénář: {len(turns)} replik, {sum(len(t['text'].split()) for t in turns)} slov")
    if len(turns) < 4:
        raise RuntimeError("Scénář podcastu je prázdný nebo neplatný.")
    return data.get("title") or digest["title"], turns


def chunks(turns):
    out, cur, n = [], [], 0
    for t in turns:
        w = len(t["text"].split())
        if cur and n + w > CHUNK_WORDS:
            out.append(cur)
            cur, n = [], 0
        cur.append(t)
        n += w
    if cur:
        out.append(cur)
    return out


def tts(cfg, turns):
    """Namluví část rozhovoru, vrátí (pcm bajty, vzorkovací frekvence)."""
    voices = {**DEFAULT_VOICES, **cfg.get("podcast_voices", {})}
    speech = {"multiSpeakerVoiceConfig": {"speakerVoiceConfigs": [
        {"speaker": s, "voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voices[s]}}} for s in SPEAKERS]}}
    gen = {"responseModalities": ["AUDIO"], "speechConfig": speech}
    transcript = "Namluv česky tento rozhovor podcastu mezi Adamem a Evou:\n" + \
        "\n".join(f"{t['speaker']}: {t['text']}" for t in turns)
    styles = [_tts_style["mode"]] if _tts_style["mode"] else ["metadata", "transcript"]
    last_err = None
    for style in styles:
        if style == "metadata":
            parts = [{"text": t["text"], "speech_metadata": {"speaker": t["speaker"]}} for t in turns]
        else:
            parts = [{"text": transcript}]
        try:
            res = run.gemini_raw(cfg.get("tts_model", "gemini-3.8-flash-tts"),
                                 {"contents": [{"role": "user", "parts": parts}], "generationConfig": gen})
        except RuntimeError as e:
            last_err = e
            if isinstance(e, run.QuotaError):
                raise
            run.log(f"    TTS styl {style} selhal: {str(e)[:200]}")
            continue
        for p in (res.get("candidates") or [{}])[0].get("content", {}).get("parts", []):
            inline = p.get("inlineData") or p.get("inline_data")
            if inline and inline.get("data"):
                _tts_style["mode"] = style
                return to_pcm(base64.b64decode(inline["data"]), inline.get("mimeType", ""))
        last_err = RuntimeError("TTS nevrátil audio: " + json.dumps(res)[:300])
    raise last_err


def to_pcm(raw, mime):
    if raw[:4] == b"RIFF":
        rate = int.from_bytes(raw[24:28], "little")
        i = raw.find(b"data", 12)
        return raw[i + 8:], rate
    m = re.search(r"rate=(\d+)", mime or "")
    return raw, int(m.group(1)) if m else 24000


def episodes_path(topic):
    return run.DATA / "podcast" / f"{topic['id']}.json"


def delete_episode(topic, digest):
    """Smaže MP3 a epizodu z RSS. Když podcast neexistuje, nic se nestane."""
    did, audio = digest["id"], digest.pop("audio", None)
    if audio:
        (AUDIO / audio["url"].rsplit("/", 1)[-1]).unlink(missing_ok=True)
    eps = run.load(episodes_path(topic), [])
    left = [e for e in eps if e["digest"] != did]
    if len(left) != len(eps):
        run.save(episodes_path(topic), left)
        write_feed(topic, left, site_base()[0])


def make_podcast(cfg, topic, digest):
    pc = topic.get("podcast", {})
    if not pc.get("enabled", True):
        return None
    minutes = int(pc.get("minutes", 15))
    run.log(f"  Podcast: píšu scénář ({minutes} min) ...")
    title, turns = write_script(cfg, topic, digest, minutes)
    pcm, rate = b"", 24000
    parts = chunks(turns)
    for i, part in enumerate(parts, 1):
        run.log(f"    Namlouvám část {i}/{len(parts)} ...")
        data, rate = tts(cfg, part)
        pcm += data
    OUT.mkdir(exist_ok=True)
    AUDIO.mkdir(parents=True, exist_ok=True)
    # Čas vzniku v názvu: nový podcast ke stejnému článku má jinou adresu, takže ho Podcasty nezamění se starým.
    fname = f"{topic['id']}-{digest['id']}-p{run.NOW:%Y%m%d%H%M%S}.mp3"
    (OUT / "audio.pcm").write_bytes(pcm)
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "s16le", "-ar", str(rate), "-ac", "1",
                    "-i", str(OUT / "audio.pcm"), "-ac", "1", "-ar", "44100", "-b:a", "64k",
                    str(AUDIO / fname)], check=True)
    (OUT / "audio.pcm").unlink()
    delete_episode(topic, digest)  # případný starší podcast ke stejnému článku
    duration = len(pcm) // (2 * rate)
    size = (AUDIO / fname).stat().st_size
    base, _ = site_base()
    url = f"{base}podcast/audio/{fname}"
    episode = {"id": digest["id"], "title": title, "url": url, "bytes": size, "duration": duration,
               "published": run.NOW.isoformat(), "digest": digest["id"]}
    if not digest.get("trial"):
        eps_path = episodes_path(topic)
        eps = [e for e in run.load(eps_path, []) if e["id"] != episode["id"]]
        eps.insert(0, episode)
        run.save(eps_path, eps)
        write_feed(topic, eps, base)
    digest.pop("audio_error", None)
    digest["audio"] = {"url": url, "duration": duration, "title": title, "script": turns}
    run.save(run.DATA / "digests" / topic["id"] / f"{digest['id']}.json", digest)
    run.log(f"  Podcast hotový: {title} ({duration // 60} min {duration % 60} s, {size // 1024} kB)")
    return episode


def write_feed(topic, eps, base):
    page = base + "kefa_summary_index.html#" + topic["id"]
    cover = base + "podcast/cover_v2.png"
    items = []
    for e in eps:
        dt_pub = run.dt.datetime.fromisoformat(e["published"])
        items.append(f"""    <item>
      <title>{escape(e['title'])}</title>
      <description>{escape('Souhrn videí, podcastů a článků k tématu ' + topic['name'] + '. Článek: ' + page + '/' + e['digest'])}</description>
      <enclosure url="{escape(e['url'])}" length="{e['bytes']}" type="audio/mpeg"/>
      <guid isPermaLink="false">{escape(e['url'])}</guid>
      <pubDate>{format_datetime(dt_pub)}</pubDate>
      <itunes:duration>{e['duration']}</itunes:duration>
      <itunes:explicit>false</itunes:explicit>
    </item>""")
    xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd" xmlns:atom="http://www.w3.org/2005/Atom">
  <channel>
    <title>{escape('Kefův sumarizátor – ' + topic['name'])}</title>
    <link>{escape(page)}</link>
    <atom:link href="{escape(base + 'podcast/' + topic['id'] + '.xml')}" rel="self" type="application/rss+xml"/>
    <language>cs</language>
    <description>{escape('Audio souhrn videí, podcastů a článků k tématu ' + topic['name'] + '. Generuje Kefův sumarizátor.')}</description>
    <itunes:author>Kefův sumarizátor</itunes:author>
    <itunes:image href="{escape(cover)}"/>
    <image><url>{escape(cover)}</url><title>{escape('Kefův sumarizátor – ' + topic['name'])}</title><link>{escape(page)}</link></image>
    <itunes:category text="Business"><itunes:category text="Investing"/></itunes:category>
    <itunes:explicit>false</itunes:explicit>
    <itunes:type>episodic</itunes:type>
{chr(10).join(items)}
  </channel>
</rss>
"""
    FEEDS.mkdir(parents=True, exist_ok=True)
    (FEEDS / f"{topic['id']}.xml").write_text(xml, encoding="utf-8")

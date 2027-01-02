# Kefův sumarizátor

Osobní souhrny YouTube kanálů, podcastů a článků podle témat (Gemini API, GitHub Actions, GitHub Pages). © 2026 KeCl · v1.5

- Web: `docs/kefa_summary_index.html` (GitHub Pages ze složky `/docs`)
- Zpracování: `pipeline/run.py` (podcasty a články `pipeline/sources.py`), spouští `.github/workflows/kefa_summary.yml` denně v 6:00 a ručně z webu
- Zkušební článek: vznikne z webu na vyžádání, neposouvá plán a videa z něj zůstávají pro řádný článek; mazání článků a podcastů také z webu
- Nastavení témat a zdrojů: `docs/data/config.json` (upravuje se z webu); je veřejné, soukromé RSS adresy předplatitelů sem nepatří
- Google přihlášení do nastavení: služba ve složce `worker/`, návod v [worker/README.md](worker/README.md), zapíná se v `docs/data/auth.json`

## Secrets (Settings → Secrets and variables → Actions)

| Název | Povinné | Popis |
| --- | --- | --- |
| `GEMINI_API_KEY` | ano | klíč z Google AI Studio |
| `GMAIL_USER` | ne | Gmail adresa, ze které se posílá |
| `GMAIL_APP_PASSWORD` | ne | heslo pro aplikace (Google účet → Zabezpečení) |
| `EMAIL_TO` | ne | příjemce, výchozí je `GMAIL_USER` |

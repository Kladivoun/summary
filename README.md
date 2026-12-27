# Kefův summarizátor

Osobní souhrny YouTube kanálů podle témat (Gemini API, GitHub Actions, GitHub Pages). (c) 2026 KeCl v1.0

- Web: `docs/kefa_summary_index.html` (GitHub Pages ze složky `/docs`)
- Zpracování: `pipeline/run.py`, spouští `.github/workflows/kefa_summary.yml` denně v 6:00 a ručně z webu
- Nastavení témat a zdrojů: `docs/data/config.json` (upravuje se z webu)

## Secrets (Settings → Secrets and variables → Actions)

| Název | Povinné | Popis |
| --- | --- | --- |
| `GEMINI_API_KEY` | ano | klíč z Google AI Studio |
| `GMAIL_USER` | ne | Gmail adresa, ze které se posílá |
| `GMAIL_APP_PASSWORD` | ne | heslo pro aplikace (Google účet → Zabezpečení) |
| `EMAIL_TO` | ne | příjemce, výchozí je `GMAIL_USER` |

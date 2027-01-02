# Google přihlášení do nastavení

© 2026 KeCl · v1.7

Služba na Cloudflare Workers ověří Google účet a teprve pak přečte nebo uloží nastavení, případně spustí zpracování nebo mazání. GitHub token drží u sebe, do prohlížeče se nedostane. Vše se vejde do bezplatných tarifů (Workers: 100 000 požadavků denně, sestavení 3 000 minut měsíčně).

Dokud je `docs/data/auth.json` prázdný, web funguje postaru s tokenem v prohlížeči.

## 1. Google: Client ID

1. Otevři [Google Auth Platform](https://console.cloud.google.com/auth/clients) a vyber nebo založ projekt.
2. Pokud si to vyžádá, vyplň název aplikace a e-mail a zvol publikum **External**.
3. **Clients → Create client → Web application**.
4. Do **Authorized JavaScript origins** přidej `https://kladivoun.github.io` (bez cesty). Redirect URI nech prázdné.
5. Zkopíruj **Client ID** (končí na `.apps.googleusercontent.com`). Není tajné. Client secret není potřeba.

## 2. GitHub: token pro službu

[Vytvoř fine-grained token](https://github.com/settings/personal-access-tokens/new) jen pro repozitář `summary` s oprávněními **Contents: Read and write** a **Actions: Read and write**. Po vypršení platnosti ho bude potřeba ve službě vyměnit.

## 3. Cloudflare: služba

1. V [Cloudflare](https://dash.cloudflare.com/) otevři **Workers & Pages → Create application → GitHub** a vyber repozitář `summary`.
2. Název musí být přesně `kefa-summary-auth`, kořenový adresář (root directory) `worker`, větev `main`. Pak **Save and Deploy**.
3. Ve službě otevři **Settings → Runtime variables and secrets** (ne podobnou sekci v části **Builds**, ta platí jen při sestavování) a přidej tři hodnoty. U každé zaškrtni **Secret**, jinak zůstane čitelná. Nakonec dej **Deploy**:

| Název | Hodnota |
| --- | --- |
| `GITHUB_TOKEN` | token z kroku 2 |
| `GOOGLE_CLIENT_ID` | Client ID z kroku 1 |
| `ALLOWED_EMAIL` | Google účet, který smí měnit nastavení (ideálně `@gmail.com`) |

4. V **Settings → Build → Build watch paths** nastav `worker/*`, aby se služba nesestavovala při každém uložení dat.

## 4. Zapnutí na webu

Do `docs/data/auth.json` doplň adresu služby (`https://kefa-summary-auth.….workers.dev`) a Client ID. Ani jedno není tajné.

## Počítadlo návštěv

Stejná služba drží i počet návštěv webu (`POST /hit` přičte, `GET /count` jen čte). Ukládá jediné číslo, žádné údaje o návštěvnících. Úložiště se založí samo při nasazení, nic se nenastavuje.

## Testy

`cd worker && npm test`

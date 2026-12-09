# RealYield Radar — Zautomatyzowany biznes (budżet 0 zł)

System pobiera codziennie dane z publicznego API DefiLlama, odrzuca pule oparte na pustej inflacji tokenów, generuje stronę pSEO (`dist/index.html`), kanał RSS (`dist/feed.xml`), gotowy plik produktowy CSV (`dist/data/weekly_report.csv`) oraz opcjonalnie wysyła alert na kanał Telegrama.

## Uruchomienie lokalne (natychmiast)

1. Uruchom testy:
   ```powershell
   python -m unittest discover -s tests
   ```
2. Wygeneruj stronę z prawdziwych danych sieciowych:
   ```powershell
   python src/radar.py
   ```
3. Otwórz plik `dist/index.html` w przeglądarce.

## Wdrożenie w chmurze za 0 zł (GitHub Actions + GitHub Pages)

1. Załóż darmowe konto na **GitHub.com** i utwórz **publiczne** repozytorium o nazwie `real-yield-radar` (publiczne repozytoria mają nielimitowane darmowe minuty w GitHub Actions).
2. Wgraj pliki tego projektu do repozytorium.
3. W ustawieniach repozytorium przejdź do **Settings -> Pages -> Build and deployment -> Source** i wybierz **GitHub Actions**.
4. *(Opcjonalnie, pod kanał Telegram)*:
   - Na Telegramie napisz do `@BotFather`, wpisz `/newbot` i skopiuj token.
   - Dodaj bota jako administratora do swojego publicznego kanału Telegram.
   - W repozytorium GitHub przejdź do **Settings -> Secrets and variables -> Actions -> New repository secret** i dodaj:
     - `TELEGRAM_BOT_TOKEN` — token od `@BotFather`
     - `TELEGRAM_CHAT_ID` — np. `@TwojKanalRealYield`
     - *(opcjonalnie)* `GEMINI_API_KEY` — darmowy klucz z Google AI Studio do podsumowań redakcyjnych.
5. Załóż darmowe konto na **Gumroad.com** (0 zł miesięcznie), wgraj wygenerowany plik `dist/data/weekly_report.csv` jako produkt płatny lub pakiet subskrypcyjny i wpisz jego link do `config.json`.
6. W zakładce **Actions** uruchom ręcznie workflow **Daily RealYield Radar** (`Run workflow`). Od tej pory system aktualizuje się sam codziennie o 07:00 UTC.

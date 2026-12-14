# Guida Pubblicazione su GitHub — PoE2 AI-Advisor

Segui questi step in ordine per pubblicare il progetto su GitHub in modo pulito, sicuro (senza esporre la tua `GEMINI_API_KEY` né i tuoi profili personali) e con una Release Windows pronta al download.

---

## Step 1 — Controllo Sicurezza & Pulizia (Obbligatorio)
Prima di fare il primo commit, verifica che **nessun dato personale** venga tracciato da Git:

1. Se non l'hai già fatto, elimina la cartella di riferimento `exile-advisor-1.11.0-beta/` (è comunque già esclusa in `.gitignore`).
2. Verifica che `.gitignore` escluda:
   * `.env` (contiene la tua `GEMINI_API_KEY` personale!)
   * `data/profiles/` (i tuoi personaggi e il tuo gear)
   * `data/config.json`, `data/eval_cache.db`, `data/*.log*`, `data/fuzz_corpus_cache.json`
   * `.venv/`, `dist/`, `build/`, `release/dist/`
3. I file in `data/` che **devono** finire su GitHub sono solo i cataloghi statici:
   * `data/class_skills.json`
   * `data/chance_bases.json`

---

## Step 2 — Crea il Repository su GitHub
1. Vai su [github.com/new](https://github.com/new).
2. Scegli un nome (es. `poe2-ai-advisor` o `PoE2-AI-Overlay`).
3. Imposta **Public** (o **Private** se preferisci).
4. **Non** spuntare *Add a README*, *.gitignore* o *License* (li abbiamo già / li aggiungiamo dal locale).
5. Clicca **Create repository** e copia l'URL (es. `https://github.com/<TUO_USER>/poe2-ai-advisor.git`).

---

## Step 3 — Primo Commit & Push (PowerShell)
Apri PowerShell nella cartella del progetto (`c:\Users\david\Desktop\PoE2 AI-Overlay`) ed esegui:

```powershell
# 1. Inizializza Git (se non già inizializzato)
git init
git branch -M main

# 2. Controlla quali file verranno aggiunti (VERIFICA che NON compaiano .env o data/profiles!)
git status

# 3. Aggiungi tutti i file consentiti da .gitignore
git add .

# 4. Doppio controllo sicurezza prima del commit
git status --short

# 5. Primo commit
git commit -m "Initial release: PoE2 AI-Advisor v1.0.0"

# 6. Collega il repository remoto e fai push
git remote add origin https://github.com/<TUO_USER>/poe2-ai-advisor.git
git push -u origin main
```

---

## Step 4 — Genera il Pacchetto Windows (`.exe` + `.zip` + SHA-256)
Esegui lo script automatico incluso in questa cartella:

```powershell
.\release\prepare_release.ps1 -Version "1.0.0"
```

Cosa fa lo script automaticamente:
1. Esegue l'intera suite `pytest -v` (blocca la build se un solo test fallisce).
2. Compila `PoE2-AI-Advisor.exe` standalone con PyInstaller (senza console nera, con icona personalizzata).
3. Crea un pacchetto pulito in `release/dist/PoE2-AI-Advisor-v1.0.0-win64.zip` contenente:
   * `PoE2-AI-Advisor.exe`
   * `assets/app_icon.png`
   * `data/class_skills.json` e `data/chance_bases.json`
   * `.env.example` e `README.md`
   * *(ZERO file personali: niente `.env`, niente `data/profiles/`, niente log)*
4. Calcola l'impronta `SHA-256` in `release/dist/SHA256SUMS.txt`.

---

## Step 5 — Pubblica la GitHub Release (`v1.0.0`)
1. Crea e pusha il tag di versione:
   ```powershell
   git tag -a v1.0.0 -m "PoE2 AI-Advisor v1.0.0"
   git push origin v1.0.0
   ```
2. Su GitHub, vai nella pagina del tuo repository → colonna di destra **Releases** → **Draft a new release**.
3. **Choose a tag:** seleziona `v1.0.0`.
4. **Release title:** `PoE2 AI-Advisor v1.0.0`.
5. **Description:** copia e incolla il contenuto di [RELEASE_NOTES_v1.0.0.md](RELEASE_NOTES_v1.0.0.md) e aggiungi in fondo l'hash presente in `release/dist/SHA256SUMS.txt`.
6. **Attach binaries:** trascina i 2 file da `release/dist/`:
   * `PoE2-AI-Advisor-v1.0.0-win64.zip`
   * `SHA256SUMS.txt`
7. Clicca **Publish release**!

---

## Step 6 — Aggiornamenti Futuri (Workflow rapido)
Per ogni nuova versione (es. `1.1.0`):
1. Aggiorna la versione in `pyproject.toml` e `src/poe2_overlay/__init__.py`.
2. Fai `git add .`, `git commit -m "..."`, `git push`.
3. Lancia `.\release\prepare_release.ps1 -Version "1.1.0"`.
4. Tagga `git tag -a v1.1.0 -m "v1.1.0"` + `git push origin v1.1.0` e carica il nuovo `.zip` su GitHub Releases.

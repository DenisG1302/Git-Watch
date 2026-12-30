<div align="center">
  <img src="gitwatch/static/favicon.svg" width="72" height="72" alt="Git Watch">
  <h1>Git Watch</h1>
  <p>Git repository updates in Telegram.</p>
  <p><strong>Python 3.11+ · local web dashboard · Raspberry Pi, Linux and Windows</strong></p>
  <p><a href="#quick-start">Quick start</a> · <a href="#screenshots">Screenshots</a> · <a href="README.ru.md">Русский</a></p>
</div>

---

Track commits and releases on GitHub, GitLab, GitFlic, GitVerse, Codeberg, Gitea, Gitee, GTA HUB and more. Git Watch checks each repository on its own schedule and sends updates to Telegram, even when your browser is closed.

![Git Watch dashboard with named monitors, Telegram status and check intervals](assets/screenshots/en/dashboard.png)

<p align="center"><sub>Actual English interface with demonstration data. Switch between English and Russian using EN / RU in the top bar.</sub></p>

## Features

| Feature | What it does |
| --- | --- |
| Commits | Watch all branches, the default branch or one selected branch |
| Releases | Stable versions by default, optional pre-releases, release notes and download links |
| Installed version | Mark or unmark a release on the dashboard, in a Telegram notification or with `/versions`. A new release shows the version you last marked. |
| Persistent history | SQLite storage, a 90-day event history and a queue that survives restarts |
| Tracking tags | Add up to 10 tags per monitor. Filter or group repositories and activity by tag. Your browser remembers each view. Use `/tags` in Telegram. |
| Tracking names | Use the project name or a custom name on the dashboard and in Telegram |
| Desktop and phone | Responsive dashboard, manual checks, pause controls and optional Telegram proxy |

## Quick start

Install **Python 3.11+**, clone this repository or download **Code → Download ZIP**, and open a terminal in the project folder.

**Linux / macOS**

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python run.py
```

<details>
<summary>Windows (PowerShell)</summary>

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe run.py
```

</details>

Open **http://127.0.0.1:8788**. Keep the process running. Press `Ctrl+C` to stop it.

The dashboard starts in your browser's language (English or Russian). Your selection in **EN / RU** is saved in the browser.

1. In **Settings**, enter a dedicated [BotFather](https://t.me/BotFather) bot token and your Telegram username. Save, then send `/start` to your bot.
2. For private GitHub repositories or a higher GitHub request limit, add a GitHub token. A fine-grained token needs **Contents: Read-only** for the selected repositories.
3. Click **Add repository** or send `/add` to the bot. Paste a repository URL and choose what to watch and how often. New monitors default to stable releases only, or version tags on Bitbucket and SourceHut. The first check saves existing versions silently.

Open **Supported hosts** in the form or send `/hosts` to see all 20 sites. Paste a public URL such as `https://gitlab.com/group/subgroup/repo` or `https://gitflic.ru/project/owner/repo`. The shortcut `owner/repo` and private access are specific to GitHub.

Bitbucket and SourceHut track tags as versions. SourceHut exposes the last 20 tags. GitLab, Bitbucket and SourceHut use tag names to identify pre-releases. GitFlic and GitVerse rely on data from public web pages.

## Screenshots

| Choose what to watch | Connect Telegram and GitHub |
| --- | --- |
| [![Repository setup with a branch selected](assets/screenshots/en/repository-setup.png)](assets/screenshots/en/repository-setup.png) | [![Connection settings with empty token fields and demo account details](assets/screenshots/en/settings.png)](assets/screenshots/en/settings.png) |

<details>
<summary>On your phone</summary>
<p align="center"><a href="assets/screenshots/en/mobile.png"><img src="assets/screenshots/en/mobile.png" width="360" alt="Git Watch dashboard on a phone"></a></p>
</details>

## Run automatically on Raspberry Pi / Linux

On Debian / Ubuntu, run these commands from the project folder:

```bash
sudo apt install -y python3 python3-venv git
sudo bash scripts/install.sh
```

This creates a systemd service bound to localhost. To use a trusted LAN, pass your device's private IP as the first argument to `install.sh`. For an installed Git checkout, update with `bash scripts/update.sh`.

**The dashboard has no login. Keep it on localhost or a trusted LAN. Do not expose it directly to the internet.** Tokens and settings are stored in `data/`, which is excluded from Git. Optional Telegram proxy URLs go in `data/telegram-proxy.json` under the `http` and `https` keys. Back up private data with `.venv/bin/python scripts/backup.py`. Keep the resulting `backups/` archives private.

<sub>Night lights from [NASA Earth Observatory, Black Marble 2016](https://science.nasa.gov/earth/earth-observatory/earth-at-night/maps/) · [Manrope](gitwatch/static/fonts/LICENSE) · [Lucide and Simple Icons](gitwatch/static/icons/LICENSE)</sub>

<div align="center">
  <img src="gitwatch/static/favicon.svg" width="72" height="72" alt="Git Watch">
  <h1>Git Watch</h1>
  <p>Обновления Git-репозиториев в Telegram.</p>
  <p><strong>Python 3.11+ · локальная веб-панель · Raspberry Pi, Linux и Windows</strong></p>
  <p><a href="#быстрый-запуск">Быстрый запуск</a> · <a href="#скриншоты">Скриншоты</a> · <a href="README.md">English</a></p>
</div>

---

Отслеживайте коммиты и релизы на GitHub, GitLab, GitFlic, GitVerse, Codeberg, Gitea, Gitee, GTA HUB и других площадках. Git Watch проверяет каждый репозиторий по своему расписанию и присылает обновления в Telegram даже при закрытом браузере.

![Панель Git Watch: имена отслеживаний, состояние Telegram и интервалы проверок](assets/screenshots/dashboard.png)

<p align="center"><sub>Настоящий интерфейс с демонстрационными данными. Русский и английский переключаются через RU / EN в верхней панели.</sub></p>

## Возможности

| Возможность | Что даёт |
| --- | --- |
| Коммиты | Все ветки, основная или одна выбранная ветка |
| Релизы | Стабильные версии, по желанию предварительные, описание изменений и ссылки на скачивание |
| Установленная версия | Поставьте или снимите отметку в карточке, в уведомлении Telegram или через `/versions`. После выхода обновления видно, какую версию вы отметили ранее. |
| Сохранение истории | SQLite, события за 90 дней и очередь, которая переживает перезапуск |
| Теги отслеживания | До 10 тегов на проект. Фильтруйте и группируйте репозитории и события по тегам. Браузер запоминает вид каждой страницы. В Telegram используйте `/tags`. |
| Имя отслеживания | В панели и Telegram отображается имя проекта или заданное вами имя |
| Компьютер и телефон | Адаптивная панель, ручная проверка, пауза и необязательный прокси для Telegram |

## Быстрый запуск

Установите **Python 3.11+**, клонируйте репозиторий или скачайте **Code → Download ZIP**. Откройте терминал в папке проекта.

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

Откройте **http://127.0.0.1:8788**. Оставьте процесс запущенным; для остановки нажмите `Ctrl+C`.

Панель выбирает русский или английский по настройкам браузера. Выбор в **RU / EN** сохраняется в браузере.

1. В **Настройках** укажите токен отдельного бота от [BotFather](https://t.me/BotFather) и свой ник в Telegram. Сохраните и отправьте боту `/start`.
2. Для приватных репозиториев GitHub или повышения лимита запросов к GitHub добавьте токен. Для fine-grained token достаточно **Contents: Read-only** у выбранных репозиториев.
3. Нажмите **Добавить репозиторий** или отправьте боту `/add`. Укажите репозиторий, выберите режим и интервал. По умолчанию отслеживаются только стабильные релизы, на Bitbucket и SourceHut — теги версий. Первый опрос запомнит существующие версии без уведомлений.

Все 20 площадок перечислены в форме под ссылкой **Поддерживаемые площадки** и в боте по команде `/hosts`. Вставьте адрес публичного проекта, например `https://gitlab.com/group/subgroup/repo` или `https://gitflic.ru/project/owner/repo`. Короткая запись `owner/repo` и доступ к приватным проектам работают только для GitHub.

На Bitbucket и SourceHut версии отслеживаются по тегам. В ленте SourceHut видны последние 20 тегов. Для GitLab, Bitbucket и SourceHut приложение определяет предварительные версии по имени тега. Для GitFlic и GitVerse используются данные публичных страниц.

## Скриншоты

| Выбор режима и интервала | Подключение Telegram и GitHub |
| --- | --- |
| [![Настройка репозитория с выбранной веткой](assets/screenshots/repository-setup.png)](assets/screenshots/repository-setup.png) | [![Настройки подключений: пустые поля токенов и демонстрационный аккаунт](assets/screenshots/settings.png)](assets/screenshots/settings.png) |

<details>
<summary>На телефоне</summary>
<p align="center"><a href="assets/screenshots/mobile.png"><img src="assets/screenshots/mobile.png" width="360" alt="Панель Git Watch на телефоне"></a></p>
</details>

## Автозапуск на Raspberry Pi / Linux

На Debian / Ubuntu выполните из папки проекта:

```bash
sudo apt install -y python3 python3-venv git
sudo bash scripts/install.sh
```

Установщик создаст службу systemd с доступом через localhost. Для доверенной локальной сети передайте локальный IP устройства первым аргументом `install.sh`. Установленный Git-клон обновляется командой `bash scripts/update.sh`.

**У панели нет авторизации. Используйте localhost или доверенную локальную сеть; не открывайте панель напрямую в интернет.** Токены и настройки хранятся в исключённом из Git каталоге `data/`. Необязательный прокси для Telegram задаётся в `data/telegram-proxy.json` ключами `http` и `https`. Резервную копию можно создать командой `.venv/bin/python scripts/backup.py`; архивы из `backups/` содержат приватные данные.

<sub>Ночные огни по данным [NASA Earth Observatory, Black Marble 2016](https://science.nasa.gov/earth/earth-observatory/earth-at-night/maps/) · [Manrope](gitwatch/static/fonts/LICENSE) · [Lucide и Simple Icons](gitwatch/static/icons/LICENSE)</sub>

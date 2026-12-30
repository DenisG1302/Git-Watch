import html
import json
import logging
import re
import secrets
import sqlite3
import threading
import time
from urllib.parse import quote
from .clients import (GitHub, Forgejo, Gitee, InputError, RemoteError, Telegram,
                      event_text, parse_repo, repo_title,
                      tracking_options, validate_display_name, validate_repo)
from .hosts import (GITHUB, GTAHUB, HOSTS, TAG_ONLY, change_url, host_label, qualified_name,
                    rate_key, repo_host, repo_path, repo_url, uses_tags, version_url)
from .bitbucket import Bitbucket
from .gitlab import GitLab
from .gitflic import GitFlic
from .gitverse import GitVerse
from .sourcehut import SourceHut
from .labels import validate_labels
from .store import Store
from .telegram_labels import label_text, show_labels
from .telegram_repos import MAIN_KEYBOARD, RepositoryDialogue
from .telegram_versions import VersionDialogue

log = logging.getLogger('gitwatch')


def initialized(repo):
    return ((repo['tracking'] == 'releases' or bool(repo['initialized']))
            and (repo['tracking'] == 'commits' or bool(repo['releases_initialized'])))


class Watcher:
    def __init__(self, directory):
        self.store = Store(directory)
        proxy_file = self.store.directory / 'telegram-proxy.json'
        proxies = json.loads(proxy_file.read_text(encoding='utf-8')) if proxy_file.exists() else {}
        if not isinstance(proxies, dict) or any(k not in ('http','https') or not isinstance(v,str) for k,v in proxies.items()):
            raise ValueError('Invalid telegram-proxy.json; expected an http/https proxy mapping')
        self.github = GitHub(self.store)
        adapters = {'gitlab':GitLab, 'gitflic':GitFlic, 'gitverse':GitVerse, 'bitbucket':Bitbucket,
                    'forgejo':Forgejo, 'gitee':Gitee, 'sourcehut':SourceHut}
        self.clients = {host:adapters[kind](self.store, host) for host, (_, kind) in HOSTS.items()
                        if host != GITHUB}
        self.gtahub = self.clients[GTAHUB]
        self.telegram = Telegram(proxies)
        self.repo_dialogue = RepositoryDialogue(self)
        self.versions = VersionDialogue(self)
        self.stop_event = threading.Event()
        self.wake = threading.Event()
        self.tg_lock = threading.RLock()
        self.check_lock = threading.Lock()
        self.checking = set()
        self.threads = []
        self.started_at = time.time()
        self.last_prune = 0
        self.next_send = 0

    def start(self):
        if self.threads:
            return
        for name, method in [('repositories',self.poll_once), ('telegram',self.telegram_once), ('delivery',self.deliver_once)]:
            thread = threading.Thread(target=self._loop, args=(name,method), name='gitwatch-'+name, daemon=True)
            self.threads.append(thread)
            thread.start()

    def stop(self):
        self.stop_event.set()
        self.wake.set()

    def _loop(self, name, method):
        while not self.stop_event.is_set():
            try:
                method()
            except Exception as exc:
                # Requests exceptions may contain secret-bearing URLs; never log their text.
                log.error('%s worker failed: %s', name, type(exc).__name__)
                self.store.put_meta('worker_'+name, {'error':'Временная ошибка. Повторяем автоматически.', 'at':time.time()})
            if name == 'repositories':
                self.wake.wait(1)
                self.wake.clear()
            else:
                self.stop_event.wait(1)

    def snapshot(self):
        settings = self.store.settings()
        repos = self.store.repos()
        for repo in repos:
            repo['heads'] = json.loads(repo['heads'])
            repo['latest_url'] = version_url(repo) if repo['latest_tag'] else ''
            repo['checking'] = repo['id'] in self.checking
            repo['enabled'] = bool(repo['enabled'])
            repo['include_prereleases'] = bool(repo['include_prereleases'])
            repo['initialized'] = initialized(repo)
            repo['installed'] = bool(repo['latest_tag'] and repo['release_key']
                                     and repo['release_key'] == repo['installed_key'])
            for key in ('latest_release', 'installed_release', 'installed_key'):
                del repo[key]
        events = self.store.events()
        labels_by_id = {repo['id']:repo['labels'] for repo in repos}
        for event in events:
            event['downloads'] = json.loads(event['downloads'])
            event['labels'] = labels_by_id.get(event.get('repo_id'), [])
        with self.store.transaction() as db:
            pending = db.execute("SELECT count(*) FROM events WHERE delivery='pending'").fetchone()[0]
            recent = db.execute('SELECT count(*) FROM events WHERE created>?', (time.time()-86400,)).fetchone()[0]
        tg_poll = self.store.meta('tg_poll', {})
        tg_send = self.store.meta('tg_send', {})
        errors = [h for h in (tg_poll,tg_send) if h.get('error')]
        error = max(errors, key=lambda h:h.get('at',0))['error'] if errors else ''
        return {
            'now':time.time(), 'started_at':self.started_at,
            'running':bool(self.threads) and all(t.is_alive() for t in self.threads),
            'repos':repos, 'events':events,
            'hosts':{host:{'label':label, 'kind':kind, 'tags':kind in TAG_ONLY}
                     for host, (label, kind) in HOSTS.items()},
            'cooldowns':self.cooldowns(repos),
            'stats':{'active':sum(r['enabled'] for r in repos),'events':recent,'pending':pending},
            'settings':{'revision':settings['revision'], 'github_configured':bool(settings['github_token']),
                'telegram':{'configured':bool(settings['telegram_token']), 'username':settings['username'],
                'bot_username':settings['bot_username'], 'connected':bool(settings['chat_id']),
                'proxy_enabled':bool(self.telegram.proxies), 'error':error}},
            'github':self.store.meta('github', {}),
            'gtahub':self.store.meta('gtahub', {}),
        }

    def source(self, name):
        host = repo_host(name)
        return self.github if host == GITHUB else self.clients[host]

    def cooldowns(self, repos):
        now = time.time()
        hosts = {repo_host(repo['full_name']) for repo in repos}
        with self.store.transaction() as db:
            return {host:until for host in hosts
                    if (until := self.store.meta(rate_key(host), {}, db).get('retry_at', 0)) > now}

    def resolve_repo(self, name):
        metadata = self.source(name).metadata(name)
        # Only the owner and project can be canonicalized by a remote API.
        canonical = qualified_name(metadata['full_name'], repo_host(name))
        return canonical, metadata

    def check_branch(self, name, branch):
        if HOSTS[repo_host(name)][1] in ('github', 'forgejo', 'gitee'):
            self.source(name).get('/repos/' + repo_path(name) + '/branches/' + quote(branch, safe=''))
        else:
            self.source(name).check_branch(name, branch)

    def branch_choices(self, value):
        name, metadata = self.resolve_repo(parse_repo(value))
        default = metadata.get('default_branch') or ''
        heads = self.source(name).heads({'full_name':name, 'mode':'all'})
        if not isinstance(heads, dict) or any(not isinstance(branch, str) or not branch for branch in heads):
            raise RemoteError('Сервер вернул некорректный список веток. Обнови список.')
        branches = sorted(heads, key=lambda branch:(branch != default, branch.casefold(), branch))
        return {'full_name':name, 'default_branch':default, 'branches':branches}

    def add_repo(self, body):
        display_name = validate_display_name(body.get('display_name', ''))
        labels = validate_labels(body.get('labels', []))
        tracking, prereleases = tracking_options(body)
        name, mode, branch, interval = validate_repo(body)
        with self.store.transaction() as db:
            if db.execute('SELECT 1 FROM repos WHERE full_name=?',(name,)).fetchone():
                raise InputError('Этот репозиторий уже добавлен. Измени его настройки в списке.')
            if db.execute('SELECT count(*) FROM repos').fetchone()[0] >= 100:
                raise InputError('Можно отслеживать до 100 репозиториев.')
        canonical, meta = self.resolve_repo(name)
        if tracking != 'releases' and mode == 'branch':
            self.check_branch(canonical, branch)
        try:
            with self.store.transaction() as db:
                cursor = db.execute("""INSERT INTO repos
                    (full_name,display_name,labels,url,description,mode,branch,interval_minutes,tracking,include_prereleases)
                    VALUES (?,?,?,?,?,?,?,?,?,?)""",
                    (canonical,display_name,json.dumps(labels),repo_url(canonical),str(meta.get('description') or '')[:500],
                     mode,branch,interval,tracking,prereleases))
                repo_id = cursor.lastrowid
        except sqlite3.IntegrityError:
            raise InputError('Этот репозиторий уже добавлен.') from None
        self.wake.set()
        return {'id':repo_id}

    def update_repo(self, repo_id, body):
        with self.store.transaction() as db:
            old = self.store.repo(repo_id, db)
            if not old:
                raise InputError('Репозиторий уже удалён.')
            if body.get('revision') != old['revision']:
                raise InputError('Настройки уже изменились. Обнови страницу и повтори.')
            display_name = validate_display_name(body.get('display_name', old['display_name']))
            labels = validate_labels(body.get('labels', old['labels']))
            tracking, prereleases = tracking_options(body, old)
            _, mode, branch, interval = validate_repo({**old, **body, 'url':old['url']})
            enabled = body.get('enabled', bool(old['enabled']))
            if type(enabled) is not bool:
                raise InputError('Некорректное состояние мониторинга.')
            # Editing a name or labels does not need a poll or a new baseline.
            if (
                mode, branch, interval, enabled, tracking, prereleases
            ) == (
                old['mode'], old['branch'], old['interval_minutes'], old['enabled'],
                old['tracking'], old['include_prereleases']
            ):
                if display_name != old['display_name'] or labels != old['labels']:
                    db.execute('UPDATE repos SET display_name=?,labels=?,revision=revision+1 WHERE id=?',
                               (display_name,json.dumps(labels),repo_id))
                return
            reset = (mode != old['mode'] or branch != old['branch']
                     or tracking == 'releases' or old['tracking'] == 'releases')
            reset_releases = tracking == 'commits' or old['tracking'] == 'commits'
            changed = tracking != old['tracking'] or prereleases != old['include_prereleases']
            if changed:
                # Don't deliver queued pushes after switching to releases only (or vice versa).
                db.execute("""UPDATE events SET delivery='skipped',error='Изменены настройки уведомлений.'
                    WHERE repo_id=? AND delivery='pending' AND
                    ((?='releases' AND kind NOT IN ('release','prerelease')) OR
                     (?='commits' AND kind IN ('release','prerelease')) OR
                     (?=0 AND kind='prerelease'))""", (repo_id, tracking, tracking, prereleases))
            if reset_releases and old['tracking'] != 'commits':
                db.execute('DELETE FROM seen_releases WHERE repo_id=?', (repo_id,))
            clear_latest = reset_releases or prereleases != old['include_prereleases']
            db.execute("""UPDATE repos SET mode=?,branch=?,interval_minutes=?,enabled=?,heads=?,initialized=?,
                tracking=?,include_prereleases=?,releases_initialized=?,latest_tag=?,next_check=?,last_error=?,
                display_name=?,labels=?,latest_release=?,release_key=?,revision=revision+1 WHERE id=?""",
                (mode,branch,interval,enabled,'{}' if reset else old['heads'],0 if reset else old['initialized'],
                 tracking,prereleases,0 if reset_releases else old['releases_initialized'],
                 '' if clear_latest else old['latest_tag'],
                 time.time(),'' if reset or changed else old['last_error'],display_name,json.dumps(labels),
                 '' if clear_latest else old['latest_release'],'' if clear_latest else old['release_key'],repo_id))
        self.wake.set()

    def set_installed(self, repo_id, release_key, installed):
        """Record a manual assertion for precisely the release shown to the user."""
        if (type(installed) is not bool or not isinstance(release_key, str)
                or not re.fullmatch(r'[0-9a-f]{16}', release_key)
                or type(repo_id) is not int or not 0 < repo_id < 2**63):
            raise InputError('Некорректная отметка версии.')
        with self.store.transaction() as db:
            repo = self.store.repo(repo_id, db)
            if (not repo or repo['tracking'] == 'commits' or not repo['latest_tag']
                    or repo['release_key'] != release_key):
                raise InputError('Версия изменилась или недоступна. Проверь актуальный релиз.')
            if installed:
                db.execute("""UPDATE repos SET installed_tag=latest_tag, installed_release=latest_release,
                              installed_key=release_key WHERE id=?""", (repo_id,))
            else:
                db.execute("""UPDATE repos SET installed_tag='', installed_release='', installed_key=''
                              WHERE id=? AND installed_key=release_key""", (repo_id,))
            return self.store.repo(repo_id, db)

    def remove_repo(self, repo_id):
        with self.store.transaction() as db:
            db.execute("UPDATE events SET delivery='skipped',error='Репозиторий удалён.' WHERE repo_id=? AND delivery='pending'", (repo_id,))
            db.execute('DELETE FROM repos WHERE id=?',(repo_id,))

    def request_check(self, repo_id=None):
        with self.store.transaction() as db:
            # A manual check never overrides a server rate-limit cooldown.
            sql = 'UPDATE repos SET next_check=? WHERE enabled=1'
            args = [time.time()]
            if repo_id is not None:
                sql += ' AND id=?'
                args.append(repo_id)
            db.execute(sql, args)
        self.wake.set()

    def poll_once(self):
        now = time.time()
        if now-self.last_prune > 86400:
            self.store.prune()
            self.last_prune = now
        due = [r for r in self.store.repos() if r['enabled'] and r['next_check'] <= now]
        if not due:
            return
        blocked = self.cooldowns(due)
        for repo in sorted(due, key=lambda r:r['next_check']):
            if repo_host(repo['full_name']) not in blocked:
                self.check_repo(repo['id'])
                break

    def _branch_changes(self, repo):
        source = self.source(repo['full_name'])
        heads = source.heads(repo)
        if not isinstance(heads,dict) or any(not isinstance(k,str) or not isinstance(v,str) or not re.fullmatch(r'[0-9a-f]{40,64}',v) for k,v in heads.items()):
            raise RemoteError('Сервер вернул некорректные данные веток. Повторим проверку.')
        old_heads = json.loads(repo['heads'])
        changes = []
        if repo['initialized']:
            for branch in sorted(set(old_heads) | set(heads)):
                old, new = old_heads.get(branch,''), heads.get(branch,'')
                if old == new:
                    continue
                # Bound optional requests when a mirror updates many branches at once.
                details = {'summary':'','author':'','commit_count':None}
                if new and len(changes) < 10:
                    details = source.details(repo['full_name'],old,new)
                kind = 'branch_created' if not old else 'branch_deleted' if not new else details.get('kind','push')
                url = change_url(repo, old, new)
                changes.append({'branch':branch,'old_sha':old,'sha':new,'kind':kind,'url':url,**{k:details.get(k) for k in ('summary','author','commit_count')}})
        return heads, changes

    def _fetch_releases(self, repo):
        name = repo['full_name']
        source = self.source(name)
        try:
            releases = source.releases(name)
        except RemoteError as exc:
            if isinstance(source, Forgejo) and exc.status == 403:
                raise RemoteError(host_label(name) + ' · Нет доступа к релизам. Для отслеживания веток выбери «Только коммиты».',
                                  status=403) from None
            raise
        if not isinstance(source, GitFlic) or not repo['releases_initialized']:
            return releases
        # The public GitFlic list has no files. Load details for new notifications
        # before entering the write transaction, without replaying the baseline.
        with self.store.transaction() as db:
            seen = set(map(tuple, db.execute('SELECT release_id,kind FROM seen_releases WHERE repo_id=?',
                                            (repo['id'],))))
        for i in range(len(releases)-1, max(-1, len(releases)-11), -1):
            item = releases[i]
            if ((item['release_id'], item['kind']) not in seen
                    and (item['kind'] == 'release' or repo['include_prereleases'])):
                releases[i] = source.enrich_release(name, item)
        return releases

    def _record_releases(self, db, repo, releases, changes):
        latest = None
        latest_added = False
        for release in releases:
            # Remember filtered pre-releases too. Enabling them must not replay old versions.
            added = db.execute('INSERT OR IGNORE INTO seen_releases VALUES (?,?,?)',
                               (repo['id'], release['release_id'], release['kind'])).rowcount
            if release['kind'] == 'prerelease' and not repo['include_prereleases']:
                continue
            latest = release
            latest_added = bool(added)
            if added and repo['releases_initialized']:
                changes.append(release)
        tag = latest['tag'] if latest else ''
        identity = f"{latest['kind']}:{latest['release_id']}" if latest else ''
        # A re-created release or promotion to stable may reuse the same tag.
        # Adopt a legacy tag's ID only if the release was already seen.
        same = tag == repo['latest_tag'] and (
            repo['latest_release'] == identity or (not repo['latest_release'] and not latest_added)
        )
        key = ''
        if latest:
            key = repo['release_key'] if same and repo['release_key'] else secrets.token_hex(8)
            if latest_added and repo['releases_initialized']:
                changes[-1] = {**latest, 'release_key':key}
        db.execute("""UPDATE repos SET releases_initialized=1, latest_tag=?, latest_release=?, release_key=?
                      WHERE id=?""", (tag, identity, key, repo['id']))
        if latest and repo['installed_tag'] == tag and (
            repo['installed_release'] == identity or repo['installed_key'] == key
        ):
            db.execute('UPDATE repos SET installed_key=?, installed_release=? WHERE id=?',
                       (key, identity, repo['id']))

    def check_repo(self, repo_id):
        if not self.check_lock.acquire(blocking=False):
            return
        repo = None
        try:
            repo = self.store.repo(repo_id)
            if not repo or not repo['enabled']:
                return
            self.checking.add(repo_id)
            heads = releases = None
            changes, errors = [], []
            # A failed request must not advance that source or block the other one.
            if repo['tracking'] != 'commits':
                try:
                    releases = self._fetch_releases(repo)
                except RemoteError as exc:
                    errors.append(exc)
            if repo['tracking'] != 'releases':
                try:
                    heads, changes = self._branch_changes(repo)
                except RemoteError as exc:
                    errors.append(exc)
            now = time.time()
            retry_at = max([now + repo['interval_minutes']*60] + [e.retry_at for e in errors])
            error = str(errors[0]) if errors else ''
            if not error and heads == {} and repo['mode'] != 'all':
                error = 'Ветка пока не существует. Продолжаем наблюдение.'
            with self.store.transaction() as db:
                current = self.store.repo(repo_id, db)
                # SQLite may reuse the ID if a monitor was removed during the request.
                if (not current or current['full_name'] != repo['full_name']
                        or current['revision'] != repo['revision'] or not current['enabled']):
                    return
                if heads is not None:
                    db.execute('UPDATE repos SET heads=?,initialized=1 WHERE id=?', (json.dumps(heads), repo_id))
                if releases is not None:
                    self._record_releases(db, current, releases, changes)
                settings = self.store.settings(db)
                delivery = 'pending' if settings['telegram_token'] and settings['username'] else 'disabled'
                for event in changes:
                    db.execute("""INSERT INTO events
                        (repo_id,full_name,branch,kind,old_sha,sha,summary,author,commit_count,url,created,
                         delivery,generation,tag,downloads,display_name,release_key) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (repo_id,repo['full_name'],event.get('branch',''),event['kind'],event.get('old_sha',''),
                         event.get('sha',''),event['summary'],event.get('author',''),event.get('commit_count'),
                         event['url'],now,delivery,settings['generation'],event.get('tag',''),
                         json.dumps(event.get('downloads',[])),repo['display_name'],event.get('release_key','')))
                db.execute('UPDATE repos SET last_checked=?,next_check=?,last_error=?,last_change=? WHERE id=?',
                           (now,retry_at,error,now if changes else repo['last_change'],repo_id))
        except Exception as exc:
            log.error('Repository check failed: %s',type(exc).__name__)
            if repo:
                with self.store.transaction() as db:
                    db.execute('UPDATE repos SET next_check=?,last_error=? WHERE id=? AND revision=? AND full_name=?',
                        (time.time()+repo['interval_minutes']*60,'Не удалось обработать ответ сервера. Повторим проверку автоматически.',repo_id,repo['revision'],repo['full_name']))
        finally:
            self.checking.discard(repo_id)
            self.check_lock.release()

    def configure_telegram(self, body):
        username = body.get('username', '')
        if not isinstance(username,str) or not re.fullmatch(r'@?[a-zA-Z0-9_]{1,32}', username.strip()):
            raise InputError('Укажи @ник своего личного Telegram-аккаунта.')
        username = username.strip().lstrip('@').lower()
        with self.tg_lock:
            old = self.store.settings()
            if body.get('revision') != old['revision']:
                raise InputError('Подключения уже изменились. Открой настройки заново.')
            token = body.get('token') or old['telegram_token']
            if not isinstance(token,str) or not re.fullmatch(r'\d+:[A-Za-z0-9_-]{20,}',token.strip()):
                raise InputError('Укажи токен бота, полученный у @BotFather.')
            token = token.strip()
            bot = self.telegram.call(token,'getMe',{})
            hook = self.telegram.call(token,'getWebhookInfo',{})
            if hook.get('url'):
                raise InputError('У этого бота включён webhook другого приложения. Создай отдельного бота в @BotFather.')
            if not bot.get('is_bot') or not bot.get('username'):
                raise InputError('Telegram не подтвердил бота.')
            changed = token != old['telegram_token'] or username != old['username']
            with self.store.transaction() as db:
                current = self.store.settings(db)
                if current['revision'] != old['revision']:
                    raise InputError('Подключения уже изменились. Открой настройки заново.')
                current.update(telegram_token=token,username=username,bot_username=bot['username'],revision=current['revision']+1)
                if changed:
                    current.update(chat_id=0,binding_after=int(time.time()),offset=0,generation=current['generation']+1)
                    db.execute("UPDATE events SET delivery='skipped',error='Получатель Telegram изменён.' WHERE delivery='pending'")
                    db.execute("DELETE FROM meta WHERE key IN ('telegram_add_repo','telegram_label_page')")
                self.store.save_settings(current,db)
            self.store.put_meta('tg_poll',{})
            self.store.put_meta('tg_send',{})

    def disconnect_telegram(self):
        with self.tg_lock, self.store.transaction() as db:
            current = self.store.settings(db)
            current.update(telegram_token='',username='',bot_username='',chat_id=0,offset=0,generation=current['generation']+1,revision=current['revision']+1)
            self.store.save_settings(current,db)
            db.execute("UPDATE events SET delivery='skipped',error='Telegram отключён.' WHERE delivery='pending'")
            db.execute("DELETE FROM meta WHERE key IN ('telegram_add_repo','telegram_label_page')")
        self.store.put_meta('tg_poll',{})
        self.store.put_meta('tg_send',{})

    def configure_github(self, body):
        old = self.store.settings()
        if body.get('revision') != old['revision']:
            raise InputError('Подключения уже изменились. Открой настройки заново.')
        token = body.get('token')
        if not isinstance(token,str) or len(token)>300 or any(c.isspace() for c in token.strip()):
            raise InputError('Некорректный GitHub-токен.')
        token = token.strip()
        if token:
            # A replacement token must be testable even after the previous token hit its quota.
            self.store.put_meta('github',{})
            self.github.get('/user', token=token)
        with self.store.transaction() as db:
            current = self.store.settings(db)
            if current['revision'] != old['revision']:
                raise InputError('Подключения уже изменились. Открой настройки заново.')
            current.update(github_token=token,revision=current['revision']+1)
            self.store.save_settings(current,db)
        self.store.put_meta('github',{})
        self.request_check()

    def _send(self, settings, text, keyboard=False, *, inline=None):
        delay = max(self.next_send,self.store.meta('tg_send',{}).get('retry_at',0))-time.time()
        if delay > 2:
            raise RemoteError('Telegram ограничил частоту сообщений. Отправка продолжится автоматически.',time.time()+delay,429)
        if delay > 0 and self.stop_event.wait(delay):
            return
        payload = {'chat_id':settings['chat_id'],'text':text,'parse_mode':'HTML','link_preview_options':{'is_disabled':True}}
        if inline:
            payload['reply_markup'] = {'inline_keyboard':inline}
        elif keyboard:
            payload['reply_markup'] = {'keyboard':MAIN_KEYBOARD if keyboard is True else keyboard,'resize_keyboard':True}
        try:
            self.telegram.call(settings['telegram_token'],'sendMessage',payload)
        except RemoteError as exc:
            self.store.put_meta('tg_send',{'error':str(exc),'retry_at':exc.retry_at,'at':time.time()})
            raise
        finally:
            self.next_send = time.time()+1.1
        self.store.put_meta('tg_send',{'at':time.time()})

    def test_telegram(self):
        with self.tg_lock:
            current = self.store.settings()
            if not current['chat_id']:
                raise InputError('Сначала отправь боту /start со своего аккаунта.')
            self._send(current,'<b>Git Watch подключён</b>\nТестовое уведомление. Здесь будут появляться уведомления о коммитах и релизах по твоим настройкам.'+ ('\nСоединение через настроенный прокси.' if self.telegram.proxies else ''),keyboard=True)

    def telegram_once(self):
        settings = self.store.settings()
        health = self.store.meta('tg_poll',{})
        if not settings['telegram_token'] or not settings['username'] or health.get('retry_at',0)>time.time():
            return
        try:
            updates = self.telegram.call(settings['telegram_token'],'getUpdates',{'offset':settings['offset'],'timeout':20,'allowed_updates':['message','callback_query']})
            for update in updates:
                with self.tg_lock:
                    current = self.store.settings()
                    if current['generation'] != settings['generation']:
                        return
                    try:
                        self.process_update(update,current)
                    finally:
                        with self.store.transaction() as db:
                            current = self.store.settings(db)
                            if current['generation'] == settings['generation']:
                                current['offset'] = max(current['offset'],update['update_id']+1)
                                self.store.save_settings(current,db)
            if self.store.settings()['generation'] == settings['generation']:
                self.store.put_meta('tg_poll',{'at':time.time()})
        except RemoteError as exc:
            if self.store.settings()['generation'] == settings['generation']:
                self.store.put_meta('tg_poll',{'error':str(exc),'at':time.time(),'retry_at':max(exc.retry_at,time.time()+(60 if exc.status==409 else 15))})

    def process_update(self, update, settings):
        if 'callback_query' in update:
            return self.versions.callback(update['callback_query'], settings)
        message = update.get('message',{})
        user, chat = message.get('from',{}), message.get('chat',{})
        user_id = user.get('id')
        if type(user_id) is not int or user_id<=0 or user.get('is_bot') or chat.get('type')!='private' or chat.get('id')!=user_id:
            return False
        if str(user.get('username','')).lower() != settings['username']:
            return False
        if settings['chat_id'] and settings['chat_id'] != user_id:
            return False
        if message.get('date',0)<settings['binding_after']:
            return False
        text = str(message.get('text','')).strip()
        command = text.split()[0].split('@')[0].lower() if text else ''
        if not settings['chat_id']:
            if command != '/start':
                return False
            with self.store.transaction() as db:
                current = self.store.settings(db)
                if current['generation']!=settings['generation']:
                    return False
                current['chat_id'] = user_id
                self.store.save_settings(current,db)
                settings = current
        if command == '/start':
            self.repo_dialogue.clear()
        if command in ('/start','/help'):
            self._send(settings,'<b>Git Watch</b>\nЛичный чат привязан. Доступ разрешён только тебе.\n\n/add — добавить репозиторий\n/tags — теги отслеживаний\n'
                       '<code>/tags тег</code> — отфильтровать\n'
                       '<code>/tags номер = теги через запятую</code> — заменить теги\n'
                       '<code>/tags номер = -</code> — снять все теги\n'
                       '/versions — отметить установленные версии\n/status — состояние репозиториев\n/check — проверить сейчас\n/repos — список репозиториев\n/cancel — отменить добавление\n\nМожно просто прислать ссылку на репозиторий. Список площадок — /hosts. Незавершённое добавление продолжается командой /add.',keyboard=self.repo_dialogue.keyboard(settings))
        elif command == '/tags' or text == '🏷 Теги':
            parts = text.split(maxsplit=1)
            show_labels(self, settings, parts[1] if command == '/tags' and len(parts) == 2 else '')
        elif command == '/hosts':
            lines = ['<b>Поддерживаемые площадки</b>', '']
            for host, (label, kind) in HOSTS.items():
                suffix = ' · теги' if kind in TAG_ONLY else ''
                lines.append(f'{html.escape(label)} · <code>{html.escape(host)}</code>{suffix}')
            lines.append('\nПришли HTTPS-ссылку на проект. Для GitHub достаточно <code>owner/repo</code>.')
            self._send(settings,'\n'.join(lines),keyboard=self.repo_dialogue.keyboard(settings))
        elif command == '/versions' or text == '📦 Версии':
            self.versions.show(settings)
        elif self.repo_dialogue.handle(update,settings,text,command):
            return True
        elif command == '/check' or text == '↻ Проверить':
            self.request_check()
            self._send(settings,'Проверка активных репозиториев запрошена. Новые изменения придут отдельными сообщениями.',keyboard=self.repo_dialogue.keyboard(settings))
        elif command in ('/status','/repos') or text == '📊 Статус':
            repos = self.store.repos()
            lines = ['<b>Git Watch · Статус</b>',f'Активны: {sum(bool(r["enabled"]) for r in repos)} из {len(repos)}','']
            # Reserve space for the heading and continuation notice in a Telegram message.
            remaining = 3900
            for index, repo in enumerate(repos):
                state = 'Пауза' if not repo['enabled'] else 'Ошибка проверки' if repo['last_error'] else 'Наблюдение' if initialized(repo) else 'Первый опрос'
                versions = 'Теги' if uses_tags(repo['full_name']) else 'Релизы'
                scope = {'commits':'Коммиты', 'releases':versions, 'both':'Коммиты и ' + versions.lower()}[repo['tracking']]
                if repo['include_prereleases']:
                    scope += ' + бета'
                host = host_label(repo['full_name'])
                line = f"{repo_title(repo)} · {host} · {scope} · {state} · {repo['interval_minutes']} мин"
                if repo['labels']:
                    line += ' · ' + label_text(repo['labels'])
                remaining -= len(line.encode('utf-16-le')) // 2 + 1
                if index == 20 or remaining < 0:
                    lines.append('Остальные репозитории доступны на сайте.')
                    break
                lines.append(html.escape(line))
            if not repos:
                lines.append('Нажми «➕ Добавить репозиторий» или отправь /add, чтобы начать наблюдение.')
            self._send(settings,'\n'.join(lines),keyboard=self.repo_dialogue.keyboard(settings))
        elif text:
            self._send(settings,'Доступные команды: /add, /hosts, /tags, /versions, /status, /repos, /check, /cancel. Для продолжения добавления отправь /add.',keyboard=self.repo_dialogue.keyboard(settings))
        return True

    def deliver_once(self):
        with self.tg_lock:
            settings = self.store.settings()
            if not settings['telegram_token'] or not settings['chat_id']:
                return
            if self.store.meta('tg_send',{}).get('retry_at',0)>time.time():
                return
            with self.store.transaction() as db:
                row = db.execute("SELECT * FROM events WHERE delivery='pending' AND next_attempt<=? ORDER BY id LIMIT 1",(time.time(),)).fetchone()
                if not row:
                    return
                event = dict(row)
                if event['generation'] != settings['generation']:
                    db.execute("UPDATE events SET delivery='skipped',error='Получатель Telegram изменён.' WHERE id=?",(event['id'],))
                    return
                repo = self.store.repo(event['repo_id'], db)
            text = event_text(event)
            if repo and repo['labels']:
                tagged = text + '\n' + html.escape(label_text(repo['labels']))
                if len(html.unescape(re.sub('<[^>]+>', '', tagged)).encode('utf-16-le')) <= 8192:
                    text = tagged
            try:
                self._send(settings,text,inline=self.versions.event_keyboard(event,settings))
            except RemoteError as exc:
                with self.store.transaction() as db:
                    retry = max(exc.retry_at,time.time()+min(3600,15*2**min(event['attempts'],8)))
                    db.execute('UPDATE events SET attempts=attempts+1,next_attempt=?,error=? WHERE id=?',(retry,str(exc),event['id']))
                return
            with self.store.transaction() as db:
                db.execute("UPDATE events SET delivery='sent',error='' WHERE id=?",(event['id'],))

"""Telegram controls for recording which releases the owner installed."""
import html
import re

from .clients import InputError, RemoteError
from .hosts import GITHUB, host_label, repo_host


PAGE_SIZE = 6
# Navigation: v:generation:page. An action also binds the desired state, repo ID
# and release key. 'e' marks a release notification whose text must stay intact.
CALLBACK = re.compile(r'v:([0-9]{1,19}):(e|[0-9]{1,2})(?::([01]):([1-9][0-9]{0,18}):([0-9a-f]{16}))?')


def _short(text, limit):
    return text if len(text) <= limit else text[:limit-1] + '…'


def _name(repo):
    return repo['display_name'] or repo['full_name'].rsplit('/', 1)[-1]


def _button(repo, generation, page, position=None):
    installed = repo['release_key'] == repo['installed_key']
    if page == 'e':
        label = '✓ Установлено · снять отметку' if installed else 'Отметить версию как установленную'
    else:
        action = 'Снять отметку' if installed else 'Отметить'
        label = f'{position}. {_short(_name(repo), 22)} · {action}'
    data = f'v:{generation}:{page}:{int(not installed)}:{repo["id"]}:{repo["release_key"]}'
    return {'text':label, 'callback_data':data}


class VersionDialogue:
    def __init__(self, watcher):
        self.w = watcher

    def _menu(self, generation, page=0):
        repos = [r for r in self.w.store.repos() if r['tracking'] in ('releases', 'both')]
        pages = max(1, (len(repos)+PAGE_SIZE-1)//PAGE_SIZE)
        page = min(page, pages-1)
        title = '<b>📦 Версии</b>'
        if pages > 1:
            title += f' · {page+1}/{pages}'
        if not repos:
            return title + '\nДобавь репозиторий с отслеживанием версий через /add.', []
        lines, rows = [title], []
        start = page * PAGE_SIZE
        for position, repo in enumerate(repos[start:start+PAGE_SIZE], start+1):
            name = f'{position}. ' + html.escape(_short(_name(repo), 48))
            if repo_host(repo['full_name']) != GITHUB:
                name += ' · ' + host_label(repo['full_name'])
            if not repo['enabled']:
                name += ' · пауза'
            if not repo['latest_tag'] or not repo['release_key']:
                lines.append(f'{name} · нет данных о версиях')
                continue
            tag = html.escape(_short(repo['latest_tag'], 40))
            if repo['release_key'] == repo['installed_key']:
                state = '✓ Установлено'
            elif repo['installed_tag'] == repo['latest_tag']:
                state = '↑ Новый выпуск'
            elif repo['installed_tag']:
                previous = html.escape(_short(repo['installed_tag'], 40))
                state = f'↑ Обновление с <code>{previous}</code>'
            else:
                state = '○ Нет отметки'
            lines.append(f'{name} · <code>{tag}</code>\n{state}')
            rows.append([_button(repo, generation, page, position)])
        navigation = []
        if page:
            navigation.append({'text':'‹ Назад', 'callback_data':f'v:{generation}:{page-1}'})
        if page + 1 < pages:
            navigation.append({'text':'Далее ›', 'callback_data':f'v:{generation}:{page+1}'})
        if rows:
            lines.append('Отметь установленные версии в Git Watch кнопками ниже.')
        if navigation:
            rows.append(navigation)
        return '\n\n'.join(lines), rows

    def show(self, settings):
        text, rows = self._menu(settings['generation'])
        self.w._send(settings, text, inline=rows or None)

    def event_keyboard(self, event, settings):
        if (event.get('kind') not in ('release', 'prerelease') or not event.get('release_key')
                or not event.get('repo_id') or event.get('generation') != settings['generation']):
            return None
        repo = self.w.store.repo(event['repo_id'])
        if (not repo or repo['tracking'] == 'commits' or repo['latest_tag'] != event['tag']
                or repo['release_key'] != event['release_key']):
            return None
        return [[_button(repo, settings['generation'], 'e')]]

    def _call(self, settings, method, **payload):
        # A stale query or deleted message should never stop the getUpdates batch.
        try:
            self.w.telegram.call(settings['telegram_token'], method, payload)
        except RemoteError:
            pass

    def callback(self, query, settings):
        if not isinstance(query, dict):
            return False
        user, message = query.get('from'), query.get('message')
        if not isinstance(user, dict) or not isinstance(message, dict):
            return False
        chat, message_id = message.get('chat'), message.get('message_id')
        chat_id, generation = settings['chat_id'], settings['generation']
        if (not chat_id or not settings['username'] or not settings['telegram_token']
                or not isinstance(chat, dict) or chat.get('type') != 'private'
                or type(chat.get('id')) is not int or chat['id'] != chat_id
                or type(user.get('id')) is not int or user['id'] != chat_id or user.get('is_bot')
                or str(user.get('username', '')).lower() != settings['username']
                or type(message_id) is not int or message_id <= 0
                or type(message.get('date', 0)) is not int or message.get('date', 0) < settings['binding_after']
                or not isinstance(query.get('id'), str) or not query['id']):
            return False
        data = query.get('data')
        match = CALLBACK.fullmatch(data) if isinstance(data, str) and len(data) <= 64 else None
        if not match or int(match[1]) != generation or (match[2] == 'e' and not match[3]):
            self._call(settings, 'answerCallbackQuery', callback_query_id=query['id'], text='Открой /versions заново.')
            return False
        _, page, action, repo_id, key = match.groups()
        answer = ''
        repo = None
        if action is not None:
            try:
                if int(repo_id) >= 2**63:
                    raise InputError
                repo = self.w.set_installed(int(repo_id), key, action == '1')
                answer = 'Версия отмечена как установленная.' if action == '1' else 'Отметка снята.'
            except InputError:
                answer = 'Версия устарела. Проверь /versions.'
        payload = {'callback_query_id':query['id']}
        if answer:
            payload['text'] = answer
        self._call(settings, 'answerCallbackQuery', **payload)
        if page == 'e':
            rows = [[_button(repo, generation, page)]] if repo else []
            self._call(settings, 'editMessageReplyMarkup', chat_id=chat_id, message_id=message_id,
                       reply_markup={'inline_keyboard':rows})
        else:
            text, rows = self._menu(generation, int(page))
            self._call(settings, 'editMessageText', chat_id=chat_id, message_id=message_id,
                       text=text, parse_mode='HTML', link_preview_options={'is_disabled':True},
                       reply_markup={'inline_keyboard':rows})
        return True

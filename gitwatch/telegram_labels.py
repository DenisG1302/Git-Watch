"""List, filter and edit the owner's custom monitor tags in Telegram."""
import html
import re
import time

from .hosts import InputError
from .labels import validate_labels


PAGE_KEY = 'telegram_label_page'
STALE = 'Список изменился или устарел. Открой /tags и проверь номер отслеживания.'


def label_text(labels):
    return ' '.join('#' + tag for tag in labels)


def _sort_key(repo):
    labels = sorted(label.casefold() for label in repo['labels'])
    return not labels, labels, (repo['display_name'] or repo['full_name']).casefold(), repo['id']


def _pages(repos):
    # Reserve room for the heading, page links and examples. Telegram counts
    # the visible text after parsing HTML, including both units of emoji.
    pages = [[]]
    available = 3400
    for repo in sorted(repos, key=_sort_key):
        name = repo['full_name']
        if repo['display_name']:
            name = f"{repo['display_name']} ({name})"
        line = f"{repo['id']}. {name}\n{label_text(repo['labels']) or 'Без тегов'}"
        size = len(line.encode('utf-16-le')) // 2 + 2
        if size > available:
            pages.append([])
            available = 3400
        available -= size
        pages[-1].append((repo, html.escape(line)))
    return pages


def _edit(watcher, settings, repo_id, value):
    labels = validate_labels([] if value == '-' else value.split(','))
    # SQLite can reuse IDs after deletion. Only accept numbers from the last
    # displayed page, and keep the identity check and update under one lock.
    with watcher.store.lock:
        page = watcher.store.meta(PAGE_KEY, {})
        if (page.get('generation') != settings['generation'] or page.get('chat_id') != settings['chat_id']
                or time.time() - page.get('at', 0) > 1800 or str(repo_id) not in page.get('visible', {})):
            raise InputError(STALE)
        repo = watcher.store.repo(repo_id)
        if not repo or page['visible'][str(repo_id)] != [repo['full_name'], repo['revision']]:
            raise InputError(STALE)
        watcher.update_repo(repo_id, {'revision':repo['revision'], 'labels':labels})
        saved = watcher.store.repo(repo_id)
        page['visible'][str(repo_id)][1] = saved['revision']
        watcher.store.put_meta(PAGE_KEY, page)
    return f"<b>{html.escape(saved['full_name'])}</b>\n" + html.escape(label_text(saved['labels']) or 'Теги сняты.')


def show_labels(watcher, settings, argument):
    keyboard = watcher.repo_dialogue.keyboard(settings)
    try:
        edit = re.fullmatch(r'([1-9][0-9]{0,18})\s*=\s*(.*)', argument, re.S)
        if edit:
            result = _edit(watcher, settings, int(edit[1]), edit[2])
            watcher._send(settings, result, keyboard=keyboard)
            return
        page = re.fullmatch(r'([1-9][0-9]{0,2}):\s*(.*)', argument, re.S)
        number, query = (int(page[1]), page[2]) if page else (1, argument)
        label = validate_labels([query])[0] if query else ''
    except InputError as exc:
        watcher._send(settings, html.escape(str(exc)), keyboard=keyboard)
        return
    repos = watcher.store.repos()
    if label:
        repos = [r for r in repos if any(t.casefold() == label.casefold() for t in r['labels'])]
    pages = _pages(repos)
    number = min(number, len(pages))
    rows = pages[number - 1]
    title = '<b>Теги отслеживаний</b>'
    if label:
        title += ' · #' + html.escape(label)
    if len(pages) > 1:
        title += f' · {number}/{len(pages)}'
    lines = [title]
    if rows:
        lines.extend(line for _, line in rows)
        suffix = ' #' + html.escape(label) if label else ''
        for name, target in [('Назад', number - 1), ('Далее', number + 1)]:
            if 1 <= target <= len(pages):
                lines.append(f'{name} · <code>/tags {target}:{suffix}</code>')
        example = rows[0][0]['id']
        lines.append('Фильтр · <code>/tags ВПН</code>\n'
                     f'Заменить теги · <code>/tags {example} = ВПН, ГТА</code>\n'
                     f'Снять все · <code>/tags {example} = -</code>')
    else:
        lines.append('Нет совпадений. Все отслеживания — /tags.' if label else 'Добавь репозиторий через /add.')
    watcher._send(settings, '\n\n'.join(lines), keyboard=keyboard)
    watcher.store.put_meta(PAGE_KEY, {
        'generation':settings['generation'], 'chat_id':settings['chat_id'], 'at':time.time(),
        'visible':{str(r['id']):[r['full_name'], r['revision']] for r, _ in rows},
    })

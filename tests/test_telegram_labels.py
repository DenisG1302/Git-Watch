import html
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from gitwatch.service import Watcher
from gitwatch.telegram_labels import PAGE_KEY
from gitwatch.telegram_repos import MAIN_KEYBOARD


class TelegramLabelTests(unittest.TestCase):
    def setUp(self):
        data = tempfile.TemporaryDirectory()
        self.addCleanup(data.cleanup)
        self.w = Watcher(data.name)
        self.w.github = Mock()
        self.w.github.metadata.side_effect = lambda name: {'full_name':name}
        self.w._send = Mock()
        with self.w.store.transaction() as db:
            settings = self.w.store.settings(db)
            settings.update(chat_id=123, username='owner', telegram_token='dummy')
            self.w.store.save_settings(settings, db)
        self.update_id = 0

    def send(self, text, **overrides):
        self.update_id += 1
        message = {'date':int(time.time()), 'from':{'id':123, 'username':'owner'},
                   'chat':{'id':123, 'type':'private'}, 'text':text, **overrides}
        update = {'update_id':self.update_id, 'message':message}
        if self.w.process_update(update, self.w.store.settings()):
            return self.w._send.call_args.args[1]

    def add(self, name, *labels):
        return self.w.add_repo({'url':name, 'labels':list(labels), 'tracking':'commits'})['id']

    def test_tags_page_contains_only_actual_monitors_and_labels(self):
        rid = self.add('team/app', 'Сеть')
        self.assertEqual(self.send('/tags'), f'<b>Теги отслеживаний</b>\n\n{rid}. team/app\n#Сеть')
        self.assertIn('/tags номер =', self.send('/help'))

    def test_filter_sort_escape_and_reuse_site_labels(self):
        self.assertIn('🏷 Теги', sum(MAIN_KEYBOARD, []))
        self.assertIn('/tags', self.send('/help'))
        self.assertIn('/add', self.send('/tags'))
        self.add('team/aaa', 'ГТА')
        self.add('team/bbb', 'ВПН', 'Сеть <A> & B')
        self.add('team/ccc')
        text = self.send('🏷 Теги')
        self.assertLess(text.index('team/bbb'), text.index('team/aaa'))
        self.assertLess(text.index('team/aaa'), text.index('team/ccc'))
        self.assertIn('#Сеть &lt;A&gt; &amp; B', text)
        self.assertIn('Без тегов', text)
        for label in ('впн', '#Впн', 'сеть  <a> & b'):
            filtered = self.send('/tags@GitWatchBot ' + label)
            self.assertIn('team/bbb', filtered)
            self.assertNotIn('team/aaa', filtered)
            self.assertNotIn('team/ccc', filtered)
        self.assertIn('Нет совпадений', self.send('/tags вп'))
        self.assertIn('#ГТА', self.send('/repos'))

    def test_set_replace_clear_and_validate(self):
        rid = self.add('org/app')
        self.send('/tags')
        self.assertIn('#ВПН #ГТА', self.send(f'/tags {rid} = ВПН, #ГТА, впн'))
        self.assertEqual(self.w.snapshot()['repos'][0]['labels'], ['ВПН', 'ГТА'])
        self.send(f'/tags {rid} = Сеть дома')
        for value in ('a,,b','x'*33,'','a,b\nc'):
            self.send(f'/tags {rid} = {value}')
            self.assertEqual(self.w.store.repo(rid)['labels'], ['Сеть дома'])
        self.send(f'/tags {rid} = -')
        self.assertEqual(self.w.store.repo(rid)['labels'], [])

    def test_edits_require_recent_authorized_view_and_same_repository(self):
        rid = self.add('team/app')
        edit = f'/tags {rid} = test'
        self.assertIn('устарел', self.send(edit))
        self.send('/tags')
        self.assertIsNone(self.send(edit, chat={'id':123, 'type':'group'}))
        self.assertIsNone(self.send(edit, **{'from':{'id':123,'username':'stranger'}}))
        self.assertEqual(self.w.store.repo(rid)['labels'], [])
        with patch('gitwatch.telegram_labels.time.time',return_value=time.time()+1801):
            self.assertIn('устарел', self.send(edit))
        self.w.update_repo(rid, {'labels':['changed'], 'revision':0})
        self.assertIn('устарел', self.send(edit))
        self.assertEqual(self.w.store.repo(rid)['labels'], ['changed'])
        self.w.remove_repo(rid)
        self.assertEqual(rid, self.add('other/project'))
        self.assertIn('устарел', self.send(edit))
        self.assertEqual(self.w.store.repo(rid)['labels'], [])
        self.w.disconnect_telegram()
        self.assertIsNone(self.w.store.meta(PAGE_KEY))

    def test_interval_shortcut_uses_stable_releases(self):
        self.send('/add org/project')
        self.send('15 мин')
        repo = self.w.store.repos()[0]
        self.assertEqual(repo['tracking'], 'releases')
        self.assertEqual(repo['interval_minutes'], 15)
        self.assertFalse(repo['include_prereleases'])

    def test_tags_preserve_add_step_and_release_defaults(self):
        self.add('team/existing')
        text = self.send('/add org/project')
        self.assertIn('по умолчанию — только релизы', text.lower())
        self.send('/tags')
        self.assertEqual(self.w._send.call_args.kwargs['keyboard'][0][0], 'Только релизы')
        self.send('Только релизы')
        self.send('Только стабильные')
        self.assertIn('/tags', self.send('5 мин'))
        self.assertEqual(self.w.store.repos()[0]['tracking'], 'releases')
        self.w.clients['bitbucket.org'] = Mock()
        self.w.clients['bitbucket.org'].metadata.return_value = {'full_name':'org/project'}
        text = self.send('/add https://bitbucket.org/org/project')
        self.assertIn('по умолчанию — только теги', text.lower())
        self.assertEqual(self.w._send.call_args.kwargs['keyboard'][0][0], 'Только теги')

    def test_status_and_notifications_use_current_labels(self):
        rid = self.add('team/app', 'Previous')
        self.w.github.details.return_value = {'summary':'Test','author':'Author','kind':'push'}
        self.w.github.heads.side_effect = [{'main':'a'*40},{'main':'b'*40}]
        self.w.check_repo(rid)
        self.w.check_repo(rid)
        self.w.update_repo(rid, {'labels':['ВПН','<test>'], 'revision':0})
        self.w.deliver_once()
        text = self.w._send.call_args.args[1]
        self.assertIn('#ВПН #&lt;test&gt;', text)
        self.assertNotIn('Previous', text)
        self.assertIn('#ВПН #&lt;test&gt;', self.send('/status'))

    def test_long_filtered_list_uses_bounded_continuation_pages(self):
        labels = ['ВПН'] + ['🚀'*31 + str(i) for i in range(9)]
        for idx in range(10):
            self.add(f'team/app{idx}', *labels)
        first = self.send('/tags ВПН')
        self.assertIn('/tags 2: #ВПН', first)
        second = self.send('/tags 2: #ВПН')
        self.assertIn('/tags 1: #ВПН', second)
        self.assertNotIn('team/app0', second)
        for page in [first, second]:
            self.assertLessEqual(len(html.unescape(page).encode('utf-16-le')), 8192)


if __name__ == '__main__':
    unittest.main()

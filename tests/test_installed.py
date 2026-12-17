import tempfile
import time
import unittest
from unittest.mock import Mock

from gitwatch.service import Watcher
from gitwatch.web import create_app


def version(number, *, tag=None, preview=False):
    return {'id':number, 'tag_name':tag or f'v{number}', 'draft':False, 'prerelease':preview,
            'published_at':f'2026-02-01T00:00:{number:02}Z'}


class InstalledReleaseTests(unittest.TestCase):
    def setUp(self):
        data = tempfile.TemporaryDirectory()
        self.addCleanup(data.cleanup)
        self.w = Watcher(data.name)
        self.w.github.get = Mock(return_value=[])
        self.w.github.metadata = Mock(return_value={'full_name':'owner/project'})
        self.w.github.heads = Mock(return_value={'main':'a'*40})
        self.w.telegram = Mock(proxies={})
        self.client = create_app(watcher=self.w).test_client()
        self.headers = {'X-GitWatch':'1', 'Accept-Language':'en'}
        self.repo_id = self.w.add_repo({'url':'owner/project', 'tracking':'releases'})['id']
        self.path = f'/api/repos/{self.repo_id}/installed'

    def state(self):
        return self.client.get('/api/state').json['repos'][0]

    def poll(self, *releases):
        self.w.github.get.return_value = list(releases)
        self.w.check_repo(self.repo_id)
        return self.state()

    def mark(self, repo, installed=True, expected=200):
        response = self.client.put(self.path, headers=self.headers,
                                   json={'installed':installed, 'release_key':repo['release_key']})
        self.assertEqual(response.status_code, expected)
        return self.state()

    def update(self, **params):
        self.w.update_repo(self.repo_id, {'revision':self.state()['revision'], **params})

    def migrate_tag(self):
        with self.w.store.transaction() as db:
            db.execute("UPDATE repos SET releases_initialized=1,latest_tag='v1'")
            db.execute("INSERT INTO seen_releases VALUES (?,1,'release')", (self.repo_id,))
        restarted = Watcher(self.w.store.directory)
        repo = self.state()
        self.assertTrue(repo['release_key'])
        self.assertFalse(repo['installed'])
        self.mark(repo)
        return repo, restarted

    def test_existing_tag_can_be_marked_before_next_poll(self):
        repo, restarted = self.migrate_tag()
        after = self.poll(version(1))
        self.assertTrue(after['installed'])
        self.assertEqual(after['release_key'], repo['release_key'])
        self.assertEqual(restarted.store.events(), [])
        self.assertTrue(Watcher(self.w.store.directory).snapshot()['repos'][0]['installed'])

    def test_first_poll_does_not_transfer_a_legacy_mark_to_a_replacement(self):
        repo, _ = self.migrate_tag()
        after = self.poll(version(2, tag='v1'))
        self.assertFalse(after['installed'])
        self.assertNotEqual(after['release_key'], repo['release_key'])
        self.assertEqual(self.mark(repo, expected=400), after)

    def test_idempotent_marker_does_not_change_schedule_settings_or_delivery(self):
        self.update(tracking='both')
        repo = self.poll(version(1))
        self.assertFalse(repo['installed'])
        calls = self.w.github.get.call_count
        for _ in range(2):
            self.assertEqual(self.mark(repo), {**repo, 'installed':True, 'installed_tag':'v1'})
        self.update(enabled=False)
        after = self.state()
        self.assertTrue(after['installed'])
        for _ in range(2):
            self.assertEqual(self.mark(repo, False), {**after, 'installed':False, 'installed_tag':''})
        self.assertEqual(self.w.github.get.call_count, calls)
        self.assertEqual(self.w.store.events(), [])
        self.w.telegram.call.assert_not_called()

    def test_latest_release_changes_and_old_buttons_do_not_affect_it(self):
        old = self.poll(version(1))
        self.mark(old)
        new = self.poll(version(1), version(2))
        self.assertEqual((new['installed'],new['installed_tag'],new['latest_tag']), (False,'v1','v2'))
        self.assertNotEqual(old['release_key'], new['release_key'])
        self.assertEqual(self.mark(old, expected=400), new)
        self.assertEqual(self.mark(new, False), new)
        current = self.mark(new)
        self.assertEqual(self.mark(old, False, expected=400), current)
        self.assertEqual(len(self.w.store.events()), 1)
        self.assertEqual(self.w.store.events()[0]['release_key'], new['release_key'])

    def test_same_tag_release_replacement_and_promotion(self):
        self.update(include_prereleases=True)
        preview = self.poll(version(1, preview=True))
        self.mark(preview)
        stable = self.poll(version(1))
        self.assertFalse(stable['installed'])
        self.assertEqual(self.mark(preview, expected=400), stable)
        self.mark(stable)
        replacement = self.poll(version(2, tag='v1'))
        self.assertFalse(replacement['installed'])
        self.assertEqual(self.mark(stable, expected=400), replacement)
        self.assertTrue(self.mark(replacement)['installed'])
        self.assertTrue(self.poll(version(2, tag='v1'))['installed'])

    def test_removal_reuse_or_commits_only_cannot_accept_stale_marks(self):
        empty = self.poll()
        self.mark(empty, expected=400)
        repo = self.poll(version(1))
        self.mark(repo)
        self.update(tracking='commits')
        self.assertFalse(self.mark(repo, expected=400)['installed'])
        self.update(tracking='releases')
        self.assertTrue(self.poll(version(1))['installed'])
        self.w.remove_repo(self.repo_id)
        new = self.w.add_repo({'url':'owner/project', 'tracking':'releases'})
        self.assertEqual(new['id'],self.repo_id)
        self.poll(version(1))
        self.assertFalse(self.mark(repo, expected=400)['installed'])

    def test_only_explicit_states_for_valid_current_release_are_allowed(self):
        repo = self.poll(version(1))
        data = {'release_key':repo['release_key'], 'installed':True}
        self.assertEqual(self.client.put(self.path, json=data).status_code, 403)
        for payload in [{}, {'extra':True,**data}, *({**data,'installed':v} for v in [None,0,1,'true',[]]),
                        *({**data,'release_key':v} for v in [None,1,{},'', 'a'*17, 'F'*16])]:
            with self.subTest(payload=payload):
                response = self.client.put(self.path, json=payload, headers=self.headers)
                self.assertEqual(response.status_code, 400)
                self.assertTrue(response.json['error'].isascii())
        self.assertEqual(self.state(), repo)

    def test_notification_clicks_polling_and_web_use_the_same_state(self):
        with self.w.store.transaction() as db:
            settings = self.w.store.settings(db)
            settings.update(chat_id=123, username='owner', telegram_token='test')
            self.w.store.save_settings(settings,db)
        self.poll(version(1))
        repo = self.poll(version(2), version(3))
        self.w.deliver_once()
        self.assertNotIn('reply_markup',self.w.telegram.call.call_args.args[2])
        self.w.next_send = 0
        self.w.deliver_once()
        _, method, payload = self.w.telegram.call.call_args.args
        self.assertEqual(method, 'sendMessage')
        mark = payload['reply_markup']['inline_keyboard'][0][0]['callback_data']
        user = {'id':123,'username':'Owner'}
        msg = {'date':int(time.time()), 'message_id':10, 'chat':{'id':123,'type':'private'}}
        click = {'id':'callback','from':user,'message':msg,'data':mark}
        update = {'update_id':5, 'callback_query':click}
        self.w.telegram.call.reset_mock()
        self.w.telegram.call.side_effect = [[update], True, True]
        self.w.telegram_once()
        calls = self.w.telegram.call.call_args_list
        self.assertIn('callback_query',calls[0].args[2]['allowed_updates'])
        self.assertEqual([c.args[1] for c in calls], ['getUpdates','answerCallbackQuery','editMessageReplyMarkup'])
        self.assertTrue(self.state()['installed'])
        self.assertEqual(self.w.store.settings()['offset'], 6)
        clear = calls[-1].args[2]['reply_markup']['inline_keyboard'][0][0]['callback_data']
        self.w.telegram.call.side_effect = None
        self.assertFalse(self.mark(repo, False)['installed'])
        self.w.process_update(update, settings)
        self.assertTrue(self.state()['installed'])
        self.w.process_update({'callback_query':{**click,'data':clear}},settings)
        self.assertFalse(self.state()['installed'])
        self.mark(repo)
        for command in ('/versions', '📦 Версии'):
            self.w.next_send = 0
            self.w.process_update({'message':{**msg,'from':user,'text':command}}, settings)
            menu = self.w.telegram.call.call_args.args[2]
            self.assertIn('✓ Установлено', menu['text'])
            self.assertIn('Снять отметку',menu['reply_markup']['inline_keyboard'][0][0]['text'])
        self.poll(version(4))
        self.w.process_update(update, settings)
        self.assertFalse(self.state()['installed'])
        self.assertEqual(self.state()['installed_tag'],'v3')
        self.assertEqual(self.w.telegram.call.call_args.args[2]['reply_markup']['inline_keyboard'], [])

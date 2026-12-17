import unittest
from unittest.mock import Mock

from gitwatch.clients import InputError, RemoteError
from gitwatch.telegram_repos import MAIN_KEYBOARD
from gitwatch.telegram_versions import PAGE_SIZE, VersionDialogue


def repository(number=1, **values):
    return {'id':number, 'full_name':f'owner/project-{number}', 'display_name':'',
            'tracking':'releases', 'enabled':True, 'latest_tag':f'v{number}',
            'release_key':f'{number:016x}', 'installed_key':'', 'installed_tag':'', **values}


class VersionDialogueTests(unittest.TestCase):
    def setUp(self):
        self.repo = repository()
        self.w = Mock()
        self.w.store.repos.return_value = [self.repo]
        self.w.store.repo.return_value = self.repo
        self.settings = {'chat_id':123, 'username':'owner', 'generation':3,
                         'binding_after':50, 'telegram_token':'test'}
        self.dialogue = VersionDialogue(self.w)
        self.event = {'kind':'release', 'repo_id':1, 'release_key':self.repo['release_key'],
                      'tag':'v1', 'generation':3}

    def query(self, data):
        return {'id':'callback-id', 'data':data, 'from':{'id':123, 'username':'Owner', 'is_bot':False},
                'message':{'chat':{'id':123, 'type':'private'}, 'message_id':8, 'date':100}}

    def menu(self):
        self.dialogue.show(self.settings)
        args = self.w._send.call_args
        return args.args[1], args.kwargs['inline']

    def test_existing_paused_and_pending_subscriptions(self):
        self.assertIn('📦 Версии', [button for row in MAIN_KEYBOARD for button in row])
        self.w.store.repos.return_value = [
            repository(1, tracking='commits'), repository(2, enabled=False, tracking='both',
                display_name='Tools <&>', latest_tag='v2<b>', installed_tag='v1<', installed_key='a'*16),
            repository(3, release_key='', latest_tag=''),
        ]
        text, rows = self.menu()
        self.assertIn('пауза', text)
        self.assertIn('Tools &lt;&amp;&gt;', text)
        self.assertIn('v2&lt;b&gt;', text)
        self.assertIn('v1&lt;', text)
        self.assertIn('project-3', text)
        self.assertNotIn('project-1', text)
        self.assertEqual(len(rows), 1)
        self.w.store.repos.return_value = []
        text, rows = self.menu()
        self.assertIn('/add', text)
        self.assertIsNone(rows)

    def test_menu_pagination_and_callback_size_for_long_names(self):
        self.settings['generation'] = 2**63-1
        self.w.store.repos.return_value = [
            repository(2**63-1, display_name='🎉'*80, latest_tag='🍎'*150, installed_tag='🏡'*150)
            for _ in range(PAGE_SIZE)
        ] + [repository(8)]
        text, rows = self.menu()
        self.assertLessEqual(len(text.encode('utf-16-le'))//2, 4096)
        for row in rows:
            for button in row:
                self.assertLessEqual(len(button['callback_data'].encode()), 64)
        self.assertTrue(self.dialogue.callback(self.query(rows[-1][-1]['callback_data']), self.settings))
        self.assertEqual(self.w.telegram.call.call_args_list[0].args[2], {'callback_query_id':'callback-id'})
        _, method, data = self.w.telegram.call.call_args.args
        self.assertEqual(method, 'editMessageText')
        self.assertIn('project-8', data['text'])
        self.assertIn('2/2', data['text'])
        self.assertEqual((data['chat_id'],data['message_id']), (123,8))
        self.w.set_installed.assert_not_called()

    def test_new_release_for_same_tag_shows_a_fresh_action(self):
        self.repo.update(installed_key='f'*16, installed_tag=self.repo['latest_tag'])
        text, rows = self.menu()
        self.assertIn('↑ Новый выпуск', text)
        self.assertEqual(text.count('v1'), 1)
        self.assertIn('Отметить', rows[0][0]['text'])

    def test_last_page_callback_with_maximum_row_id_and_generation_fits_telegram(self):
        self.settings['generation'] = 2**63-1
        self.w.store.repos.return_value = [repository(i) for i in range(1,100)] + [repository(2**63-1)]
        _, rows = self.dialogue._menu(self.settings['generation'], 99)
        button = rows[-2][0]
        self.assertIn('100.', button['text'])
        self.assertLess(len(button['callback_data'].encode('utf-8')), 65)
        self.dialogue.callback(self.query(button['callback_data']), self.settings)
        self.w.set_installed.assert_called_once_with(2**63-1, '7fffffffffffffff', True)

    def test_menu_actions_set_explicit_state_on_retry_and_redraw_the_same_page(self):
        self.w.store.repos.return_value = [repository(i+2) for i in range(PAGE_SIZE)] + [self.repo]
        _, rows = self.menu()
        self.dialogue.callback(self.query(rows[-1][0]['callback_data']), self.settings)
        page = self.w.telegram.call.call_args.args[2]
        mark = self.query(page['reply_markup']['inline_keyboard'][0][0]['callback_data'])
        self.repo.update(installed_key=self.repo['release_key'], installed_tag='v1')
        self.w.set_installed.return_value = self.repo
        for _ in range(2):
            self.dialogue.callback(mark, self.settings)
            self.w.set_installed.assert_called_with(1, self.repo['release_key'], True)
        page = self.w.telegram.call.call_args.args[2]
        self.assertIn('2/2', page['text'])
        self.assertIn('Установлено', page['text'])
        clear = self.query(page['reply_markup']['inline_keyboard'][0][0]['callback_data'])
        self.dialogue.callback(clear, self.settings)
        self.w.set_installed.assert_called_with(1, self.repo['release_key'], False)

    def test_notification_preserves_release_text_and_dismisses_obsolete_buttons(self):
        for change in ({'kind':'push'}, {'release_key':''}, {'release_key':'f'*16}, {'generation':2},
                       {'tag':'v2'}, {'repo_id':None}):
            self.assertIsNone(self.dialogue.event_keyboard({**self.event, **change}, self.settings))
        rows = self.dialogue.event_keyboard(self.event, self.settings)
        mark = self.query(rows[0][0]['callback_data'])
        self.w.set_installed.return_value = {**self.repo, 'installed_key':self.repo['release_key']}
        self.dialogue.callback(mark, self.settings)
        calls = self.w.telegram.call.call_args_list
        self.assertEqual([call.args[1] for call in calls], ['answerCallbackQuery','editMessageReplyMarkup'])
        self.assertEqual(calls[0].args[2]['callback_query_id'], mark['id'])
        data = calls[1].args[2]
        self.assertNotIn('text', data)
        self.assertIn('снять', data['reply_markup']['inline_keyboard'][0][0]['text'])
        self.w.set_installed.side_effect = InputError('stale release')
        self.dialogue.callback(mark, self.settings)
        self.assertIn('/versions', calls[-2].args[2]['text'])
        self.assertEqual(calls[-1].args[2]['reply_markup']['inline_keyboard'], [])

    def test_unbound_foreign_group_and_stale_generation_cannot_change_versions(self):
        data = self.menu()[1][0][0]['callback_data']
        query = self.query(data)
        for change in ({'from':{'id':123,'username':'outsider'}},
                       {'from':{'id':124,'username':'owner'}},
                       {'from':{'id':123,'username':'owner','is_bot':True}},
                       {'message':{**query['message'], 'chat':{'id':123,'type':'group'}}},
                       {'message':{**query['message'], 'chat':{'id':124,'type':'private'}}},
                       {'message':{**query['message'], 'date':49}}, {'message':None}):
            self.assertFalse(self.dialogue.callback({**query, **change}, self.settings))
        self.assertFalse(self.dialogue.callback(query, {**self.settings,'chat_id':0}))
        self.w.telegram.call.assert_not_called()
        self.assertFalse(self.dialogue.callback(query, {**self.settings,'generation':4}))
        for invalid in ('', 'x'*65, 'v:3:e', data+'?', None):
            self.assertFalse(self.dialogue.callback(self.query(invalid), self.settings))
        self.w.set_installed.assert_not_called()
        self.assertTrue(all(call.args[1]=='answerCallbackQuery' for call in self.w.telegram.call.call_args_list))

    def test_edit_or_answer_failure_does_not_interrupt_polling(self):
        query = self.query(self.menu()[1][0][0]['callback_data'])
        self.w.telegram.call.side_effect = RemoteError('message no longer available')
        self.assertTrue(self.dialogue.callback(query, self.settings))
        self.assertEqual(self.w.telegram.call.call_count, 2)
        self.w.set_installed.assert_called_once_with(1, self.repo['release_key'], True)

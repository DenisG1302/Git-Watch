import unittest
from unittest.mock import Mock, call

from gitwatch.clients import RemoteError
from gitwatch.gitflic import GitFlic


HOST = 'gitflic.ru'
PATH = '/project/team/sample'
NAME = HOST + PATH
API = '/api' + PATH
SHA = 'a' * 40
RID = '29060e21-d85b-40ae-aeba-3052d74eb10a'
OTHER = 'c125694e-6667-43dd-b83b-c1cb0f908743'
PROJECT = '''<meta name="ownerAlias" content="team" />
<meta name="projectAlias" content="sample" />
<meta name="description" content="Git &amp; other tools" />
<meta name="defaultBranch" content="main" />
<a href="/team/team" data-testid="project-owner">team</a>'''


def branch(name, sha=SHA):
    return {'name':name, 'lastCommit':{'hash':sha}}


def branches(number, total, *rows):
    data = {'page':{'size':1, 'totalElements':total, 'totalPages':total, 'number':number}}
    if rows:
        data['_embedded'] = {'branchModelList':list(rows)}
    return data


def row(key=RID, tag='v1', badge='Релиз'):
    return f'''<li class="list-group-item">
      <a href="{PATH}/release/{key}" data-testid="release-list-title">Tools &amp; more</a>
      <span class="badge badge-success d-none">{badge}</span>
      <span data-testid="release-list-tag"> {tag} </span>
    </li>'''


def listings(rows, pages=1, number=0):
    return (PROJECT + f'''<section class="release-page"><ul>
        <li class="list-group-item branch-title">Релизы</li>
        {rows}
        <pagination :pager="{{ totalPages: {pages}, number: {number} }}"></pagination>
        </ul></section>''').encode()


class GitFlicTests(unittest.TestCase):
    def setUp(self):
        self.api = GitFlic(Mock(), HOST)
        self.api.get = Mock()
        self.api.raw = Mock()
        self.api.page_size = 1

    def test_metadata_uses_public_page_and_canonical_aliases(self):
        self.api.raw.return_value = PROJECT.encode()
        self.assertEqual(self.api.metadata(NAME.upper()),
                         {'full_name':'team/sample', 'default_branch':'main', 'description':'Git & other tools'})
        self.api.raw.assert_called_once_with(PATH + '/branch')

    def test_login_pages_other_projects_and_incomplete_html_are_errors(self):
        for data in [b'<form>Login</form>', b'\xff', PROJECT.replace('sample', 'other').encode(),
                     PROJECT.replace('defaultBranch', 'other').encode()]:
            with self.subTest(data=data), self.assertRaises(RemoteError):
                self.api.raw.return_value = data
                self.api.metadata(NAME)

    def test_avatar_confined_to_owner_and_uploads(self):
        profile = f'<meta property="og:image" content="https://gitflic.ru/upload/img/{RID}.png">'
        self.api.raw.side_effect = [PROJECT.encode(), profile.encode()]
        self.assertEqual(self.api.avatar_url(NAME), f'https://gitflic.ru/upload/img/{RID}.png')
        self.assertEqual(self.api.raw.call_args_list, [call(PATH + '/branch'), call('/team/team')])
        for invalid in [profile.replace('gitflic.ru', 'gitflic.ru.example'),
                        profile.replace('img/', 'img/../'), profile.replace('.png', '.svg')]:
            self.api.raw.side_effect = [PROJECT.encode(), invalid.encode()]
            self.assertEqual(self.api.avatar_url(NAME), '')
        self.api.raw.side_effect = [PROJECT.replace('/team/team', '/team/other').encode()]
        self.assertEqual(self.api.avatar_url(NAME), '')

    def test_branch_modes_and_pagination(self):
        pages = [branches(0, 2, branch('main')), branches(1, 2, branch('feature/sub', 'b' * 40))]
        self.api.get.side_effect = pages + [branch('main')] + pages
        self.assertEqual(self.api.heads({'full_name':NAME, 'mode':'all'}),
                         {'main':SHA, 'feature/sub':'b' * 40})
        self.assertEqual(self.api.get.call_args_list,
                         [call(API + '/branch/all?page=0&size=1'), call(API + '/branch/all?page=1&size=1')])
        self.assertEqual(self.api.heads({'full_name':NAME, 'mode':'default'}), {'main':SHA})
        self.api.get.assert_called_with(API + '/branch/default')
        self.assertEqual(self.api.check_branch(NAME, 'feature/sub'), 'b' * 40)

    def test_empty_repository_and_deleted_branch_need_a_complete_response(self):
        repo = {'full_name':NAME, 'mode':'branch', 'branch':'gone'}
        self.api.get.return_value = branches(0, 0)
        self.assertEqual(self.api.heads({'full_name':NAME, 'mode':'all'}), {})
        self.api.get.return_value = branches(0, 1, branch('main'))
        self.assertEqual(self.api.heads(repo), {})
        with self.assertRaises(RemoteError) as caught:
            self.api.check_branch(NAME, 'gone')
        self.assertEqual(caught.exception.status, 404)
        self.api.get.side_effect = RemoteError('No project', status=404)
        with self.assertRaises(RemoteError):
            self.api.heads(repo)

    def test_invalid_branch_pages_cannot_generate_deletions(self):
        first = branches(0, 2, branch('main'))
        for pages in [[{}], [branches(0, 1)], [branches(0, 1, branch('bad', '123'))],
                      [branches(0, 1, branch('x/../y'))], [first, first], [first, branches(1, 2)],
                      [first, branches(1, 2, branch('main'))], [first, branches(1, 3, branch('next'))]]:
            with self.subTest(pages=pages), self.assertRaises(RemoteError):
                self.api.get.side_effect = pages
                self.api.heads({'full_name':NAME, 'mode':'all'})

    def test_commit_details_fall_back_to_author_without_inventing_a_count(self):
        self.api.get.return_value = {'hash':SHA, 'message':'Fix\nDetails', 'authorIdent':{'name':'Dev'}}
        self.assertEqual(self.api.details(NAME, 'c' * 40, SHA),
                         {'summary':'Fix', 'author':'Dev', 'commit_count':None, 'kind':'push'})
        self.api.get.assert_called_once_with(API + '/commit/' + SHA)
        self.api.get.return_value['user'] = {'username':'author'}
        self.assertEqual(self.api.details(NAME, '', SHA)['author'], 'author')
        self.api.get.side_effect = RemoteError('Unavailable')
        self.assertEqual(self.api.details(NAME, '', SHA)['summary'], '')

    def test_releases_are_ordered_by_gitflic_and_not_by_tag_or_uuid(self):
        self.api.raw.side_effect = [listings(row(OTHER, 'v10'), 2), listings(row(RID, 'v2', 'Pre-release'), 2, 1)]
        older, latest = self.api.releases(NAME)
        self.assertEqual((older['release_id'], older['summary'], older['kind']),
                         (OTHER, 'Tools & more', 'release'))
        self.assertEqual((latest['release_id'], latest['tag'], latest['kind']), (RID, 'v2', 'prerelease'))
        self.assertEqual(latest['url'], 'https://' + NAME + '/release/' + RID)
        path = PATH + '/release?sort=TIME&direction=ASC&size=1&page='
        self.assertEqual(self.api.raw.call_args_list, [call(path + '0'), call(path + '1')])
        self.api.get.assert_not_called()

    def test_only_confirmed_empty_release_page_clears_the_list(self):
        empty = '<li>Нет релизов</li>'
        self.api.raw.return_value = listings(empty, 0)
        self.assertEqual(self.api.releases(NAME), [])
        for pages in [[b'<form>Login</form>'], [PROJECT.encode()], [listings(empty)],
                      [listings(row(), 0)], [listings(row('bad'))], [listings(row(tag=''))],
                      [listings(row(badge='unknown'))], [listings(row()).replace(b'/sample/', b'/other/')],
                      [listings(row())[:-10]], [listings(row(), 2), listings(row(), 2, 1)]]:
            with self.subTest(pages=pages), self.assertRaises(RemoteError):
                self.api.raw.side_effect = pages
                self.api.releases(NAME)

    def test_details_include_only_downloads_from_the_matching_release(self):
        url = PATH + '/release/' + RID + '/' + OTHER + '/download'
        links = [url, 'https://other.invalid' + url, url.replace('team', 'other'),
                 url.replace(RID, OTHER), url.replace(OTHER, '%2e%2e'), url + '?foo']
        card = PROJECT + '''<span data-testid="release-tag-name">v1</span>
              <div data-testid="release-description"><p>Notes &amp; <strong>details</strong></p></div>'''
        card += ''.join(f'<a href="{link}" data-testid="release-file">app.zip</a>' for link in links)
        self.api.raw.side_effect = [listings(row()), card.encode(), RemoteError('No card')]
        release, = self.api.releases(NAME)
        enriched = self.api.enrich_release(NAME, release)
        self.assertEqual(enriched['downloads'], [{'name':'app.zip', 'url':'https://' + HOST + url}])
        self.assertIn('Notes & details', enriched['summary'])
        self.assertEqual(self.api.enrich_release(NAME, release), release)
        self.assertEqual(release['downloads'], [])

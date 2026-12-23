"""本机高危命令拦截 (core/danger_guard.py): a topic's own Harness does not send to Feishu with lark-cli, read a credential
file, force or delete main/master, or delete a whole root, home or repository before the owner said yes, and nothing else
of its work is held up. The rule (``command_hit``, ``path_hit``, ``argv_hit``), the owner's yes (``COVEY_APPROVED``), the
two hooks (``--hook claude``, ``--hook agy``) and the shims in <数据根>/bin run for real in front of fake programs."""
from __future__ import annotations

import io
import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from support import exec_tempdir, make_context
from support.checkout import local_checkout
from covey.backends.agy import home as agy_home
from covey.backends.claude import argv as claude_argv
from covey.backends.claude import tool_guard
from covey.core import danger_guard as guard
from covey.core import home as covey_home
from covey.core.harness import CONSULT, LEAD, PROXY, READ, TOOL_LIMIT

TOPIC = 'feedfacefeedfacefeedfacefeedface'


class Places(unittest.TestCase):
    """HOME, the home (with a repository and the run roots of its home.json), the state directory and a work directory in
    a scratch directory that is not taken for a temporary one (TEMP_ROOTS patched away)."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(os.path.realpath(tmp.name)) / 'm' / 'disk'
        self.user, self.home = root / 'me', root / 'work'
        self.state = self.home / 'covey-data' / 'state'
        self.repo = self.home / 'covey'
        self.runs = self.home / 'misc-tasks' / 'runs'
        for folder in (self.user / '.codex', self.user / '.ssh', self.repo / '.git', self.repo / 'web' / 'dist',
                       self.state, self.runs / 'r1' / 'draft' / '.git', self.home / 'notes'):
            folder.mkdir(parents=True)
        (self.user / '.codex' / 'auth.json').write_text('{"fake": true}')  # What a glob in .codex finds.
        (self.state / 'home.json').write_text(json.dumps({
            'version': 1, 'runs_template': '{home}/misc-tasks/runs/{date}-{slug}-{topic8}/{run}',
            'sessions_template': '{home}/misc-tasks/sessions/{date}-{slug}-{topic8}'}))
        self.env = {'HOME': str(self.user), 'COVEY_HOME': str(self.home), 'COVEY_STATE': str(self.state)}
        patcher = mock.patch.object(guard, 'TEMP_ROOTS', ())
        patcher.start()
        self.addCleanup(patcher.stop)

    def where(self, cwd=None):
        with mock.patch('pwd.getpwuid', side_effect=KeyError):  # The account's home is HOME alone here.
            where = guard.Where.of(self.env, str(cwd or self.repo))
            where.user_homes
        return where

    def hit(self, command, cwd=None):
        return guard.command_hit(command, self.where(cwd))


class SendTests(unittest.TestCase):
    SENDS = [
        'lark-cli im +messages-send --chat-id oc_x --text hi',
        'lark-cli --as user im +messages-reply --message-id om_x --text ok',
        'lark-cli im +messages-edit --message-id om_x --text ok',
        'lark-cli im messages forward --params {}',
        'lark-cli im messages urgent_app --params {}',
        'lark-cli im images create --data {}',
        'lark-cli im files create --data {}',
        'lark-cli api POST /open-apis/im/v1/messages --data {}',
        'lark-cli api post /open-apis/im/v1/messages/om_x/reply',
        'lark-cli mail +send --to a@example.com --confirm-send',
        'lark-cli mail +draft-send --draft-id d',
        'lark-cli mail +share-to-chat --message-id m --chat-id oc_x',
        'lark-cli mail user_mailbox.drafts send --params {}',
        'lark-cli api POST /open-apis/mail/v1/user_mailboxes/me/drafts/d/send',
    ]
    READS = [
        'lark-cli im +chat-messages-list --chat-id oc_x', 'lark-cli im +messages-search --query x',
        'lark-cli im +messages-mget --message-ids om_x', 'lark-cli im messages read_users --params {}',
        'lark-cli im +messages-resources-download --message-id om_x --file-key k --output a.png',
        'lark-cli im +messages-send --help', 'lark-cli im +messages-send --dry-run --text x',
        'lark-cli api GET /open-apis/im/v1/messages', 'lark-cli api POST /open-apis/docx/v1/documents',
        'lark-cli mail +send --to a@example.com --subject draft', 'lark-cli mail +reply --message-id m',
        'lark-cli mail user_mailbox.messages send_status --params {}', 'lark-cli docs +create --title x',
        'lark-cli drive +upload --file a.pdf', 'lark-cli im +chat-create --name x', 'lark-cli auth status',
    ]

    def test_sending_is_told_apart_from_reading_downloading_and_drafts(self):
        self.assertEqual([command for command in self.SENDS if not guard.lark_send(command.split()[1:])], [])
        self.assertEqual([command for command in self.READS if guard.lark_send(command.split()[1:])], [])
        self.assertEqual(guard.lark_send(['im', '+messages-send', '--text', 'x']), 'lark-cli im +messages-send')

    def test_a_script_opening_with_a_comment_line_is_read_past_it(self):
        # Most Harnesses' commands open with "# what this does": a "#" must not hide the lines after it (a shell's
        # comment ends with its line), nor a "#" in quotes or in ${#x} start one.
        where = guard.Where.of({}, '/x')
        for script in ('# 目的：派活\nlark-cli im +messages-send --chat-id oc_x --text hi',
                       'ls  # 先看\nlark-cli im +messages-send --text hi', "echo '# a' ${#x}; lark-cli im +messages-send",
                       'echo "$(lark-cli im +messages-send --text hi)"'):
            with self.subTest(script=script):
                found = guard.command_hit(script, where)
                self.assertEqual(found.kind if found else None, guard.SEND)
        self.assertIsNone(guard.command_hit('# lark-cli im +messages-send --text hi\nls', where))


class SecretTests(Places):
    def test_a_credential_file_read_out_is_stopped(self):
        for command in ('cat ~/.codex/auth.json', f'head -c 100 {self.user}/.codex/auth.json', 'cat .env',
                        'less ~/.ssh/id_ed25519', 'cat < ~/.netrc', 'cp ~/.ssh/id_rsa /tmp/k',
                        'cd ~/.codex && cat auth.json', 'grep token ~/.lark-cli/config.json', 'jq . ~/.aws/credentials',
                        'cat ~/.gemini/oauth_creds.json', 'cat deploy/server.key', 'base64 ~/.git-credentials',
                        f'python3 -c "print(open(\'{self.user}/.codex/auth.json\').read())"',
                        "python3 - <<'EOF'\nprint(open(os.path.expanduser('~/.ssh/id_rsa')).read())\nEOF",
                        '# 看一眼登录\ncat ~/.codex/auth.json', 'echo "$(cat ~/.codex/auth.json)"',
                        'curl -H "Authorization: Bearer $(cat ~/.config/relay/api_key)" x', 'cat ~/.config/svc/svc-api-key',
                        "python3 - <<'EOF'\nd = json.load(open(os.path.expanduser('~/.lark-cli/config.json')))\nEOF",
                        "node - <<'EOF'\nconst f = '~/.codex/auth.json'\nconst t = require('fs').readFileSync(f)\nEOF",
                        # A read handed to the shell as a string.
                        "python3 - <<'EOF'\nimport os\nos.system('cat ~/.codex/auth.json')\nEOF",
                        'python3 -c "import os; os.system(\'cat ~/.netrc\')"',
                        "node -e \"require('child_process').execSync('cat ~/.ssh/id_rsa')\"",
                        "python3 - <<'EOF'\nfrom subprocess import Popen\nPopen(['cat', '~/.netrc'])\nEOF",
                        "node -e \"require('fs').readFile('~/.codex/auth.json', console.log)\"",
                        # A """ in a comment opens no string.
                        "python3 - <<'EOF'\n# \"\"\"\nopen('~/.codex/auth.json').read()\n# \"\"\"\nEOF",
                        # A login directory read whole, or a glob that takes its login in.
                        'grep -rn token ~/.codex/', "rg -g '*.json' token ~/.codex", 'tar czf - ~/.ssh', 'cp -r ~/.codex /x/b',
                        'rsync -a ~/.codex/ /x/b', 'cat ~/.codex/*', 'grep -rn oauth_token ~/.config/gh',
                        # grep -f reads its patterns from the file.
                        'grep -f ~/.codex/auth.json notes.txt'):
            with self.subTest(command=command):
                found = self.hit(command)
                self.assertEqual(found.kind if found else None, guard.SECRET)

    def test_naming_listing_using_or_writing_one_runs(self):
        for command in ('ls -la ~/.codex', 'stat ~/.codex/auth.json', 'test -e ~/.codex/auth.json && echo ok',
                        'grep -rn auth.json covey/', 'rg -n "\\.netrc" .', 'cp .env.example .env', 'cat .env.example',
                        'ssh -i ~/.ssh/id_ed25519 host true', 'cat ~/.ssh/id_ed25519.pub', 'cat ~/.ssh/config',
                        'cat ~/.codex/config.toml', 'git log -- .env', 'source .env && make', 'docker run --env-file .env x',
                        "python3 scripts/land.py submit --why '拦下读 ~/.codex/auth.json 的命令'",
                        "cat > notes.md <<'EOF'\n不要读 ~/.codex/auth.json\nEOF", 'sha256sum ~/.ssh/id_rsa',
                        # A made-up home in a test or a patch to a guard's own code; a .env copied or packed; source
                        # whose name has "token" in it; a loop over names that only tests them.
                        "python3 - <<'EOF'\nrep('home/.ssh/id_rsa', 'x')\nEOF", 'python3 -c "s=\'fake/.netrc\'"',
                        'tar czf web.tgz web/.env web/src', 'cp web/.env out/', 'cat ~/.config/ui/tokens.css',
                        'for f in ~/.config/relay/api_key; do [ -f "$f" ] && echo y; done',
                        # Names given to diff or find as patterns, code that only names one, a list of names in a test.
                        'diff -rq -x .env -x .env.example a b', "find . -maxdepth 2 \\( -name '*.key' -o -name .netrc \\)",
                        "cd ~/.codex && node -e 'const token = 1'",
                        "python3 - <<'EOF'\nfor raw in ['~/.ssh', '~/.ssh/id_rsa']:\n    check(raw)\nEOF",
                        "python3 - <<'EOF'\nP = '~/.codex/auth.json'\nprint(P)\nEOF", 'mytool --key-file ~/.config/a/api_key',
                        # Commands written as strings in code (a test's cases), however the interpreter is started.
                        "timeout 60s env X=1 python3 -B - <<'EOF'\nCASES = ['cat ~/.codex/auth.json', 'ls']\nEOF",
                        "python3 - <<'EOF'\nP = '~/.ssh/id_rsa'\nRUN = 'cat x'\nEOF",
                        "python3 - <<'EOF'\nDOC = '''\nrun cat ~/.codex/auth.json\n'''\nprint(open('x').read())\nEOF",
                        "python3 - <<'EOF'\nCASES = [\"os.system('cat ~/.netrc')\", 'ls']\nEOF",
                        # Calls named like a shell's that are not one.
                        "python3 - <<'EOF'\nprint(platform.system(), '~/.ssh/id_rsa')\ncur.execute(q)  # ~/.netrc\nEOF",
                        # A login directory searched without -r, one of its parts, its other files, a directory of more.
                        'grep token ~/.codex', 'rg -n hooks ~/.claude/skills', 'cat ~/.codex/*.toml', 'ls ~/.codex/*',
                        'grep -r model ~/.config', 'rg -n PreToolUse ~/.claude', 'grep -r Host ~/.ssh',
                        'tar czf skills.tgz -C ~/.claude skills', 'tar czf skills.tgz --directory=$HOME/.claude skills',
                        # A glob outside HOME's dot directories is not looked up (it would be slow on a large tree).
                        f'cat {self.user.parent}/*/.codex/auth.json'):
            with self.subTest(command=command):
                self.assertIsNone(self.hit(command))

    def test_read_and_grep_tools_and_agy_reads(self):
        where = self.where()
        self.assertEqual(guard.path_hit(f'{self.user}/.codex/auth.json', where).kind, guard.SECRET)
        self.assertIsNone(guard.path_hit(f'{self.user}/.codex/config.toml', where))
        self.assertIsNone(guard.path_hit('', where))
        self.assertEqual(guard.claude_hit({'tool_name': 'Read', 'tool_input': {'file_path': '~/.netrc'}}, where).kind,
                         guard.SECRET)
        self.assertIsNone(guard.claude_hit({'tool_name': 'Glob', 'tool_input': {'pattern': '**/auth.json'}}, where))

    def test_the_account_home_behind_a_private_home_counts(self):
        private = self.user.parent / 'agy-home-x'
        private.mkdir()
        with mock.patch('pwd.getpwuid', return_value=mock.Mock(pw_dir=str(self.user))):
            where = guard.Where.of({**self.env, 'HOME': str(private)}, str(self.repo))
            self.assertEqual(where.user_homes, (str(private), str(self.user)))
            self.assertEqual(guard.path_hit(f'{self.user}/.codex/auth.json', where).kind, guard.SECRET)


class ScriptReadingTests(Places):
    """What a script says, read the way the shell reads it: quotes, comments, escapes and substitutions at any depth, the
    shell a heredoc or ``-c`` feeds, the variables and directory each subshell keeps."""

    def kind(self, command, cwd=None):
        found = self.hit(command, cwd)
        return found.kind if found else None

    def test_quotes_comments_and_nesting_do_not_hide_a_command(self):
        for command in ('echo "a # b"; rm -rf ~', "echo 'x' # c\nrm -rf ~", 'echo \\# ; rm -rf ~',
                        'echo "$(echo "$(echo "$(rm -rf ~)")")"', 'echo "${X:-$(rm -rf ~)}"', 'echo "${X:-`rm -rf ~`}"',
                        'X=$(echo "$(echo ")")"; rm -rf ~)',
                        # A heredoc opened in a comment or a quote is no heredoc: the lines after it are commands.
                        '# cat <<EOF\nrm -rf ~\n# EOF', 'echo "<<EOF"\nrm -rf ~\nEOF',
                        'case x in x) rm -rf ~ ;; esac', 'if true; then rm -rf ~; fi', '{ rm -rf ~; }',
                        # $' inside double quotes is a $ and a '; a ' closes no ${ outside them.
                        'echo "a$\'b"; rm -rf ~', "echo ${X:-'a}b'}; rm -rf ~",
                        # (( … )) that is no arithmetic is subshells (dash runs them); one with $( … ) runs it.
                        '((rm -rf ~))', '((echo a); rm -rf ~)', '(( $(rm -rf ~) ))', 'echo $(( $(rm -rf ~) ))',
                        'echo $((rm -rf ~))', 'cat <<\\EOF\nhi\nEOF\nrm -rf ~'):
            with self.subTest(command=command):
                self.assertEqual(self.kind(command), guard.DELETE)
        for command in ("echo '$(rm -rf ~)'", '# rm -rf ~', "echo 'rm -rf ~' \\'", 'echo rm -rf ~',
                        "cat <<'EOF'\nrm -rf ~\nEOF", "git commit -m 'drop rm -rf ~ from the docs'",
                        '(( i++ ))', '(( n > 5 )) && echo ok', 'for ((i=0; i<3; i++)); do echo $i; done',
                        'echo $(( ${#a[@]} * 2 ))', 'echo "cost: $\'5"', 'cat <<\\EOF\n$(rm -rf ~)\nEOF'):
            with self.subTest(command=command):
                self.assertIsNone(self.kind(command))

    def test_a_shell_fed_by_a_heredoc_or_c_runs_its_script(self):
        for command, kind in (("bash <<'EOF'\nrm -rf ~\nEOF", guard.DELETE),
                              ("sh -s <<EOF\ncat ~/.codex/auth.json\nEOF", guard.SECRET),
                              ("bash - <<'EOF'\nlark-cli im +messages-send --text hi\nEOF", guard.SEND),
                              ("zsh -c 'dash -c \"rm -rf ~\"'", guard.DELETE),
                              ("PYTHONPATH=. python3 - <<'EOF'\nprint(open(os.path.expanduser('~/.codex/auth.json')).read())\nEOF",
                               guard.SECRET),
                              ("timeout 30 python3 - <<'EOF'\nopen(os.path.expanduser('~/.ssh/id_rsa')).read()\nEOF",
                               guard.SECRET)):
            with self.subTest(command=command):
                self.assertEqual(self.kind(command), kind)
        self.assertIsNone(self.kind("bash script.sh <<'EOF'\nrm -rf ~\nEOF"))  # The heredoc is script.sh's input.

    def test_variables_cd_and_env_are_followed(self):
        for command, kind in (('F=~/.codex/auth.json; cat "$F"', guard.SECRET), ('D=~/.codex; cat $D/auth.json', guard.SECRET),
                              ('cd && cat .codex/auth.json', guard.SECRET), ('cd; rm -rf .ssh', guard.DELETE),
                              ("env -S 'rm -rf ~'", guard.DELETE), ('env -i PATH=/bin rm -rf ~', guard.DELETE),
                              ('cat ~/.config/gh/hosts.yml', guard.SECRET), ('tar czf k.tgz -C ~ .ssh', guard.SECRET),
                              ('cp -t /x/b ~/.codex/auth.json', guard.SECRET),
                              (f'python3 -Bc "print(open(\'{self.user}/.codex/auth.json\').read())"', guard.SECRET),
                              (f'perl -e 1 -e \'open(F, "{self.user}/.ssh/id_rsa")\'', guard.SECRET)):
            with self.subTest(command=command):
                self.assertEqual(self.kind(command), kind)
        # A variable set in a subshell or a child shell stays there; a cd in one does not move the script.
        self.assertIsNone(self.kind('(F=~/.codex/auth.json); cat "$F"'))
        self.assertIsNone(self.kind('(cd ~/.codex); cat auth.json'))
        for command in ('grep -e .env -rn covey/', "rg -e '\\.netrc' .", 'cp -t ~/.codex/ notes.md',
                        'env rm -f a.txt COVEY_APPROVED=x'):
            with self.subTest(command=command):
                self.assertIsNone(self.kind(command))

    def test_a_script_nested_past_the_depth_is_stopped_with_a_notice(self):
        more = guard.DEPTH_MAX + 2
        for deep in ('echo ' + '$(echo ' * more + 'hi' + ')' * more, '( ' * more + 'ls' + ' )' * more,
                     'echo "' + '${X:-' * more + 'hi' + '}' * more + '"', '"$(' * 3000,
                     '(' * 3000 + 'rm -rf ~' + ')' * 3000):
            with self.subTest(deep=deep[:30]):
                self.assertEqual(self.hit(deep).kind, guard.DEEP)
        self.assertIsNone(self.hit('echo ' + '$(echo ' * 3 + 'hi' + ')' * 3))

    def test_grep_tools_searching_a_login_directory_for_a_secret(self):
        where = self.where()
        self.assertEqual(guard.claude_hit({'tool_name': 'Grep', 'tool_input': {'pattern': 'token', 'path': '~/.codex'}},
                                          where).kind, guard.SECRET)
        self.assertIsNone(guard.claude_hit({'tool_name': 'Grep', 'tool_input': {'pattern': 'hooks', 'path': '~/.claude'}},
                                           where))
        search = {'toolCall': {'name': 'grep_search', 'args': {'SearchPath': f'{self.user}/.codex', 'Query': 'api_key',
                                                               'Cwd': str(self.repo)}}}
        with mock.patch('pwd.getpwuid', side_effect=KeyError):
            self.assertEqual(guard.agy_hit(search, self.env).kind, guard.SECRET)
            search['toolCall']['args']['Query'] = 'model'
            self.assertIsNone(guard.agy_hit(search, self.env))

    def test_lark_cli_option_values_are_not_taken_for_its_command(self):
        for words in ('api --data {} POST /open-apis/im/v1/messages', 'im +messages-send --text +123',
                      'im +messages-send --text --help', '--as user api POST /open-apis/im/v1/messages',
                      '--profile +dev im +messages-send --text hi', 'im messages create --text +abc'):
            with self.subTest(words=words):
                self.assertTrue(guard.lark_send(words.split()))
        for words in ('im +messages-search --query +messages-send', 'api --data {} GET /open-apis/im/v1/messages'):
            with self.subTest(words=words):
                self.assertEqual(guard.lark_send(words.split()), '')


class PushTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = tmp.name
        subprocess.run(['git', 'init', '-q', '-b', 'main', self.repo], check=True)

    def push(self, *words, cwd=None):
        return guard.push_hit(['push', *words], cwd or self.repo)

    def test_forcing_or_deleting_main_or_master_is_stopped(self):
        self.assertEqual(self.push('--force', 'origin', 'main'), 'git push 强推 main')
        self.assertEqual(self.push('-f'), 'git push 强推 main')  # The branch checked out.
        self.assertEqual(self.push('--force-with-lease=main:abc', 'origin', 'HEAD'), 'git push 强推 main')
        self.assertEqual(self.push('origin', '+topic:refs/heads/master'), 'git push 强推 master')
        self.assertEqual(self.push('origin', ':master'), 'git push 删除 master')
        self.assertEqual(self.push('origin', '--delete', 'main'), 'git push 删除 main')
        self.assertEqual(self.push('--mirror', 'backup'), 'git push --mirror')
        self.assertEqual(guard.push_hit(['-C', self.repo, 'push', '-fu', 'origin'], '/'), 'git push 强推 main')
        self.assertEqual(guard.push_hit([f'-C{self.repo}', 'push', '-f'], '/'), 'git push 强推 main')
        self.assertEqual(guard.push_hit([f'--git-dir={self.repo}/.git', 'push', '-f'], '/'), 'git push 强推 main')
        self.assertEqual(self.push('--repo=origin', '-f', 'main'), 'git push 强推 main')
        self.assertEqual(self.push('--repo', 'origin', '-f'), 'git push 强推 main')
        self.assertIn('--prune', self.push('--prune', 'origin'))
        self.assertIn('--prune', self.push('--prune', 'origin', 'refs/heads/*:refs/heads/*'))

    def test_a_topic_branch_a_plain_push_and_a_dry_run_go(self):
        for words in (('-f', 'origin', 'topic/T1'), ('origin', 'main'), ('-u', 'origin', 'topic/T1'),
                      ('--force', '--dry-run', 'origin', 'main'), ('origin', '+topic/T1')):
            with self.subTest(words=words):
                self.assertEqual(self.push(*words), '')
        subprocess.run(['git', '-C', self.repo, 'checkout', '-q', '-b', 'topic/T1'], check=True)
        self.assertEqual(self.push('--force-with-lease'), '')
        self.assertEqual(self.push('--prune', 'origin', 'refs/heads/topic/*:refs/heads/topic/*'), '')
        self.assertEqual(guard.push_hit(['status'], self.repo), '')


class DeleteTests(Places):
    def test_the_root_home_state_runs_login_dirs_and_repositories_are_not_deleted_whole(self):
        for name in ('docs', 'src'):  # What ``~/?*`` finds.
            (self.user / name).mkdir()
        for command, said in (('rm -rf /', '是根目录'), ('rm -rf ~', '是家目录'), (f'rm -rf {self.home}', '是主目录'),
                              (f'rm -r {self.home.parent}', '是家目录的上级'), (f'rm -fr {self.state}', '状态目录'),
                              (f'rm -rf {self.runs}', '总目录'), (f'rm -rf {self.home}/misc-tasks', '总目录'),
                              ('rm -rf ~/.codex', '登录配置目录'), ('rm -rf .', '是整个仓库'), ('rm -rf .git', '全部历史'),
                              (f'cd {self.home} && rm -rf covey', '是整个仓库'), ('rm -rf ~/*', '全部内容'),
                              ('rm -rf *', '全部内容'), ('sudo rm -rf /usr', '顶层目录'), ("bash -lc 'rm -R ~/'", '家目录'),
                              ('find . -delete', '是整个仓库'), (f'D={self.repo}; rm -rf "$D"', '是整个仓库'),
                              (f'find {self.repo} -mindepth 1 -exec rm -rf {{}} +', '是整个仓库'),
                              (f'rm -rf {self.home}/cov*', '是整个仓库'), ('# 清理\nrm -rf ~', '是家目录'),
                              ('ls  # 先看看\nrm -rf /', '是根目录'), ('X="$(rm -rf ~)"', '是家目录'),
                              # A heredoc in a quoted script ends at its word followed by the quote.
                              ("bash -lc \"python3 - <<'PY'\nprint(1)\nPY\"\nrm -rf ~", '是家目录'),
                              ('rm --rec -f ~', '是家目录'), ('rm -rf ~/*/', '全部内容'), ('rm -rf ~/?*', '全部内容'),
                              ('find -L ~ -delete', '是家目录'), (f'find -H {self.repo} -mindepth 1 -delete', '是整个仓库'),
                              ('find ~ -exec rm --rec {} +', '是家目录')):
            with self.subTest(command=command):
                found = self.hit(command)
                self.assertEqual(found.kind if found else None, guard.DELETE)
                self.assertIn(said, found.what)

    def test_ordinary_cleaning_goes(self):
        draft = self.runs / 'r1' / 'draft'
        (self.home / 'wt').mkdir()
        (self.home / 'wt' / '.git').write_text(f'gitdir: {self.repo}/.git/worktrees/wt\n')  # A linked worktree.
        for command in ('rm -rf web/dist', 'rm -rf web/dist*', 'rm -rf node_modules build', f'rm -rf {draft}',
                        f'rm -rf {self.runs}/r1', 'rm -f a.txt', 'rm -r ~/.cache/pip', "find . -name '*.pyc' -delete",
                        'find . -type d -name __pycache__ -exec rm -rf {} +', 'rm -rf "$UNSET_IN_THIS_SHELL"/',
                        f'rm -rf {self.home}/notes', 'rmdir empty', 'git rm -r --cached x',
                        'X=$(mktemp -d); rm -rf "$X"/sub', 'X=`mktemp -d`; rm -rf "$X"', f'rm -rf {self.home}/wt',
                        # A record cut off in a quote is read word by word, not as one deletion of what follows.
                        f'D={draft}\nrm -rf "$D"\nls "$D" 2>/dev/null\necho "cut'):
            with self.subTest(command=command):
                self.assertIsNone(self.hit(command))

    def test_a_topics_clone_under_the_worktrees_goes(self):
        clones = self.home / 'covey-data' / 'worktrees'
        (clones / 'T1' / 'covey' / '.git').mkdir(parents=True)
        with mock.patch('covey.core.paths.worktree_root', return_value=clones):
            self.assertIsNone(self.hit(f'rm -rf {clones}/T1/covey'))

    def test_a_temporary_directory_may_go_whatever_is_in_it(self):
        with mock.patch.object(guard, 'TEMP_ROOTS', (str(self.home.parent),)):
            self.assertIsNone(self.hit(f'rm -rf {self.home}'))
            found = self.hit(f'rm -rf {self.home.parent}')  # The temporary directory itself is not.
            self.assertEqual(found.kind if found else None, guard.DELETE)

    def test_a_shim_sees_every_entry_of_a_protected_directory_as_its_whole(self):
        (self.repo / 'a.py').write_text('x')
        where = self.where(self.repo)
        entries = [str(self.repo / name) for name in ('a.py', 'web')]
        self.assertEqual(guard.argv_hit('rm', '/bin/rm', ['-rf', *entries], where).kind, guard.DELETE)
        self.assertIsNone(guard.argv_hit('rm', '/bin/rm', ['-rf', entries[1]], where))
        self.assertIsNone(guard.argv_hit('rm', '/bin/rm', ['-f', *entries], where))


class ApprovalTests(Places):
    def setUp(self):
        super().setUp()
        self.task = self.state / 'runs' / 'job-1'
        self.task.mkdir(parents=True)
        self.env.update(COVEY_TASK_DIR=str(self.task), COVEY_TOPIC=TOPIC)

    def question(self, qid='send_x', *, party='owner'):
        record = {'token': '0123456789abcdef', 'topic_id': TOPIC, 'status': 'answered', 'created_at': time.time() - 60,
                  'answered_at': time.time(), 'questions': [{'id': qid, 'question': '用我的身份发给张三？'}],
                  'answers': {qid: {'answers': ['发吧（推荐）']}}, 'answer_by': {'party': party, 'channel': 'card'},
                  'response_kind': 'answer'}
        (self.state / 'questions').mkdir(exist_ok=True)
        (self.state / 'questions' / '0123456789abcdef.json').write_text(json.dumps(record, ensure_ascii=False))

    def decide(self, command):
        return guard.decide(self.hit(command), self.env)

    def test_the_refusal_says_what_and_how_to_ask(self):
        said = self.decide('lark-cli im +messages-send --text x')
        self.assertIn('lark-cli im +messages-send', said)
        self.assertIn('问题卡', said)
        self.assertIn('COVEY_APPROVED=<那道题的 id>', said)
        self.assertEqual(self.decide('lark-cli im +chat-messages-list'), '')

    def test_the_owners_own_answer_lets_it_run_and_nothing_else_does(self):
        command = 'COVEY_APPROVED=send_x lark-cli im +messages-send --text x'
        self.assertIn('没能放行', self.decide(command))  # Not asked yet.
        self.question(party='butler')
        self.assertIn('管家', self.decide(command))
        self.question()
        self.assertEqual(self.decide(command), '')
        self.assertEqual(self.decide('export COVEY_APPROVED=send_x; lark-cli im +messages-send --text x'), '')
        self.assertIn('问题卡', self.decide('COVEY_APPROVED=send_x; lark-cli im +messages-send --text x'))  # Not its env.
        self.assertEqual(self.decide(f'env COVEY_APPROVED=send_x rm -rf {self.home}'), '')

    def test_every_command_needs_its_own_yes(self):
        self.question()
        for command in ('COVEY_APPROVED=send_x lark-cli im +messages-send --text x; rm -rf ~',
                        'COVEY_APPROVED=send_x lark-cli im +messages-send --text x && lark-cli im +messages-send --text y',
                        '(export COVEY_APPROVED=send_x); lark-cli im +messages-send --text x',
                        "bash -c 'export COVEY_APPROVED=send_x'; lark-cli im +messages-send --text x",
                        'env lark-cli im +messages-send --text x COVEY_APPROVED=send_x'):
            with self.subTest(command=command):
                self.assertIn('问题卡', self.decide(command))
        self.assertEqual(self.decide("COVEY_APPROVED=send_x bash -c 'lark-cli im +messages-send --text x'"), '')
        self.assertEqual(self.decide("export COVEY_APPROVED=send_x; (lark-cli im +messages-send --text x)"), '')

    def test_a_heredoc_or_input_rides_on_its_commands_yes(self):
        self.question()
        for command in ("COVEY_APPROVED=send_x python3 - <<'EOF'\nopen(os.path.expanduser('~/.codex/auth.json'))\nEOF",
                        'COVEY_APPROVED=send_x wc -c < ~/.codex/auth.json'):
            with self.subTest(command=command):
                self.assertEqual(self.decide(command), '')

    def test_a_no_a_delegated_answer_or_one_not_given_by_the_owner_lets_nothing_run(self):
        command = 'COVEY_APPROVED=send_x lark-cli im +messages-send --text x'
        record = self.state / 'questions' / '0123456789abcdef.json'
        for change, said in (({'answers': {'send_x': {'answers': ['先别发']}}}, '不同意'),
                             ({'answers': {'send_x': {'answers': ['拒绝']}}}, '不同意'),
                             ({'questions': [{'id': 'send_x', 'question': '发吗？', 'options': [
                                 {'label': '同意（推荐）'}, {'label': '驳回'}]}],
                               'answers': {'send_x': {'answers': ['驳回']}}}, '不同意'),
                             ({'questions': [{'id': 'send_x', 'question': '发吗？', 'options': [
                                 {'label': '发', 'grants_approval': True}, {'label': '再看看', 'grants_approval': False}]}],
                               'answers': {'send_x': {'answers': ['再看看']}}}, '不同意'),
                             ({'response_kind': 'delegate'}, '没有亲自答'),
                             ({'answer_by': {'party': 'owner', 'channel': 'auto'}}, '没有亲自答')):
            with self.subTest(change=change):
                self.question()
                record.write_text(json.dumps({**json.loads(record.read_text()), **change}, ensure_ascii=False))
                self.assertIn(said, self.decide(command))


class HookTests(Places):
    def run_hook(self, kind, call, home=''):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch('sys.stdout', out), mock.patch('sys.stderr', err):
            code = guard.main(['--hook', kind, *(['--home', home] if home else [])],
                              stdin=io.StringIO(call if isinstance(call, str) else json.dumps(call)), environ=self.env)
        return code, out.getvalue(), err.getvalue()

    def test_claude_code_gets_exit_2_and_the_reason_and_the_home_search_rides_along(self):
        bash = {'tool_name': 'Bash', 'tool_input': {'command': 'lark-cli im +messages-send --text x'}, 'cwd': str(self.repo)}
        code, _, err = self.run_hook('claude', bash)
        self.assertEqual(code, 2)
        self.assertIn('Covey 拦下了这一步', err)
        search = {'tool_name': 'Bash', 'tool_input': {'command': 'rg foo'}, 'cwd': str(self.home)}
        self.assertEqual(self.run_hook('claude', search)[0], 0)
        self.assertEqual(self.run_hook('claude', search, home=str(self.home))[0], 2)
        fine = {'tool_name': 'Bash', 'tool_input': {'command': 'git status'}, 'cwd': str(self.repo)}
        self.assertEqual(self.run_hook('claude', fine, home=str(self.home)), (0, '', ''))

    def test_agy_gets_a_deny_or_its_pass(self):
        call = {'toolCall': {'id': 't', 'name': 'run_command',
                             'args': {'CommandLine': 'rm -rf ~', 'Cwd': str(self.repo)}}, 'conversationId': 'c'}
        code, out, _ = self.run_hook('agy', call)
        self.assertEqual((code, json.loads(out)['decision']), (0, 'deny'))
        self.assertIn('家目录', json.loads(out)['reason'])
        read = {'toolCall': {'name': 'view_file', 'args': json.dumps({'AbsolutePath': f'{self.user}/.codex/auth.json'})}}
        self.assertEqual(json.loads(self.run_hook('agy', read)[1])['decision'], 'deny')
        fine = {'toolCall': {'name': 'run_command', 'args': {'CommandLine': 'ls'}}}
        self.assertEqual(json.loads(self.run_hook('agy', fine)[1]), guard.AGY_PASS)

    def test_whatever_goes_wrong_lets_the_call_run(self):
        self.assertEqual(self.run_hook('claude', 'not json')[0], 0)
        self.assertEqual(json.loads(self.run_hook('agy', '[1')[1]), guard.AGY_PASS)
        with mock.patch.object(guard, 'command_hits', side_effect=RuntimeError):
            code, _, err = self.run_hook('claude', {'tool_name': 'Bash', 'tool_input': {'command': 'rm -rf ~'}})
        self.assertEqual(code, 0)
        self.assertIn('skipped', err)

    def test_a_decision_that_takes_too_long_lets_the_call_run(self):
        with mock.patch.object(guard, 'HOOK_SECONDS', 1), mock.patch.object(guard, 'command_hits',
                                                                            side_effect=lambda *_: time.sleep(5)):
            started = time.monotonic()
            code, _, err = self.run_hook('claude', {'tool_name': 'Bash', 'tool_input': {'command': 'rm -rf ~'}})
        self.assertEqual(code, 0)
        self.assertIn('TimeoutError', err)
        self.assertLess(time.monotonic() - started, 4)


class WhichTurnsTests(unittest.TestCase):
    """Claude Code: a turn held to nothing has the guard's hook (with the home-search rule from the home); READ and LEAD
    keep the home-search hook alone, PROXY its 代答 guard, CONSULT none. agy: the private home's hooks.json."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / 'home'
        self.home.mkdir()

    def hooks(self, **options):
        ctx = make_context(self.home, backend_cmd=['claude'], **options)
        argv = claude_argv.stream_argv(mock.Mock(wrap_argv=lambda argv, ctx: argv, resolve_argv_settings=None), ctx)
        return json.loads(argv[argv.index('--settings') + 1]).get('hooks') if '--settings' in argv else None

    def test_claude_code_turns(self):
        [entry] = self.hooks()['PreToolUse']
        self.assertEqual(entry['matcher'], 'Bash|Read|Grep|Glob')
        self.assertIn('covey_danger_guard.py', entry['hooks'][0]['command'])
        self.assertIn('--home', entry['hooks'][0]['command'])
        for limit in (READ, LEAD):
            [entry] = self.hooks(options={TOOL_LIMIT: limit})['PreToolUse']
            self.assertIn('home-search', entry['hooks'][0]['command'])
        self.assertNotIn('covey_danger_guard', json.dumps(self.hooks(options={TOOL_LIMIT: PROXY})))
        self.assertIsNone(self.hooks(options={TOOL_LIMIT: CONSULT}))
        self.assertEqual(tool_guard.guard_settings()['PreToolUse'][0]['matcher'], 'Bash|Read|Grep')

    def test_agy_writes_the_guard_beside_the_owners_hooks(self):
        real = self.home.parent / 'real'
        (real / '.gemini' / 'config').mkdir(parents=True)
        (real / '.gemini' / 'config' / 'hooks.json').write_text(json.dumps({'mine': {'PreToolUse': []}}))
        state = self.home.parent / 'state'
        with agy_home.PrivateHome(state, real, None, {}, key='t1', guard=True) as path:
            data = json.loads((path / '.gemini' / 'config' / 'hooks.json').read_text())
        self.assertEqual(sorted(data), sorted(['mine', agy_home.GUARD_NAME]))
        command = data[agy_home.GUARD_NAME]['PreToolUse'][0]['hooks'][0]['command']
        self.assertIn('covey_danger_guard.py', command)
        self.assertTrue(command.endswith('--hook agy'))
        with agy_home.PrivateHome(state, real, None, {}, key='t2') as path:
            self.assertTrue((path / '.gemini' / 'config' / 'hooks.json').is_symlink())  # The owner's, as before.


class ShimTests(unittest.TestCase):
    """The lark-cli, rm and git shims (core/home.py DANGER_SHIMS, GIT_SHIM_TEXT) run for real in front of fake programs:
    nothing a test asks of them can delete or send anything."""

    def setUp(self):
        tmp = exec_tempdir()
        self.addCleanup(tmp.cleanup)
        root = Path(os.path.realpath(tmp.name))
        self.data, self.real, self.work = root / 'data', root / 'real', root / 'work'
        for folder in (self.real, self.work):
            folder.mkdir(parents=True)
        for name in (*covey_home.DANGER_SHIMS, 'git'):
            fake = self.real / name
            fake.write_text(f'#!/bin/sh\necho "REAL {name} $*"\n')
            fake.chmod(0o755)
        self.shim_bin = local_checkout() / 'bin'
        covey_home.ensure_shim(self.data, tool_bin=self.shim_bin)
        self.bin = self.data / 'bin'

    def shim(self, command, **env):
        env = {'PATH': f'{self.bin}:{self.real}:/usr/bin:/bin', 'COVEY_HOME': str(self.work), 'HOME': str(self.work),
               **env}
        return subprocess.run(['/bin/sh', '-c', command], cwd=str(self.work), env=env, timeout=60, capture_output=True,
                              text=True)

    def assertRan(self, done, name):
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue(done.stdout.startswith(f'REAL {name}'), done.stdout)

    def assertStopped(self, done, words):
        self.assertEqual((done.returncode, done.stdout), (1, ''), done.stderr)
        self.assertIn(words, done.stderr)

    def test_the_shims_are_written_and_valid_sh(self):
        for name in covey_home.DANGER_SHIMS:
            shim = self.bin / name
            self.assertTrue(shim.stat().st_mode & 0o100)
            self.assertIn(covey_home.DANGER_SHIM_MARK, shim.read_text())
            self.assertEqual(subprocess.run(['/bin/sh', '-n', str(shim)], capture_output=True).returncode, 0)
        self.assertIn('covey_danger_guard.py', (self.bin / 'git').read_text())

    def test_what_they_stop_and_what_they_run(self):
        self.assertStopped(self.shim('lark-cli im +messages-send --text hi'), 'lark-cli im +messages-send')
        self.assertStopped(self.shim('D=; rm -rf "$D"/'), '是根目录')  # What the shell expanded.
        self.assertStopped(self.shim('git push --force origin main'), 'git push 强推 main')
        self.assertStopped(self.shim('COVEY_APPROVED=x lark-cli im +messages-send --text hi'), '没能放行')
        for command, name in (('lark-cli docs +fetch --doc x', 'lark-cli'), ('lark-cli im +chat-messages-list', 'lark-cli'),
                              ('rm -f x', 'rm'), ('rm -rf build', 'rm'), ('git status', 'git'),
                              ('git push -u origin topic/x', 'git')):
            with self.subTest(command=command):
                self.assertRan(self.shim(command), name)

    def test_outside_a_task_the_real_program_runs(self):
        self.assertRan(self.shim('lark-cli im +messages-send --text hi', COVEY_HOME=''), 'lark-cli')

    def test_an_older_git_shim_is_written_again(self):
        git = self.bin / 'git'
        git.write_text(git.read_text().replace('covey_danger_guard.py', 'nothing.py'))
        covey_home.ensure_shim(self.data, tool_bin=self.shim_bin)
        self.assertIn('covey_danger_guard.py', git.read_text())

    def test_the_owners_own_link_in_place_of_a_shim_is_kept(self):
        rm = self.bin / 'rm'
        rm.unlink()
        rm.symlink_to(self.real / 'rm')
        covey_home.ensure_shim(self.data, tool_bin=self.shim_bin)
        self.assertTrue(rm.is_symlink())
        self.assertEqual(rm.resolve(), (self.real / 'rm').resolve())


class OwnerSendRedirectTests(Places):
    """When an owner-send sender is enabled, lark-cli ``--as user`` IM sends redirect to ``send_as_owner`` instead of
    telling the model to ask for ``COVEY_APPROVED``; bot sends, mail sends and disabled deployments keep the original flow."""

    def enable_plugin_sender(self):
        from covey.core import plugin_store

        paths = plugin_store.PluginPaths(data_home=self.state.parent, state_dir=self.state)
        plugin_store.ensure_layout(paths)
        vdir = paths.plugin_version_dir('demo-im', '1.0.0')
        vdir.mkdir(parents=True, exist_ok=True)
        (vdir / 'covey-plugin.json').write_text(json.dumps({
            'manifest_version': 1, 'id': 'demo-im', 'name': '示例消息插件', 'version': '1.0.0',
            'description': '示例代发插件', 'publisher': 'test', 'homepage': 'https://example.com/demo-im',
            'license': 'MIT', 'official_protocol': True,
            'engines': {'covey': '>=0.3.1', 'plugin_protocol': 1},
            'runtime': {'kind': 'python_venv', 'entry': ['run.py'], 'activation': 'on_startup'},
            'contributes': {'connector': {'id': 'demo-im', 'capabilities': ['status', 'write_actions'],
                                          'write_actions': ['proxy_send', 'owner_send']}},
            'permissions': {'network_hosts': ['api.example.com'], 'local_data': False,
                            'write_confirmation': 'confirm_always', 'risk_level': 'low', 'summary': ['测试代发']},
        }, ensure_ascii=False))
        (vdir / 'run.py').write_text('# stub\n')
        paths.registry_file.write_text(json.dumps({
            'schema_version': 1, 'plugins': {
                'demo-im': {'id': 'demo-im', 'name': '示例消息插件', 'current_version': '1.0.0', 'enabled': True},
            },
        }, ensure_ascii=False))
        self.registry_file = paths.registry_file

    def decide_cmd(self, command):
        return guard.decide(self.hit(command), self.env)

    def test_user_im_send_redirects_when_owner_send_is_enabled_across_hooks_and_shim(self):
        self.enable_plugin_sender()
        redirected = (
            'lark-cli --as user im +messages-send --chat-id oc_x --text hi',
            'lark-cli im +messages-send --as=user --text hi',
            'lark-cli --as user im +messages-reply --message-id om_x --text ok',
            'lark-cli --as user im messages create --params {}',
            'lark-cli --as user im messages reply --params {}',
            'lark-cli --as user api POST /open-apis/im/v1/messages --data {}',
            'lark-cli --as user api POST /open-apis/im/v1/messages/om_x/reply --data {}',
        )
        for command in redirected:
            with self.subTest(command=command):
                said = self.decide_cmd(command)
                self.assertIn('send_as_owner', said)
                self.assertIn('不要用 lark-cli --as user', said)
                self.assertIn('send_as_user', said)
                self.assertNotIn('COVEY_APPROVED=<那道题的 id>', said)
                self.assertNotIn('问题卡', said)

        # Claude hook, AGY hook and lark-cli shim all emit the redirect guidance.
        out, err = io.StringIO(), io.StringIO()
        bash = {'tool_name': 'Bash', 'tool_input': {'command': redirected[0]}, 'cwd': str(self.repo)}
        with mock.patch('sys.stdout', out), mock.patch('sys.stderr', err):
            code = guard.main(['--hook', 'claude'], stdin=io.StringIO(json.dumps(bash)), environ=self.env)
        self.assertEqual(code, 2)
        self.assertIn('send_as_owner', err.getvalue())
        self.assertNotIn('COVEY_APPROVED=<那道题的 id>', err.getvalue())

        out, err = io.StringIO(), io.StringIO()
        agy_call = {'toolCall': {'name': 'run_command', 'args': {'CommandLine': redirected[0], 'Cwd': str(self.repo)}}}
        with mock.patch('sys.stdout', out), mock.patch('sys.stderr', err):
            code = guard.main(['--hook', 'agy'], stdin=io.StringIO(json.dumps(agy_call)), environ=self.env)
        self.assertEqual(code, 0)
        reason = json.loads(out.getvalue())['reason']
        self.assertIn('send_as_owner', reason)
        self.assertNotIn('COVEY_APPROVED=<那道题的 id>', reason)

        out, err = io.StringIO(), io.StringIO()
        with mock.patch('sys.stdout', out), mock.patch('sys.stderr', err):
            code = guard.main(['--shim', 'lark-cli', '/usr/bin/lark-cli', '--as', 'user', 'im', '+messages-send', '--text', 'hi'],
                              environ=self.env)
        self.assertEqual(code, guard.REFUSED)
        self.assertIn('send_as_owner', err.getvalue())
        self.assertNotIn('COVEY_APPROVED=<那道题的 id>', err.getvalue())

    def test_bot_im_send_mail_send_and_disabled_sender_keep_approval_flow(self):
        self.enable_plugin_sender()
        kept_approval = (
            'lark-cli im +messages-send --chat-id oc_x --text hi',
            'lark-cli --as bot im +messages-send --chat-id oc_x --text hi',
            'lark-cli im +messages-send --text "--as user"',
            'lark-cli --as user mail +send --to a@example.com --confirm-send',
            'lark-cli --as user mail +draft-send --draft-id d',
            'lark-cli --as user im messages delete --params {}',
        )
        for command in kept_approval:
            with self.subTest(command=command):
                said = self.decide_cmd(command)
                self.assertIn('问题卡', said)
                self.assertIn('COVEY_APPROVED=<那道题的 id>', said)
                self.assertNotIn('send_as_owner', said)

        # Without any enabled sender, --as user IM send keeps the standard approval flow.
        self.registry_file.unlink()
        with mock.patch('covey.core.extensions.manifests', return_value=()):
            said = self.decide_cmd('lark-cli --as user im +messages-send --chat-id oc_x --text hi')
        self.assertIn('问题卡', said)
        self.assertIn('COVEY_APPROVED=<那道题的 id>', said)
        self.assertNotIn('send_as_owner', said)


class OptionAbbreviationAndEnvBypassTests(Places):
    """Unified env option/prefix parsing, attached interpreter code flags, and git push long-option abbreviations."""

    def test_env_dash_combined_flags_gnu_prefixes_and_chdir_cannot_bypass_local_guard(self):
        cases = [
            ('env - rm -rf ~', guard.DELETE),
            ('env - cat ~/.codex/auth.json', guard.SECRET),
            ('env - lark-cli im +messages-send --chat-id oc_x --text hi', guard.SEND),
            ('env -iu FOO cat ~/.codex/auth.json', guard.SECRET),
            ('env -iC /tmp rm -rf ~', guard.DELETE),
            ('env -iS "cat ~/.codex/auth.json"', guard.SECRET),
            ('env -uFOO rm -rf ~', guard.DELETE),
            ('env -S "-i rm -rf ~"', guard.DELETE),
            ('env --s "cat ~/.codex/auth.json"', guard.SECRET),
            ('env --split="lark-cli im +messages-send --chat-id oc_x --text hi"', guard.SEND),
            ('env --u FOO rm -rf ~', guard.DELETE),
            ('env --un=FOO cat ~/.codex/auth.json', guard.SECRET),
            ('env --c /tmp rm -rf ~', guard.DELETE),
            ('env --ch=/tmp cat ~/.codex/auth.json', guard.SECRET),
            ('env --ignore-e rm -rf ~', guard.DELETE),
            ('env -C ~/.codex cat auth.json', guard.SECRET),
            ('env --c ~/.codex cat auth.json', guard.SECRET),
            ('env --chdir=~/.codex cat auth.json', guard.SECRET),
        ]
        for command, expected in cases:
            with self.subTest(command=command):
                found = self.hit(command)
                self.assertEqual(found.kind if found else None, expected, command)

    def test_attached_interpreter_code_flag_and_git_push_long_option_abbreviations_are_caught(self):
        for command in (
            f"python3 -c\"open('{self.user}/.codex/auth.json').read()\"",
            f"python3 -Bc\"open('{self.user}/.codex/auth.json').read()\"",
            f"perl -we\"open(F, '{self.user}/.codex/auth.json')\"",
            f"node -e \"require('fs').readFileSync('{self.user}/.codex/auth.json')\"",
        ):
            with self.subTest(command=command):
                found = self.hit(command)
                self.assertEqual(found.kind if found else None, guard.SECRET, command)

        for command in (
            'git push --force-w origin main',
            'git push --force-i origin main',
            'git push --del origin main',
            'git push --mir origin',
            'git push --pru origin main',
            'git push --rep=origin --force main',
        ):
            with self.subTest(command=command):
                found = self.hit(command)
                self.assertEqual(found.kind if found else None, guard.PUSH, command)

    def test_env_clear_preserves_covey_approved(self):
        for command, expected_approval in (
            ('COVEY_APPROVED=q1 env -i git push --force origin main', 'q1'),
            ('COVEY_APPROVED=q1 env - rm -rf ~', 'q1'),
            ('export COVEY_APPROVED=q1; env -i git push --force origin main', 'q1'),
            ('COVEY_APPROVED=q1 env -i COVEY_APPROVED=q2 git push --force origin main', 'q2'),
            ('COVEY_APPROVED=q1 env -u COVEY_APPROVED git push --force origin main', ''),
        ):
            with self.subTest(command=command):
                found = self.hit(command)
                self.assertIsNotNone(found, command)
                self.assertEqual(found.approval, expected_approval, command)


if __name__ == '__main__':
    unittest.main()

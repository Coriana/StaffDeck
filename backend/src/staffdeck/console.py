"""Human terminal commands over the same SDK used by the JSON API CLI."""
from __future__ import annotations

import argparse
import io
import json
import os
import sys
from contextlib import closing, redirect_stdout
from pathlib import Path

from . import cli as api_cli
from .client import StaffDeck
from .errors import APIError, RunFailedError, StaffDeckError, WaitTimeout
from .profiles import ProfileStore, connection_url

ALIASES = {
    'agent': 'agents', 'sop': 'sops', 'skill': 'skills', 'tool': 'tools',
    'session': 'sessions', 'kb': 'knowledge-bases', '--chat': 'chat', '--auth': 'auth',
}
_GLOBAL_VALUES = {'--base-url', '--profile', '--http-timeout', '--max-retries', '--output'}


class UsageError(Exception):
    pass


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise UsageError(f'Parameters are incomplete or the command is incorrect. Please run: {self.prog} --help')


def _clean(value):
    return ''.join(c for c in str(value) if c in '\n\t' or (ord(c) >= 32 and ord(c) != 127))


def _normalise(argv):
    args = list(argv)
    index = 0
    while index < len(args) and args[index] in _GLOBAL_VALUES:
        index += 2
    if index < len(args):
        args[index] = ALIASES.get(args[index], args[index])
        if args[index] in {'login', 'logout', 'status'}:
            args.insert(index, 'auth')
    return args, index


def _options(parser, root=False):
    default = None if root else argparse.SUPPRESS
    parser.add_argument('--base-url', default=os.environ.get('STAFFDECK_BASE_URL') if root else default)
    parser.add_argument('--profile', default=os.environ.get('STAFFDECK_PROFILE', 'local') if root else default)
    parser.add_argument('--http-timeout', type=float, default=30.0 if root else default)
    parser.add_argument('--max-retries', type=int, default=2 if root else default)


def _parser():
    parser = Parser(prog='staffdeck', description='StaffDeck Open Source Command Line',
                    formatter_class=argparse.RawDescriptionHelpFormatter,
                    epilog='Quick Start:\n  staffdeck login                 Log in (Default admin / admin)\n'
                           '  staffdeck agent list            List employees and personal twins\n'
                           '  staffdeck agent create --help   Create an employee or a private personal twin\n'
                           '  staffdeck chat                  Choose an employee and start a chat\n'
                           '  staffdeck chat --agent Finance  Chat with Finance\n'
                           '  staffdeck chat --agent IT "Hello" Send one message and exit\n'
                           '  staffdeck setup --help          View local, LAN and public network settings\n'
                           '  staffdeck guide                 Read the resource and run command guide\n'
                           '  staffdeck --output json ...     Print JSON for scripts')
    _options(parser, root=True)
    root = Path(os.environ.get('STAFFDECK_INSTALL_ROOT') or
                (sys._MEIPASS if getattr(sys, 'frozen', False) else Path(__file__).resolve().parents[3]))
    manifest = root / 'distribution/manifest.json'
    version = json.loads(manifest.read_text(encoding='utf-8')).get('version', '0.6.0') if manifest.is_file() else '0.6.0'
    parser.add_argument('--version', action='version', version='StaffDeck CLI ' + version)
    groups = parser.add_subparsers(dest='command')
    chat = groups.add_parser('chat', help='Start an interactive chat or send one message')
    _options(chat)
    chat.add_argument('--agent-id', '--agent', dest='agent_id', help='Name or employee ID. A single employee is selected automatically.')
    chat.add_argument('prompt', nargs='*', help='Message to send. Omit for interactive chat.')
    chat.add_argument('--message', help='Send a message or use - to read from stdin')
    chat.add_argument('--session-id', help='Continue an existing session by ID')
    chat.add_argument('--stream', action='store_true', help='Show step-by-step responses')
    chat.add_argument('--timeout', type=float, default=420)
    agents = groups.add_parser('agents', aliases=['agent'], help='View available employees')
    _options(agents)
    actions = agents.add_subparsers(dest='action')
    listing = actions.add_parser('list', help='List employee names, IDs and statuses')
    _options(listing)
    listing.add_argument('--limit', type=int, default=100)
    auth = groups.add_parser('auth', help='Sign in, check connection status or sign out')
    _options(auth)
    actions = auth.add_subparsers(dest='action')
    login = actions.add_parser('login', help='Log in. Fresh installations use admin / admin')
    _options(login)
    login.add_argument('--username', default='admin')
    login.add_argument('--tenant-id', default=os.environ.get('STAFFDECK_TENANT_ID'))
    login.add_argument('--password-stdin', action='store_true')
    for name in ('status', 'logout'):
        _options(actions.add_parser(name))
    return parser


def _connection(args):
    key = os.environ.get('STAFFDECK_API_KEY', '').strip()
    base = args.base_url
    if not key:
        profile = ProfileStore(args.profile).load()
        if profile:
            if base and connection_url(base) != profile['base_url']:
                raise UsageError('This profile belongs to another service. Check --profile and --base-url.')
            base, key = profile['base_url'], profile['api_key']
    if not key or not base:
        raise UsageError('Sign in with staffdeck login. Fresh installations use admin / admin.')
    return StaffDeck(base_url=base, api_key=key, timeout=args.http_timeout,
                     max_retries=args.max_retries)


def _rows(client, limit=100):
    return [row for row in client.agents.list(limit=limit).data['data']
            if not row.get('is_overall') and row.get('status') not in {'archived', 'deleted'}]


def _choose_agent(client, reference):
    if reference and reference.startswith('agent_'):
        return client.agents.get(reference).data
    rows = _rows(client)
    if reference:
        matches = [row for row in rows if reference in (row['id'], row['name'])]
        if not matches:
            matches = [row for row in rows if reference.casefold()
                       == row['name'].removesuffix('Assistant').strip().casefold()]
        if len(matches) == 1:
            return matches[0]
        raise UsageError('No unique match. Run staffdeck agent list to check employee names and IDs.')
    if not rows:
        raise UsageError('No employees available. Create one in My Employees.')
    if len(rows) == 1:
        return rows[0]
    if not sys.stdin.isatty():
        raise UsageError('Choose an employee, for example: staffdeck chat --agent Finance.')
    print('Select an employee:')
    for index, row in enumerate(rows, 1):
        print(f'  {index}. {_clean(row["name"])}')
    while True:
        answer = input('Enter a number or employee name, or /exit to quit: ').strip()
        if answer in {'/exit', '/quit', 'Exit'}:
            return None
        if answer.isdecimal() and 1 <= int(answer) <= len(rows):
            return rows[int(answer) - 1]
        matches = [row for row in rows if answer in (row['name'], row['id'])]
        if len(matches) == 1:
            return matches[0]
        print('No unique match. Try again.')


def _turn(client, agent, message, session, args):
    body = {'input': message, 'session_mode': 'stateful'}
    if session:
        body['session_id'] = session
    receipt = client.runs.create(agent['id'], body)
    run_id = receipt.data.get('run_id') or receipt.data.get('id')
    if not run_id:
        raise UsageError('The service returned no run ID. Check your runs before submitting again.')
    args.last_run_id = run_id
    print('Running…', file=sys.stderr, flush=True)
    streamed = False
    if args.stream:
        with closing(client.runs.events(run_id)) as events:
            for event in events:
                if event.event == 'run.output.delta' and isinstance(event.data, dict):
                    text = event.data.get('content', '')
                    if text:
                        print(_clean(text), end='', flush=True)
                        streamed = True
        state = client.runs.get(run_id).data
        if state.get('status') in {'failed', 'cancelled'}:
            raise RunFailedError(run_id, state)
        result = client.runs.result(run_id).data
    else:
        result = client.runs.wait(run_id, timeout=args.timeout).data
    if not streamed:
        print(_clean(result.get('reply') or 'Run completed without a text response.'), flush=True)
    else:
        print()
    return result.get('session_id', session)


def _chat(client, args):
    agent = _choose_agent(client, args.agent_id)
    if agent is None:
        return 0
    if args.message and args.prompt:
        raise UsageError('Enter a prompt after chat or use --message, but not both.')
    message = args.message if args.message is not None else (' '.join(args.prompt) or None)
    interactive = message is None and sys.stdin.isatty()
    if message == '-' or (message is None and not interactive):
        message = sys.stdin.read()
    session = args.session_id
    if not interactive:
        if not message or not message.strip():
            raise UsageError('Enter a message, for example: staffdeck chat --agent Finance "Hello".')
        _turn(client, agent, message, session, args)
        return 0
    print(f'Chatting with {_clean(agent["name"])}. Use /new to start over or /exit to quit.')
    while True:
        try:
            message = input('\nYou: ').strip()
        except EOFError:
            print('\nChat ended.')
            return 0
        if message in {'/exit', '/quit', 'exit', 'quit', 'Exit'}:
            print('Chat ended.')
            return 0
        if message == '/new':
            session = None
            print('New session started.')
        elif message:
            print(f'\n{_clean(agent["name"])}:', flush=True)
            session = _turn(client, agent, message, session, args)


def _auth(args):
    profile = ProfileStore(args.profile).load()
    if args.action == 'login' and profile:
        if profile.get('user', {}).get('username') != args.username:
            raise UsageError('Another account is signed in. Run staffdeck logout or choose a different --profile.')
        with _connection(args) as client:
            identity = client.system.whoami().data
        print(f'Login: {_clean(identity["username"])} ({_clean(profile["base_url"])})')
        return 0
    if args.action == 'login' and not args.tenant_id:
        root = Path(os.environ.get('STAFFDECK_INSTALL_ROOT') or
                    (sys._MEIPASS if getattr(sys, 'frozen', False) else Path(__file__).resolve().parents[3]))
        manifest = root / 'distribution/manifest.json'
        args.tenant_id = (json.loads(manifest.read_text(encoding='utf-8'))['installation']['tenant_id']
                          if manifest.is_file() else 'tenant_demo')
    if args.action == 'login' and not args.base_url:
        # Read only: honor the local application's saved port without changing
        # remote profiles or running the server/bootstrap during client commands.
        data = os.environ.get('ULTRARAG_DATA_DIR')
        if not data:
            data = (Path.home() / 'Library/Application Support/StaffDeck' if sys.platform == 'darwin'
                    else Path(os.environ.get('APPDATA', Path.home())) / 'StaffDeck' if os.name == 'nt'
                    else Path.home() / '.local/share/StaffDeck')
        current = Path(data) / 'service.json'
        network = Path(data) / 'network.json'
        state = current if current.is_file() else network
        config = json.loads(state.read_text(encoding='utf-8')) if state.is_file() else {}
        args.base_url = f"http://127.0.0.1:{int(config.get('port', 5173))}"
    output = io.StringIO()
    with redirect_stdout(output):
        result = api_cli._auth(args)
    data = json.loads(output.getvalue())
    if args.action == 'logout':
        print('Signed out.')
    elif args.action == 'login':
        print(f'Signed in: {_clean(data["user"]["username"])}')
    else:
        print(f'Login: {_clean(data["data"]["username"])} (Tenant {_clean(data["data"]["tenant_id"])})')
    return result


def main(argv=None):
    if os.name == 'nt':
        for stream in (sys.stdout, sys.stderr):
            if stream is not None and hasattr(stream, 'reconfigure'):
                stream.reconfigure(encoding='utf-8')
    raw, index = _normalise(sys.argv[1:] if argv is None else argv)
    # Machine output is an explicit projection of the existing SDK CLI.
    if '--output' in raw:
        place = raw.index('--output')
        if place + 1 < len(raw) and raw[place + 1] == 'json':
            return api_cli.main(raw[:place] + raw[place + 2:])
    resource = raw[index] if index < len(raw) else None
    if (resource or '').replace('-', '_') in api_cli._COMMANDS and resource != 'agents':
        return api_cli.main(raw)
    if resource == 'agents' and index + 1 < len(raw) and raw[index + 1] not in {'list', '--help', '-h'}:
        return api_cli.main(raw)
    if resource == 'guide':
        return api_cli.main(raw)
    parser = _parser()
    args = None
    try:
        if resource is None:
            parser.print_help()
            return 0
        if resource == 'auth' and index + 1 == len(raw):
            print('Log in: staffdeck login\nCheck connection: staffdeck auth status\nExit: staffdeck logout')
            return 0
        args = parser.parse_args(raw)
        if args.command == 'auth':
            return _auth(args)
        with _connection(args) as client:
            if args.command == 'chat':
                return _chat(client, args)
            if args.command in {'agents', 'agent'}:
                rows = _rows(client, getattr(args, 'limit', 100))
                print('Name\tID\tStatus')
                for row in rows:
                    print(f'{_clean(row["name"])}\t{_clean(row["id"])}\t{_clean(row["status"])}')
                if not rows:
                    print('No available employees.')
                return 0
    except api_cli.UsageError:
        print('Not yet connected, please run staffdeck login. Fresh installations use admin / admin.', file=sys.stderr)
        return 2
    except UsageError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except (EOFError, KeyboardInterrupt):
        print('\nInterrupted. Remote runs are not automatically cancelled.', file=sys.stderr)
        return 130
    except WaitTimeout as exc:
        print(f'Timed out. The run may still be active. Check: staffdeck runs get --run-id {_clean(exc.run_id)}', file=sys.stderr)
        return 5
    except APIError as exc:
        print(f'HTTP {exc.status_code}. Run staffdeck auth status to check your connection.', file=sys.stderr)
        return 1
    except (StaffDeckError, ValueError, OSError):
        print('Connection or execution failed. Check the local service and model configuration. Run staffdeck --help for usage.', file=sys.stderr)
        if args is not None and getattr(args, 'last_run_id', None):
            print(f'View Run: staffdeck runs get --run-id {_clean(args.last_run_id)}', file=sys.stderr)
        return 3
    return 0

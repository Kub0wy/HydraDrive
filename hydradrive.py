#!/usr/bin/env python3
"""HydraDrive: minimalist macOS terminal browser for read-only Google Drive copies."""
from __future__ import annotations
import curses
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import time
import tempfile
from dataclasses import replace
from server_destinations import Server, RemoteTransfer, load_servers, save_servers

APP = 'HYDRA DRIVE'
VERSION = '1.1.1'
BUY_ME_A_COFFEE_URL = 'https://buymeacoffee.com/jakubrolkab'
REMOTE = os.environ.get('HYDRADRIVE_REMOTE', 'GoogleDrive')
STATE = Path.home() / '.config' / 'hydradrive' / 'preferences.json'
LOG = Path.home() / 'Library' / 'Logs' / 'HydraDrive' / 'transfer.log'
ANSI = re.compile(r'\x1b\[[0-9;]*[a-zA-Z]')
AUTH_ERROR_PHRASES = ('invalid_grant', 'couldn\'t fetch token', 'token expired', 'token has expired', 'access_denied')


def is_auth_error(output: str) -> bool:
    return any(phrase in output.lower() for phrase in AUTH_ERROR_PHRASES)



def terminal_safe(s: str) -> str:
    return ''.join(ch for ch in str(s) if ch.isprintable() and ch not in '\r\n\t')


def trim(s: str, width: int) -> str:
    s = terminal_safe(s)
    return s if len(s) <= max(0, width) else s[:max(0, width - 1)] + '…'


def safe_folder_name(name: str) -> str:
    """Validate a single macOS folder component without changing user input."""
    if not name or name in ('.', '..') or name.strip() != name:
        raise ValueError('Enter a valid folder name.')
    if '/' in name or '\x00' in name or ':' in name:
        raise ValueError('Folder names cannot contain /, : or NUL characters.')
    if any(ord(c) < 32 or ord(c) == 127 for c in name):
        raise ValueError('The folder name contains control characters.')
    return name


def copy_paths(location: list[str], selected_item, destination: Path):
    """Return exact source directory and matching destination folder."""
    if selected_item is None:
        if not location:
            raise ValueError('Select a source folder on Google Drive.')
        source = list(location)
    else:
        name, is_dir, _ = selected_item
        if not is_dir:
            raise ValueError('Select a folder, not a file.')
        source = list(location) if name == '..' else list(location) + [name]
    if not source:
        raise ValueError('Copying the entire Google Drive root is not supported.')
    return source, destination / source[-1]


def display_size(num: int) -> str:
    val = float(num)
    for unit in ('B', 'KB', 'MB', 'GB', 'TB'):
        if val < 1024 or unit == 'TB':
            return f'{val:.0f} {unit}' if unit == 'B' else f'{val:.1f} {unit}'
        val /= 1024
    return ''




def folder_table_row(name: str, is_dir: bool, size_label: str, inner_width: int) -> str:
    """Two fixed columns: flexible name, right-aligned 10-cell size column."""
    size_width = 10
    separator = ' │ '
    name_width = max(1, inner_width - size_width - len(separator))
    prefix = '▸ ' if is_dir else '  '
    label = prefix + trim(name, max(0, name_width - len(prefix)))
    return label.ljust(name_width) + separator + trim(size_label, size_width).rjust(size_width)


def selected_size_key(pane):
    """Stable path key; '..' represents the current remote folder."""
    if not pane.remote and pane.server:
        return None
    if not pane.items or pane.selected >= len(pane.items):
        return None
    name, is_dir, _ = pane.items[pane.selected]
    if not is_dir:
        return None
    if pane.remote:
        parts = pane.location if name == '..' else pane.location + [name]
        return (('server_drive', pane.server, tuple(parts)) if pane.server else ('remote', tuple(parts))) if parts else None
    return ('local', str(pane.location / name))


def calculate_folder_size(key):
    """Compute recursively outside the TUI event loop."""
    if key[0] == 'server_drive':
        _, server, parts = key
        info = server.call('size', parts=list(parts))
        return int(info['bytes']), int(info['count'])
    typ, path = key
    if typ == 'remote':
        cmd = ['rclone', 'size', f'{REMOTE}:' + '/'.join(path),
               '--drive-shared-with-me', '--json']
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        if result.returncode:
            raise RuntimeError(result.stderr.strip()[-280:] or 'rclone size failed')
        info = json.loads(result.stdout)
        return int(info['bytes']), int(info['count'])
    total = 0
    count = 0
    def onerror(error):
        raise error
    for base, _, filenames in os.walk(path, onerror=onerror, followlinks=False):
        for name in filenames:
            try:
                fp = Path(base) / name
                if fp.is_symlink():
                    continue
                total += fp.stat().st_size
                count += 1
            except FileNotFoundError:
                continue  # A file disappeared during scan.
    return total, count


class SizeLookup:
    """One worker; rapid selection changes coalesce into the newest request."""
    def __init__(self):
        self.cache = {}
        self.running = set()
        self.pending = None
        self.lock = threading.Lock()
        self.wakeup = threading.Event()
        threading.Thread(target=self._worker, daemon=True).start()

    def start(self, key, force=False):
        if key is None:
            return
        with self.lock:
            if key in self.running and not force:
                return
            if not force and key in self.cache:
                return
            if force:
                self.cache.pop(key, None)
            if self.pending is not None:
                self.running.discard(self.pending)
            self.pending = key
            self.running.add(key)
            self.wakeup.set()

    def _worker(self):
        while True:
            self.wakeup.wait()
            with self.lock:
                key = self.pending
                self.pending = None
                self.wakeup.clear()
            if key is None:
                continue
            try:
                data = ('ok', calculate_folder_size(key))
            except (OSError, ValueError, RuntimeError, KeyError, subprocess.SubprocessError) as exc:
                data = ('error', str(exc)[-180:])
            with self.lock:
                self.cache[key] = data
                self.running.discard(key)

    def get(self, key):
        with self.lock:
            return self.cache.get(key), key in self.running


def read_prefs():
    try:
        data = json.loads(STATE.read_text())
        if not isinstance(data, dict):
            raise ValueError("Invalid preferences")
        return {"local_path": "/Volumes", **data}
    except (ValueError, OSError, TypeError):
        return {"local_path": "/Volumes"}


def save_prefs(local_path, **updates):
    try:
        data = read_prefs()
        data.update(local_path=str(local_path), **updates)
        STATE.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", dir=STATE.parent, delete=False) as out:
            json.dump(data, out, ensure_ascii=False, indent=2)
            temporary = out.name
        os.chmod(temporary, 0o600)
        os.replace(temporary, STATE)
        return True
    except OSError:
        return False


def saved_server_path(server, prefs):
    paths = prefs.get("server_paths", {})
    root = Path(server.root)
    location = Path(paths.get(server.name, server.root)) if isinstance(paths, dict) else root
    if ".." in location.parts or (location != root and root not in location.parents):
        return root
    return location


def startup_server(servers, prefs):
    # Migrate the first release, which saved profiles but never recorded the active one.
    if "active_server" not in prefs and len(servers) == 1:
        return servers[0]
    return next((server for server in servers if server.name == prefs.get("active_server")), None)


class Pane:
    def __init__(self, location, remote=False):
        self.location = location
        self.remote = remote
        self.server = None
        self.free = None
        self.items = []
        self.selected = 0
        self.scroll = 0

    def title(self):
        if self.remote:
            return 'Shared with me' if not self.location else '/'.join(self.location)
        if self.server:
            root = Path(self.server.root)
            try:
                rel = self.location.relative_to(root)
                return str(Path(root.name or "/") / rel)
            except ValueError:
                pass
        return str(self.location)


class Transfer:
    def __init__(self, source, dest):
        self.source, self.dest = source, dest
        self.proc = None
        self.messages = []
        self.stats = 'Preparing transfer…'
        self.percent = None
        self.start = time.monotonic()
        self.done = False
        self.code = None
        self.cancelled = False
        self.auth_error = False
        self.lock = threading.Lock()
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def run(self):
        LOG.parent.mkdir(parents=True, exist_ok=True)
        cmd = ['rclone', 'copy', f'{REMOTE}:' + '/'.join(self.source), str(self.dest),
               '--drive-shared-with-me', '--transfers', '4', '--checkers', '8',
               '--retries', '10', '--stats', '1s', '--stats-one-line',
               '--stats-log-level', 'NOTICE', '--log-level', 'INFO', '--use-json-log']
        try:
            with LOG.open('a', encoding='utf-8') as log:
                log.write(f'\n=== Transfer {time.strftime("%Y-%m-%d %H:%M:%S")} ===\n')
                log.write('Source: ' + f'{REMOTE}:' + '/'.join(self.source) + '\n')
                log.write('Destination: ' + str(self.dest) + '\n')
                self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                             text=True, errors='replace', bufsize=1)
                for line in self.proc.stdout:
                    log.write(line)
                    try:
                        info = json.loads(line)
                        msg = info.get('msg', '')
                        level = info.get('level', '')
                    except ValueError:
                        msg, level = line.strip(), ''
                    if not msg:
                        continue
                    if is_auth_error(msg):
                        self.auth_error = True
                    with self.lock:
                        if 'Transferred:' in msg or 'ETA' in msg or '%' in msg and ('/s' in msg or 'Bytes' in msg):
                            self.stats = msg.replace('\n', ' · ')
                            m = re.search(r'(\d+(?:\.\d+)?)%', msg)
                            if m:
                                self.percent = min(100.0, float(m.group(1)))
                        elif level in ('error', 'warning') or 'Copied' in msg or 'Failed' in msg:
                            self.messages.append(terminal_safe(msg))
                            self.messages = self.messages[-5:]
                self.code = self.proc.wait()
        except (OSError, ValueError) as exc:
            with self.lock:
                self.messages.append(str(exc))
            self.code = 1
        finally:
            self.done = True

    def cancel(self):
        self.cancelled = True
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()


def addstr(win, y, x, txt, attr=0):
    h, w = win.getmaxyx()
    if y < 0 or y >= h or x >= w:
        return
    try:
        win.addnstr(y, max(0, x), trim(txt, w-max(0, x)-1), max(0, w-max(0, x)-1), attr)
    except curses.error:
        pass


class UI:
    def __init__(self, screen):
        self.scr = screen
        curses.curs_set(0)
        curses.use_default_colors()
        curses.start_color()
        curses.init_pair(1, curses.COLOR_CYAN, -1)
        curses.init_pair(2, curses.COLOR_BLACK, curses.COLOR_CYAN)
        curses.init_pair(3, curses.COLOR_GREEN, -1)
        curses.init_pair(4, curses.COLOR_YELLOW, -1)
        self.scr.timeout(160)
        local = Path(read_prefs()['local_path']).expanduser()
        if not local.is_dir():
            local = Path('/Volumes') if Path('/Volumes').is_dir() else Path.home()
        self.remote = Pane([], True)
        self.local = Pane(local)
        self.local_path = local
        self.server = None
        self.focus = 0
        self.message = 'Select a source folder on the left and a destination on the right. C = Copy, N = New folder.'
        self.transfer = None
        self.confirm = False
        self.pending_copy = None
        self.cancelling = False
        self.auth_failed = False
        self.sizes = SizeLookup()
        self.last_size_key = None
        try:
            restored = startup_server(load_servers(), read_prefs())
        except (ValueError, OSError, TypeError):
            restored = None
            self.message = 'Unable to load saved servers. D: Destinations.'
        if restored:
            # Stay on the chosen server even if it is temporarily unreachable.
            # Never silently change a server copy into a local copy.
            self.select_server(restored, check=False)
        else:
            self.refresh(self.remote)
            self.refresh(self.local)

    def refresh(self, pane):
        try:
            if pane.remote and pane.server:
                entries = pane.server.call('drive', parts=pane.location)
                pane.items = [(e['Name'], bool(e.get('IsDir')), int(e.get('Size', 0))) for e in entries]
                self.auth_failed = False
            elif pane.remote:
                path = '/'.join(pane.location)
                cmd = ['rclone', 'lsjson', f'{REMOTE}:' + path, '--drive-shared-with-me', '--max-depth', '1']
                result = subprocess.run(cmd, capture_output=True, text=True, timeout=45)
                if result.returncode:
                    if is_auth_error(result.stderr):
                        self.auth_failed = True
                        pane.items = []
                        self.message = 'Google sign-in required. Press G to reconnect.'
                        return False
                    raise RuntimeError(result.stderr.strip()[-350:] or 'rclone returned an error')
                self.auth_failed = False
                entries = json.loads(result.stdout)
                pane.items = [(e['Name'], bool(e.get('IsDir')), int(e.get('Size', 0))) for e in entries]
            elif pane.server:
                data = pane.server.call('list', path=str(pane.location))
                pane.items = [(e['name'], e['is_dir'], e['size']) for e in data['entries']]
                pane.free = data['free']
            else:
                pane.items = []
                for child in pane.location.iterdir():
                    try:
                        isdir = child.is_dir()
                        if not isdir or child.name.startswith('.'):
                            continue
                        pane.items.append((child.name, True, 0))
                    except OSError:
                        continue
            pane.items.sort(key=lambda i: (not i[1], i[0].casefold()))
            if pane.remote and pane.location:
                pane.items.insert(0, ('..', True, 0))  # Copy the current folder without selecting an individual child
            pane.selected = min(pane.selected, max(0, len(pane.items)-1))
            pane.scroll = 0
            return True
        except Exception as exc:
            self.message = 'Unable to read: ' + str(exc)[-180:]
            pane.items = []
            return False

    def selected_size(self):
        return selected_size_key(self.remote if self.focus == 0 else self.local)

    def schedule_size(self):
        key = self.selected_size()
        if key != self.last_size_key:
            self.last_size_key = key
            self.sizes.start(key)

    def recompute_size(self):
        key = self.selected_size()
        if key is None:
            self.message = 'Select a folder to calculate its size.'
            return
        self.sizes.start(key, force=True)
        self.message = 'Recalculating selected folder size…'

    def google_reconnect(self):
        """Run rclone's own OAuth flow in the terminal, never handle tokens here."""
        if self.server:
            self.message = 'Reconnect the rclone remote on the server via SSH. D: switch to local.'
            return
        if self.transfer and not self.transfer.done:
            self.message = 'Finish or cancel the transfer first.'
            return
        # rclone may ask whether an existing token should be refreshed.
        # Give it an actual TTY so the question and browser hand-off work.
        result = None
        curses.def_prog_mode()
        curses.endwin()
        try:
            print('\nHYDRA DRIVE  /  GOOGLE LOGIN\n')
            print('Reconnect to Google Drive using rclone.')
            print('Your web browser should open automatically.')
            print('If rclone asks to refresh the token, select Y.\n')
            result = subprocess.run(['rclone', 'config', 'reconnect', REMOTE + ':'], check=False)
            if result.returncode == 0:
                status = 'Sign-in complete. Refreshing Google Drive…'
            else:
                status = 'Sign-in failed (exit code {}). Press G to try again.'.format(result.returncode)
        except OSError as exc:
            status = 'rclone error: ' + str(exc)
        finally:
            try:
                input('\nPress Enter to return to HydraDrive… ')
            except EOFError:
                pass
            curses.reset_prog_mode()
            self.scr.clear()
            self.scr.refresh()
        self.message = status
        if result is not None and result.returncode == 0:
            self.sizes = SizeLookup()
            self.last_size_key = None
            self.refresh(self.remote)
            if not self.auth_failed:
                self.message = 'Google Drive connected. You can continue copying.'

    def enter(self, pane):
        if not pane.items:
            return
        name, isdir, _ = pane.items[pane.selected]
        if not isdir:
            self.message = ('File: ' + name + ' | ' + display_size(pane.items[pane.selected][2])) if not pane.remote else 'Select folders, not individual files.'
            return
        if pane.remote:
            if name == '..':
                self.message = 'CURRENT FOLDER selected: press C to copy the entire folder.'
                return
            pane.location.append(name)
        else:
            pane.location /= name
        pane.selected = 0
        self.message = 'Selected: ' + pane.title()
        if self.refresh(pane) and not pane.remote:
            self.remember_destination()

    def back(self, pane):
        if pane.remote:
            if pane.location:
                pane.location.pop()
        elif pane.location.parent != pane.location and (not pane.server or pane.location != Path(pane.server.root)):
            pane.location = pane.location.parent
        pane.selected = 0
        if self.refresh(pane) and not pane.remote:
            self.remember_destination()

    def start_copy(self):
        if not self.remote.items:
            self.message = 'No source entries. Refresh the Google Drive pane first.'
            return
        if self.server:
            self.start_server_copy()
            return
        if not self.local.location.is_dir() or not os.access(self.local.location, os.W_OK):
            self.message = 'Destination does not exist or is not writable.'
            return
        try:
            # Highlighted source folder always wins, regardless of focused pane.
            # ".." is a virtual row meaning the CURRENT remote directory.
            item = self.remote.items[self.remote.selected] if self.remote.items else None
            self.pending_copy = copy_paths(self.remote.location, item, self.local.location)
        except (ValueError, IndexError) as exc:
            self.message = str(exc)
            return
        self.confirm = True

    def create_folder(self):
        self.focus = 1
        if not self.server and (not self.local.location.is_dir() or not os.access(self.local.location, os.W_OK)):
            self.message = 'You do not have permission to create folders here.'
            return
        h, w = self.scr.getmaxyx()
        prompt = 'New folder name (Esc = Cancel): '
        self.scr.erase()
        addstr(self.scr, max(2, h // 2 - 2), 3, 'NEW FOLDER  /  ' + str(self.local.location), curses.color_pair(1) | curses.A_BOLD)
        addstr(self.scr, max(3, h // 2), 3, prompt)
        self.scr.refresh()
        name = ''
        try:
            curses.curs_set(1)
            self.scr.timeout(-1)
            while True:
                event = self.scr.get_wch()
                if isinstance(event, str) and event in ('\n', '\r'):
                    break
                if event in (27, '\x1b'):
                    self.message = 'Folder creation cancelled.'
                    return
                if event in (curses.KEY_BACKSPACE, 127, 8, '\b', '\x7f'):
                    name = name[:-1]
                elif isinstance(event, str) and event.isprintable() and len(name) < 150:
                    name += event
                y = max(3, h // 2)
                addstr(self.scr, y, 3 + len(prompt), ' ' * max(0, w - len(prompt) - 6))
                addstr(self.scr, y, 3 + len(prompt), trim(name, max(1, w-len(prompt)-7)))
                self.scr.move(y, min(w-2, 3+len(prompt)+len(name)))
                self.scr.refresh()
            name = safe_folder_name(name)
            target = self.local.location / name
            if self.server:
                self.server.call('mkdir', path=str(self.local.location), name=name)
            else:
                target.mkdir(exist_ok=False)
            self.refresh(self.local)
            for i, item in enumerate(self.local.items):
                if item[0] == name:
                    self.local.selected = i
                    break
            self.message = 'Folder created: ' + str(target)
        except FileExistsError:
            self.message = 'That folder already exists.'
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            self.message = 'Unable to create folder: ' + str(exc)
        finally:
            curses.curs_set(0)
            self.scr.timeout(160)

    def terminal_dialog(self, callback):
        curses.def_prog_mode()
        curses.endwin()
        try:
            callback()
        except (Exception, KeyboardInterrupt) as exc:
            self.message = terminal_safe(str(exc)) or 'Cancelled.'
            print('Error: ' + self.message)
            try:
                input('Press Enter to return...')
            except (EOFError, KeyboardInterrupt):
                pass
        finally:
            curses.reset_prog_mode()
            self.scr.clear()
            self.scr.refresh()

    def remember_destination(self):
        if self.server:
            paths = read_prefs().get("server_paths", {})
            paths = dict(paths) if isinstance(paths, dict) else {}
            paths[self.server.name] = str(self.local.location)
            return save_prefs(self.local_path, active_server=self.server.name, server_paths=paths)
        self.local_path = self.local.location
        return save_prefs(self.local_path, active_server=None)

    def select_server(self, server, check=True):
        if server and check:
            data = server.call('test')
            server = replace(server, root=data['root'])
        if not self.server:
            self.local_path = self.local.location
        self.server = server
        self.remote = Pane([], True)
        self.remote.server = server
        self.local = Pane(saved_server_path(server, read_prefs()) if server else self.local_path)
        self.local.server = server
        self.sizes = SizeLookup()
        self.last_size_key = None
        self.message = 'Destination: ' + (server.name if server else 'Local storage')
        self.refresh(self.remote)
        if self.refresh(self.local):
            self.remember_destination()
        else:
            # Preserve active selection, but do not save an unreadable subfolder as a new choice.
            save_prefs(self.local_path, active_server=server.name if server else None)

    def destination_menu(self):
        def dialog():
            servers = load_servers()
            while True:
                print('\nHYDRA DRIVE / DESTINATIONS')
                print('0. Local storage')
                for i, server in enumerate(servers, 1):
                    print(f'{i}. {terminal_safe(server.name)} ({terminal_safe(server.user)}@{terminal_safe(server.host)})')
                print('A Add   E Edit   X Remove   T Test   Q Back')
                action = input('Choice: ').strip().lower()
                if action in ('', 'q'):
                    return
                if action.isdigit():
                    index = int(action)
                    if index == 0:
                        self.select_server(None)
                        return
                    if 1 <= index <= len(servers):
                        self.select_server(servers[index-1])
                        return
                    continue
                if action not in ('a', 'e', 'x', 't'):
                    continue
                index = None
                old = None
                if action != 'a':
                    pick = input('Server number: ').strip()
                    if not pick.isdigit() or not 1 <= int(pick) <= len(servers):
                        continue
                    index = int(pick)-1
                    old = servers[index]
                if action == 'x':
                    if input('Remove saved profile only? (y/N): ').lower() == 'y':
                        if self.server and self.server.name == old.name:
                            self.select_server(None)
                        del servers[index]
                        save_servers(servers)
                    continue
                if action == 't':
                    profile = old
                else:
                    def ask(label, default=''):
                        answer = input(f'{label} [{default}]: ').strip()
                        return answer or default
                    profile = Server(
                        ask('Name', old.name if old else 'Home NAS'),
                        ask('Host / IP', old.host if old else ''),
                        ask('SSH user', old.user if old else ''),
                        int(ask('SSH port', str(old.port) if old else '22')),
                        ask('SSH private key path (blank = SSH agent/default keys)', old.identity if old else ''),
                        ask('Destination root (absolute server path)', old.root if old else ''),
                        ask('rclone remote on server', old.remote if old else REMOTE),
                    ).validate()
                print('Testing SSH host key and authentication. Verify any new host fingerprint.')
                result = subprocess.run(profile.ssh(interactive=True) + ['true'])
                if result.returncode:
                    print('SSH login failed. Check identity, agent, VPN and host.')
                    continue
                try:
                    data = profile.call('test')
                except Exception as exc:
                    print('Server test failed:', terminal_safe(str(exc)))
                    print('For a passphrase-protected key, load it with ssh-add on your Mac first.')
                    continue
                profile = replace(profile, root=data['root'])
                print('Connected. Free space:', display_size(data['free']))
                if action == 't':
                    input('Press Enter...')
                    continue
                if any(x.name == profile.name for i, x in enumerate(servers) if i != index):
                    print('A server with this name already exists.')
                    continue
                if index is None:
                    servers.append(profile)
                else:
                    servers[index] = profile
                save_servers(servers)
                self.select_server(profile)
                return
        self.terminal_dialog(dialog)

    def start_server_copy(self):
        def dialog():
            item = self.remote.items[self.remote.selected]
            source, dest = copy_paths(self.remote.location, item, self.local.location)
            print('\nHYDRA DRIVE / REMOTE COPY')
            print('Server:', terminal_safe(self.server.name))
            print('From:', terminal_safe(self.server.remote + ':' + '/'.join(source)))
            print('To:  ', terminal_safe(str(dest)))
            print('Runs on the server, including after this app closes.')
            print('New and changed files are copied; destination-only files are not deleted.')
            if input('Start remote transfer? (y/N): ').lower() != 'y':
                self.message = 'Copy cancelled.'
                return
            jid = self.server.call('start', path=str(self.local.location), parts=source)
            self.message = 'Remote job queued: ' + jid[:8] + '  (J: Jobs)'
            self.transfer = RemoteTransfer(self.server, jid, self.server.remote + ':' + '/'.join(source), str(dest))
        self.terminal_dialog(dialog)

    def jobs_menu(self):
        if not self.server:
            self.message = 'Select a server using D before opening its jobs.'
            return
        def dialog():
            while True:
                jobs = self.server.call('jobs')
                print('\nHYDRA DRIVE / JOBS / ' + terminal_safe(self.server.name))
                if not jobs:
                    print('No remote jobs yet.')
                for i, job in enumerate(jobs, 1):
                    print(f"{i}. {job['state'].upper():12} {job['id'][:8]}  {terminal_safe(job['source'])}")
                    print('    ' + terminal_safe(job.get('progress', job.get('error', ''))))
                print('Enter Refresh   # Open live progress   X Cancel job   Q Back')
                choice = input('Choice: ').strip().lower()
                if choice == 'q':
                    return
                if choice == 'x':
                    pick = input('Job number: ').strip()
                    if pick.isdigit() and 1 <= int(pick) <= len(jobs):
                        job = jobs[int(pick)-1]
                        if input('Cancel ' + job['id'][:8] + '? (y/N): ').lower() == 'y':
                            self.server.call('cancel', id=job['id'])
                    continue
                if choice.isdigit() and 1 <= int(choice) <= len(jobs):
                    job = jobs[int(choice)-1]
                    self.transfer = RemoteTransfer(self.server, job['id'], job['source'], job['dest'])
                    return
        self.terminal_dialog(dialog)

    def draw_pane(self, pane, x, y, w, h, active):
        color = curses.color_pair(1) if active else curses.A_DIM
        addstr(self.scr, y, x, '╭' + '─'*(w-2) + '╮', color)
        for i in range(1, h-1):
            addstr(self.scr, y+i, x, '│', color)
            addstr(self.scr, y+i, x+w-1, '│', color)
        addstr(self.scr, y+h-1, x, '╰' + '─'*(w-2) + '╯', color)
        title = 'GOOGLE DRIVE' if pane.remote else ('SERVER: ' + pane.server.name if pane.server else 'LOCAL DISK')
        addstr(self.scr, y+1, x+2, trim('  ' + title, w-4), curses.A_BOLD | color)
        path_title = pane.title()
        if pane.server and not pane.remote and len(path_title) > w-4:
            path_title = '…' + path_title[-(w-5):]
        addstr(self.scr, y+2, x+2, trim(path_title, w-4), curses.A_DIM)
        # Reserve a fixed width for sizes so long filenames never hide them.
        inner_width = w - 4
        size_width = 10
        name_width = max(1, inner_width - size_width - 3)
        addstr(self.scr, y+3, x+2,
               ('NAME'.ljust(name_width) + ' │ ' + 'SIZE'.rjust(size_width))[:inner_width],
               curses.A_DIM)
        if not pane.items:
            addstr(self.scr, y+4, x+3, 'Empty folder / unavailable', curses.A_DIM)
        vis = max(1, h-6)
        if pane.selected < pane.scroll:
            pane.scroll = pane.selected
        if pane.selected >= pane.scroll+vis:
            pane.scroll = pane.selected-vis+1
        for i in range(pane.scroll, min(len(pane.items), pane.scroll+vis)):
            name, isdir, size = pane.items[i]
            prefix = '▸ ' if isdir else '  '
            if pane.remote and name == '..':
                name = '[ CURRENT FOLDER ]'
            parts = tuple(pane.location if pane.items[i][0] == '..' else pane.location + [pane.items[i][0]]) if pane.remote else ()
            key = (('server_drive', pane.server, parts) if pane.server else ('remote', parts)) if pane.remote and isdir else (('local', str(pane.location / pane.items[i][0])) if isdir and not pane.server else None)
            cached, busy = self.sizes.get(key) if key else (None, False)
            size_label = ''
            if cached and cached[0] == 'ok':
                size_label = display_size(cached[1][0])
            elif busy:
                size_label = '…'
            elif cached and cached[0] == 'error':
                size_label = '!'
            if not isdir:
                size_label = display_size(size)
            attr = curses.color_pair(2) | curses.A_BOLD if active and i == pane.selected else (curses.A_REVERSE if i == pane.selected else 0)
            row = folder_table_row(name, isdir, size_label, inner_width)
            addstr(self.scr, y+4+i-pane.scroll, x+2, row, attr)
        footer = f'{len(pane.items)} items'
        if pane.server and not pane.remote and pane.free is not None:
            footer += ' | ' + display_size(pane.free) + ' free'
        addstr(self.scr, y+h-2, x+2, trim(footer, w-4), curses.A_DIM)

    def draw_transfer(self, h, w):
        t = self.transfer
        remote = isinstance(t, RemoteTransfer)
        title = 'TRANSFER  /  ' + t.server.name + '  /  ' + t.state.upper() if remote else 'TRANSFER  /  RCLONE'
        addstr(self.scr, 3, 3, title, curses.color_pair(1) | curses.A_BOLD)
        addstr(self.scr, 5, 3, 'FROM', curses.A_DIM)
        addstr(self.scr, 6, 3, t.source if remote else f'{REMOTE}:' + '/'.join(t.source))
        addstr(self.scr, 8, 3, 'TO', curses.A_DIM)
        addstr(self.scr, 9, 3, str(t.dest))
        width = max(10, w-8)
        progress = 0 if t.percent is None else t.percent
        filled = int((width-2)*progress/100)
        addstr(self.scr, 12, 3, '▰'*filled + '▱'*(width-2-filled), curses.color_pair(1))
        addstr(self.scr, 14, 3, f'{progress:.1f}%' if t.percent is not None else 'Reading progress…', curses.A_BOLD)
        with t.lock:
            stats = t.stats
            msgs = list(t.messages)
        addstr(self.scr, 16, 3, trim(stats, w-7), curses.A_DIM)
        for i,msg in enumerate(msgs[-min(4,max(0,h-23)):]):
            addstr(self.scr, 19+i, 3, trim(msg,w-7), curses.A_DIM)
        if t.done:
            result = 'TRANSFER COMPLETE' if t.code == 0 else ('CANCELLED' if t.cancelled else ('SERVER JOB INTERRUPTED' if remote and t.state == 'interrupted' else f'ERROR — code {t.code}'))
            addstr(self.scr, h-4, 3, result, curses.color_pair(3 if t.code == 0 else 4)|curses.A_BOLD)
            addstr(self.scr, h-2, 3, 'ENTER  Back to browser    L  Show log path', curses.A_DIM)
        else:
            addstr(self.scr, h-3, 3, 'ESC Back (job continues)  X Cancel  Q Quit' if remote else 'X  Cancel transfer (confirmation required)   •   Keep Terminal open', curses.A_DIM)

    def open_support_link(self):
        """Open the support page in the default browser without leaving the TUI."""
        try:
            subprocess.Popen(['open', BUY_ME_A_COFFEE_URL],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.message = 'Opening Buy Me a Coffee in your browser.'
        except OSError:
            self.message = 'Open this URL: ' + BUY_ME_A_COFFEE_URL

    def draw(self):
        self.scr.erase()
        h,w = self.scr.getmaxyx()
        if h < 23 or w < 72:
            addstr(self.scr,0,0,'Resize Terminal window (minimum 72 × 23).')
            self.scr.refresh()
            return
        addstr(self.scr, 1, 3, '◈  ' + APP, curses.color_pair(1) | curses.A_BOLD)
        addstr(self.scr, 1, w-24, ('CLOUD → SERVER / v' if self.server else 'CLOUD → LOCAL  /  v') + VERSION, curses.A_DIM)
        addstr(self.scr, 2, 3, '─'*(w-6), curses.A_DIM)
        if self.transfer:
            self.draw_transfer(h,w)
        else:
            width = (w-8)//2
            self.draw_pane(self.remote, 2, 4, width, h-10, self.focus==0)
            self.draw_pane(self.local, 5+width, 4, w-7-width, h-10, self.focus==1)
            key = self.selected_size()
            info, busy = self.sizes.get(key) if key else (None, False)
            if busy:
                detail = 'SIZE: calculating…'
            elif info and info[0] == 'ok':
                amount, count = info[1]
                detail = f'SIZE: {display_size(amount)}  ·  {count} files  ·  S: recalculate'
            elif info and info[0] == 'error':
                detail = 'SIZE: calculation failed (S: retry)'
                if is_auth_error(info[1]):
                    detail += ' · G: reconnect'
            else:
                detail = 'SIZE: select a folder'
                if self.focus == 1 and self.local.server:
                    detail = 'N: new folder  |  R: refresh  |  ENTER: open folder'
                    if self.local.items and not self.local.items[self.local.selected][1]:
                        detail = 'FILE SIZE: ' + display_size(self.local.items[self.local.selected][2])
            addstr(self.scr,h-6,3,trim(detail,w-7),curses.color_pair(1))
            addstr(self.scr,h-5,3,trim(self.message,w-7),curses.color_pair(4))
            addstr(self.scr,h-3,3,'↑↓ Select  ENTER Open  ← Back  TAB Pane  S Size  R Refresh',curses.A_DIM)
            addstr(self.scr,h-2,3,'C Copy  N New folder  D Destinations  J Jobs  G Login  Q Quit',curses.color_pair(1))
        addstr(self.scr, h-1, 3, trim('B  Buy Me a Coffee  ·  ' + BUY_ME_A_COFFEE_URL, w-7), curses.A_DIM)
        if self.confirm and not self.cancelling:
            path_hint = str(self.pending_copy[1]) if self.pending_copy else ''
            self.overlay('COPY → ' + trim(path_hint, max(12, w-32)) + '  Y = YES   N = NO')
        if self.transfer and self.cancelling and not self.transfer.done and self.confirm:
            self.overlay('Cancel transfer? Y = YES   N = NO')
        self.scr.refresh()

    def overlay(self, msg):
        h,w = self.scr.getmaxyx()
        y=h//2
        addstr(self.scr,y-1,4,' '*(w-8),curses.color_pair(2))
        addstr(self.scr,y,4,(' '+trim(msg,w-12)).ljust(w-8),curses.color_pair(2)|curses.A_BOLD)
        addstr(self.scr,y+1,4,' '*(w-8),curses.color_pair(2))

    def run(self):
        while True:
            if not self.transfer and not self.confirm:
                self.schedule_size()
            self.draw()
            key = self.scr.getch()
            if key == -1:
                continue
            if self.transfer and not self.transfer.done:
                if isinstance(self.transfer, RemoteTransfer) and not self.cancelling:
                    if key in (ord('q'), ord('Q')):
                        self.transfer.detach()
                        return
                    if key == 27:
                        self.transfer.detach()
                        self.transfer = None
                        self.message = 'Server job continues in background. J: Jobs.'
                        self.refresh(self.local)
                        continue
                if self.cancelling:
                    if key in (ord('y'),ord('Y')):
                        self.transfer.cancel()
                        self.cancelling = False
                        self.confirm = False
                    elif key in (ord('n'),ord('N'),27):
                        self.cancelling = False
                        self.confirm = False
                    continue
                if key in (ord('x'),ord('X')):
                    self.cancelling = True
                    self.confirm = True
                continue
            if self.transfer and self.transfer.done:
                if key in (10,13,27):
                    failed_auth = self.transfer.auth_error
                    remote = isinstance(self.transfer, RemoteTransfer)
                    self.transfer = None
                    self.confirm = self.cancelling = False
                    self.message = ('Google sign-in required. Press G to reconnect.'
                                    if failed_auth else 'Ready for the next operation.')
                    self.auth_failed = failed_auth
                    if remote:
                        self.refresh(self.local)
                elif key in (ord('l'),ord('L')):
                    self.transfer.stats = ('Server log: ~/.local/state/hydradrive/jobs/' + self.transfer.jid + '/transfer.log' if isinstance(self.transfer, RemoteTransfer) else str(LOG))
                continue
            if self.confirm:
                if key in (ord('y'),ord('Y')):
                    self.confirm = False
                    source, dest = self.pending_copy
                    self.transfer = Transfer(source, dest)
                    self.pending_copy = None
                elif key in (ord('n'),ord('N'),27):
                    self.confirm = False
                    self.pending_copy = None
                continue
            pane = self.remote if self.focus == 0 else self.local
            if key in (ord('q'),ord('Q'),27):
                return
            elif key == 9:
                self.focus = 1-self.focus
            elif key in (curses.KEY_UP,ord('k')):
                pane.selected = max(0, pane.selected-1)
            elif key == curses.KEY_DOWN:
                pane.selected = min(len(pane.items)-1, pane.selected+1) if pane.items else 0
            elif key in (10,13,curses.KEY_RIGHT):
                self.enter(pane)
            elif key in (curses.KEY_LEFT, curses.KEY_BACKSPACE, 127, 8):
                self.back(pane)
            elif key in (ord('r'),ord('R')):
                self.refresh(pane)
                self.last_size_key = None
            elif key in (ord('s'),ord('S')):
                self.recompute_size()
            elif key in (ord('g'),ord('G')):
                self.google_reconnect()
            elif key in (ord('b'),ord('B')):
                self.open_support_link()
            elif key in (ord('d'),ord('D')):
                self.destination_menu()
            elif key in (ord('j'),ord('J')):
                self.jobs_menu()
            elif key in (ord('c'),ord('C')):
                self.start_copy()
            elif key in (ord('n'),ord('N')):
                self.create_folder()


def main():
    if not shutil.which('rclone'):
        sys.exit('rclone is not installed.\nInstall with Homebrew: brew install rclone\nHomebrew: https://brew.sh\nrclone downloads: https://rclone.org/downloads/\nHydraDrive was not started.')
    if not os.isatty(0) or not os.isatty(1):
        sys.exit('Run HydraDrive in an interactive macOS Terminal.')
    try:
        subprocess.run(['rclone','config','show', REMOTE], stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=10, check=True)
    except (subprocess.SubprocessError, OSError):
        sys.exit(f'No rclone remote named {REMOTE}. Run: rclone config')
    curses.wrapper(lambda screen: UI(screen).run())


if __name__ == '__main__':
    main()


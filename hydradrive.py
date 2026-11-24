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

APP = 'HYDRA DRIVE'
VERSION = '1.0.0'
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
    if not pane.items or pane.selected >= len(pane.items):
        return None
    name, is_dir, _ = pane.items[pane.selected]
    if not is_dir:
        return None
    if pane.remote:
        parts = pane.location if name == '..' else pane.location + [name]
        return ('remote', tuple(parts)) if parts else None
    return ('local', str(pane.location / name))


def calculate_folder_size(key):
    """Compute recursively outside the TUI event loop."""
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
            except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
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
        return {'local_path': data.get('local_path', '/Volumes')}
    except (ValueError, OSError, TypeError):
        return {'local_path': '/Volumes'}


def save_prefs(local_path):
    try:
        STATE.parent.mkdir(parents=True, exist_ok=True)
        STATE.write_text(json.dumps({'local_path': str(local_path)}, indent=2))
    except OSError:
        pass


class Pane:
    def __init__(self, location, remote=False):
        self.location = location
        self.remote = remote
        self.items = []
        self.selected = 0
        self.scroll = 0

    def title(self):
        if self.remote:
            return 'Shared with me' if not self.location else '/'.join(self.location)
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
        self.focus = 0
        self.message = 'Select a source folder on the left and a destination on the right. C = Copy, N = New folder.'
        self.transfer = None
        self.confirm = False
        self.pending_copy = None
        self.cancelling = False
        self.auth_failed = False
        self.sizes = SizeLookup()
        self.last_size_key = None
        self.refresh(self.remote)
        self.refresh(self.local)

    def refresh(self, pane):
        try:
            if pane.remote:
                path = '/'.join(pane.location)
                cmd = ['rclone', 'lsjson', f'{REMOTE}:' + path, '--drive-shared-with-me', '--max-depth', '1']
                result = subprocess.run(cmd, capture_output=True, text=True, timeout=45)
                if result.returncode:
                    if is_auth_error(result.stderr):
                        self.auth_failed = True
                        pane.items = []
                        self.message = 'Google sign-in required. Press G to reconnect.'
                        return
                    raise RuntimeError(result.stderr.strip()[-350:] or 'rclone returned an error')
                self.auth_failed = False
                entries = json.loads(result.stdout)
                pane.items = [(e['Name'], bool(e.get('IsDir')), int(e.get('Size', 0))) for e in entries]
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
        except Exception as exc:
            self.message = 'Unable to read: ' + str(exc)[-180:]
            pane.items = []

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
            self.message = 'Select folders, not individual files.'
            return
        if pane.remote:
            if name == '..':
                self.message = 'CURRENT FOLDER selected: press C to copy the entire folder.'
                return
            pane.location.append(name)
        else:
            pane.location /= name
            save_prefs(pane.location)
        pane.selected = 0
        self.message = 'Selected: ' + pane.title()
        self.refresh(pane)

    def back(self, pane):
        if pane.remote:
            if pane.location:
                pane.location.pop()
        elif pane.location.parent != pane.location:
            pane.location = pane.location.parent
        pane.selected = 0
        self.refresh(pane)

    def start_copy(self):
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
        if self.focus != 1:
            self.message = 'N works in the right (LOCAL) pane. Press Tab to switch.'
            return
        if not self.local.location.is_dir() or not os.access(self.local.location, os.W_OK):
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
                if event == 27:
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
            target.mkdir(exist_ok=False)
            self.refresh(self.local)
            for i, item in enumerate(self.local.items):
                if item[0] == name:
                    self.local.selected = i
                    break
            self.message = 'Folder created: ' + str(target)
        except FileExistsError:
            self.message = 'That folder already exists.'
        except (OSError, ValueError) as exc:
            self.message = 'Unable to create folder: ' + str(exc)
        finally:
            curses.curs_set(0)
            self.scr.timeout(160)

    def draw_pane(self, pane, x, y, w, h, active):
        color = curses.color_pair(1) if active else curses.A_DIM
        addstr(self.scr, y, x, '╭' + '─'*(w-2) + '╮', color)
        for i in range(1, h-1):
            addstr(self.scr, y+i, x, '│', color)
            addstr(self.scr, y+i, x+w-1, '│', color)
        addstr(self.scr, y+h-1, x, '╰' + '─'*(w-2) + '╯', color)
        addstr(self.scr, y+1, x+2, ('  GOOGLE DRIVE  ' if pane.remote else '  LOCAL DISK  '), curses.A_BOLD | color)
        addstr(self.scr, y+2, x+2, trim(pane.title(), w-4), curses.A_DIM)
        # Reserve a fixed width for sizes so long filenames never hide them.
        inner_width = w - 4
        size_width = 10
        name_width = max(1, inner_width - size_width - 3)
        addstr(self.scr, y+3, x+2,
               ('NAME'.ljust(name_width) + ' │ ' + 'SIZE'.rjust(size_width))[:inner_width],
               curses.A_DIM)
        if not pane.items:
            addstr(self.scr, y+4, x+3, 'No folders / loading…', curses.A_DIM)
            return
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
            key = (('remote', tuple(pane.location if pane.items[i][0] == '..' else pane.location + [pane.items[i][0]]))
                   if pane.remote else ('local', str(pane.location / pane.items[i][0]))) if isdir else None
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
        addstr(self.scr, y+h-2, x+2, f'{len(pane.items)} items', curses.A_DIM)

    def draw_transfer(self, h, w):
        t = self.transfer
        addstr(self.scr, 3, 3, 'TRANSFER  /  RCLONE', curses.color_pair(1) | curses.A_BOLD)
        addstr(self.scr, 5, 3, 'FROM', curses.A_DIM)
        addstr(self.scr, 6, 3, f'{REMOTE}:' + '/'.join(t.source))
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
            result = 'TRANSFER COMPLETE' if t.code == 0 else ('CANCELLED' if t.cancelled else f'ERROR — code {t.code}')
            addstr(self.scr, h-4, 3, result, curses.color_pair(3 if t.code == 0 else 4)|curses.A_BOLD)
            addstr(self.scr, h-2, 3, 'ENTER  Back to browser    L  Show log path', curses.A_DIM)
        else:
            addstr(self.scr, h-3, 3, 'X  Cancel transfer (confirmation required)   •   Keep Terminal open', curses.A_DIM)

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
        addstr(self.scr, 1, w-24, 'CLOUD → LOCAL  /  v' + VERSION, curses.A_DIM)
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
            addstr(self.scr,h-6,3,trim(detail,w-7),curses.color_pair(1))
            addstr(self.scr,h-5,3,trim(self.message,w-7),curses.color_pair(4))
            addstr(self.scr,h-3,3,'↑↓ Select  ENTER Open  ← Back  TAB Pane  S Size  R Refresh',curses.A_DIM)
            addstr(self.scr,h-2,3,'C Copy   N New folder   G Google login   B Support   Q Quit',curses.color_pair(1))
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
                if key in (10,13):
                    failed_auth = self.transfer.auth_error
                    self.transfer = None
                    self.message = ('Google sign-in required. Press G to reconnect.'
                                    if failed_auth else 'Ready for the next operation.')
                    self.auth_failed = failed_auth
                elif key in (ord('l'),ord('L')):
                    self.transfer.stats = str(LOG)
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
            elif key in (curses.KEY_DOWN,ord('j')):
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

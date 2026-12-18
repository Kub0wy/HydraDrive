# Server Destinations — HydraDrive 1.1.1

## Requirements

- macOS Terminal, Python 3.8+ and rclone on the Mac (the existing local mode still requires a local rclone remote).
- A reachable Linux/Unix SSH server with Python 3.8+, rclone and tmux.
- A non-root user with write access to the selected destination folder and
  a configured Google Drive rclone remote on the server. Use a read-only
  Google OAuth scope where possible. Configure Google Drive separately on the
  server; HydraDrive does not copy tokens or passwords across machines.
- SSH public-key authentication. Connect over a trusted network or VPN.
  Do not expose administrative SSH unnecessarily on the public Internet.

## Connect

For a private key protected by a passphrase, load it into the macOS SSH agent
before launching HydraDrive. For example (replace the filename):

    ssh-add --apple-use-keychain ~/.ssh/my_server_key

Launch `hydradrive`, press D (Destinations), then A (Add). Enter a friendly
name, host, user, port, optional private key filename, absolute destination
root on the server, and the name of the server's rclone remote (without colon).
Verify the SSH host key fingerprint if prompted. Password-only authentication
is not supported. The identity file path may be blank to use the SSH agent or
default SSH keys. Saved profiles are stored in
`~/.config/hydradrive/servers.json` with private file permissions; no passwords,
private key contents or rclone tokens are stored there.

D selects a saved profile, edits it, removes it (profile only), tests the
connection, or returns to local storage (0). The app starts in local mode
only when local storage was last selected or no saved server can be selected. The last active server and directory are restored, including migration of a single existing 1.1.0 profile. If the restored server is unreachable, the app does not silently switch to a local destination. The source pane on a selected server uses its own configured
remote, so it can differ from the Mac's source. The root is a browsing
boundary, not a server-side security sandbox; use appropriate OS permissions.

## Transfers and recovery

Select a source folder, navigate to the destination and press C. Review the
full server path and answer y. The live progress view opens automatically and refreshes about every two seconds. Esc returns to the browser without cancelling; Q exits while the server keeps running. J lists jobs on the selected server; Enter refreshes the list, a number opens the live progress screen, X requests cancellation, and Q returns to the browser. Root folders and individual files cannot be
selected for copy in this release; folder trees are supported.

The server creates private per-job metadata and logs in
`~/.local/state/hydradrive/jobs/` and launches a detached tmux session.
One rclone process runs at a time per SSH user; additional jobs wait for
a lock (strict FIFO ordering is not guaranteed). Transfers continue when
the Mac closes or VPN drops, while the server stays online. Reconnect and use
J to view jobs again. Removing a local profile does not cancel its jobs.
Jobs are not automatically restarted after a server reboot; run the copy
again to skip unchanged completed files. Partial individual files may need
to download again. Cancelling leaves completed files in place.

Progress is polled automatically in the transfer screen; press Enter in Jobs to refresh the list. The right pane shows directories and files with file sizes; press Tab then Enter to open a directory, Left to go back, N to create a folder, R to refresh the focused pane. The destination refreshes on return from a transfer. Files are listed for inspection, not opened or deleted by HydraDrive. Network
operations can briefly block the TUI. A lost connection during submission
may leave a job running; reconnect and check J before submitting again.
Remote folder size scanning is available on the Google Drive pane; the
destination pane shows free space rather than recursive directory size.
G reconnects Google only in local mode. If server OAuth fails, reconnect
rclone on the server using its documented authorization workflow.

The transfer engine uses `rclone copy`: unchanged files are skipped,
changed files may be overwritten, and destination-only files are not
deleted. Keep backups. Do not copy different jobs to a single destination
if overwriting would be undesirable.

## Verification status

This version was tested on Linux using real rclone for local fixture data,
unit tests for profile persistence, path boundaries, shell quoting,
protocol calls and job state. An optional PTY test exercises the curses UI with simulated SSH. The project maintainer also confirmed the remote transfer and interface on their Mac and NAS. Other server distributions and configurations have not been independently tested.

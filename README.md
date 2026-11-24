# HydraDrive

<p align="center">
  <img src="LOGO/HydraDrive_Logo.png" alt="HydraDrive logo" width="220">
</p>

<p align="center"><strong>A keyboard-first Google Drive downloader for macOS Terminal.</strong></p>

![HydraDrive showing Google Drive and local folder panels](assets/screenshots/hydradrive.png)

HydraDrive is a free, English-language terminal interface for [rclone](https://rclone.org/). Browse folders shared with you on Google Drive, choose a destination on your Mac or an external drive, and download whole folder trees with visible transfer progress.

- Two-pane navigation: Google Drive → local storage
- Copy a selected folder, including all its subfolders, into a same-named destination folder
- Create destination folders (`N`)
- Calculate the selected folder’s total size in the background, displayed in a fixed `SIZE` column
- Reconnect to Google (`G`) when authorization expires
- Download new and updated files without deleting destination-only files
- English interface; terminal only; no Google password handled by HydraDrive

## Demo

The demo uses synthetic folders and a local test backend; no Google Drive data is accessed.

![HydraDrive navigation and transfer demo](assets/demo/hydradrive-demo.gif)

## Get started (macOS)

**1. Install rclone** (one-time prerequisite). If you have [Homebrew](https://brew.sh/), run:

```sh
brew install rclone
```

Without Homebrew, use the [official rclone downloads](https://rclone.org/downloads/). HydraDrive checks for `rclone` when it starts: if missing, it prints installation instructions and exits. If present, it starts without extra messages.

**2. Install HydraDrive.** Download the latest release ZIP, extract it, open Terminal in the extracted `HydraDrive-v1.0.0` directory, then run:

```sh
zsh install.sh
```

Open a new Terminal tab and run `hydradrive`.

**3. Connect your Google account (one time).** Google Drive requires an OAuth application and rclone remote. The official rclone shared Google client ID is being retired in 2026, so a **personal client ID is required** for reliable access. Follow the **[step-by-step Google Drive setup guide](docs/GOOGLE_DRIVE_SETUP.md)**. It covers every Google Cloud click, the `rclone config` prompts, and preventing the common seven-day token expiry. You do not need to create a website or write code to get started; Google may require extra information for production publishing.

**4. Use HydraDrive.** Run:

```sh
hydradrive
```

Highlight a folder on the left, navigate to a destination on the right, press `C`, verify the destination, and confirm with `Y`.

Already have an rclone remote named `GoogleDrive`? **Skip step 3** and launch HydraDrive. To check: `rclone listremotes`.

## Keyboard shortcuts

| Key | Action |
| --- | --- |
| `↑` / `↓` | Move selection |
| `Enter` / `→` | Open selected folder |
| `←` / `Backspace` | Parent folder |
| `Tab` | Switch source/destination panel |
| `C` | Copy selected folder (with subfolders) |
| `N` | New folder (right panel) |
| `S` | Recalculate selected folder size |
| `R` | Refresh current panel |
| `G` | Reconnect Google sign-in |
| `B` | Open Buy Me a Coffee |
| `X` | Cancel transfer (with confirmation) |
| `Y` / `N` | Confirm / decline |
| `Q` / `Esc` | Quit browser |
| `L` | Show transfer log location after a transfer |

## What happens when I copy twice?

HydraDrive uses `rclone copy`. Unchanged files are skipped; **new files are downloaded** and changed destination files may be **overwritten**. Destination-only files are never deleted. A partial individual file may need to be downloaded again after interruption. It is **not** a “missing files only / never overwrite” mode. Always review the target folder before confirming.

## Privacy and safety

- HydraDrive is a **local program**. Google authorization is handled by rclone using your own Google OAuth client, not by this project.
- Choose `drive.readonly` during rclone setup. This permits download and listing of accessible Drive files, but not Drive changes.
- Never post `rclone.conf`, OAuth JSON, access tokens or refresh tokens publicly. A Google "Desktop app" client secret is not a substitute for protecting the resulting rclone tokens.
- The program does not delete Drive files or destination-only local files.
- Terminal with at least 72 × 23 cells is required; a standard macOS `/usr/bin/python3` must be present.

## Need help?

- [Google Drive setup, step by step](docs/GOOGLE_DRIVE_SETUP.md)
- [Troubleshooting and reconnect](docs/TROUBLESHOOTING.md)
- [Official rclone Google Drive documentation](https://rclone.org/drive/)

- Transfer logs: `~/Library/Logs/HydraDrive/transfer.log`
- Saved local destination preference: `~/.config/hydradrive/preferences.json`
- Alternate remote: `HYDRADRIVE_REMOTE=Name hydradrive`

## Support

[Buy Me a Coffee](https://buymeacoffee.com/jakubrolkab) · optional; press `B` inside the app.

## License

MIT — see [LICENSE](LICENSE).

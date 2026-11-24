# Troubleshooting HydraDrive / Google Drive

Start with the error message below. You usually **do not** need to reinstall HydraDrive or create another Google Cloud project.

## `invalid_grant`, `couldn't fetch token`, `maybe token expired`

Google rejected rclone's saved authorization token.

1. In HydraDrive, press **`G`** to start Google sign-in again (finish/cancel any transfer first).
2. Sign in to the correct Google account in your browser.
3. Refresh folders with **`R`**.

Or in Terminal:

```sh
rclone config reconnect GoogleDrive:
```

If it happens about **every seven days**, your External OAuth app may still have **Publishing status: Testing**. Follow [setup guide, Part C](GOOGLE_DRIVE_SETUP.md#part-c--avoid-google-sign-in-expiring-every-7-days). Going into production avoids the special seven-day limit, but does not make tokens permanent.

## Google: `403 access_denied`, app is being tested

Your login account is not an authorized tester. Open [Google Cloud → Audience](https://console.cloud.google.com/auth/audience) in the correct project, find **Test users**, add the exact Gmail account, save, and retry `rclone config reconnect GoogleDrive:`.

## Google: app not verified

If you created the OAuth client **yourself**, check its project name, requested scope (`drive.readonly`), and the account shown before you continue. Do not ignore a warning for an unknown app. For public use or certain scopes, Google may require a verification review.

## `No rclone remote named GoogleDrive`

Run:

```sh
rclone listremotes
```

If there is no `GoogleDrive:`, follow [Google Drive setup](GOOGLE_DRIVE_SETUP.md). If you already have a remote with another name, launch with:

```sh
HYDRADRIVE_REMOTE=YourRemoteName hydradrive
```

## `rclone is not installed`

If you have Homebrew:

```sh
brew install rclone
```

Otherwise follow [official rclone downloads](https://rclone.org/downloads/). Restart your Terminal and run `hydradrive` again. You do not need `mount`/FUSE for HydraDrive.

## Shared folder is missing

1. Confirm that the correct Google account has access to that folder.
2. In Terminal:

   ```sh
   rclone lsf GoogleDrive: --drive-shared-with-me --dirs-only
   ```

3. In Google Drive web UI, open **Shared with me**, confirm folder visibility and permissions.
4. A Google Workspace **Shared drive** is different from a folder an individual has shared; configuration might differ.

## Copying the same folder again

HydraDrive uses `rclone copy`, so unchanged files are skipped and new files download. If the original changed, the local file **may be replaced**. Destination-only files are not deleted. Always check the destination if you have edited local copies of source files.

## Security / support diagnostics

For a basic diagnosis, share the **error text only**, after removing credentials and personally sensitive paths. Never paste complete output of `rclone config show`, `rclone.conf`, OAuth JSON, `access_token` or `refresh_token`.

- HydraDrive transfer log: `~/Library/Logs/HydraDrive/transfer.log`
- rclone docs: <https://rclone.org/drive/>
- OAuth docs: <https://developers.google.com/identity/protocols/oauth2>

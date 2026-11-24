# Connect Google Drive to HydraDrive — step by step

This is a **one-time setup** for macOS. You do **not** need programming experience. Follow the steps in order. If Google Cloud looks different, look for the English menu labels shown below (the Polish interface may translate them).

> **Before you start**
> - Sign in to the Google account you plan to use with Drive.
> - Install [rclone](https://rclone.org/downloads/) (`brew install rclone`).
> - Have HydraDrive installed ([README](../README.md)).
> - You **do not** need to make your Google Drive files public, pay for cloud storage, download Drive for Desktop, or use your personal password in the Terminal.
>
> **Existing users:** If `rclone listremotes` already shows `GoogleDrive:`, skip this guide and open `hydradrive`.

## Part A — Create your own Google app (once)

Google is retiring rclone's shared Google Drive client ID in 2026. Each user should configure their own personal OAuth client. You create this in **your own** Google Cloud project, not in HydraDrive's GitHub repository. [Official rclone instructions](https://rclone.org/drive/#making-your-own-client-id).

### 1. Create a Google Cloud project

1. Open [Create a Google Cloud project](https://console.cloud.google.com/projectcreate).
2. Sign in. If prompted to accept Google Cloud terms, follow the on-screen instructions.
3. **Project name:** `HydraDrive` (or any name you recognize).
4. Leave **Location** at its default for a personal account; click **Create**.
5. In the **top project selector**, choose your new project **HydraDrive**. All next pages must belong to this project.

### 2. Enable Google Drive API

1. Open [Google Drive API](https://console.cloud.google.com/apis/library/drive.googleapis.com).
2. Check the project name at the top.
3. Click **Enable** (if you see **Manage**, it is already enabled).

### 3. Set up the Google OAuth consent screen

1. Open [Google Auth Platform — Overview](https://console.cloud.google.com/auth/overview).
2. If shown, click **Get started**.
3. Under **App information** enter **App name**: `HydraDrive`, and choose your own email for **User support email**.
4. Under **Audience**, choose **External**. For personal Gmail accounts, **Internal** normally isn't offered.
5. Under **Contact information**, enter your email address; accept the required terms and click **Create** / **Save**. If your console shows separate pages, work through them until setup is complete.
6. Open [Data Access](https://console.cloud.google.com/auth/scopes) (may appear as **Data Access** in the left navigation). If Google asks you to declare scopes, click **Add or remove scopes** and choose or manually add:

   `https://www.googleapis.com/auth/drive.readonly`

   Save. This scope permits **reading and downloading** files, not modification. Avoid requesting full `drive` access for a download-only app.

7. Open [Audience](https://console.cloud.google.com/auth/audience). While the app is in **Testing**, scroll to **Test users** → **Add users**. Add **the exact Google email address you will sign in with**, then save. If this user is missing, Google may show **403: access_denied**.

### 4. Create Desktop OAuth credentials

1. Open [Clients](https://console.cloud.google.com/auth/clients).
2. Click **Create client** (or **Create OAuth client**).
3. **Application type:** `Desktop app` (NOT Web application).
4. **Name:** `HydraDrive macOS`.
5. Leave optional AI-agent features disabled; click **Create**.
6. Google displays **Client ID** and **Client Secret**. Keep this page open (or **Download JSON** and keep it privately on your Mac).

**Do not upload the JSON to GitHub, email it to support, or paste secrets in screenshots.** You will enter the two values locally in rclone.

## Part B — Connect rclone (once)

### 5. Start configuration

Open Terminal and run:

```sh
rclone config
```

Enter the **answers below** when asked. The numeric item for Google Drive can vary with rclone releases, so type `drive` rather than a number.

| Prompt from rclone | Your answer |
| --- | --- |
| `n/s/q>` / `e/n/d/r/...>` | `n` (New remote) |
| `name>` | `GoogleDrive` **exactly** |
| `Storage>` | `drive` |
| `client_id>` | Paste your **Client ID** |
| `client_secret>` | Paste your **Client Secret** |
| `scope>` | `2` (Read-only — `drive.readonly`); or type `drive.readonly` |
| `service_account_file>` | Press **Enter** (leave blank) |
| `Edit advanced config?` | `n` |
| `Use web browser to automatically authenticate...?` | `y` |
| `Configure this as a Shared Drive (Team Drive)?` | `n` for a normal folder shared by another person; `y` only for a Google Workspace **Shared drive** |
| `Keep this remote?` | `y` |
| Main configuration menu | `q` (Quit) |

**Tip:** The value `GoogleDrive` matters because HydraDrive looks for that remote by default. The "Shared drive" prompt does **not** mean a regular folder in Google Drive's **Shared with me** section.

### 6. Approve Google sign-in

When rclone opens your browser:

1. Choose the **same Google account** you added as a test user.
2. Read the access request and allow Drive read-only access if you agree.
3. Your browser may warn that your **personal app** is unverified; confirm it really belongs to the project you just created before continuing. Do not bypass warnings for unfamiliar apps.
4. Return to Terminal. You should see authorization completed.

If you see **403: access_denied**, return to **Part A → Step 3.7** and add the correct test user. If your browser doesn't open, follow the localhost link printed by rclone on the same Mac.

### 7. Test the connection

Run:

```sh
rclone listremotes
rclone lsf GoogleDrive: --drive-shared-with-me --dirs-only
```

You should see `GoogleDrive:` and the names of folders shared with you (if there are any). For a Drive with no shared folders, try `rclone lsd GoogleDrive:` to list your own folders.

Now launch:

```sh
hydradrive
```

Highlight a folder on the left, choose your destination on the right, press `C`, and confirm with `Y`.

## Part C — Avoid Google sign-in expiring every 7 days

**Important:** This is not optional for a stable long-term setup if you use an External OAuth app and the `drive.readonly` scope. Under Google's rules, **Testing** typically issues refresh tokens that **expire after 7 days**. The fix is to change the app's **publishing status** to **In production**, then reconnect. [Google OAuth documentation](https://developers.google.com/identity/protocols/oauth2).

### 8. Switch to In production

1. Open [Google Auth Platform — Audience](https://console.cloud.google.com/auth/audience) in your HydraDrive project.
2. Find **Publishing status** (often **Testing**).
3. Click **Publish app** / **Opublikuj aplikację** and follow the prompts to change it to **In production**.
4. If **Publish app** is disabled, open [Branding](https://console.cloud.google.com/auth/branding), complete any specifically required fields and return to **Audience**. Some projects may request additional information, domain ownership or OAuth verification. **Do not invent website or privacy policy URLs.** Follow Google's requirements and policies.
5. You are aiming for **Publishing status: In production**. You do **not** need to make any Drive folders public.

**Caution:** Production status avoids the special Testing seven-day token expiration; it **does not guarantee** that Google will never revoke access. Unverified production apps requesting sensitive scopes may show a warning, have user limits, or require verification, depending on Google's policies. If Google requires verification you cannot complete, do not assume publishing bypasses it; consult [Google's app verification documentation](https://developers.google.com/identity/protocols/oauth2/production-readiness/overview).

### 9. Reconnect once after publishing

After switching to production, run:

```sh
rclone config reconnect GoogleDrive:
```

Authorize your own app in the browser once more. Alternatively, inside HydraDrive press **`G`** to begin the same reconnection. If prompted in Terminal, choose **Y** to renew.

Run the test again:

```sh
rclone lsf GoogleDrive: --drive-shared-with-me --dirs-only
```

Now use `hydradrive` normally. You generally should **not** need to reauthorize weekly.

## That's it — your ongoing workflow

- Open Terminal → type **`hydradrive`**.
- Select a folder → select destination → **`C`** → confirm with **`Y`**.
- Later, press **`R`** to refresh listings; **`S`** to recalculate size after new uploads.
- If Google asks for authorization again, press **`G`** and sign in through the browser. No Google Cloud setup should be necessary again unless the OAuth project is changed or disabled.

For common errors, see [Troubleshooting](TROUBLESHOOTING.md).

# Discord Game Deals Bot

Posts to a Discord channel whenever:
- A **Steam** game is discounted **60% or more** (including 100% off = free promos)
- A game is **permanently free-to-play on Steam** (posted once, the first time it's seen)
- A game becomes **free on the Epic Games Store**

No bot token needed -- just a Discord webhook.

This version is built to run as a **scheduled job (cron)**, not a script you
leave open forever. That's what makes free 24/7 hosting possible -- see the
Render deployment section below.

---

## Local setup (test it on your PC first)

### 1. Install dependencies
```
pip install requests
```

### 2. Create a Discord webhook
1. In Discord, go to the channel you want deals posted to.
2. Gear icon (Edit Channel) -> **Integrations** -> **Webhooks** -> **New Webhook**.
3. Click **Copy Webhook URL**.

### 3. Configure the script
Either set an environment variable:
```
set DISCORD_WEBHOOK_URL=https://discord.com/api/webhooks/your/url/here
```
or open `deals_bot.py` and paste the URL directly into `WEBHOOK_URL`.

### 4. Run it
```
python deals_bot.py
```
It runs **one check cycle and exits** -- check your Discord channel and
`deals_bot.log` to confirm it worked.

---

## Hosting it 24/7 for free (Render)

Render's free tier doesn't expire the way some others do, but its free
background-job features are built for *scheduled* runs rather than a
script that loops forever -- which is exactly what this script does now.

### Step 1: Put your code on GitHub
Render deploys from a Git repo. If you don't have a GitHub account:
1. Create one at github.com (free).
2. Create a new repository (e.g. `discord-deals-bot`).
3. Upload `deals_bot.py` and `requirements.txt` (see below) to it.

Create a `requirements.txt` file alongside `deals_bot.py` with this content:
```
requests
```

**Important:** do NOT upload your webhook URL inside the code to a public
GitHub repo. Leave `WEBHOOK_URL` as the default placeholder in the file --
you'll set the real one as a secret environment variable on Render instead
(step 4 below).

### Step 2: Create a Render account
Go to https://render.com and sign up (free, no credit card required for
this kind of job).

### Step 3: Create a new Cron Job
1. From the Render dashboard, click **New** -> **Cron Job**.
2. Connect your GitHub repo.
3. Set:
   - **Build Command:** `pip install -r requirements.txt`
   - **Command:** `python deals_bot.py`
   - **Schedule:** a cron expression for how often to run, e.g. every 4 hours:
     ```
     0 */4 * * *
     ```

### Step 4: Add your webhook URL as an environment variable
1. In the service's **Environment** tab, add a variable:
   - Key: `DISCORD_WEBHOOK_URL`
   - Value: your actual webhook URL
2. Save changes.

### Step 5: Deploy
Render will build and run the job on your schedule automatically, forever,
with your laptop fully off. You can trigger a manual run from the
dashboard the first time to confirm it works.

### A note on duplicate-detection across restarts
The script remembers what it's already posted using a local file
(`seen_deals.json`) next to the script. On Render's free tier, this file is
**not guaranteed to persist** between deploys/restarts -- if that happens,
the bot may re-post a handful of already-seen deals once. This isn't
dangerous, just occasionally repetitive. If that becomes annoying, the fix
is to swap local-file storage for a small free database (e.g. a free
Postgres instance or a key-value service); ask if you want that built in.

---

## Settings you can tweak (top of `deals_bot.py`)

| Variable | Purpose |
|---|---|
| `STEAM_DISCOUNT_THRESHOLD` | Minimum discount % to post (default 60; 100 = free) |
| `STEAM_COUNTRY_CODE` | Affects currency/region for Steam pricing (default "us") |
| `INCLUDE_STEAM_F2P` | Whether to post permanently free-to-play Steam games (default True) |

## Notes

- Both Steam's and Epic's APIs here are undocumented-but-public endpoints
  many community tools rely on. They can occasionally change shape -- the
  script logs a warning and skips malformed entries rather than crashing.
- The Steam F2P check is capped to the first ~150 free-to-play titles by
  search relevance, so you get a reasonable one-time batch rather than
  every F2P game Steam has ever listed flooding your channel at once.
- Discord webhooks have rate limits; the script sleeps briefly between
  posts and handles 429 (rate limit) responses automatically.

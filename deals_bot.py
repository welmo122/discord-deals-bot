"""
Discord Game Deals Bot
-----------------------
Posts to a Discord channel (via webhook) whenever:
  - A Steam game is discounted STEAM_DISCOUNT_THRESHOLD% or more (including 100% = free)
  - A Steam game is permanently free-to-play (posted once, the first time it's seen)
  - A game becomes free on the Epic Games Store

No Discord bot token needed -- just a webhook URL.

DESIGNED TO RUN AS A SCHEDULED JOB (cron), not a long-running loop.
Each run does exactly one check-and-post cycle, then exits. Use Render's
free Cron Job feature (or Windows Task Scheduler / Linux cron) to trigger
it every few hours. See README.md for full deployment steps.

Setup:
  1. pip install requests
  2. Create a webhook in Discord: Channel Settings -> Integrations -> Webhooks -> New Webhook
  3. Paste the webhook URL into WEBHOOK_URL below (or set the DISCORD_WEBHOOK_URL env var)
  4. python deals_bot.py
"""

import os
import json
import time
import logging
from datetime import datetime, timezone

import requests

# ----------------------------------------------------------------------------
# CONFIG -- edit these
# ----------------------------------------------------------------------------

WEBHOOK_URL = os.environ.get("DISCORD_WEBHOOK_URL", "https://discord.com/api/webhooks/1518167376158527600/JArvqeWqX3yPmk2nTcFTU_lnVthLvWdFirsQGl5HbCVKtcZ3AIc73pSgFFwVX-2JxtW-E")

STEAM_DISCOUNT_THRESHOLD = 60   # percent -- only post Steam deals at or above this (100 = free promos included)
STEAM_COUNTRY_CODE = "us"       # affects currency + which deals show
INCLUDE_STEAM_F2P = True        # post permanently free-to-play Steam games (once each, ever)

SEEN_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "seen_deals.json")
LOG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "deals_bot.log")

# ----------------------------------------------------------------------------
# Logging setup
# ----------------------------------------------------------------------------

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.FileHandler(LOG_FILE, encoding="utf-8"),
        logging.StreamHandler(),
    ],
)
log = logging.getLogger("deals_bot")


# ----------------------------------------------------------------------------
# Persistence -- track what we've already posted so we don't spam duplicates
# ----------------------------------------------------------------------------

def load_seen():
    if not os.path.exists(SEEN_FILE):
        return {"steam": {}, "epic": {}, "steam_f2p": {}}
    try:
        with open(SEEN_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            data.setdefault("steam", {})
            data.setdefault("epic", {})
            data.setdefault("steam_f2p", {})
            return data
    except (json.JSONDecodeError, OSError) as e:
        log.warning(f"Could not read {SEEN_FILE} ({e}); starting fresh.")
        return {"steam": {}, "epic": {}, "steam_f2p": {}}


def save_seen(seen):
    try:
        with open(SEEN_FILE, "w", encoding="utf-8") as f:
            json.dump(seen, f, indent=2)
    except OSError as e:
        log.error(f"Could not write {SEEN_FILE}: {e}")


# ----------------------------------------------------------------------------
# Steam -- discounted deals (including 100% off / temporary free promos)
# ----------------------------------------------------------------------------

def fetch_steam_deals(threshold=STEAM_DISCOUNT_THRESHOLD, cc=STEAM_COUNTRY_CODE):
    """
    Returns a list of dicts: {id, name, discount_percent, final_price, url}
    for Steam games currently discounted >= threshold%. This includes 100%
    off (temporary free promos), since 100 >= any reasonable threshold.
    """
    url = "https://store.steampowered.com/api/featuredcategories"
    params = {"cc": cc, "l": "english"}

    try:
        resp = requests.get(url, params=params, timeout=15)
        resp.raise_for_status()
        data = resp.json()
    except requests.RequestException as e:
        log.error(f"Steam API request failed: {e}")
        return []
    except json.JSONDecodeError as e:
        log.error(f"Steam API returned invalid JSON: {e}")
        return []

    specials = data.get("specials", {}).get("items", [])
    if not specials:
        log.info("Steam: no items found under 'specials' (API shape may have changed).")

    deals = []
    for item in specials:
        try:
            discount_pct = int(item.get("discount_percent", 0))
            if discount_pct < threshold:
                continue

            app_id = item.get("id")
            name = item.get("name", "Unknown title")
            final_price_cents = item.get("final_price")
            final_price = (
                f"${final_price_cents / 100:.2f}" if isinstance(final_price_cents, (int, float)) else "?"
            )

            deals.append({
                "id": str(app_id),
                "name": name,
                "discount_percent": discount_pct,
                "final_price": final_price,
                "url": f"https://store.steampowered.com/app/{app_id}",
            })
        except (TypeError, ValueError) as e:
            log.warning(f"Skipping malformed Steam item ({e}): {item}")
            continue

    return deals


# ----------------------------------------------------------------------------
# Steam -- permanently free-to-play games
# ----------------------------------------------------------------------------

def fetch_steam_f2p_games(cc=STEAM_COUNTRY_CODE, max_pages=3):
    """
    Returns a list of dicts: {id, name, url} for games tagged as free-to-play
    on Steam, via the public storefront search API. Capped at max_pages * 50
    results to avoid an enormous one-time post storm.
    """
    games = []
    url = "https://store.steampowered.com/api/storesearch"

    for page in range(max_pages):
        try:
            resp = requests.get(
                url,
                params={"cc": cc, "l": "english", "term": "free to play", "start": page * 50, "count": 50},
                timeout=15,
            )
            resp.raise_for_status()
            data = resp.json()
        except requests.RequestException as e:
            log.error(f"Steam F2P search request failed (page {page}): {e}")
            break
        except json.JSONDecodeError as e:
            log.error(f"Steam F2P search returned invalid JSON (page {page}): {e}")
            break

        items = data.get("items", [])
        if not items:
            break

        for item in items:
            try:
                if not item.get("is_free", False):
                    continue
                app_id = item.get("id")
                name = item.get("name", "Unknown title")
                games.append({
                    "id": str(app_id),
                    "name": name,
                    "url": f"https://store.steampowered.com/app/{app_id}",
                })
            except (TypeError, ValueError) as e:
                log.warning(f"Skipping malformed Steam F2P item ({e}): {item}")
                continue

    return games


# ----------------------------------------------------------------------------
# Epic Games
# ----------------------------------------------------------------------------

def fetch_epic_free_games():
    """
    Returns a list of dicts: {id, name, url} for games CURRENTLY free on
    the Epic Games Store (ignores upcoming-but-not-yet-free promos).
    """
    url = "https://store-site-backend-static.ak.epicgames.com/freeGamesPromotions"
    params = {"locale": "en-US", "country": "US", "allowCountries": "US"}

    try:
        resp = requests.get(url, params=params, timeout=15)
        resp.raise_for_status()
        data = resp.json()
    except requests.RequestException as e:
        log.error(f"Epic API request failed: {e}")
        return []
    except json.JSONDecodeError as e:
        log.error(f"Epic API returned invalid JSON: {e}")
        return []

    try:
        elements = (
            data.get("data", {})
                .get("Catalog", {})
                .get("searchStore", {})
                .get("elements", [])
        )
    except AttributeError as e:
        log.error(f"Unexpected Epic API structure: {e}")
        return []

    if not elements:
        log.info("Epic: no catalog elements found (API shape may have changed).")

    now = datetime.now(timezone.utc)
    free_games = []

    for game in elements:
        try:
            promotions = game.get("promotions") or {}
            active_promos = promotions.get("promotionalOffers") or []

            is_currently_free = False
            for promo_block in active_promos:
                for offer in promo_block.get("promotionalOffers", []):
                    start = offer.get("startDate")
                    end = offer.get("endDate")
                    discount_setting = offer.get("discountSetting", {})
                    discount_pct = discount_setting.get("discountPercentage")

                    if not (start and end):
                        continue

                    start_dt = datetime.fromisoformat(start.replace("Z", "+00:00"))
                    end_dt = datetime.fromisoformat(end.replace("Z", "+00:00"))

                    if start_dt <= now <= end_dt and discount_pct == 0:
                        is_currently_free = True

            if not is_currently_free:
                continue

            title = game.get("title", "Unknown title")
            slug = (
                game.get("catalogNs", {}).get("mappings", [{}])[0].get("pageSlug")
                or game.get("urlSlug")
                or game.get("productSlug")
                or ""
            )
            game_url = f"https://store.epicgames.com/en-US/p/{slug}" if slug else "https://store.epicgames.com/en-US/free-games"
            game_id = game.get("id", title)

            free_games.append({
                "id": str(game_id),
                "name": title,
                "url": game_url,
            })
        except (TypeError, ValueError, KeyError, IndexError) as e:
            log.warning(f"Skipping malformed Epic item ({e}): {game.get('title', '?')}")
            continue

    return free_games


# ----------------------------------------------------------------------------
# Discord
# ----------------------------------------------------------------------------

def post_to_discord(content):
    if not WEBHOOK_URL or WEBHOOK_URL == "PASTE_YOUR_WEBHOOK_URL_HERE":
        log.error("No Discord webhook URL configured. Set DISCORD_WEBHOOK_URL or edit WEBHOOK_URL in the script.")
        return False

    try:
        resp = requests.post(WEBHOOK_URL, json={"content": content}, timeout=10)
        if resp.status_code == 429:
            retry_after = resp.json().get("retry_after", 5)
            log.warning(f"Rate limited by Discord, retrying after {retry_after}s")
            time.sleep(retry_after)
            resp = requests.post(WEBHOOK_URL, json={"content": content}, timeout=10)
        resp.raise_for_status()
        return True
    except requests.RequestException as e:
        log.error(f"Failed to post to Discord: {e}")
        return False


def format_steam_message(deal):
    label = "FREE" if deal["discount_percent"] >= 100 else f"{deal['discount_percent']}% OFF"
    emoji = "GIFT" if deal["discount_percent"] >= 100 else "FIRE"
    emoji_char = "\U0001F381" if deal["discount_percent"] >= 100 else "\U0001F525"
    return (
        f"{emoji_char} **STEAM DEAL -- {label}**\n"
        f"**{deal['name']}** -- now {deal['final_price']}\n"
        f"{deal['url']}"
    )


def format_steam_f2p_message(game):
    return (
        f"\U0001F193 **FREE-TO-PLAY ON STEAM**\n"
        f"**{game['name']}**\n"
        f"{game['url']}"
    )


def format_epic_message(game):
    return (
        f"\U0001F381 **FREE ON EPIC GAMES**\n"
        f"**{game['name']}**\n"
        f"{game['url']}"
    )


# ----------------------------------------------------------------------------
# Main check cycle -- runs ONCE per invocation (designed for cron scheduling)
# ----------------------------------------------------------------------------

def run_once():
    seen = load_seen()
    posted_count = 0

    log.info("Checking Steam deals...")
    steam_deals = fetch_steam_deals()
    log.info(f"Steam: found {len(steam_deals)} deal(s) >= {STEAM_DISCOUNT_THRESHOLD}%.")

    for deal in steam_deals:
        if deal["id"] in seen["steam"]:
            continue
        if post_to_discord(format_steam_message(deal)):
            seen["steam"][deal["id"]] = {
                "name": deal["name"],
                "posted_at": datetime.now(timezone.utc).isoformat(),
            }
            posted_count += 1
            time.sleep(1)

    if INCLUDE_STEAM_F2P:
        log.info("Checking Steam free-to-play games...")
        f2p_games = fetch_steam_f2p_games()
        log.info(f"Steam F2P: found {len(f2p_games)} game(s).")

        for game in f2p_games:
            if game["id"] in seen["steam_f2p"]:
                continue
            if post_to_discord(format_steam_f2p_message(game)):
                seen["steam_f2p"][game["id"]] = {
                    "name": game["name"],
                    "posted_at": datetime.now(timezone.utc).isoformat(),
                }
                posted_count += 1
                time.sleep(1)

    log.info("Checking Epic Games free games...")
    epic_games = fetch_epic_free_games()
    log.info(f"Epic: found {len(epic_games)} free game(s).")

    for game in epic_games:
        if game["id"] in seen["epic"]:
            continue
        if post_to_discord(format_epic_message(game)):
            seen["epic"][game["id"]] = {
                "name": game["name"],
                "posted_at": datetime.now(timezone.utc).isoformat(),
            }
            posted_count += 1
            time.sleep(1)

    save_seen(seen)
    log.info(f"Done. Posted {posted_count} new deal(s).")
    return posted_count


if __name__ == "__main__":
    log.info("Discord Deals Bot -- single run starting.")
    log.info(f"Steam threshold: {STEAM_DISCOUNT_THRESHOLD}%+ | Steam F2P: {INCLUDE_STEAM_F2P}")
    try:
        run_once()
    except Exception as e:
        log.exception(f"Unexpected error during check cycle: {e}")
    log.info("Run complete. Exiting.")

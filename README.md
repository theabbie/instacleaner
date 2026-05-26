# instacleaner

Automatically clean up your Instagram following list using a local LLM. Runs entirely on your machine — no third-party services, no API keys, no rate-limit bans from browser extensions.

Uses an Android emulator + ADB to control the Instagram app directly, reads profile info from the UI (no OCR, no scraping), and asks a local Ollama model to decide who to unfollow. Includes a live web dashboard at `localhost:6969`.

![dashboard](assets/dashboard.png)

---

## How it works

1. Connects to an Android emulator running Instagram via ADB
2. Navigates to your Following list (sorted by latest)
3. For each account:
   - Checks if they follow you back → keeps them
   - Visits their profile and reads bio, follower count, display name from the UI
   - Asks a local LLM (via Ollama) to decide: `UNFOLLOW` or `KEEP`
   - Unfollows if decided, with a rate limit between actions
4. Detects if Instagram silently blocks unfollows and stops automatically
5. Saves all results to CSV and JSON, resumes where it left off on restart

---

## Requirements

### System

- macOS or Linux
- Python 3.9+
- [Android Studio](https://developer.android.com/studio) — for the emulator
- [Ollama](https://ollama.com) — local LLM runtime

### Android Emulator

Create a **Pixel 8a** AVD in Android Studio with:
- API level: **34 (Android 14)**
- Target: **Google Play** (production build, not `google_apis`)
- ABI: `arm64-v8a` (Apple Silicon) or `x86_64` (Intel)

Start the emulator, open Instagram, and log in manually before running the script.

### Ollama Model

Install and pull a model:

```bash
brew install ollama
ollama serve &
ollama pull qwen2.5:7b
```

You can use any model. Set `OLLAMA_MODEL` in `unfollow.py` to match. Larger models (32B) give better decisions but are slower. `7b` is a good balance.

---

## Setup

```bash
git clone https://github.com/theabbie/instacleaner
cd instacleaner
pip install -r requirements.txt
```

Install uiautomator2 server on the emulator:

```bash
python3 -m uiautomator2 init
```

---

## Usage

### Step 1 — Scrape your followers

This builds a list of accounts that follow you back, so they are never unfollowed.

```bash
python3 scrape_followers.py
```

Make sure the emulator is running and Instagram is open. The script will navigate automatically.

Output: `~/instacleaner_followers.json`

### Step 2 — Run the cleaner

```bash
python3 unfollow.py
```

The script will:
- Close and reopen Instagram
- Navigate to Following → sort by Latest
- Process each account with the LLM
- Open a live dashboard at **http://localhost:6969**

Output files (in your home directory):
- `instacleaner_unfollowed.csv` — all unfollowed accounts with timestamps
- `instacleaner_results.json` — full results with profile info and decisions
- `instacleaner_processed.json` — processed accounts (for resuming)

### Resuming

If the script stops (rate limit, crash, manual stop), just run it again. It skips already-processed accounts and continues from where it left off.

If Instagram is already on the Following list and you don't want to reopen the app:

```bash
python3 unfollow.py --continue
```

---

## Configuration

All configurable options are at the top of `unfollow.py`:

| Variable | Default | Description |
|---|---|---|
| `DEVICE` | `emulator-5554` | ADB device ID |
| `OLLAMA_MODEL` | `qwen2.5:7b` | Ollama model to use |
| `UNFOLLOW_RATE_LIMIT_SECS` | `11` | Minimum seconds between unfollows |

### Customizing the LLM decision prompt

Edit `DECISION_PROMPT` in `unfollow.py` to match your own criteria. The prompt receives:
- `{username}` — the Instagram username
- `{profile_text}` — parsed profile info: followers, following, posts, display name, bio

The model must respond with exactly `UNFOLLOW` or `KEEP`. Any other response defaults to `KEEP`.

Example criteria you might add:
- Keep accounts from a specific country
- Unfollow anyone with over 10K followers
- Keep accounts with a specific keyword in their bio

---

## Dashboard

Open **http://localhost:6969** while the script is running.

Features:
- Live stats: total unfollowed, kept, processed
- Current account being processed with stage indicator
- Parsed profile text sent to the LLM
- Scrollable activity feed with last 50 actions
- Wake Lock button to prevent your screen from sleeping
- Auto-detects rate limit block and shows a red banner

---

## Rate limits

Instagram silently ignores unfollows when you do too many too fast. The script:
- Waits `UNFOLLOW_RATE_LIMIT_SECS` between each unfollow
- Detects silent blocks (button doesn't change to Follow after click)
- Stops immediately and updates the dashboard when blocked

Typical safe throughput: ~200–300 unfollows per session before a cooldown is needed. Wait a few hours before running again.

---

## Notes

- The script does **not** use the Instagram API or any unofficial API client
- It controls the Android app directly via ADB — the same as tapping manually
- No credentials are stored or transmitted anywhere
- Works on macOS and Linux; Windows untested

---

## License

MIT

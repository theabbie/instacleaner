import uiautomator2 as u2
import time
import re
import json
import csv
import sys
import requests
import threading
import queue
from pathlib import Path
from lxml import etree
from flask import Flask, Response, send_file
from datetime import datetime

DEVICE = 'emulator-5554'
FOLLOWERS_FILE = Path.home() / 'instacleaner_followers.json'
RESULTS_FILE = Path.home() / 'instacleaner_results.json'
UNFOLLOW_CSV = Path.home() / 'instacleaner_unfollowed.csv'
PROCESSED_FILE = Path.home() / 'instacleaner_processed.json'
DASHBOARD_HTML = Path(__file__).parent / 'dashboard.html'
OLLAMA_URL = 'http://localhost:11434/api/generate'

OLLAMA_MODEL = 'qwen2.5:7b'

UNFOLLOW_RATE_LIMIT_SECS = 11

DECISION_PROMPT = """You are deciding whether to unfollow an Instagram account.

Profile info:
---
{profile_text}
---
Username: {username}

UNFOLLOW if:
- Brand, business, company, product or service account
- Meme page, humor page, entertainment or fan account
- News, media or publication account
- Any non-human account (no real person behind it)
- Public creator/influencer with large following you don't personally know

KEEP if:
- Looks like someone you personally know (friend, colleague, classmate)
- Uncertain or not enough info

Reply with exactly one word: UNFOLLOW or KEEP"""


sse_clients = []
sse_lock = threading.Lock()
state = {
    'status': 'starting',
    'total_processed': 0,
    'total_unfollowed': 0,
    'total_kept': 0,
    'current_username': None,
    'current_stage': None,
    'current_ocr': None,
    'current_decision': None,
    'rate_limit_wait': 0,
    'feed': [],
}

app = Flask(__name__)


def push_event(data: dict):
    state.update({k: v for k, v in data.items() if k != 'feed_item'})
    if 'feed_item' in data:
        state['feed'].insert(0, data['feed_item'])
        state['feed'] = state['feed'][:50]
    msg = 'data: ' + json.dumps(state) + '\n\n'
    with sse_lock:
        for q in sse_clients:
            q.put(msg)


@app.route('/events')
def events():
    q = queue.Queue()
    with sse_lock:
        sse_clients.append(q)
    def stream():
        try:
            yield 'data: ' + json.dumps(state) + '\n\n'
            while True:
                try:
                    msg = q.get(timeout=20)
                    yield msg
                except queue.Empty:
                    yield ': ping\n\n'
        finally:
            with sse_lock:
                sse_clients.remove(q)
    return Response(stream(), mimetype='text/event-stream',
                    headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})


@app.route('/')
def index():
    return send_file(str(DASHBOARD_HTML))


def run_server():
    import logging
    logging.getLogger('werkzeug').setLevel(logging.ERROR)
    app.run(host='0.0.0.0', port=6969, threaded=True)


def load_followers():
    if FOLLOWERS_FILE.exists():
        return set(json.loads(FOLLOWERS_FILE.read_text()))
    print("[!] Followers file not found — run scrape_followers.py first")
    return set()


def get_visible_usernames(d):
    xml = d.dump_hierarchy()
    return re.findall(
        r'text="([^"]+)" resource-id="com.instagram.android:id/follow_list_username"', xml
    )


def dump_profile_text(d):
    xml = d.dump_hierarchy()
    root = etree.fromstring(xml.encode())
    texts = [n.attrib.get('text', '').strip() for n in root.iter() if n.attrib.get('text', '').strip()]

    LABELS = {'posts', 'followers', 'following', 'subscriptions'}
    SKIP = {'Message', 'Follow', 'Following', 'Contact', 'See translation', 'Share profile',
            'Edit profile', 'Add story', 'Posts', 'Reels', 'Tagged', 'Subscriptions'}

    counts = {}
    bio_lines = []
    i = 0
    while i < len(texts):
        t = texts[i]
        nxt = texts[i+1].lower() if i + 1 < len(texts) else ''
        if nxt in LABELS and re.match(r'^[\d,.KMBkmb]+$', t):
            counts[nxt] = t
            i += 2
            continue
        if t in SKIP or re.match(r'^\d{1,2}:\d{2}$', t):
            i += 1
            continue
        if t.lower().startswith('followed by'):
            i += 1
            continue
        bio_lines.append(t)
        i += 1

    parts = []
    if 'posts' in counts:     parts.append(f"Posts: {counts['posts']}")
    if 'followers' in counts: parts.append(f"Followers: {counts['followers']}")
    if 'following' in counts: parts.append(f"Following: {counts['following']}")
    if bio_lines:
        parts.append(f"Display name: {bio_lines[0]}")
        if len(bio_lines) > 1:
            parts.append(f"Bio: {' | '.join(bio_lines[1:])}")
    return '\n'.join(parts)


def ask_ollama(username, profile_text):
    prompt = DECISION_PROMPT.format(username=username, profile_text=profile_text)
    try:
        resp = requests.post(OLLAMA_URL, json={
            'model': OLLAMA_MODEL,
            'prompt': prompt,
            'stream': False,
            'options': {'temperature': 0, 'num_predict': 10}
        }, timeout=120)
        resp.raise_for_status()
        raw = resp.json().get('response', '').strip().upper()
        if raw.startswith('UNFOLLOW'):
            return 'UNFOLLOW'
        elif raw.startswith('KEEP'):
            return 'KEEP'
        else:
            print(f"  [!] Unexpected LLM output: {repr(raw)} — defaulting to KEEP")
            return 'KEEP'
    except Exception as e:
        print(f"  [!] Ollama error: {e} — defaulting to KEEP")
        return 'KEEP'


def navigate_to_following_list(d):
    d.app_stop('com.instagram.android')
    time.sleep(1)
    d.app_start('com.instagram.android', activity='.activity.MainTabActivity')
    time.sleep(3)

    d(description="Profile").click()
    time.sleep(2)

    xml = d.dump_hierarchy()
    root = etree.fromstring(xml.encode())
    texts = re.findall(r'text="([^"]+)"', xml)
    for i, t in enumerate(texts):
        if i + 1 < len(texts) and texts[i+1].lower() == 'following' and re.match(r'^[\d,.KMBkmb]+$', t):
            nodes = root.xpath(f'//*[@text="{t}"]')
            if nodes:
                bounds = nodes[0].attrib['bounds']
                nums = list(map(int, re.findall(r'\d+', bounds)))
                d.click((nums[0]+nums[2])//2, (nums[1]+nums[3])//2)
            break
    time.sleep(2)

    if d(text="Sorted by Default").exists(timeout=2):
        d(resourceId="com.instagram.android:id/sorting_entry_row_icon").click()
        time.sleep(1.5)
        d(text="Date followed: Latest").click()
        time.sleep(3)
        print("[✓] Sorted by Date followed: Latest")
    elif d(textStartsWith="Sorted by").exists(timeout=1):
        print("[~] Already sorted")
        time.sleep(3)


def visit_profile(d, username):
    xml = d.dump_hierarchy()
    root = etree.fromstring(xml.encode())
    nodes = root.xpath(
        f'//*[@resource-id="com.instagram.android:id/follow_list_username" and @text="{username}"]'
    )
    if not nodes:
        return False
    bounds = nodes[0].attrib['bounds']
    nums = list(map(int, re.findall(r'\d+', bounds)))
    d.click((nums[0]+nums[2])//2, (nums[1]+nums[3])//2)
    time.sleep(1)
    for btn_text in ("OK", "Not Now", "Cancel", "Dismiss", "Skip"):
        if d(text=btn_text).exists(timeout=0):
            d(text=btn_text).click()
            break
    return True


def unfollow(d, username):
    xml = d.dump_hierarchy()
    root = etree.fromstring(xml.encode())
    nodes = root.xpath(
        f'//*[@resource-id="com.instagram.android:id/follow_list_username" and @text="{username}"]'
    )
    if not nodes:
        print(f"  [!] {username} not visible")
        return False

    row = nodes[0].getparent().getparent().getparent()
    following_btn = row.xpath('.//*[contains(@content-desc, "Following") or @text="Following"]')

    if following_btn:
        bounds = following_btn[0].attrib['bounds']
        nums = list(map(int, re.findall(r'\d+', bounds)))
        d.click((nums[0]+nums[2])//2, (nums[1]+nums[3])//2)
    else:
        more_btn = row.xpath('.//*[@resource-id="com.instagram.android:id/media_option_button"]')
        if not more_btn:
            print(f"  [!] No unfollow button found for {username}")
            return False
        bounds = more_btn[0].attrib['bounds']
        nums = list(map(int, re.findall(r'\d+', bounds)))
        d.click((nums[0]+nums[2])//2, (nums[1]+nums[3])//2)
        time.sleep(2)
        if d(text="Unfollow").exists(timeout=2):
            d(text="Unfollow").click()

    time.sleep(0.5)

    if d(text="Unfollow").exists(timeout=1):
        print(f"  [~] Private account — skipping")
        if d(text="Cancel").exists(timeout=1):
            d(text="Cancel").click()
        else:
            d.press("back")
        return False

    time.sleep(0.9)
    xml = d.dump_hierarchy()
    root = etree.fromstring(xml.encode())
    nodes = root.xpath(
        f'//*[@resource-id="com.instagram.android:id/follow_list_username" and @text="{username}"]'
    )
    if nodes:
        row = nodes[0].getparent().getparent().getparent()
        if not row.xpath('.//*[@text="Follow"]'):
            print(f"  [!] Rate limited — stopping")
            return 'blocked'

    return True


def main():
    t = threading.Thread(target=run_server, daemon=True)
    t.start()
    print(f"[✓] Dashboard → http://localhost:6969")

    d = u2.connect(DEVICE)
    if '--continue' not in sys.argv:
        navigate_to_following_list(d)
    else:
        print("[~] --continue: skipping app reopen, using current screen")
    followers = load_followers()
    print(f"[✓] Loaded {len(followers)} followers")

    processed = set(json.loads(PROCESSED_FILE.read_text())) if PROCESSED_FILE.exists() else set()
    print(f"[~] {len(processed)} already processed — will skip")

    existing_unfollowed = 0
    if UNFOLLOW_CSV.exists():
        with open(UNFOLLOW_CSV) as f:
            existing_unfollowed = sum(1 for _ in f) - 1

    results = {}
    seen = set()
    no_new_count = 0
    last_unfollow_time = 0
    session_unfollowed = 0
    session_kept = 0

    if not UNFOLLOW_CSV.exists():
        with open(UNFOLLOW_CSV, 'w', newline='') as f:
            csv.writer(f).writerow(['username', 'timestamp'])

    push_event({'status': 'running', 'total_unfollowed': existing_unfollowed, 'total_processed': len(processed)})

    while True:
        visible = get_visible_usernames(d)
        new = [u for u in visible if u not in seen]

        if not new:
            no_new_count += 1
            if no_new_count >= 3:
                print("\n[✓] Reached end of following list.")
                push_event({'status': 'done'})
                break
            d.swipe(540, 1400, 540, 400, duration=0.16)
            time.sleep(0.6)
            continue

        no_new_count = 0

        for username in new:
            seen.add(username)

            if username in processed:
                continue

            push_event({
                'current_username': username,
                'current_stage': 'visiting',
                'current_ocr': None,
                'current_decision': None,
                'total_processed': len(processed),
                'total_unfollowed': existing_unfollowed + session_unfollowed,
                'total_kept': session_kept,
            })
            print(f"\n[@{username}]")

            if username in followers:
                print(f"  [♥] Follows back — keeping")
                session_kept += 1
                results[username] = {'action': 'kept', 'reason': 'follows_back', 'decision': 'KEEP'}
                processed.add(username)
                PROCESSED_FILE.write_text(json.dumps(list(processed)))
                push_event({
                    'current_stage': 'kept', 'current_decision': 'KEEP',
                    'total_kept': session_kept, 'total_processed': len(processed),
                    'feed_item': {'ts': datetime.now().strftime('%H:%M:%S'), 'username': username,
                                  'action': 'kept', 'reason': 'follows_back', 'ocr': ''}
                })
                continue

            if not visit_profile(d, username):
                print(f"  [!] Could not open profile — skipping")
                d.press("back")
                time.sleep(2)
                continue

            push_event({'current_stage': 'dump'})
            profile_text = dump_profile_text(d)
            print(f"  [DUMP] {profile_text[:80].replace(chr(10), ' ')}")

            d.press("back")

            push_event({'current_stage': 'llm', 'current_ocr': profile_text})
            print(f"  [LLM] Asking ollama...")
            decision = ask_ollama(username, profile_text)
            print(f"  [LLM] Decision: {decision}")

            if decision == 'UNFOLLOW':
                elapsed = time.time() - last_unfollow_time
                if elapsed < UNFOLLOW_RATE_LIMIT_SECS:
                    wait = round(UNFOLLOW_RATE_LIMIT_SECS - elapsed, 1)
                    print(f"  [⏳] Waiting {wait}s")
                    push_event({'current_stage': 'rate_limit', 'rate_limit_wait': wait})
                    time.sleep(wait)

                push_event({'current_stage': 'unfollowing', 'rate_limit_wait': 0})
                success = unfollow(d, username)
                last_unfollow_time = time.time()

                if success == 'blocked':
                    print(f"\n[!] Instagram rate-limited — stopping.")
                    RESULTS_FILE.write_text(json.dumps(results, indent=2))
                    push_event({'status': 'blocked', 'current_stage': 'blocked'})
                    return
                elif success:
                    session_unfollowed += 1
                    print(f"  [-] Unfollowed @{username}")
                    results[username] = {'action': 'unfollowed', 'decision': decision, 'profile': profile_text}
                    with open(UNFOLLOW_CSV, 'a', newline='') as f:
                        csv.writer(f).writerow([username, time.strftime('%Y-%m-%d %H:%M:%S')])
                    push_event({
                        'current_stage': 'unfollowed', 'current_decision': decision,
                        'total_unfollowed': existing_unfollowed + session_unfollowed,
                        'feed_item': {'ts': datetime.now().strftime('%H:%M:%S'), 'username': username,
                                      'action': 'unfollowed', 'ocr': profile_text}
                    })
                else:
                    print(f"  [~] Unfollow skipped for @{username}")
                    results[username] = {'action': 'unfollow_failed', 'decision': decision, 'profile': profile_text}
                    push_event({
                        'current_stage': 'unfollow_failed',
                        'feed_item': {'ts': datetime.now().strftime('%H:%M:%S'), 'username': username,
                                      'action': 'unfollow_failed', 'ocr': profile_text}
                    })
            else:
                session_kept += 1
                print(f"  [♥] Keeping @{username}")
                results[username] = {'action': 'kept', 'reason': 'llm_decision', 'decision': decision, 'profile': profile_text}
                push_event({
                    'current_stage': 'kept', 'current_decision': decision, 'total_kept': session_kept,
                    'feed_item': {'ts': datetime.now().strftime('%H:%M:%S'), 'username': username,
                                  'action': 'kept', 'reason': 'llm', 'ocr': profile_text}
                })

            RESULTS_FILE.write_text(json.dumps(results, indent=2))
            processed.add(username)
            PROCESSED_FILE.write_text(json.dumps(list(processed)))

        d.swipe(540, 1400, 540, 400, duration=0.4)
        time.sleep(1.5)

    RESULTS_FILE.write_text(json.dumps(results, indent=2))
    kept = sum(1 for v in results.values() if v['action'] == 'kept')
    unfollowed = sum(1 for v in results.values() if v['action'] == 'unfollowed')
    print(f"\n[✓] Done. Kept: {kept} | Unfollowed: {unfollowed} | Total: {len(results)}")


if __name__ == "__main__":
    main()

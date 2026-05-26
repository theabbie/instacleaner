import uiautomator2 as u2
import re
import json
import time
from pathlib import Path
from lxml import etree

DEVICE = 'emulator-5554'
FOLLOWERS_FILE = Path.home() / 'instacleaner_followers.json'


def navigate_to_followers(d):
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
        if i + 1 < len(texts) and texts[i+1].lower() == 'followers' and re.match(r'^[\d,.KMBkmb]+$', t):
            nodes = root.xpath(f'//*[@text="{t}"]')
            if nodes:
                bounds = nodes[0].attrib['bounds']
                nums = list(map(int, re.findall(r'\d+', bounds)))
                d.click((nums[0]+nums[2])//2, (nums[1]+nums[3])//2)
            break
    time.sleep(2)


def get_visible_usernames(d):
    xml = d.dump_hierarchy()
    return re.findall(
        r'text="([^"]+)" resource-id="com.instagram.android:id/follow_list_username"', xml
    )


def main():
    d = u2.connect(DEVICE)
    navigate_to_followers(d)

    usernames = set()
    no_new_count = 0

    while True:
        visible = get_visible_usernames(d)
        new = [u for u in visible if u not in usernames]

        print(f"Visible: {len(visible)} | New: {len(new)} | Total: {len(usernames)}")

        if not new:
            no_new_count += 1
            if no_new_count >= 3:
                print("No new users after 3 scrolls — reached end.")
                break
        else:
            no_new_count = 0
            usernames.update(new)

        d.swipe(540, 1400, 540, 400, duration=0.4)
        time.sleep(1.5)

    FOLLOWERS_FILE.write_text(json.dumps(list(usernames)))
    print(f"\n[✓] Saved {len(usernames)} followers → {FOLLOWERS_FILE}")


if __name__ == "__main__":
    main()

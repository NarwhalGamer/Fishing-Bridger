"""
Roblox Auto-Fisher
Keybinds:
  L = hover over bobber then press to mark position
  Close terminal to quit
"""

import numpy as np
import pyautogui
import keyboard
import time
import threading
import os
import io
import requests
from PIL import ImageGrab, Image

# Terminal colors
CYAN   = "\033[96m"
GREEN  = "\033[92m"
YELLOW = "\033[93m"
RED    = "\033[91m"
RESET  = "\033[0m"

# ── Config ────────────────────────────────────────────────────────────────────
SPLASH_RADIUS    = 60    # px radius for splash detection around marked pos
SPLASH_PIXELS    = 18    # min matching cyan pixels to trigger (raised to ignore rain)
CLICK_DELAY      = 0.5   # seconds after splash before catch click
RECAST_DELAY     = 0.5   # seconds between catch click and recast click
COOLDOWN         = 4.5   # seconds to ignore after a catch/recast
CAST_IGNORE      = 4.5   # seconds to ignore after marking bobber
FAILSAFE_TIMEOUT = 10.0  # seconds without red bobber before failsafe click
FAILSAFE_CHECK   = 4.0   # how often (seconds) to do the red bobber check

# Cyan splash detection
CYAN_MAX_R       = 100   # splash always has low red
CYAN_LEAD_SUM    = 55    # (G + B) - (2 * R) must be >= this
CYAN_MIN_GB      = 30    # floor: both G and B must be at least this

# Red bobber detection — bobber is vivid red, R dominates heavily
RED_MIN_LEAD = 55   # R must exceed both G and B by this much

# ── Debug screenshots (REMOVE WHEN WORKING) ──────────────────────────────────
DEBUG_SCREENSHOTS  = False
DEBUG_DIR          = r"D:\ClaudesCode\debug_screenshots"
BASELINE_INTERVAL  = 30.0   # save a baseline screenshot every N seconds

# ── Discord webhook ──────────────────────────────────────────────────────────
DISCORD_WEBHOOK    = "https://discord.com/api/webhooks/1490035330869624935/gR7bPg4_YQ3NocMKYlT-Y1OzWNTWRM-lQ5el-RciCpKz3ZJQZIVbG2QsIfUq9ZP7V25s"
DISCORD_INTERVAL   = 900    # seconds between screenshots (15 minutes)
# ─────────────────────────────────────────────────────────────────────────────

bobber_pos   = None
running      = True
ignore_until = 0
catch_tally  = 0
debug_count  = 0


def debug_save(tag, splash_img=None, full_img=None, extra=""):
    """Save debug screenshots with a tag and pixel stats."""
    if not DEBUG_SCREENSHOTS:
        return
    global debug_count
    debug_count += 1
    ts = time.strftime("%H%M%S")
    prefix = f"{ts}_{debug_count:04d}_{tag}"

    if splash_img is not None:
        path = os.path.join(DEBUG_DIR, f"{prefix}_splash.png")
        Image.fromarray(splash_img).save(path)

        # Save pixel stats
        r = splash_img[:, :, 0].astype(np.int16)
        g = splash_img[:, :, 1].astype(np.int16)
        b = splash_img[:, :, 2].astype(np.int16)
        lead = (g + b) - 2 * r
        cyan_mask = (lead >= CYAN_LEAD_SUM) & (g >= CYAN_MIN_GB) & (b >= CYAN_MIN_GB)
        cyan_count = int(np.sum(cyan_mask))
        max_lead = int(np.max(lead))
        avg_r = int(np.mean(r))
        avg_g = int(np.mean(g))
        avg_b = int(np.mean(b))

        stats_path = os.path.join(DEBUG_DIR, f"{prefix}_stats.txt")
        with open(stats_path, "w") as f:
            f.write(f"tag: {tag}\n")
            f.write(f"time: {ts}\n")
            f.write(f"bobber_pos: {bobber_pos}\n")
            f.write(f"cyan_pixels: {cyan_count}\n")
            f.write(f"max_lead_sum: {max_lead}\n")
            f.write(f"avg_rgb: ({avg_r}, {avg_g}, {avg_b})\n")
            f.write(f"CYAN_LEAD_SUM threshold: {CYAN_LEAD_SUM}\n")
            f.write(f"SPLASH_PIXELS threshold: {SPLASH_PIXELS}\n")
            if extra:
                f.write(f"notes: {extra}\n")

    if full_img is not None:
        path = os.path.join(DEBUG_DIR, f"{prefix}_full.png")
        Image.fromarray(full_img).save(path)


def grab_region(cx, cy, radius):
    region = (cx - radius, cy - radius, cx + radius, cy + radius)
    return np.array(ImageGrab.grab(bbox=region).convert("RGB"))


def grab_full_screen():
    return np.array(ImageGrab.grab().convert("RGB"))


def detect_cyan(pixels):
    r = pixels[:, :, 0].astype(np.int16)
    g = pixels[:, :, 1].astype(np.int16)
    b = pixels[:, :, 2].astype(np.int16)
    cyan_mask = (
        (r <= CYAN_MAX_R) &
        ((g + b) - 2 * r >= CYAN_LEAD_SUM) &
        (g >= CYAN_MIN_GB) &
        (b >= CYAN_MIN_GB)
    )
    count = int(np.sum(cyan_mask))
    if count > 0:
        print(f"{CYAN}[DEBUG] cyan px: {count}{RESET}   ", end="\r")
    return count >= SPLASH_PIXELS


def detect_red(pixels):
    r = pixels[:, :, 0].astype(np.int16)
    g = pixels[:, :, 1].astype(np.int16)
    b = pixels[:, :, 2].astype(np.int16)
    red_mask = (
        (r - g >= RED_MIN_LEAD) &
        (r - b >= RED_MIN_LEAD)
    )
    return int(np.sum(red_mask)) > 0


def mark_bobber():
    global bobber_pos, ignore_until
    x, y = pyautogui.position()
    bobber_pos   = (x, y)
    ignore_until = time.time() + CAST_IGNORE
    print(f"\n{YELLOW}[INFO] Bobber marked at {bobber_pos}{RESET}")


def watch_loop():
    global ignore_until, catch_tally
    splash_start     = None
    last_red_seen    = time.time()
    last_red_check   = 0
    last_check_print = time.time()
    last_baseline    = 0

    while running:
        now = time.time()

        if bobber_pos is None or now < ignore_until:
            splash_start     = None
            last_red_seen    = now
            last_red_check   = now
            last_check_print = now
            time.sleep(0.03)
            continue

        cx, cy = bobber_pos

        # ── Splash detection (every frame, small region = fast) ───────
        splash_img = grab_region(cx, cy, SPLASH_RADIUS)

        # Save baseline screenshot periodically
        if DEBUG_SCREENSHOTS and now - last_baseline >= BASELINE_INTERVAL:
            last_baseline = now
            debug_save("baseline", splash_img=splash_img)

        if detect_cyan(splash_img) and splash_start is None:
            splash_start = now
            print(f"\n{CYAN}[DETECT] Splash!{RESET}")
            debug_save("splash_detected", splash_img=splash_img)

        if splash_start is not None and now - splash_start >= CLICK_DELAY:
            pyautogui.click()
            time.sleep(RECAST_DELAY)
            pyautogui.click()
            catch_tally += 1
            print(f"\n{GREEN}[CATCH] Fish caught! Total: {catch_tally}{RESET}")
            debug_save("catch", splash_img=splash_img)
            splash_start = None
            ignore_until = now + COOLDOWN
            time.sleep(0.03)
            continue

        # ── Red bobber failsafe (every FAILSAFE_CHECK secs, full screen) ─
        if now - last_red_check >= FAILSAFE_CHECK:
            last_red_check = now
            red_region = grab_region(cx, cy, 300)

            if detect_red(red_region):
                last_red_seen = now
                if now - last_check_print >= 10.0:
                    print(f"\n{GREEN}[CHECK] Bobber visible{RESET}")
                    last_check_print = now
            elif now - last_red_seen >= FAILSAFE_TIMEOUT:
                print(f"\n{RED}[FAILSAFE] No bobber — re-casting{RESET}")
                debug_save("failsafe", splash_img=splash_img,
                           extra="No red detected in 300px region")
                pyautogui.click()
                last_red_seen    = now
                last_check_print = now
                ignore_until     = now + COOLDOWN
                splash_start     = None

        time.sleep(0.03)


def send_discord_screenshot():
    try:
        img = ImageGrab.grab()
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        buf.seek(0)
        msg = f"Auto-Fisher update — Total catches: {catch_tally}"
        requests.post(DISCORD_WEBHOOK, data={"content": msg},
                      files={"file": ("screenshot.png", buf, "image/png")},
                      timeout=10)
        print(f"\n{YELLOW}[DISCORD] Screenshot sent ({catch_tally} catches){RESET}")
    except Exception as e:
        print(f"\n{RED}[DISCORD] Failed to send: {e}{RESET}")


def discord_loop():
    """Send a full screenshot + catch count to Discord on start then every DISCORD_INTERVAL."""
    send_discord_screenshot()
    while running:
        time.sleep(DISCORD_INTERVAL)
        send_discord_screenshot()


def main():
    if DEBUG_SCREENSHOTS:
        os.makedirs(DEBUG_DIR, exist_ok=True)
        print(f"{RED}!! DEBUG MODE: saving screenshots to {DEBUG_DIR}{RESET}")
        print(f"{RED}!! Remember to set DEBUG_SCREENSHOTS = False when working!{RESET}\n")

    print("=" * 45)
    print("  Roblox Auto-Fisher")
    print("=" * 45)
    print("  L = hover over bobber and press to mark")
    print("  Close terminal to quit")
    print("=" * 45)
    print(f"\n{YELLOW}[INFO] Discord screenshots every {DISCORD_INTERVAL // 60:.0f} min{RESET}")
    print(f"{YELLOW}[INFO] Waiting for bobber (press L)…{RESET}")

    keyboard.add_hotkey("l", mark_bobber)
    threading.Thread(target=watch_loop, daemon=True).start()
    threading.Thread(target=discord_loop, daemon=True).start()
    keyboard.wait()


if __name__ == "__main__":
    main()

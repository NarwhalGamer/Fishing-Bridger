"""
Roblox Auto-Fisher (GUI Edition)
Keybinds:
  L   = hover over bobber then press to mark position
  ]   = pause / resume
"""

import tkinter as tk
from tkinter import scrolledtext
import threading
import time
import numpy as np
import pyautogui
import keyboard
import io
import requests
from PIL import ImageGrab

SPLASH_RADIUS    = 60
SPLASH_PIXELS    = 18
CLICK_DELAY      = 0.5
RECAST_DELAY     = 0.5
COOLDOWN         = 4.5
CAST_IGNORE      = 4.5
FAILSAFE_TIMEOUT = 10.0
FAILSAFE_CHECK   = 4.0

CYAN_MAX_R       = 100
CYAN_LEAD_SUM    = 55
CYAN_MIN_GB      = 30
RED_MIN_LEAD     = 55

DISCORD_WEBHOOK  = "https://discord.com/api/webhooks/1490035330869624935/gR7bPg4_YQ3NocMKYlT-Y1OzWNTWRM-lQ5el-RciCpKz3ZJQZIVbG2QsIfUq9ZP7V25s"
DISCORD_INTERVAL = 900

C_BG     = "#0f0f1a"
C_PANEL  = "#1a1a2e"
C_GREEN  = "#00e676"
C_RED    = "#ff1744"
C_CYAN   = "#00e5ff"
C_YELLOW = "#ffea00"
C_TEXT   = "#e0e0e0"
C_MUTED  = "#666680"

bobber_pos   = None
running      = True
paused       = False
ignore_until = 0.0
catch_tally  = 0


def grab_region(cx, cy, radius):
    box = (cx - radius, cy - radius, cx + radius, cy + radius)
    return np.array(ImageGrab.grab(bbox=box).convert("RGB"))


def detect_cyan(pixels):
    r = pixels[:, :, 0].astype(np.int16)
    g = pixels[:, :, 1].astype(np.int16)
    b = pixels[:, :, 2].astype(np.int16)
    mask = (
        (r <= CYAN_MAX_R) &
        ((g + b) - 2 * r >= CYAN_LEAD_SUM) &
        (g >= CYAN_MIN_GB) &
        (b >= CYAN_MIN_GB)
    )
    return int(np.sum(mask)) >= SPLASH_PIXELS


def detect_red(pixels):
    r = pixels[:, :, 0].astype(np.int16)
    g = pixels[:, :, 1].astype(np.int16)
    b = pixels[:, :, 2].astype(np.int16)
    mask = (r - g >= RED_MIN_LEAD) & (r - b >= RED_MIN_LEAD)
    return int(np.sum(mask)) > 0


def send_discord_screenshot(app):
    try:
        img = ImageGrab.grab()
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        buf.seek(0)
        requests.post(
            DISCORD_WEBHOOK,
            data={"content": f"Auto-Fisher update - Total catches: {catch_tally}"},
            files={"file": ("screenshot.png", buf, "image/png")},
            timeout=10,
        )
        app.log_msg(f"Discord screenshot sent ({catch_tally} catches)", C_YELLOW)
    except Exception as e:
        app.log_msg(f"Discord send failed: {e}", C_RED)


class AutoFisherApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("Auto Fisher")
        self.root.geometry("420x580")
        self.root.configure(bg=C_BG)
        self.root.resizable(False, False)
        self._build_ui()
        keyboard.add_hotkey("l", self._mark_bobber)
        keyboard.add_hotkey("]", self._toggle_pause)
        threading.Thread(target=self._watch_loop,   daemon=True).start()
        threading.Thread(target=self._discord_loop, daemon=True).start()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    def _build_ui(self):
        hdr = tk.Frame(self.root, bg=C_PANEL, pady=14)
        hdr.pack(fill=tk.X)
        tk.Label(hdr, text="ROBLOX AUTO-FISHER",
                 font=("Segoe UI", 14, "bold"), bg=C_PANEL, fg=C_TEXT).pack()

        sr = tk.Frame(self.root, bg=C_BG, pady=18)
        sr.pack()
        self._dot_canvas = tk.Canvas(sr, width=22, height=22, bg=C_BG, highlightthickness=0)
        self._dot_canvas.pack(side=tk.LEFT, padx=(0, 10))
        self._dot = self._dot_canvas.create_oval(1, 1, 21, 21, fill=C_GREEN, outline="")
        self._status_var = tk.StringVar(value="WATCHING")
        self._status_lbl = tk.Label(sr, textvariable=self._status_var,
                                     font=("Segoe UI", 13, "bold"), bg=C_BG, fg=C_GREEN)
        self._status_lbl.pack(side=tk.LEFT)

        info = tk.Frame(self.root, bg=C_PANEL, padx=20, pady=12)
        info.pack(fill=tk.X, padx=20)
        self._catch_lbl  = self._info_row(info, "Fish Caught", "0")
        self._bobber_lbl = self._info_row(info, "Bobber", "Not set - press L", fg=C_MUTED)

        self._pause_btn = tk.Button(
            self.root, text="PAUSE  [ ] ]",
            font=("Segoe UI", 11, "bold"),
            bg="#1a3a2a", fg=C_GREEN,
            activebackground="#254d38", activeforeground=C_GREEN,
            relief=tk.FLAT, bd=0, padx=30, pady=10,
            cursor="hand2", command=self._toggle_pause,
        )
        self._pause_btn.pack(pady=16)

        hints = tk.Frame(self.root, bg=C_PANEL, padx=20, pady=10)
        hints.pack(fill=tk.X, padx=20)
        for key, desc in [("L", "mark bobber position"), ("]", "pause / resume")]:
            row = tk.Frame(hints, bg=C_PANEL)
            row.pack(fill=tk.X, pady=1)
            tk.Label(row, text=key, font=("Consolas", 9, "bold"),
                     bg=C_PANEL, fg=C_CYAN).pack(side=tk.LEFT)
            tk.Label(row, text=f"  {desc}", font=("Segoe UI", 9),
                     bg=C_PANEL, fg=C_MUTED).pack(side=tk.LEFT)

        lw = tk.Frame(self.root, bg=C_BG)
        lw.pack(fill=tk.BOTH, expand=True, padx=20, pady=(14, 16))
        tk.Label(lw, text="Activity Log",
                 font=("Segoe UI", 8, "bold"), bg=C_BG, fg=C_MUTED).pack(anchor=tk.W)
        self._log = scrolledtext.ScrolledText(
            lw, height=9, font=("Consolas", 8),
            bg="#0a0a14", fg=C_TEXT, insertbackground=C_TEXT,
            relief=tk.FLAT, state=tk.DISABLED, wrap=tk.WORD,
        )
        self._log.pack(fill=tk.BOTH, expand=True)
        for tag, color in [("green", C_GREEN), ("red", C_RED),
                           ("cyan", C_CYAN), ("yellow", C_YELLOW), ("muted", C_MUTED)]:
            self._log.tag_config(tag, foreground=color)

    def _info_row(self, parent, label_text, default, fg=None):
        row = tk.Frame(parent, bg=C_PANEL)
        row.pack(fill=tk.X, pady=2)
        tk.Label(row, text=label_text + ":", font=("Segoe UI", 9),
                 bg=C_PANEL, fg=C_MUTED).pack(side=tk.LEFT)
        lbl = tk.Label(row, text=default, font=("Segoe UI", 9, "bold"),
                       bg=C_PANEL, fg=fg or C_TEXT)
        lbl.pack(side=tk.RIGHT)
        return lbl

    def log_msg(self, msg, color=None):
        tag = {C_GREEN: "green", C_RED: "red",
               C_CYAN: "cyan", C_YELLOW: "yellow"}.get(color, "muted")
        def _do():
            self._log.configure(state=tk.NORMAL)
            self._log.insert(tk.END, f"[{time.strftime('%H:%M:%S')}] {msg}\n", tag)
            self._log.see(tk.END)
            self._log.configure(state=tk.DISABLED)
        self.root.after(0, _do)

    def _set_status(self, text, color):
        def _do():
            self._status_var.set(text)
            self._status_lbl.configure(fg=color)
            self._dot_canvas.itemconfig(self._dot, fill=color)
        self.root.after(0, _do)

    def _mark_bobber(self):
        global bobber_pos, ignore_until
        if paused:
            return
        x, y = pyautogui.position()
        bobber_pos   = (x, y)
        ignore_until = time.time() + CAST_IGNORE
        self.root.after(0, lambda: self._bobber_lbl.configure(text=f"{x}, {y}", fg=C_TEXT))
        self.log_msg(f"Bobber marked at ({x}, {y})", C_CYAN)

    def _toggle_pause(self):
        global paused
        paused = not paused
        if paused:
            self._set_status("PAUSED", C_RED)
            self.root.after(0, lambda: self._pause_btn.configure(
                text="RESUME  [ ] ]", bg="#3a1a1a", fg=C_RED,
                activebackground="#4d2525", activeforeground=C_RED))
            self.log_msg("Paused", C_RED)
        else:
            self._set_status("WATCHING", C_GREEN)
            self.root.after(0, lambda: self._pause_btn.configure(
                text="PAUSE  [ ] ]", bg="#1a3a2a", fg=C_GREEN,
                activebackground="#254d38", activeforeground=C_GREEN))
            self.log_msg("Resumed", C_GREEN)

    def _watch_loop(self):
        global ignore_until, catch_tally
        splash_start   = None
        last_red_seen  = time.time()
        last_red_check = 0.0
        while running:
            now = time.time()
            if paused or bobber_pos is None or now < ignore_until:
                splash_start = None
                if not paused and bobber_pos is not None:
                    last_red_seen  = now
                    last_red_check = now
                time.sleep(0.03)
                continue
            cx, cy = bobber_pos
            splash_img = grab_region(cx, cy, SPLASH_RADIUS)
            if detect_cyan(splash_img) and splash_start is None:
                splash_start = now
                self._set_status("SPLASH!", C_CYAN)
                self.log_msg("Splash detected!", C_CYAN)
            if splash_start is not None and now - splash_start >= CLICK_DELAY:
                pyautogui.click()
                time.sleep(RECAST_DELAY)
                pyautogui.click()
                catch_tally += 1
                self.root.after(0, lambda n=catch_tally: self._catch_lbl.configure(text=str(n)))
                self.log_msg(f"Fish caught! Total: {catch_tally}", C_GREEN)
                self._set_status("WATCHING", C_GREEN)
                splash_start = None
                ignore_until = now + COOLDOWN
                time.sleep(0.03)
                continue
            if splash_start is None:
                self._set_status("WATCHING", C_GREEN)
            if now - last_red_check >= FAILSAFE_CHECK:
                last_red_check = now
                red_region = grab_region(cx, cy, 300)
                if detect_red(red_region):
                    last_red_seen = now
                elif now - last_red_seen >= FAILSAFE_TIMEOUT:
                    self.log_msg("No bobber detected - re-casting", C_YELLOW)
                    pyautogui.click()
                    last_red_seen = now
                    ignore_until  = now + COOLDOWN
                    splash_start  = None
            time.sleep(0.03)

    def _discord_loop(self):
        send_discord_screenshot(self)
        while running:
            time.sleep(DISCORD_INTERVAL)
            if not paused:
                send_discord_screenshot(self)

    def _on_close(self):
        global running
        running = False
        try:
            keyboard.unhook_all()
        except Exception:
            pass
        self.root.destroy()


def main():
    root = tk.Tk()
    AutoFisherApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()

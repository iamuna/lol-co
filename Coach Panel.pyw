"""Control panel for the League voice coach. Double-click to open."""
import queue
import subprocess
import sys
import threading
import tkinter as tk
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PYTHON = Path(sys.executable).with_name("python.exe")
BG, CARD, TEXT, DIM = "#14181f", "#1e2530", "#eef1f5", "#9aa5b4"
GREEN, RED, GOLD, OFF = "#2f9e5b", "#c8473f", "#d9a441", "#333c49"
STOP_GRACE_MS = 8000


class Panel:
    def __init__(self, root, extra_args=()):
        self.root, self.extra = root, list(extra_args)
        self.proc, self.lines, self.stopping, self.kill_job = None, queue.Queue(), False, None
        root.title("League Coach")
        root.configure(bg=BG)
        root.geometry("460x440")
        root.minsize(380, 320)
        root.protocol("WM_DELETE_WINDOW", self.close)

        self.status = tk.Label(root, bg=BG, fg=DIM, font=("Segoe UI Semibold", 15), anchor="w")
        self.status.pack(fill="x", padx=18, pady=(16, 10))
        row = tk.Frame(root, bg=BG)
        row.pack(fill="x", padx=18)
        self.start_btn = self.button(row, "Start", self.start)
        self.start_btn.pack(side="left", expand=True, fill="x", padx=(0, 6))
        self.stop_btn = self.button(row, "Stop", self.stop)
        self.stop_btn.pack(side="left", expand=True, fill="x", padx=(6, 0))
        self.review_btn = tk.Button(root, text="Open last review", command=self.open_review, bg=CARD, fg=TEXT,
                                    activebackground=OFF, activeforeground=TEXT, font=("Segoe UI", 10),
                                    relief="flat", bd=0, pady=6)
        self.review_btn.pack(fill="x", padx=18, pady=(10, 0))
        tk.Label(root, text="Activity", bg=BG, fg=DIM, font=("Segoe UI", 10), anchor="w").pack(
            fill="x", padx=18, pady=(16, 4))
        self.box = tk.Text(root, bg=CARD, fg=TEXT, font=("Segoe UI", 10), wrap="word", relief="flat",
                           padx=10, pady=8, state="disabled", height=8, spacing3=4)
        self.box.pack(fill="both", expand=True, padx=18, pady=(0, 18))
        self.show("Stopped", DIM)
        self.root.after(150, self.tick)

    @staticmethod
    def button(parent, text, command):
        return tk.Button(parent, text=text, command=command, font=("Segoe UI Semibold", 13), fg="white",
                         activeforeground="white", disabledforeground="#7c8796", relief="flat", bd=0, pady=9)

    def show(self, text, color):
        self.status.config(text=text, fg=color)
        running = self.proc is not None
        self.start_btn.config(state="disabled" if running else "normal", bg=OFF if running else GREEN)
        can_stop = running and not self.stopping
        self.stop_btn.config(state="normal" if can_stop else "disabled", bg=RED if can_stop else OFF)

    def open_review(self):
        reviews = sorted((ROOT / "games").glob("game_*.md"))
        if reviews:
            subprocess.Popen(["notepad.exe", str(reviews[-1])])
        else:
            self.write("No review yet. Finish a match with the coach running first.")

    def write(self, line):
        self.box.config(state="normal")
        self.box.insert("end", line + "\n")
        if int(self.box.index("end-1c").split(".")[0]) > 300:
            self.box.delete("1.0", "50.0")
        self.box.config(state="disabled")
        self.box.see("end")

    def start(self):
        if self.proc:
            return
        self.stopping = False
        try:
            self.proc = subprocess.Popen(
                [str(PYTHON), "-u", "-X", "utf8", "-m", "coach.main", "run", "--panel", *self.extra],
                cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace", creationflags=subprocess.CREATE_NO_WINDOW)
        except OSError as e:
            self.write(f"Could not start: {e}")
            self.show("Could not start", RED)
            return
        threading.Thread(target=self.read, args=(self.proc,), daemon=True).start()
        self.show("Starting", GOLD)

    def read(self, proc):
        for line in proc.stdout:
            self.lines.put(line.rstrip())
        proc.wait()
        self.lines.put(None)

    def stop(self):
        if not self.proc or self.stopping:
            return
        self.stopping = True
        self.show("Stopping", GOLD)
        try:
            self.proc.stdin.close()        # the coach shuts down when this pipe closes
        except OSError:
            pass
        self.kill_job = self.root.after(STOP_GRACE_MS, self.force)

    def force(self):
        self.kill_job = None
        if self.proc and self.proc.poll() is None:
            self.proc.kill()

    def tick(self):
        while not self.lines.empty():
            line = self.lines.get()
            if line is None:
                self.finished()
                continue
            if not line:
                continue
            self.write(line)
            if self.stopping:
                continue
            for text, label, color in (("Waiting for a League match", "Waiting for a match", GOLD),
                                       ("Game found", "Coaching your match", GREEN),
                                       ("Game over", "Reviewing your match", GOLD)):
                if text in line:
                    self.show(label, color)
        self.root.after(150, self.tick)

    def finished(self):
        code, wanted = self.proc.returncode, self.stopping
        self.proc, self.stopping = None, False
        if self.kill_job:
            self.root.after_cancel(self.kill_job)
            self.kill_job = None
        if wanted or code == 0:
            self.show("Stopped", DIM)
        else:
            self.show("Stopped by a problem, see below", RED)

    def close(self):
        if self.proc:
            proc = self.proc
            self.stop()
            self.root.withdraw()
            try:
                proc.wait(STOP_GRACE_MS / 1000)
            except subprocess.TimeoutExpired:
                proc.kill()
        self.root.destroy()


if __name__ == "__main__":
    window = tk.Tk()
    Panel(window, sys.argv[1:])
    window.mainloop()

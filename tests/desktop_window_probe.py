"""Drive the real desktop window, hidden, in its own process and report what it showed.

Used by tests/test_portable.py. A fresh process keeps each window's Tcl interpreter away from
the other GUI tests (a Tk created in a process after another one can fail to load its scripts).

    python desktop_window_probe.py <config.json> <scenario> <result.json>

scenario "die": the worker dies after the window says it is running (it sets stop first, as the
real Worker.run does); "wait": the worker runs until the window is closed.
"""
import json
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import messagebox

from academic_os import portable, runtime

config, scenario, output = Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3])
statuses, seen = [], {}
die = threading.Event()


def worker(self, stop):
    if scenario == "die":
        die.wait(30)
        stop.set()
        time.sleep(.5)
        raise PermissionError("synthetic export lock")
    stop.wait()


class RecordingVariable(tk.StringVar):
    def set(self, value):
        statuses.append(value)
        return super().set(value)


original_tk = tk.Tk


def factory():
    root = original_tk()
    root.withdraw()

    def buttons(widget):
        for child in widget.winfo_children():
            if child.winfo_class() == "TButton":
                yield child
            yield from buttons(child)

    def drive(attempt=0):
        controls = {button.cget("text"): button for button in buttons(root)}
        running = str(controls["打开工作台"].cget("state")) == "normal"
        if running and "runtime" not in seen:
            seen["runtime"] = json.loads((config.parent / "data" / "runtime.json").read_text(encoding="utf-8"))
            die.set()
        done = any("已停止" in status for status in statuses) if scenario == "die" else running
        if not done and attempt < 150:
            root.after(100, lambda: drive(attempt + 1))
            return
        controls["停止并退出"].invoke()

    root.after(300, drive)
    return root


runtime.Worker.run = worker
portable.webbrowser.open = lambda url: None
messagebox.showerror = lambda *args, **kwargs: statuses.append("showerror")
tk.StringVar = RecordingVariable
tk.Tk = factory
code = portable.launch_gui(config)
output.write_text(json.dumps({"code": code, "statuses": statuses, **seen}, ensure_ascii=False), encoding="utf-8")

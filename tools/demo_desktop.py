#!/usr/bin/env python3
"""Demo desktop for trying the agent on a virtual display."""

from __future__ import annotations

import json
import os
import tkinter as tk
from pathlib import Path


STATE_PATH = Path(__file__).resolve().parent.parent / "runtime" / "demo-state.json"


class DemoDesktop:
    def __init__(self) -> None:
        self.count = 0
        self.root = tk.Tk()
        self.root.title("Demo virtual PC")
        self.root.geometry("1280x800+0+0")
        self.root.configure(bg="#171b24")

        title = tk.Label(
            self.root,
            text="MUSE//CONTROL VIRTUAL PC",
            font=("DejaVu Sans", 34, "bold"),
            fg="white",
            bg="#171b24",
        )
        title.place(x=70, y=55)

        subtitle = tk.Label(
            self.root,
            text="This desktop runs in the development environment and is shown in the localhost page.",
            font=("DejaVu Sans", 17),
            fg="#c7cede",
            bg="#171b24",
        )
        subtitle.place(x=72, y=125)

        self.counter = tk.Label(
            self.root,
            text="Clicks received: 0",
            font=("DejaVu Sans", 26, "bold"),
            fg="#ffb066",
            bg="#171b24",
        )
        self.counter.place(x=72, y=210)

        self.button = tk.Button(
            self.root,
            text="CLICK ME FROM THE BROWSER",
            font=("DejaVu Sans", 18, "bold"),
            bg="#ff7a00",
            fg="#17110a",
            activebackground="#ff9a3d",
            command=self.clicked,
        )
        # Known coordinates for tests: centro approssimativo (300, 360).
        self.button.place(x=72, y=310, width=456, height=100)

        label = tk.Label(
            self.root,
            text="Keyboard test field:",
            font=("DejaVu Sans", 17),
            fg="white",
            bg="#171b24",
        )
        label.place(x=72, y=465)

        self.entry = tk.Entry(self.root, font=("DejaVu Sans", 20))
        self.entry.place(x=72, y=510, width=620, height=54)
        self.entry.bind("<KeyRelease>", lambda _event: self.save_state())

        self.status = tk.Label(
            self.root,
            text="Waiting for a click from the control page…",
            font=("DejaVu Sans", 17),
            fg="#48d597",
            bg="#171b24",
        )
        self.status.place(x=72, y=610)
        self.save_state()

    def clicked(self) -> None:
        self.count += 1
        self.counter.configure(text=f"Clicks received: {self.count}")
        self.status.configure(text="Click received correctly by the virtual desktop.")
        self.entry.focus_set()
        self.save_state()

    def save_state(self) -> None:
        STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        STATE_PATH.write_text(
            json.dumps(
                {
                    "count": self.count,
                    "entry": self.entry.get(),
                    "display": os.environ.get("DISPLAY", ""),
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

    def run(self) -> None:
        self.root.mainloop()


if __name__ == "__main__":
    DemoDesktop().run()

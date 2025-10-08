"""Retro-styled Tkinter UI for interacting with Agente_Perfilamiento."""

from __future__ import annotations

import os
import platform
import uuid
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

import tkinter as tk
from tkinter import StringVar

try:  # Pillow enables JPEG background loading
    from PIL import Image, ImageTk  # type: ignore
except ImportError:  # pragma: no cover - Pillow is optional
    Image = None  # type: ignore
    ImageTk = None  # type: ignore

from agente_perfilamiento.main import process_conversation
from agente_perfilamiento.domain.models.conversation_state import ConversationState
from agente_perfilamiento.domain.services.memory_service import MemoryService
from agente_perfilamiento.adapters.in_memory_repository import InMemoryMemoryRepository
from agente_perfilamiento.infrastructure.persistence.provider import set_memory_service
from agente_perfilamiento.infrastructure.config.settings import (
    ensure_data_directories,
    settings,
)
from agente_perfilamiento.infrastructure.logging.logger import configure_logging

# Path to retro background art bundled with the UI
UI_FOLDER = Path(__file__).resolve().parent
BACKGROUND_IMAGE_PATH = UI_FOLDER / "digital-companion-joi-blade-runner-2049-4k-8b4dy6fr3sg0vmpt.jpg"


def initialize_environment() -> None:
    """Prepare logging, folders, and short-term memory."""
    configure_logging(settings.log_level)
    ensure_data_directories()

    repo = InMemoryMemoryRepository()
    memory_service = MemoryService(
        repository=repo,
        ttl_seconds=settings.memory_ttl_seconds,
        max_items_per_agent=settings.memory_max_items_per_agent,
        window_limit=settings.memory_window_limit,
    )
    set_memory_service(memory_service)


class RetroChatWindow:
    """Lightweight retro chat surface with comic-style bubbles."""

    intro_message: str = (
        "Bienvenido a itti Academy. Escribe tu mensaje y presiona Enter o Send."
    )

    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("Agente Perfilamiento - Retro Demo")
        self.root.geometry("960x720")
        self.root.minsize(820, 600)

        self.font_body = ("Consolas", 16)
        self.font_small = ("Consolas", 12)

        self.user_id_var = StringVar(value="cli_user")
        self.input_var = StringVar()

        self.conversation_id = str(uuid.uuid4())
        self.current_state: Optional[ConversationState] = None

        self.display_messages: List[Tuple[str, str]] = []
        self.canvas_width = 800
        self.bg_image_source: Optional["Image.Image"] = None  # type: ignore[name-defined]
        self.bg_image_runtime: Optional["ImageTk.PhotoImage"] = None  # type: ignore[name-defined]
        self.bg_image_id: Optional[int] = None

        self._build_ui()
        self._load_background_image()
        self._add_intro_message()

    # ------------------------------------------------------------------ UI build
    def _build_ui(self) -> None:
        theme_bg = "#050505"
        accent = "#00ff7f"
        self.root.configure(bg=theme_bg)

        # Canvas + scrollbar for conversation bubbles
        canvas_container = tk.Frame(self.root, bg=theme_bg, highlightthickness=0)
        canvas_container.pack(fill=tk.BOTH, expand=True, padx=16, pady=(16, 8))

        self.canvas = tk.Canvas(
            canvas_container,
            bg=theme_bg,
            highlightthickness=0,
            bd=0,
        )
        self.canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        scrollbar = tk.Scrollbar(
            canvas_container,
            orient=tk.VERTICAL,
            command=self.canvas.yview,
            bg=theme_bg,
        )
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        self.canvas.configure(yscrollcommand=scrollbar.set)

        # Entry bar
        control_frame = tk.Frame(self.root, bg=theme_bg, highlightthickness=0)
        control_frame.pack(fill=tk.X, padx=16, pady=(0, 16))

        user_label = tk.Label(
            control_frame,
            text="User ID",
            fg=accent,
            bg=theme_bg,
            font=self.font_small,
        )
        user_label.pack(side=tk.LEFT, padx=(0, 6))

        self.user_entry = tk.Entry(
            control_frame,
            textvariable=self.user_id_var,
            font=self.font_small,
            fg=accent,
            bg="#131313",
            insertbackground=accent,
            relief=tk.FLAT,
            width=18,
        )
        self.user_entry.pack(side=tk.LEFT, padx=(0, 12))

        self.input_entry = tk.Entry(
            control_frame,
            textvariable=self.input_var,
            font=self.font_body,
            fg="#f8f8f8",
            bg="#1b1b1b",
            insertbackground=accent,
            relief=tk.FLAT,
        )
        self.input_entry.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(0, 12))
        self.input_entry.bind("<Return>", self._on_send)

        self.send_button = tk.Button(
            control_frame,
            text="SEND",
            font=self.font_body,
            fg="#1b1b1b",
            bg="#f9ed69",
            activebackground="#ffe74c",
            activeforeground="#1b1b1b",
            relief=tk.FLAT,
            command=self._on_send,
            width=9,
            cursor="hand2",
        )
        self.send_button.pack(side=tk.LEFT)

        # Mouse wheel scrolling
        self.canvas.bind("<Configure>", self._on_canvas_configure)
        if platform.system() == "Darwin":  # macOS uses different delta
            self.canvas.bind_all("<MouseWheel>", self._on_mousewheel_osx)
        else:
            self.canvas.bind_all("<MouseWheel>", self._on_mousewheel)

    # ------------------------------------------------------------- Background
    def _load_background_image(self) -> None:
        if Image is None or ImageTk is None:  # Pillow missing
            return

        if not BACKGROUND_IMAGE_PATH.exists():
            return

        try:
            self.bg_image_source = Image.open(BACKGROUND_IMAGE_PATH)
        except Exception:
            self.bg_image_source = None
            return

        width = max(self.canvas.winfo_width(), 800)
        height = max(self.canvas.winfo_height(), 600)
        self._apply_background_image(width, height)

    def _apply_background_image(self, width: int, height: int) -> None:
        if self.bg_image_source is None or ImageTk is None:
            return

        resized = self.bg_image_source.resize((width, height), Image.LANCZOS)
        self.bg_image_runtime = ImageTk.PhotoImage(resized)

        if self.bg_image_id is None:
            self.bg_image_id = self.canvas.create_image(
                0,
                0,
                image=self.bg_image_runtime,
                anchor="nw",
                tags=("background",),
            )
        else:
            self.canvas.itemconfigure(self.bg_image_id, image=self.bg_image_runtime)
        self.canvas.tag_lower(self.bg_image_id)

    # --------------------------------------------------------------- Rendering
    def _add_intro_message(self) -> None:
        self.display_messages = [("system", self.intro_message)]
        self._render_messages(scroll_to_bottom=False)

    def _render_messages(self, scroll_to_bottom: bool = True) -> None:
        self.canvas.delete("bubble")

        y = 60
        padding = 16
        gap = 28
        canvas_width = max(self.canvas_width, 760)
        max_text_width = int(canvas_width * 0.55)

        for role, content in self.display_messages:
            if not content:
                continue

            role_lower = role.lower()
            bubble_fill = "#ffffff"
            outline = "#161616"
            text_color = "#1b1b1b"
            font = self.font_body
            anchor = "left"

            if role_lower == "assistant":
                x_offset = 40
                bubble_fill = "#ffffff"
                outline = "#3f3f3f"
                text_color = "#1c1c1c"
            elif role_lower == "user":
                bubble_fill = "#fffbf0"
                outline = "#ddba4b"
                text_color = "#352907"
                anchor = "right"
            else:  # system / narrator
                bubble_fill = "#e0ffe5"
                outline = "#18b279"
                text_color = "#0f402a"
                font = self.font_small

            text_id = self.canvas.create_text(
                0,
                y,
                anchor="nw",
                text=content,
                width=max_text_width,
                font=font,
                fill=text_color,
                tags=("bubble", "bubble-text"),
            )
            bbox = self.canvas.bbox(text_id)
            if not bbox:
                continue

            bubble_width = bbox[2] - bbox[0]
            bubble_height = bbox[3] - bbox[1]

            if anchor == "right":
                x_offset = canvas_width - bubble_width - (padding * 2) - 40
            elif role_lower == "system":
                x_offset = (canvas_width - bubble_width) // 2 - padding
            else:
                x_offset = 40

            self.canvas.move(text_id, x_offset + padding, 0)

            rect_id = self.canvas.create_rectangle(
                x_offset,
                y - padding,
                x_offset + bubble_width + padding * 2,
                y + bubble_height + padding,
                fill=bubble_fill,
                outline=outline,
                width=2,
                tags=("bubble", "bubble-rect"),
            )
            self.canvas.tag_lower(rect_id, text_id)

            y += bubble_height + padding * 2 + gap

        self.canvas.configure(scrollregion=(0, 0, canvas_width, y + gap))
        if scroll_to_bottom:
            self.canvas.after(10, lambda: self.canvas.yview_moveto(1.0))

    def _update_from_state(self, messages: Sequence[dict]) -> None:
        normalized: List[Tuple[str, str]] = []
        if self.display_messages and self.display_messages[0][0] == "system":
            normalized.append(self.display_messages[0])

        for msg in messages:
            role = msg.get("role")
            content = msg.get("content", "")
            if not role or not content:
                continue
            normalized.append((role, content))

        self.display_messages = normalized or self.display_messages
        self._render_messages()

    # --------------------------------------------------------------- Handlers
    def _on_canvas_configure(self, event: tk.Event) -> None:  # type: ignore[type-arg]
        self.canvas_width = event.width
        if self.bg_image_source is not None:
            self._apply_background_image(event.width, event.height)
        self._render_messages(scroll_to_bottom=False)

    def _on_mousewheel(self, event: tk.Event) -> None:  # type: ignore[type-arg]
        self.canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")

    def _on_mousewheel_osx(self, event: tk.Event) -> None:  # pragma: no cover - mac only
        self.canvas.yview_scroll(int(-1 * event.delta), "units")

    def _on_send(self, event: tk.Event | None = None) -> None:
        user_input = self.input_var.get().strip()
        if not user_input:
            return

        user_id = self.user_id_var.get().strip() or "cli_user"
        self.input_var.set("")
        self.send_button.configure(state=tk.DISABLED)

        try:
            result = process_conversation(
                user_id=user_id,
                user_input=user_input,
                conversation_id=self.conversation_id,
                existing_state=self.current_state,
            )
        except Exception as exc:  # pragma: no cover - UI feedback path
            self.display_messages.append(("system", f"Error: {exc}"))
            self._render_messages()
            self.send_button.configure(state=tk.NORMAL)
            return

        self.conversation_id = result.get("id_conversacion", self.conversation_id)
        self.current_state = result
        messages = result.get("mensajes_previos", []) or []
        self._update_from_state(messages)
        self.send_button.configure(state=tk.NORMAL)


def run_ui() -> None:
    """Launch the retro demo UI."""
    initialize_environment()

    root = tk.Tk()
    RetroChatWindow(root)
    root.mainloop()


if __name__ == "__main__":
    run_ui()

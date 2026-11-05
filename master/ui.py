"""Antarmuka desktop (Tkinter) untuk Giga MasterCam.

Tampilan: header dengan PIN + URL, grid 8 kamera, dan status bar. Klik tile
untuk memilih kamera mana yang dikirim ke virtual camera.
"""

from __future__ import annotations

import io
import webbrowser

import tkinter as tk

from PIL import Image, ImageOps, ImageTk

from .config import APP_NAME, VERSION, ZOOM_STEP
from .frames import zoom_crop

BG = "#0b0f14"
PANEL = "#141b23"
LINE = "#26313d"
TEXT = "#e8eef6"
MUTED = "#8b9caf"
ACCENT = "#33d17a"
VCAM_COLOR = "#4da3ff"
WARN = "#f6c445"
DANGER = "#ff6b6b"

TILE_W = 300
TILE_H = 169
REFRESH_MS = 110


def _decode_preview(jpeg: bytes, size: tuple[int, int], zoom: float = 1.0):
    try:
        with Image.open(io.BytesIO(jpeg)) as image:
            factor = max(1.0, float(zoom))
            image.draft("RGB", (int(size[0] * factor), int(size[1] * factor)))
            image = zoom_crop(image.convert("RGB"), zoom)
            return ImageOps.pad(image, size, color=(0, 0, 0), method=Image.BILINEAR)
    except Exception:
        return None


class CameraTile:
    """Satu kotak kamera di grid."""

    def __init__(self, parent: tk.Widget, index: int, on_select) -> None:
        self.index = index
        self.version = -1
        self.zoom = 1.0
        self.photo = None

        self.frame = tk.Frame(
            parent, bg=PANEL, highlightthickness=2, highlightbackground=LINE, bd=0
        )
        self.canvas = tk.Canvas(
            self.frame, width=TILE_W, height=TILE_H, bg="#05070a", highlightthickness=0
        )
        self.canvas.pack()
        self.image_id = self.canvas.create_image(TILE_W // 2, TILE_H // 2, anchor="center")
        self.placeholder = self.canvas.create_text(
            TILE_W // 2,
            TILE_H // 2,
            text=f"Slot {index + 1}\nmenunggu HP",
            fill=MUTED,
            font=("Segoe UI", 11),
            justify="center",
        )

        footer = tk.Frame(self.frame, bg=PANEL)
        footer.pack(fill="x", padx=9, pady=(5, 7))
        self.name_label = tk.Label(
            footer, text=f"Slot {index + 1}", bg=PANEL, fg=TEXT,
            font=("Segoe UI", 9, "bold"), anchor="w",
        )
        self.name_label.pack(side="left")
        self.stat_label = tk.Label(
            footer, text="kosong", bg=PANEL, fg=MUTED, font=("Segoe UI", 8), anchor="e"
        )
        self.stat_label.pack(side="right")

        for widget in (self.frame, self.canvas, self.name_label, self.stat_label):
            widget.bind("<Button-1>", self._click(on_select))
            try:
                widget.configure(cursor="hand2")
            except tk.TclError:
                pass

    def _click(self, on_select):
        def handler(_event=None):
            on_select(self.index)
        return handler

    def update(self, hub, camera: dict | None, selected: bool, is_source: bool,
               zoom: float = 1.0) -> None:
        border = LINE
        if selected:
            border = VCAM_COLOR if is_source else ACCENT
        self.frame.configure(highlightbackground=border)

        if camera is None:
            self.canvas.itemconfigure(
                self.image_id, image=""
            )
            self.canvas.itemconfigure(
                self.placeholder, text=f"Slot {self.index + 1}\nmenunggu HP", fill=MUTED
            )
            self.name_label.configure(text=f"Slot {self.index + 1}", fg=TEXT)
            self.stat_label.configure(text="kosong", fg=MUTED)
            self.photo = None
            self.version = -1
            return

        version = int(camera.get("version", 0))
        if camera.get("hasVideo") and (version != self.version or zoom != self.zoom):
            jpeg, _ = hub.latest_frame(self.index)
            if jpeg:
                image = _decode_preview(jpeg, (TILE_W, TILE_H), zoom)
                if image is not None:
                    self.photo = ImageTk.PhotoImage(image)
                    self.canvas.itemconfigure(self.image_id, image=self.photo)
                    self.canvas.itemconfigure(self.placeholder, text="")
                    self.version = version
                    self.zoom = zoom

        name = camera.get("name") or f"HP {self.index + 1}"
        marker = "  ● VC" if is_source else ""
        self.name_label.configure(text=name[:22] + marker, fg=VCAM_COLOR if is_source else TEXT)

        if camera.get("stalled"):
            stats = "menunggu video…"
            color = WARN
        elif camera.get("hasVideo"):
            stats = f"{camera['width']}×{camera['height']} · {camera['fps']:g} fps"
            color = ACCENT
        else:
            stats = "menyiapkan…"
            color = MUTED
        self.stat_label.configure(text=stats, fg=color)


class MasterWindow:
    def __init__(self, hub, server, vcam, on_close=None) -> None:
        self.hub = hub
        self.server = server
        self.vcam = vcam
        self.on_close = on_close
        self._closing = False

        self.root = tk.Tk()
        self.root.title(f"{APP_NAME} {VERSION}")
        self.root.configure(bg=BG)
        self.root.geometry("1300x740")
        self.root.minsize(980, 600)
        self.root.protocol("WM_DELETE_WINDOW", self.close)

        self._build()
        for slot in range(min(self.hub.max_cameras, 9)):
            self.root.bind(str(slot + 1), lambda _e, s=slot: self.select_slot(s))
        for key in ("<plus>", "<equal>", "<KP_Add>"):
            self.root.bind(key, lambda _e: self.zoom_in())
        for key in ("<minus>", "<KP_Subtract>"):
            self.root.bind(key, lambda _e: self.zoom_out())
        self.root.bind("0", lambda _e: self.reset_zoom())
        self._tick()

    # ------------------------------------------------------------------ build
    def _build(self) -> None:
        header = tk.Frame(self.root, bg=BG)
        header.pack(fill="x", padx=16, pady=(14, 6))

        left = tk.Frame(header, bg=BG)
        left.pack(side="left", anchor="w")
        tk.Label(
            left, text=APP_NAME, bg=BG, fg=TEXT, font=("Segoe UI", 17, "bold")
        ).pack(anchor="w")
        self.url_label = tk.Label(
            left, text="menyiapkan…", bg=BG, fg=MUTED, font=("Consolas", 10)
        )
        self.url_label.pack(anchor="w", pady=(3, 0))

        right = tk.Frame(header, bg=BG)
        right.pack(side="right")

        pin_box = tk.Frame(right, bg=PANEL, highlightthickness=1, highlightbackground=LINE)
        pin_box.pack(side="left", padx=(0, 10))
        tk.Label(
            pin_box, text="PIN", bg=PANEL, fg=MUTED, font=("Segoe UI", 8)
        ).pack(side="left", padx=(12, 6), pady=10)
        self.pin_label = tk.Label(
            pin_box, text="------", bg=PANEL, fg=ACCENT, font=("Consolas", 20, "bold")
        )
        self.pin_label.pack(side="left", padx=(0, 14), pady=2)

        self._button(right, "Buka halaman HP", self._open_page)
        self._button(right, "Salin URL", self._copy_url)
        self._button(right, "PIN baru", self._new_pin)
        self._button(right, "Cermin", self._toggle_mirror)
        self._button(right, "Zoom −", self.zoom_out)
        self.zoom_label = tk.Label(
            right, text="1×", bg=BG, fg=TEXT, font=("Segoe UI", 9, "bold"), width=5
        )
        self.zoom_label.pack(side="left")
        self._button(right, "Zoom +", self.zoom_in)

        grid = tk.Frame(self.root, bg=BG)
        grid.pack(fill="both", expand=True, padx=10, pady=4)

        self.tiles: list[CameraTile] = []
        columns = 4
        for index in range(self.hub.max_cameras):
            tile = CameraTile(grid, index, self.select_slot)
            tile.frame.grid(
                row=index // columns, column=index % columns, padx=6, pady=6, sticky="n"
            )
            self.tiles.append(tile)
        for column in range(columns):
            grid.grid_columnconfigure(column, weight=1)

        footer = tk.Frame(self.root, bg=BG)
        footer.pack(fill="x", padx=18, pady=(4, 14))
        self.vcam_label = tk.Label(
            footer, text="", bg=BG, fg=MUTED, font=("Segoe UI", 9), anchor="w",
            justify="left", wraplength=1240,
        )
        self.vcam_label.pack(fill="x")
        self.status_label = tk.Label(
            footer, text="", bg=BG, fg=MUTED, font=("Segoe UI", 9), anchor="w"
        )
        self.status_label.pack(fill="x", pady=(3, 0))
        self.hint_label = tk.Label(
            footer,
            text="Klik tile untuk memilih kamera yang dikirim ke virtual camera · "
                 "1-8 pilih cepat · +/− zoom, 0 normal",
            bg=BG,
            fg="#5b6a7a",
            font=("Segoe UI", 8),
            anchor="w",
        )
        self.hint_label.pack(fill="x", pady=(3, 0))

    def _button(self, parent: tk.Widget, text: str, command) -> None:
        tk.Button(
            parent,
            text=text,
            command=command,
            bg=PANEL,
            fg=TEXT,
            activebackground=LINE,
            activeforeground=TEXT,
            relief="flat",
            bd=0,
            padx=12,
            pady=9,
            font=("Segoe UI", 9),
            cursor="hand2",
        ).pack(side="left", padx=3)

    # ----------------------------------------------------------------- aksi
    def select_slot(self, slot: int) -> None:
        if self.hub.camera(slot) is None:
            self.hub.log(f"Slot {slot + 1} belum ada HP yang tersambung")
            return
        self.hub.set_active_slot(slot)

    def _open_page(self) -> None:
        webbrowser.open(self.server.urls()["app"])

    def _copy_url(self) -> None:
        url = self.server.urls()["app"]
        self.root.clipboard_clear()
        self.root.clipboard_append(url)
        self.hub.log("URL disalin ke clipboard")

    def _new_pin(self) -> None:
        self.hub.new_pin()

    def _toggle_mirror(self) -> None:
        self.hub.set_mirror(not self.hub.mirror)
        self.hub.log("Cermin " + ("aktif" if self.hub.mirror else "mati"))

    def zoom_in(self) -> None:
        self.hub.log(f"Zoom {self.hub.zoom_by(ZOOM_STEP):g}× — perbesar")

    def zoom_out(self) -> None:
        self.hub.log(f"Zoom {self.hub.zoom_by(-ZOOM_STEP):g}× — perkecil")

    def reset_zoom(self) -> None:
        self.hub.log(f"Zoom {self.hub.set_zoom(1.0):g}× — normal")

    # ------------------------------------------------------------------ loop
    def _tick(self) -> None:
        if self._closing:
            return
        try:
            snapshot = self.hub.snapshot()
            urls = self.server.urls()
            self.pin_label.configure(text=snapshot["pin"])
            zoom = snapshot.get("zoom", 1.0)
            self.zoom_label.configure(text=f"{zoom:g}×")
            self.url_label.configure(
                text=(
                    f"{urls['app']}   ·   {snapshot['connectedCount']}/{snapshot['maxCameras']} "
                    f"kamera tersambung"
                )
            )

            status = self.vcam.status()
            active = snapshot["activeSlot"]
            source_ok = bool(status.get("available"))

            for tile in self.tiles:
                index = tile.index
                camera = snapshot["slots"][index] if index < len(snapshot["slots"]) else None
                tile.update(
                    self.hub,
                    camera,
                    selected=(index == active),
                    is_source=source_ok and index == status.get("sourceSlot"),
                    zoom=zoom,
                )

            if status.get("available"):
                source = status.get("sourceSlot")
                base = (
                    f"Virtual camera menulis frame · {status['size']} · "
                    f"{status['fps']:g} fps · sumber: "
                    f"slot {source + 1 if isinstance(source, int) else '-'}"
                )
                if status.get("driverInstalled", True):
                    self.vcam_label.configure(
                        text=base + " · pilih 'OBS Virtual Camera' di Zoom/Teams/Chrome",
                        fg=ACCENT,
                    )
                elif status.get("obsInstalled"):
                    self.vcam_label.configure(
                        text=base
                        + " · OBS terpasang tapi 'OBS Virtual Camera' belum aktif: buka OBS, "
                        "klik 'Start Virtual Camera' sekali, lalu tutup OBS.",
                        fg=WARN,
                    )
                else:
                    self.vcam_label.configure(
                        text=base
                        + " · DRIVER OBS Virtual Camera tidak terdeteksi: pasang OBS Studio "
                        "(gratis), klik 'Start Virtual Camera' sekali, lalu tutup OBS.",
                        fg=WARN,
                    )
            elif not status.get("enabled"):
                self.vcam_label.configure(text="Virtual camera dimatikan (--no-vcam)", fg=MUTED)
            else:
                hint = status.get("driverHint") or ""
                self.vcam_label.configure(
                    text=f"Virtual camera belum aktif · {status.get('error') or '-'}"
                         + (f" · {hint}" if hint else ""),
                    fg=WARN,
                )

            mirror = "aktif" if snapshot.get("mirror") else "mati"
            messages = snapshot.get("messages") or []
            last = messages[0]["text"] if messages else ""
            self.status_label.configure(
                text=(
                    f"{snapshot['uploadKbps']:g} kbps masuk · cermin {mirror} · "
                    f"{snapshot['freeSlots'] and len(snapshot['freeSlots']) or 0} slot kosong"
                    + (f"   —   {last}" if last else "")
                )
            )
        except tk.TclError:
            return
        self.root.after(REFRESH_MS, self._tick)

    # ----------------------------------------------------------------- tutup
    def close(self) -> None:
        if self._closing:
            return
        self._closing = True
        if self.on_close is not None:
            try:
                self.on_close()
            except Exception:
                pass
        self.root.destroy()

    def run(self) -> None:
        self.root.mainloop()


def run_ui(hub, server, vcam, on_close=None) -> None:
    MasterWindow(hub, server, vcam, on_close=on_close).run()

"""Animated creature widget that fetches downloaded files and shelves them."""

from __future__ import annotations

import math
from collections import deque

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QApplication, QSizePolicy, QWidget


_SHELF_PALETTE = (
    QColor("#f59e0b"),  # RAW amber
    QColor("#38bdf8"),  # JPEG sky blue
    QColor("#34d399"),  # emerald
    QColor("#a78bfa"),  # violet
    QColor("#fb7185"),  # rose
    QColor("#60a5fa"),  # blue
)


class SyncCreatureWidget(QWidget):
    """Compact animated scene showing a little creature grabbing files and shelving them."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        app_pt = QApplication.font().pointSizeF()
        self._caption_pt = max(8.0, (app_pt if app_pt > 0 else 10.0) * 0.82)
        caption_fm = QFontMetrics(QFont("Segoe UI", int(round(self._caption_pt))))
        target_h = max(80, caption_fm.height() * 2 + 52)
        self.setMinimumHeight(target_h)
        self.setMaximumHeight(target_h + 16)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        self._state = "idle"  # idle | paused | to_cloud | grabbing | to_shelf | shelving | celebrating
        self._pos_t = 0.55  # normalized horizontal position: 0.0 (cloud) -> 1.0 (bookshelf)
        self._facing = 1  # 1 right, -1 left
        self._tick = 0
        self._state_ticks = 0
        self._is_syncing = False
        self._is_paused = False

        self._current_album = ""
        self._carrying_role = ""
        self._active_role = "raw"
        self._shelved_items: list[QColor] = []
        self._total_shelved = 0
        self._pending_deliveries: deque[tuple[str, str]] = deque(maxlen=2)
        self._pop_label = ""
        self._pop_ticks = 0
        self._speed_factor = 1.0
        self._drop_kind = ""  # "" | "energy" | "chill"
        self._drop_ticks = 0
        self._drop_max_ticks = 26
        self._scan_dir = -1
        self._scan_label = ""

        self._timer = QTimer(self)
        self._timer.setInterval(30)
        self._timer.timeout.connect(self._on_tick)
        self._timer.start()

    # ---- Public State Hooks ----

    def trigger_speed_boost(self, mbps: float = 0.0) -> None:
        """Drop an energy drink onto the creature when download speed cap increases."""
        self.set_speed_limit_mbps(mbps)
        self._drop_kind = "energy"
        self._drop_ticks = self._drop_max_ticks
        self.update()

    def trigger_speed_chill(self, mbps: float = 0.0) -> None:
        """Drop a cozy chill teacup onto the creature when slowing down."""
        self.set_speed_limit_mbps(mbps)
        self._drop_kind = "chill"
        self._drop_ticks = self._drop_max_ticks
        self.update()

    def set_speed_limit_mbps(self, mbps: float) -> None:
        """Scale the creature's running cadence to reflect the network speed cap."""
        if mbps <= 0.0:
            self._speed_factor = 1.25
        elif mbps <= 15.0:
            self._speed_factor = 0.55
        elif mbps <= 60.0:
            self._speed_factor = 0.85
        elif mbps <= 200.0:
            self._speed_factor = 1.05
        else:
            self._speed_factor = 1.25

    def start_scanning(self, label: str = "Scanning Lightroom library...") -> None:
        """Have the fox pace slowly back and forth holding a magnifying glass."""
        self._scan_label = label
        if not self._is_syncing and not self._is_paused:
            self._set_state("scanning")

    def stop_scanning(self) -> None:
        """Return from scouting to idle when a non-sync scan finishes."""
        self._scan_label = ""
        if self._state == "scanning":
            self._set_state("idle")

    def start_sync(self) -> None:
        """Reset run state when a new sync starts."""
        self._scan_label = ""
        self._is_syncing = True
        self._is_paused = False
        self._pending_deliveries.clear()
        self._pop_label = ""
        self._pop_ticks = 0
        self._set_state("to_cloud")

    def notify_downloading(self, role: str, album_name: str) -> None:
        """Called when a worker starts pulling a file from Lightroom Cloud."""
        self._active_role = role or "raw"
        if album_name:
            self._current_album = album_name
        if self._state in {"idle", "celebrating"} and not self._is_paused:
            self._set_state("to_cloud")

    def notify_item_downloaded(self, role: str, album_name: str) -> None:
        """Called when a full file finishes downloading and is ready to be shelved."""
        if album_name:
            self._current_album = album_name
        self._total_shelved += 1
        color = self._color_for_role(role)
        self._shelved_items.append(color)
        if len(self._shelved_items) > 18:
            self._shelved_items = self._shelved_items[-18:]

        if self._state in {"to_shelf", "shelving"}:
            self._pending_deliveries.append((role, album_name))
            return

        self._carrying_role = role
        self._set_state("to_shelf")

    def set_paused(self, paused: bool) -> None:
        """Freeze movement with a sleeping bubble while downloads are paused."""
        self._is_paused = paused
        if paused:
            self._set_state("paused")
        elif self._is_syncing:
            if self._pending_deliveries:
                role, album = self._pending_deliveries.popleft()
                if album:
                    self._current_album = album
                self._carrying_role = role
                self._set_state("to_shelf")
            else:
                self._set_state("to_cloud")
        else:
            self._set_state("idle")

    def finish_sync(self, *, cancelled: bool = False) -> None:
        """Transition cleanly when sync stops or completes."""
        self._is_syncing = False
        self._is_paused = False
        self._pending_deliveries.clear()
        self._carrying_role = ""
        if not cancelled and self._total_shelved > 0:
            self._set_state("celebrating")
        else:
            self._set_state("idle")

    def reset_idle(self) -> None:
        """Clear shelf counters back to initial idle state."""
        self._is_syncing = False
        self._is_paused = False
        self._pending_deliveries.clear()
        self._shelved_items.clear()
        self._total_shelved = 0
        self._current_album = ""
        self._carrying_role = ""
        self._pop_label = ""
        self._pop_ticks = 0
        self._set_state("idle")

    # ---- Animation Loop ----

    def _set_state(self, new_state: str) -> None:
        self._state = new_state
        self._state_ticks = 0
        if new_state == "to_cloud":
            self._facing = -1
        elif new_state == "to_shelf":
            self._facing = 1

    def _on_tick(self) -> None:
        self._tick += 1
        self._state_ticks += 1
        if self._pop_ticks > 0:
            self._pop_ticks -= 1
        if self._drop_ticks > 0:
            self._drop_ticks -= 1
            if self._drop_ticks == 0:
                self._drop_kind = ""

        step = 0.055 * self._speed_factor

        if self._state == "to_cloud":
            self._facing = -1
            self._pos_t = max(0.0, self._pos_t - step)
            if self._pos_t <= 0.0:
                if self._pending_deliveries:
                    role, album = self._pending_deliveries.popleft()
                    if album:
                        self._current_album = album
                    self._carrying_role = role
                    self._set_state("to_shelf")
                else:
                    self._set_state("grabbing")

        elif self._state == "grabbing":
            self._facing = -1
            if self._pending_deliveries:
                role, album = self._pending_deliveries.popleft()
                if album:
                    self._current_album = album
                self._carrying_role = role
                self._set_state("to_shelf")

        elif self._state == "to_shelf":
            self._facing = 1
            self._pos_t = min(1.0, self._pos_t + step)
            if self._pos_t >= 1.0:
                self._pop_label = "+1 " + (
                    "RAW" if self._carrying_role == "raw" else "JPG" if self._carrying_role == "jpeg_edit" else "FILE"
                )
                self._pop_ticks = 22
                self._carrying_role = ""
                self._set_state("shelving")

        elif self._state == "shelving":
            self._facing = 1
            if self._state_ticks >= 8:
                if self._pending_deliveries:
                    self._set_state("to_cloud")
                elif self._is_syncing:
                    self._set_state("to_cloud")
                else:
                    self._set_state("idle")

        elif self._state == "scanning":
            self._pos_t += 0.014 * float(self._scan_dir)
            if self._pos_t <= 0.06:
                self._pos_t = 0.06
                self._scan_dir = 1
            elif self._pos_t >= 0.94:
                self._pos_t = 0.94
                self._scan_dir = -1
            self._facing = self._scan_dir

        elif self._state == "celebrating":
            if self._state_ticks >= 48:
                self._set_state("idle")

        self.update()

    @staticmethod
    def _color_for_role(role: str) -> QColor:
        if role == "raw":
            return QColor("#f59e0b")
        if role == "jpeg_edit":
            return QColor("#38bdf8")
        return QColor("#34d399")

    # ---- Painting ----

    def paintEvent(self, event) -> None:  # type: ignore[override]
        _ = event
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        w = float(self.width())
        h = float(self.height())

        # Card background
        bg_rect = QRectF(1.0, 1.0, max(10.0, w - 2.0), max(10.0, h - 2.0))
        p.setPen(QPen(QColor("#2d323b"), 1.0))
        p.setBrush(QColor("#111317"))
        p.drawRoundedRect(bg_rect, 8.0, 8.0)

        floor_y = h - 14.0
        left_x = 46.0
        right_x = max(left_x + 80.0, w - 78.0)

        # Subtle ground line
        p.setPen(QPen(QColor("#262b34"), 1.5))
        p.drawLine(int(left_x - 24), int(floor_y), int(right_x + 48), int(floor_y))

        self._draw_cloud_pickup(p, left_x, floor_y)
        self._draw_bookshelf(p, right_x, floor_y)

        # Creature position along track
        track_start = left_x + 28.0
        track_end = right_x - 24.0
        creature_x = track_start + (track_end - track_start) * self._pos_t
        self._draw_creature(p, creature_x, floor_y)
        if self._drop_ticks > 0 and self._drop_kind:
            self._draw_drop_item(p, creature_x, floor_y)

        # Album & status caption centered at top (elided cleanly at any DPI)
        caption_font = QFont("Segoe UI", int(round(self._caption_pt)))
        caption_fm = QFontMetrics(caption_font)
        caption_rect = QRectF(
            left_x + 36.0,
            4.0,
            max(40.0, right_x - left_x - 68.0),
            float(caption_fm.height() + 4),
        )
        if self._state == "scanning" and self._scan_label:
            p.setPen(QColor("#7dd3fc"))
            p.setFont(caption_font)
            elided = caption_fm.elidedText(
                self._scan_label, Qt.TextElideMode.ElideRight, int(caption_rect.width())
            )
            p.drawText(caption_rect, Qt.AlignmentFlag.AlignCenter, elided)
        elif self._current_album or self._total_shelved > 0:
            label = (
                f"Album: {self._current_album}  •  Shelved: {self._total_shelved}"
                if self._current_album
                else f"Shelved: {self._total_shelved}"
            )
            p.setPen(QColor("#94a3b8"))
            p.setFont(caption_font)
            elided = caption_fm.elidedText(
                label, Qt.TextElideMode.ElideRight, int(caption_rect.width())
            )
            p.drawText(caption_rect, Qt.AlignmentFlag.AlignCenter, elided)

        p.end()

    def _draw_cloud_pickup(self, p: QPainter, cx: float, floor_y: float) -> None:
        # Cloud crate pedestal
        p.setPen(QPen(QColor("#334155"), 1.0))
        p.setBrush(QColor("#1e293b"))
        p.drawRoundedRect(QRectF(cx - 22.0, floor_y - 12.0, 44.0, 12.0), 3.0, 3.0)

        # Stylized cloud icon above pedestal
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#2563eb") if self._is_syncing else QColor("#334155"))
        p.drawEllipse(QRectF(cx - 16.0, floor_y - 52.0, 18.0, 14.0))
        p.drawEllipse(QRectF(cx - 7.0, floor_y - 58.0, 20.0, 18.0))
        p.drawEllipse(QRectF(cx + 4.0, floor_y - 51.0, 14.0, 13.0))
        p.drawRoundedRect(QRectF(cx - 14.0, floor_y - 45.0, 30.0, 8.0), 4.0, 4.0)

        # Waiting file card on pedestal when downloading
        if self._is_syncing and self._state in {"to_cloud", "grabbing"}:
            bob = math.sin(self._tick * 0.25) * 1.5
            self._draw_file_card(
                p,
                cx,
                floor_y - 19.0 + bob,
                self._active_role,
            )

    def _draw_bookshelf(self, p: QPainter, bx: float, floor_y: float) -> None:
        shelf_w = 54.0
        shelf_h = 48.0
        left = bx - 8.0
        top = floor_y - shelf_h

        # Outer wooden/slate cabinet
        bounce = -2.0 if (self._state == "shelving" and self._state_ticks < 4) else 0.0
        p.setPen(QPen(QColor("#92400e"), 1.5))
        p.setBrush(QColor("#451a03"))
        p.drawRoundedRect(QRectF(left, top + bounce, shelf_w, shelf_h), 4.0, 4.0)

        # Shelf dividers (3 rows)
        p.setPen(QPen(QColor("#78350f"), 1.5))
        row_h = shelf_h / 3.0
        for r in range(1, 3):
            y = top + bounce + r * row_h
            p.drawLine(int(left + 2), int(y), int(left + shelf_w - 2), int(y))

        # Shelved photo binders inside the 3 rows (up to 6 per row = 18 slots)
        p.setPen(Qt.PenStyle.NoPen)
        for idx, color in enumerate(self._shelved_items[:18]):
            row = idx // 6
            col = idx % 6
            slot_x = left + 5.0 + col * 7.5
            slot_y = top + bounce + row * row_h + 3.0
            p.setBrush(color)
            p.drawRoundedRect(QRectF(slot_x, slot_y, 5.5, row_h - 5.0), 1.5, 1.5)

        # Floating "+1 RAW / JPG" pop
        if self._pop_ticks > 0 and self._pop_label:
            alpha = min(255, self._pop_ticks * 14)
            col = QColor("#4ade80")
            col.setAlpha(alpha)
            p.setPen(col)
            p.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
            lift = (22 - self._pop_ticks) * 0.6
            p.drawText(
                QRectF(left - 14.0, top - 16.0 - lift, shelf_w + 28.0, 16.0),
                Qt.AlignmentFlag.AlignCenter,
                self._pop_label,
            )

    def _draw_file_card(self, p: QPainter, cx: float, cy: float, role: str) -> None:
        color = self._color_for_role(role)
        card = QRectF(cx - 8.0, cy - 10.0, 16.0, 12.0)
        p.setPen(QPen(QColor("#ffffff"), 1.0))
        p.setBrush(color)
        p.drawRoundedRect(card, 2.0, 2.0)
        p.setPen(QColor("#0f172a"))
        p.setFont(QFont("Segoe UI", 5, QFont.Weight.Bold))
        tag = "RAW" if role == "raw" else "JPG" if role == "jpeg_edit" else "IMG"
        p.drawText(card, Qt.AlignmentFlag.AlignCenter, tag)

    def _draw_creature(self, p: QPainter, cx: float, floor_y: float) -> None:
        running = self._state in {"to_cloud", "to_shelf"}
        scouting = self._state == "scanning"
        hopping = self._state == "celebrating"
        bob = (
            abs(math.sin(self._tick * 0.55)) * -4.0
            if running
            else abs(math.sin(self._tick * 0.28)) * -2.2
            if scouting
            else abs(math.sin(self._tick * 0.35)) * -8.0
            if hopping
            else math.sin(self._tick * 0.12) * 1.0
        )

        body_y = floor_y - 16.0 + bob
        dir_x = float(self._facing)

        # Shadow on floor
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(0, 0, 0, 90))
        p.drawEllipse(QRectF(cx - 11.0, floor_y - 3.0, 22.0, 5.0))

        # Wagging tail behind creature
        tail_wag = math.sin(self._tick * (0.5 if running else 0.18)) * 3.0
        tail_x = cx - dir_x * 12.0
        p.setBrush(QColor("#fb923c"))
        p.drawEllipse(QRectF(tail_x - 5.0, body_y - 2.0 + tail_wag, 10.0, 7.0))
        p.setBrush(QColor("#fef3c7"))
        p.drawEllipse(QRectF(tail_x - dir_x * 2.5 - 2.5, body_y - 1.0 + tail_wag, 5.0, 4.5))

        # Animated legs
        stride = (
            math.sin(self._tick * 0.7) * 5.0
            if running
            else math.sin(self._tick * 0.35) * 3.5
            if scouting
            else 0.0
        )
        p.setPen(QPen(QColor("#c2410c"), 2.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(int(cx - 4 + stride), int(body_y + 7), int(cx - 4 + stride * 1.2), int(floor_y - 1))
        p.drawLine(int(cx + 4 - stride), int(body_y + 7), int(cx + 4 - stride * 1.2), int(floor_y - 1))

        # Round critter body
        p.setPen(QPen(QColor("#ea580c"), 1.0))
        p.setBrush(QColor("#f97316"))
        p.drawEllipse(QRectF(cx - 10.0, body_y - 9.0, 20.0, 17.0))

        # Cream tummy patch
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#ffedd5"))
        p.drawEllipse(QRectF(cx + dir_x * 2.0 - 5.0, body_y - 2.0, 10.0, 8.0))

        # Pointy ears
        p.setBrush(QColor("#ea580c"))
        for ear_offset in (-5.5, 3.5):
            ear = QPainterPath()
            ex = cx + ear_offset
            ear.moveTo(ex - 2.5, body_y - 7.0)
            ear.lineTo(ex + 0.5, body_y - 15.0)
            ear.lineTo(ex + 3.5, body_y - 7.0)
            ear.closeSubpath()
            p.drawPath(ear)

        # Eyes (blink briefly every ~120 ticks, closed when paused)
        eye_x = cx + dir_x * 4.5
        eye_y = body_y - 4.0
        if self._state == "paused" or (self._tick % 120) in (0, 1, 2):
            p.setPen(QPen(QColor("#1e293b"), 1.5))
            p.drawLine(int(eye_x - 2), int(eye_y), int(eye_x + 2), int(eye_y))
        else:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#0f172a"))
            p.drawEllipse(QRectF(eye_x - 1.8, eye_y - 1.8, 3.6, 3.6))
            p.setBrush(QColor("#ffffff"))
            p.drawEllipse(QRectF(eye_x - 0.6, eye_y - 1.4, 1.3, 1.3))

        # Carried photo card held overhead while running to the bookshelf
        if self._carrying_role:
            self._draw_file_card(p, cx + dir_x * 3.0, body_y - 17.0, self._carrying_role)

        # Magnifying glass held in front while scouting/scanning
        if scouting:
            glass_bob = math.sin(self._tick * 0.22) * 1.5
            self._draw_magnifying_glass(p, cx + dir_x * 13.0, body_y - 3.0 + glass_bob, dir_x)

        # Sleeping bubble when paused
        if self._state == "paused":
            p.setPen(QColor("#93c5fd"))
            p.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
            float_y = (self._tick % 30) * 0.25
            p.drawText(int(cx + 8), int(body_y - 12 - float_y), "zZ")

    @staticmethod
    def _draw_magnifying_glass(p: QPainter, gx: float, gy: float, dir_x: float) -> None:
        """Draw a magnifying glass held out in front of the scouting fox."""
        handle_x = gx - dir_x * 5.0
        handle_y = gy + 5.5
        p.setPen(QPen(QColor("#94a3b8"), 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(int(gx - dir_x * 1.5), int(gy + 2.0), int(handle_x), int(handle_y))

        lens = QRectF(gx - 5.5, gy - 5.5, 11.0, 11.0)
        p.setPen(QPen(QColor("#e2e8f0"), 1.8))
        p.setBrush(QColor(56, 189, 248, 95))
        p.drawEllipse(lens)

        # Tiny specular glint on lens
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 180))
        p.drawEllipse(QRectF(gx - 2.5, gy - 3.0, 2.5, 2.0))

    def _draw_drop_item(self, p: QPainter, cx: float, floor_y: float) -> None:
        """Animate a falling energy drink can or chill teacup onto the creature."""
        elapsed = self._drop_max_ticks - self._drop_ticks
        fall_ticks = 14
        target_y = floor_y - 34.0

        if elapsed <= fall_ticks:
            t = elapsed / float(fall_ticks)
            eased = t * t
            item_y = 8.0 + (target_y - 8.0) * eased
            if self._drop_kind == "energy":
                self._draw_energy_drink(p, cx, item_y)
            else:
                self._draw_chill_mug(p, cx, item_y)
            return

        # Impact burst / floating reaction label
        burst_t = elapsed - fall_ticks
        alpha = max(0, 255 - burst_t * 20)
        p.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
        if self._drop_kind == "energy":
            col = QColor("#22d3ee")
            col.setAlpha(alpha)
            p.setPen(col)
            p.drawText(
                QRectF(cx - 38.0, target_y - 14.0 - burst_t * 0.8, 76.0, 16.0),
                Qt.AlignmentFlag.AlignCenter,
                "⚡ BOOST!",
            )
        else:
            col = QColor("#c4b5fd")
            col.setAlpha(alpha)
            p.setPen(col)
            p.drawText(
                QRectF(cx - 38.0, target_y - 14.0 - burst_t * 0.8, 76.0, 16.0),
                Qt.AlignmentFlag.AlignCenter,
                "~ CHILL ~",
            )

    @staticmethod
    def _draw_energy_drink(p: QPainter, cx: float, cy: float) -> None:
        can = QRectF(cx - 6.0, cy - 9.0, 12.0, 18.0)
        p.setPen(QPen(QColor("#e2e8f0"), 1.0))
        p.setBrush(QColor("#06b6d4"))
        p.drawRoundedRect(can, 2.5, 2.5)
        # Silver top/bottom rims
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#cbd5e1"))
        p.drawRect(QRectF(cx - 5.0, cy - 9.0, 10.0, 2.5))
        p.drawRect(QRectF(cx - 5.0, cy + 6.5, 10.0, 2.5))
        # Golden lightning bolt
        bolt = QPainterPath()
        bolt.moveTo(cx + 1.5, cy - 5.0)
        bolt.lineTo(cx - 2.5, cy + 0.5)
        bolt.lineTo(cx + 0.5, cy + 0.5)
        bolt.lineTo(cx - 1.5, cy + 5.5)
        bolt.lineTo(cx + 3.0, cy - 0.5)
        bolt.lineTo(cx, cy - 0.5)
        bolt.closeSubpath()
        p.setBrush(QColor("#fde047"))
        p.drawPath(bolt)

    @staticmethod
    def _draw_chill_mug(p: QPainter, cx: float, cy: float) -> None:
        # Mug handle
        p.setPen(QPen(QColor("#c4b5fd"), 1.8))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawArc(QRectF(cx + 3.0, cy - 4.0, 6.0, 8.0), -90 * 16, 180 * 16)
        # Cozy mug body
        p.setPen(QPen(QColor("#ddd6fe"), 1.0))
        p.setBrush(QColor("#7c3aed"))
        p.drawRoundedRect(QRectF(cx - 6.5, cy - 6.0, 12.0, 13.0), 2.5, 2.5)
        # Rising steam wisps
        p.setPen(QPen(QColor("#e2e8f0"), 1.2))
        p.drawLine(int(cx - 2.5), int(cy - 8.0), int(cx - 1.5), int(cy - 12.0))
        p.drawLine(int(cx + 1.5), int(cy - 8.0), int(cx + 2.5), int(cy - 12.0))


class WorkerDeskWidget(QWidget):
    """Row of 8 mini creatures sitting at desks; active workers type on keyboards."""

    def __init__(
        self,
        *,
        max_workers: int = 8,
        active_workers: int = 3,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._max_workers = max(1, max_workers)
        self._active_workers = max(1, min(self._max_workers, active_workers))
        self._is_syncing = False
        self._is_paused = False
        self._tick = 0

        app_pt = QApplication.font().pointSizeF()
        desk_pt = max(8, int(round((app_pt if app_pt > 0 else 10.0) * 0.8)))
        desk_fm = QFontMetrics(QFont("Segoe UI", desk_pt))
        desk_h = max(46, desk_fm.height() + 30)
        self.setMinimumSize(180, desk_h)
        self.setMaximumHeight(desk_h + 8)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        self._timer = QTimer(self)
        self._timer.setInterval(45)
        self._timer.timeout.connect(self._on_tick)
        self._timer.start()

    def set_active_workers(self, count: int) -> None:
        """Set how many of the 8 desk critters are awake and typing."""
        self._active_workers = max(0, min(self._max_workers, int(count)))
        self.update()

    def set_syncing(self, syncing: bool) -> None:
        """Boost typing speed & screen glow while downloads are actively running."""
        self._is_syncing = bool(syncing)
        if not syncing:
            self._is_paused = False
        self.update()

    def set_paused(self, paused: bool) -> None:
        """Put all desks on pause while transfers are paused."""
        self._is_paused = bool(paused)
        self.update()

    def _on_tick(self) -> None:
        self._tick += 1
        self.update()

    def paintEvent(self, event) -> None:  # type: ignore[override]
        _ = event
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        w = float(self.width())
        h = float(self.height())
        p.setPen(QPen(QColor("#2d323b"), 1.0))
        p.setBrush(QColor("#111317"))
        p.drawRoundedRect(QRectF(0.5, 0.5, max(10.0, w - 1.0), max(10.0, h - 1.0)), 6.0, 6.0)

        slot_w = (w - 12.0) / float(self._max_workers)
        desk_y = h - 9.0

        for idx in range(self._max_workers):
            cx = 6.0 + slot_w * (idx + 0.5)
            is_active = (idx < self._active_workers) and not self._is_paused
            self._draw_desk_worker(p, cx, desk_y, idx, is_active)

        p.end()

    def _draw_desk_worker(
        self,
        p: QPainter,
        cx: float,
        desk_y: float,
        idx: int,
        is_active: bool,
    ) -> None:
        phase = self._tick * (0.85 if self._is_syncing else 0.52) + idx * 1.4
        head_bob = math.sin(phase * 0.7) * 0.9 if is_active else 0.0

        # Tiny orange critter sitting behind desk (dimmed if inactive)
        body_col = QColor("#f97316") if is_active else QColor("#374151")
        ear_col = QColor("#ea580c") if is_active else QColor("#2d333f")
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(body_col)
        p.drawEllipse(QRectF(cx - 6.5, desk_y - 21.0 + head_bob, 13.0, 12.0))

        # Pointy ears
        p.setBrush(ear_col)
        for ear_dx in (-4.0, 2.0):
            ear = QPainterPath()
            ex = cx + ear_dx
            ear.moveTo(ex - 1.5, desk_y - 19.0 + head_bob)
            ear.lineTo(ex + 0.5, desk_y - 25.0 + head_bob)
            ear.lineTo(ex + 2.5, desk_y - 19.0 + head_bob)
            ear.closeSubpath()
            p.drawPath(ear)

        # Eyes (bright when typing, closed line when inactive/paused)
        if is_active:
            p.setBrush(QColor("#0f172a"))
            p.drawEllipse(QRectF(cx - 3.2, desk_y - 17.0 + head_bob, 2.0, 2.0))
            p.drawEllipse(QRectF(cx + 1.2, desk_y - 17.0 + head_bob, 2.0, 2.0))
        else:
            p.setPen(QPen(QColor("#64748b"), 1.0))
            p.drawLine(int(cx - 3.5), int(desk_y - 16.0), int(cx - 1.0), int(desk_y - 16.0))
            p.drawLine(int(cx + 1.0), int(desk_y - 16.0), int(cx + 3.5), int(desk_y - 16.0))

        # Desk & tiny keyboard
        p.setPen(QPen(QColor("#334155"), 1.0))
        p.setBrush(QColor("#1e293b"))
        p.drawRoundedRect(QRectF(cx - 12.0, desk_y - 2.0, 24.0, 5.0), 1.5, 1.5)

        # Mini laptop / monitor on desk
        screen_col = (
            QColor("#38bdf8")
            if (is_active and self._is_syncing)
            else QColor("#2563eb")
            if is_active
            else QColor("#1e2430")
        )
        p.setPen(QPen(QColor("#475569"), 1.0))
        p.setBrush(screen_col)
        p.drawRoundedRect(QRectF(cx - 6.5, desk_y - 12.0, 13.0, 8.5), 1.5, 1.5)

        # Animated typing code lines on active laptop screen + tapping paws
        if is_active:
            p.setPen(QPen(QColor("#e0f2fe"), 1.0))
            line_shift = (self._tick + idx) % 3
            p.drawLine(int(cx - 4.0), int(desk_y - 9.0), int(cx + 1.0 + line_shift), int(desk_y - 9.0))
            p.drawLine(int(cx - 4.0), int(desk_y - 6.5), int(cx + 3.0 - line_shift), int(desk_y - 6.5))

            # Two tiny tapping paws alternating rapidly above keyboard
            tap_l = abs(math.sin(phase * 1.9)) * -3.0
            tap_r = abs(math.cos(phase * 1.9)) * -3.0
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#ffedd5"))
            p.drawEllipse(QRectF(cx - 6.5, desk_y - 4.5 + tap_l, 3.6, 3.2))
            p.drawEllipse(QRectF(cx + 3.0, desk_y - 4.5 + tap_r, 3.6, 3.2))
        elif idx >= self._active_workers or self._is_paused:
            p.setPen(QColor("#475569"))
            p.setFont(QFont("Segoe UI", 6))
            p.drawText(int(cx + 5), int(desk_y - 20), "z")

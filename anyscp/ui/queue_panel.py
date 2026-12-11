# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 anySCP contributors
"""Transfer queue (a strip along the bottom of the window, as in WinSCP)
and the header-bar progress indicator."""

from __future__ import annotations

import math

from gi.repository import Adw, Gdk, GLib, GObject, Graphene, Gsk, Gtk, Pango

from ..compat import shortcut_label
from ..transfer import CANCELLED, DONE, FAILED, QUEUED, RUNNING
from ..utils import format_duration, format_size, format_speed

ICONS = {"upload": "go-up-symbolic", "download": "go-down-symbolic", "copy": "edit-copy-symbolic",
         "delete": "user-trash-symbolic"}

# The columns right of the destination have fixed widths, so that they line
# up from row to row; together they still fit the smallest window (640 px).
PROGRESS_WIDTH = 150        # px
STATUS_CHARS = 36           # the full text is in the tooltip
BUTTONS_WIDTH = 54          # px: room for two buttons, however many are shown
MAX_LIST_HEIGHT = 172       # px: about five transfers, then the list scrolls


class JobRow(Gtk.ListBoxRow):
    """One transfer on one line: what, where to, progress, figures, buttons."""

    def __init__(self, panel, job):
        super().__init__(activatable=False, selectable=False)
        self.panel = panel
        self.job = job
        self.add_css_class("job-row")

        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        icon_name = ICONS.get(getattr(job, "direction", job.kind), "folder-download-symbolic")
        self.icon = Gtk.Image(icon_name=icon_name)
        self.icon.add_css_class("job-icon")
        if job.kind == "delete":
            self.icon.add_css_class("delete")
        box.append(self.icon)

        self.title = Gtk.Label(label=job.title, xalign=0, ellipsize=Pango.EllipsizeMode.MIDDLE,
                               max_width_chars=48)
        self.title.add_css_class("job-title")
        self.subtitle = Gtk.Label(label=job.subtitle, xalign=0, hexpand=True,
                                  ellipsize=Pango.EllipsizeMode.START)
        self.subtitle.add_css_class("dim-label")
        self.subtitle.set_tooltip_text(job.subtitle)
        box.append(self.title)
        box.append(self.subtitle)

        self.progress = Gtk.ProgressBar(valign=Gtk.Align.CENTER)
        self.progress.set_size_request(PROGRESS_WIDTH, -1)
        self.progress.add_css_class("job-progress")
        box.append(self.progress)

        self.status = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END,
                                width_chars=STATUS_CHARS, max_width_chars=STATUS_CHARS)
        self.status.add_css_class("caption")
        self.status.add_css_class("numeric")
        box.append(self.status)

        self.buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        self.buttons.set_size_request(BUTTONS_WIDTH, -1)
        self.cancel_btn = self._button("process-stop-symbolic", "Cancel", lambda: panel.manager.cancel(job))
        self.retry_btn = self._button("view-refresh-symbolic", "Retry", lambda: panel.manager.retry(job))
        self.remove_btn = self._button("window-close-symbolic", "Remove", lambda: panel.manager.remove(job))
        for b in (self.cancel_btn, self.retry_btn, self.remove_btn):
            self.buttons.append(b)
        box.append(self.buttons)
        self.set_child(box)
        self.update()

    def _button(self, icon, tip, cb):
        b = Gtk.Button(icon_name=icon, tooltip_text=tip)
        b.add_css_class("flat")
        b.add_css_class("circular")
        b.connect("clicked", lambda *_a: cb())
        return b

    def update(self):
        job = self.job
        state = job.state
        deleting = job.kind == "delete"
        self.title.set_text(job.title)
        self.progress.set_fraction(job.fraction)
        for cls in ("success", "error", "warning", "accent", "deleting"):
            self.progress.remove_css_class(cls)
        if deleting and state in (QUEUED, RUNNING):
            self.progress.add_css_class("deleting")     # a red bar, filling as files go
        self.cancel_btn.set_visible(state in (QUEUED, RUNNING))
        self.retry_btn.set_visible(state in (FAILED, CANCELLED))
        self.remove_btn.set_visible(state not in (QUEUED, RUNNING))
        if state == QUEUED:
            self.status.set_text("Waiting…")
            self.progress.set_fraction(0)
        elif state == RUNNING and deleting:
            if job.total_files:
                verb = "moved to the trash" if job.trash else "deleted"
                text = f"{job.done_files:,} of {job.total_files:,} {verb}"
            else:
                text = job.current or "Scanning…"
                self.progress.pulse()
            self.status.set_text(text)
            self.status.set_tooltip_text("\n".join(t for t in (text, job.current) if t and t != text))
        elif state == RUNNING:
            speed = job.sample_speed()
            if job.total_bytes:
                parts = [f"{format_size(job.done_bytes)} of {format_size(job.total_bytes)}"]
                if speed > 0:
                    parts.append(format_speed(speed))
                    eta = job.eta(speed)
                    if eta is not None:
                        parts.append(f"{format_duration(eta)} left")
                if job.total_files > 1:
                    parts.append(f"file {min(job.done_files + 1, job.total_files)}/{job.total_files}")
                text = " · ".join(parts)
            else:
                text = job.current or "Starting…"
                if not job.total_files:
                    self.progress.pulse()
            self.status.set_text(text)
            self.status.set_tooltip_text("\n".join(t for t in (text, job.current) if t))
        elif state == DONE:
            self.progress.add_css_class("success")
            took = (job.finished_at or 0) - (job.started_at or 0)
            if deleting:
                n = job.deleted
                items = f"{n:,} item{'s' if n != 1 else ''}"
                text = f"Moved {items} to the trash" if job.trash else f"Deleted {items}"
            else:
                text = f"Done · {format_size(job.total_bytes)}" if job.total_bytes else "Done"
                if job.total_files > 1:
                    text += f" · {job.total_files} files"
            if took > 1:
                text += f" in {format_duration(took)}"
            self.status.set_text(text)
            self.status.set_tooltip_text(text)
            if job.warnings:
                self.status.set_text(f"{text} · {len(job.warnings)} {'failed' if deleting else 'skipped'}")
                self.progress.add_css_class("warning")
                self.status.set_tooltip_text("\n".join([text, ""] + job.warnings[:20]))
            elif deleting and job.untrashable:
                n = len(job.untrashable)
                kept = f"{n:,} item{'s' if n != 1 else ''} kept: no trash on that disk"
                self.status.set_text(kept if not job.deleted else f"{text} · {kept}")
                self.progress.add_css_class("warning")
                self.status.set_tooltip_text("\n".join(
                    ["Not moved to the trash (that file system has none):"] + [i.name for i in job.untrashable[:20]]))
        elif state == FAILED:
            self.progress.add_css_class("error")
            self.status.set_text(job.error or "Failed")
            self.status.set_tooltip_text(job.error)
        elif state == CANCELLED:
            self.status.set_text("Cancelled")
            self.status.set_tooltip_text(None)


class QueuePanel(Gtk.Box):
    """The transfers, along the bottom of the window: a bar that is always
    there, with a summary, and below it the list of transfers (newest first),
    which opens and closes when the bar is clicked."""

    __gtype_name__ = "AnyscpQueuePanel"

    expanded = GObject.Property(type=bool, default=False)

    def __init__(self, manager):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.add_css_class("queue-panel")
        self.manager = manager
        self.rows: dict[int, JobRow] = {}
        self._timer = 0

        self.bar = bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        bar.add_css_class("queue-bar")
        bar.set_cursor_from_name("pointer")
        title = Gtk.Label(label="Transfers", xalign=0)
        title.add_css_class("heading")
        bar.append(title)
        self.summary = Gtk.Label(xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.END)
        self.summary.add_css_class("caption")
        self.summary.add_css_class("dim-label")
        bar.append(self.summary)
        self.clear_btn = Gtk.Button(icon_name="edit-clear-all-symbolic", tooltip_text="Clear finished")
        self.clear_btn.add_css_class("flat")
        self.clear_btn.connect("clicked", lambda *_a: manager.clear_finished())
        bar.append(self.clear_btn)
        self.expand_btn = Gtk.Button()
        self.expand_btn.add_css_class("flat")
        self.expand_btn.connect("clicked", lambda *_a: self.toggle())
        bar.append(self.expand_btn)
        # A click anywhere on the bar opens or closes the list (the buttons on
        # it take their own clicks).
        click = Gtk.GestureClick(button=Gdk.BUTTON_PRIMARY)
        click.connect("released", lambda *_a: self.toggle())
        bar.add_controller(click)
        self.append(bar)

        self.empty = Gtk.Label(label="No transfers. Drag files between the panes, or select files and press F5.",
                               xalign=0, ellipsize=Pango.EllipsizeMode.END)
        self.empty.add_css_class("queue-empty")
        self.empty.add_css_class("dim-label")
        self.listbox = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        self.listbox.add_css_class("queue-list")
        self.scroller = Gtk.ScrolledWindow(child=self.listbox, hscrollbar_policy=Gtk.PolicyType.NEVER,
                                           propagate_natural_height=True,
                                           max_content_height=MAX_LIST_HEIGHT)
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        body.append(self.empty)
        body.append(self.scroller)
        self.revealer = Gtk.Revealer(child=body, transition_type=Gtk.RevealerTransitionType.SLIDE_UP,
                                     transition_duration=150)
        self.bind_property("expanded", self.revealer, "reveal-child", GObject.BindingFlags.SYNC_CREATE)
        self.connect("notify::expanded", lambda *_a: self._expanded_changed())
        self.append(self.revealer)

        manager.connect("changed", lambda *_a: self.sync_rows())
        self.sync_rows()
        self._expanded_changed()

    def toggle(self):
        self.props.expanded = not self.props.expanded

    def _expanded_changed(self):
        if self.props.expanded:
            self.expand_btn.set_icon_name("pan-down-symbolic")
            self.expand_btn.set_tooltip_text(shortcut_label("Close the list of transfers (Ctrl+J)"))
            self.add_css_class("expanded")
        else:
            self.expand_btn.set_icon_name("pan-up-symbolic")
            self.expand_btn.set_tooltip_text(shortcut_label("Show the transfers (Ctrl+J)"))
            self.remove_css_class("expanded")

    def sync_rows(self):
        current = {job.id: job for job in self.manager.jobs}
        for jid in list(self.rows):
            if jid not in current:
                self.listbox.remove(self.rows.pop(jid))
        for job in reversed(self.manager.jobs):   # newest on top
            if job.id not in self.rows:
                row = JobRow(self, job)
                self.rows[job.id] = row
                self.listbox.prepend(row)
        for row in self.rows.values():
            row.update()
        self.scroller.set_visible(bool(self.rows))
        self.empty.set_visible(not self.rows)
        # As tall as its rows, up to MAX_LIST_HEIGHT, and no smaller: the
        # window's toolbar view sizes its content with the bars' natural
        # heights, so a queue that could shrink below them would leave the
        # panes less than their minimum height (and GTK warning about it).
        if self.rows:
            height = min(MAX_LIST_HEIGHT, self.listbox.measure(Gtk.Orientation.VERTICAL, -1)[1])
            if height != self.scroller.get_min_content_height():
                self.scroller.set_min_content_height(height)
        self.clear_btn.set_sensitive(any(j.state not in (QUEUED, RUNNING) for j in self.manager.jobs))
        self._update_summary()
        if self.manager.active and not self._timer:
            self._timer = GLib.timeout_add(250, self._tick)

    def _tick(self):
        for row in self.rows.values():
            if row.job.state in (RUNNING, QUEUED):
                row.update()
        self._update_summary()
        if not self.manager.active:
            self._timer = 0
            return False
        return True

    def _update_summary(self):
        active = self.manager.active
        if active:
            running = sum(1 for j in active if j.state == RUNNING)
            self.summary.set_text(f"{running} running, {len(active) - running} waiting")
        else:
            done = sum(1 for j in self.manager.jobs if j.state == DONE)
            failed = sum(1 for j in self.manager.jobs if j.state == FAILED)
            text = f"{done} completed"
            if failed:
                text += f", {failed} failed"
            self.summary.set_text(text if self.manager.jobs else "")


class ProgressIcon(Gtk.Widget):
    """Header-bar icon with a circular progress ring around it."""

    __gtype_name__ = "AnyscpProgressIcon"

    def __init__(self, manager):
        super().__init__()
        self.manager = manager
        self.set_size_request(24, 24)
        self.add_css_class("progress-ring")
        self.icon = Gtk.Image(icon_name="folder-download-symbolic")
        self.icon.set_parent(self)
        self._fraction = None
        self._timer = 0
        manager.connect("changed", lambda *_a: self._changed())

    def do_dispose(self):
        if self.icon is not None:
            self.icon.unparent()
            self.icon = None

    def do_measure(self, orientation, for_size):
        return 24, 24, -1, -1

    def do_size_allocate(self, width, height, baseline):
        nat = 16
        point = Graphene.Point()
        point.x, point.y = (width - nat) // 2, (height - nat) // 2
        self.icon.allocate(nat, nat, baseline, Gsk.Transform.new().translate(point))

    def _changed(self):
        if self.manager.active and not self._timer:
            self._timer = GLib.timeout_add(250, self._tick)
        self._tick()

    def _tick(self):
        active = self.manager.active
        if active:
            self._fraction = self.manager.overall_fraction()
            deleting = all(j.kind == "delete" for j in active)
            if deleting:
                self.add_css_class("deleting")      # the ring (and icon) in red
            else:
                self.remove_css_class("deleting")
            self.icon.set_from_icon_name("user-trash-symbolic" if deleting else "folder-download-symbolic")
            self.queue_draw()
            return True
        self.remove_css_class("deleting")
        self.icon.set_from_icon_name("folder-download-symbolic")
        self._fraction = None
        self._timer = 0
        self.queue_draw()
        return False

    def do_snapshot(self, snapshot):
        if self._fraction is not None:
            width, height = self.get_width(), self.get_height()
            size = min(width, height)
            cx, cy = width / 2, height / 2
            r = size / 2 - 1.5
            color = self.get_color()
            try:
                rect = Graphene.Rect().init(0, 0, width, height)
                cr = snapshot.append_cairo(rect)
                cr.set_line_width(2.5)
                cr.set_source_rgba(color.red, color.green, color.blue, 0.18)
                cr.arc(cx, cy, r, 0, 2 * math.pi)
                cr.stroke()
                if self.has_css_class("deleting"):
                    accent = color                      # the destructive color, from style.css
                else:
                    accent = Adw.StyleManager.get_default().get_accent_color_rgba()
                cr.set_source_rgba(accent.red, accent.green, accent.blue, 1)
                cr.arc(cx, cy, r, -math.pi / 2, -math.pi / 2 + 2 * math.pi * max(0.02, self._fraction))
                cr.stroke()
            except (ImportError, TypeError):
                pass
        self.snapshot_child(self.icon, snapshot)

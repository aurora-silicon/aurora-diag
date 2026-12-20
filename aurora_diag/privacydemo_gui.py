# SPDX-License-Identifier: MIT
"""The privacy demo window (GTK 4). The logic is in privacydemo.py."""

import sys
import threading

from . import privacydemo as pd

CSS = b"""
.pd-chip { border-radius: 8px; padding: 6px 14px; font-weight: bold; color: #1b1b1b; }
.pd-chip-red { background: #CF5665; }
.pd-chip-orange { background: #D98847; }
.pd-chip-green { background: #5FC481; }
.pd-chip-none { background: alpha(currentColor, 0.12); color: inherit; font-weight: normal; }
.pd-card { border-radius: 12px; padding: 12px; background: alpha(currentColor, 0.05); }
.pd-title { font-weight: bold; font-size: 1.1em; }
.pd-blocked { color: #D98847; font-weight: bold; }
.pd-error { color: #CF5665; }
.pd-live { color: #5FC481; font-weight: bold; }
.pd-preview { background: black; border-radius: 8px; }
"""


def run(start=(), seconds=None, show_picture=True):
    try:
        import gi
        gi.require_version("Gtk", "4.0")
        gi.require_version("Gdk", "4.0")
        from gi.repository import Gdk, Gio, GLib, Gtk
        pd.gst()
    except (ImportError, ValueError) as e:
        print("privacy-demo: the window needs GTK 4, PyGObject and GStreamer (%s). "
              "Headless: aurora-diag privacy-demo --camera --hq-mic --lp-mic --seconds 10" % e, file=sys.stderr)
        return pd.EXIT_ERROR

    # Not unique: a second run must not be handed to (and reconfigure) the first.
    app = Gtk.Application(application_id="org.aurorasilicon.Diag.PrivacyDemo", flags=Gio.ApplicationFlags.NON_UNIQUE)
    state = {}

    def activate(app):
        prov = Gtk.CssProvider()
        prov.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), prov, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        win = Window(app, Gtk, GLib, show_picture)
        state["win"] = win
        win.present()
        for r in win.rows:
            if r.kind in start and r.switch.get_sensitive():
                r.switch.set_active(True)
        if seconds:
            GLib.timeout_add(int(seconds * 1000), lambda: (win.stop_all(), app.quit(), False)[2])

    app.connect("activate", activate)
    try:
        rc = app.run([sys.argv[0]])
    finally:
        if "win" in state:
            state["win"].stop_all()
    return rc


class Row:
    """One source: a switch, its state, a meter or the preview, loopback."""

    def __init__(self, win, kind, Gtk):
        self.win, self.kind, self.Gtk = win, kind, Gtk
        self.src = None
        self.looking = False
        self.lookup_error = None
        entry = win.inv[kind]
        self.box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.box.add_css_class("pd-card")
        head = Gtk.Box(spacing=12)
        dot = Gtk.Label(label=pd.COLOURS[kind][0])
        dot.add_css_class("pd-chip")
        dot.add_css_class("pd-chip-" + pd.COLOURS[kind][0])
        title = Gtk.Label(label=pd.TITLES[kind], xalign=0, hexpand=True)
        title.add_css_class("pd-title")
        self.switch = Gtk.Switch(valign=Gtk.Align.CENTER)
        head.append(dot)
        head.append(title)
        head.append(self.switch)
        self.box.append(head)
        if entry["available"]:
            dev = entry.get("alsa") or entry["devices"][0]["device"]
            name = entry.get("name") or entry["devices"][0]["name"]
            sub = "%s (%s)" % (name, dev)
            if kind == pd.MIC_HQ:
                sub = "%s, through PipeWire" % name
        else:
            sub = entry["why"]
            self.switch.set_sensitive(False)
            self.box.set_opacity(0.55)
        self.sub = Gtk.Label(label=sub, xalign=0, wrap=True)
        self.sub.add_css_class("dim-label")
        self.box.append(self.sub)
        self.status = Gtk.Label(label="off", xalign=0, wrap=True)
        self.box.append(self.status)
        self.meter = self.preview = self.loop = self.vol = None
        if kind == pd.CAMERA:
            self.preview = Gtk.Picture(content_fit=Gtk.ContentFit.CONTAIN, can_shrink=True)
            self.preview.set_size_request(480, 270)
            self.preview.add_css_class("pd-preview")
            self.preview.set_visible(False)
            pb = Gtk.Box(spacing=8)
            self.show = Gtk.Switch(valign=Gtk.Align.CENTER, active=win.show_picture)
            pb.append(Gtk.Label(label="Show the picture (the camera and its light stay on either way)"))
            pb.append(self.show)
            self.show.connect("notify::active", lambda *a: self._show())
            self.box.append(pb)
            self.box.append(self.preview)
        else:
            self.meter = Gtk.LevelBar(min_value=0, max_value=1)
            self.box.append(self.meter)
            lb = Gtk.Box(spacing=8)
            self.loop = Gtk.Switch(valign=Gtk.Align.CENTER)
            self.vol = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 1, 0.05)
            self.vol.set_value(0.3)
            self.vol.set_hexpand(True)
            lb.append(Gtk.Label(label="Play back (loopback, use headphones)"))
            lb.append(self.loop)
            lb.append(self.vol)
            self.loop.set_sensitive(False)
            self.vol.set_sensitive(False)
            self.loop.connect("notify::active", lambda *a: self._loopback())
            self.vol.connect("value-changed", lambda *a: self._loopback())
            self.box.append(lb)
        self.switch.connect("notify::active", lambda *a: self._toggle())

    def _toggle(self):
        if self.switch.get_active():
            if (self.src and self.src.pipe) or self.looking:
                return
            if self.kind == pd.MIC_HQ:
                # Asking PipeWire can take seconds (it waits for a session
                # that is still starting): keep the window responsive.
                self.looking = True
                self.lookup_error = None
                entry = self.win.inv[self.kind]

                def look():
                    try:
                        target = pd.hq_target(entry)
                    except Exception as exc:
                        self.win.GLib.idle_add(self._found, None, str(exc))
                    else:
                        self.win.GLib.idle_add(self._found, target)
                threading.Thread(target=look, daemon=True).start()
                self.win.refresh()
                return
            self._begin(pd.LOOKUP)
        else:
            self.stop()
        self.win.refresh()

    def _found(self, target, error=None):
        self.looking = False
        if self.switch.get_active():  # still wanted
            if error is None:
                self._begin(target)
            else:
                self.lookup_error = error
                self.switch.set_active(False)
        self.win.refresh()
        return False

    def _begin(self, target):
        self.src = pd.source_for(self.kind, self.win.inv, loopback=self.kind != pd.CAMERA,
                                 preview=self.kind == pd.CAMERA, on_change=lambda s: self.win.refresh(),
                                 target=target)
        if self.src is None:
            return
        if self.kind == pd.MIC_HQ:
            entry = self.win.inv[self.kind]
            self.sub.set_label("%s, through PipeWire (%s)" % (entry["name"], self.src.target)
                               if self.src.route == "pipewire" else
                               "%s, directly from the ALSA PCM %s (PipeWire has no node for it)"
                               % (entry["name"], entry["alsa"]))
        if self.src.state != "off" or not self.src.start():
            self.win.refresh()
            return
        if self.preview is not None and self.src.paintable is not None:
            self.preview.set_paintable(self.src.paintable)
            self._show()
        if self.loop is not None:
            self.loop.set_sensitive(True)
            self.vol.set_sensitive(True)
            self._loopback()

    def _show(self):
        self.preview.set_visible(self.show.get_active() and self.src is not None and self.src.paintable is not None
                                 and self.src.state in ("starting", "live"))

    def _loopback(self):
        if self.src and self.loop is not None:
            self.src.set_loopback(self.loop.get_active(), self.vol.get_value())

    def stop(self):
        if self.src:
            self.src.stop()  # keeps a blocked/error message on screen
        if self.preview is not None:
            self.preview.set_paintable(None)
            self.preview.set_visible(False)
        if self.loop is not None:
            self.loop.set_active(False)
            self.loop.set_sensitive(False)
            self.vol.set_sensitive(False)
        if self.switch.get_active():
            self.switch.set_active(False)

    def live(self):
        return self.src is not None and self.src.state == "live"

    def update(self):
        s = self.src
        for c in ("pd-live", "pd-blocked", "pd-error"):
            self.status.remove_css_class(c)
        if self.looking:
            self.status.set_label("looking for the microphone in PipeWire...")
        elif self.lookup_error is not None:
            self.status.set_label(f"Microphone lookup failed ({self.lookup_error}). Switch it on to retry.")
            self.status.add_css_class("pd-error")
        elif s is None or s.state == "off":
            self.status.set_label("off")
        elif s.state == "live":
            self.status.set_label("on: %s" % ("live preview, nothing is saved" if self.kind == pd.CAMERA else "listening, nothing is recorded"))
            self.status.add_css_class("pd-live")
        elif s.state == "starting":
            self.status.set_label("starting...")
        else:
            self.status.set_label(s.detail)
            self.status.add_css_class("pd-blocked" if s.state == "blocked" else "pd-error")
            if self.switch.get_active():
                self.switch.set_active(False)  # the message stays
        if self.meter is not None:
            p = s.peak_db if s is not None and s.state == "live" else None
            self.meter.set_value(0 if p is None else max(0.0, min(1.0, (p + 60.0) / 60.0)))


class Window:
    def __init__(self, app, Gtk, GLib, show_picture=True):
        self.show_picture = show_picture
        self.Gtk, self.GLib = Gtk, GLib
        self.inv = pd.inventory()
        self.mics = pd.find_mics()
        self.cam_node = self.inv[pd.CAMERA]["devices"][0].get("node") if self.inv[pd.CAMERA]["available"] else None
        self.win = Gtk.ApplicationWindow(application=app, title="Privacy indicator demo")
        self.win.set_default_size(760, 900)
        self.win.connect("close-request", lambda *a: (self.stop_all(), False)[1])
        outer = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_top=16, margin_bottom=16,
                      margin_start=16, margin_end=16)
        outer.set_child(box)
        self.win.set_child(outer)

        h = Gtk.Label(label="Privacy indicator demo: %s" % pd.model(), xalign=0)
        h.add_css_class("title-2")
        box.append(h)
        intro = Gtk.Label(xalign=0, wrap=True, label=(
            "Turn the camera and the microphones on in any combination and watch the indicator at the top of "
            "the screen. Nothing is recorded, saved or sent anywhere. Playback goes to the current output and "
            "starts muted: use headphones before turning it up."))
        box.append(intro)

        ind = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        ind.add_css_class("pd-card")
        t = Gtk.Label(label="The indicator should show", xalign=0)
        t.add_css_class("pd-title")
        ind.append(t)
        self.chips = Gtk.Box(spacing=6)
        ind.append(self.chips)
        self.indicator = Gtk.Label(xalign=0, wrap=True, selectable=True)
        self.kernel = Gtk.Label(xalign=0, wrap=True, selectable=True)
        ind.append(self.indicator)
        ind.append(self.kernel)
        box.append(ind)

        self.rows = [Row(self, k, Gtk) for k in (pd.CAMERA, pd.MIC_HQ, pd.MIC_LP)]
        for r in self.rows:
            box.append(r.box)

        stop = Gtk.Button(label="Stop everything")
        stop.add_css_class("destructive-action")
        stop.connect("clicked", lambda *a: self.stop_all())
        box.append(stop)
        self._chip_kinds = None
        self.refresh()
        GLib.timeout_add(250, self._tick)

    def present(self):
        self.win.present()

    def _tick(self):
        self.refresh()
        return True

    def refresh(self):
        Gtk = self.Gtk
        for r in self.rows:
            r.update()
        active = [r.kind for r in self.rows if r.live()]
        if active != self._chip_kinds:
            self._chip_kinds = active
            child = self.chips.get_first_child()
            while child is not None:
                nxt = child.get_next_sibling()
                self.chips.remove(child)
                child = nxt
            cols = pd.expected(active)
            if not cols:
                lab = Gtk.Label(label="nothing: no indicator")
                lab.add_css_class("pd-chip")
                lab.add_css_class("pd-chip-none")
                self.chips.append(lab)
            for kind, name, hexv in cols:
                lab = Gtk.Label(label="%s %s  %s" % (name, hexv, pd.TITLES[kind].lower()))
                lab.add_css_class("pd-chip")
                lab.add_css_class("pd-chip-" + name)
                self.chips.append(lab)
            if len(cols) > 1:
                self.chips.append(Gtk.Label(label="(split)"))
        rep = pd.kernel_report(self.mics, cam_node=self.cam_node)
        ind_line = "Kernel indicator: " + pd.indicator_text(rep)
        pol = rep.get("policy") or {}
        if (pd.CAMERA in active and rep.get("indicator") is not None
                and rep.get("camera_indicator") == "none"
                and pol.get("mode") and pol.get("camera") == "auto"):
            ind_line += " (camera uses its hardware light; set capture_privacy.camera=on for an on-screen camera indicator)"
        self.indicator.set_label(ind_line)
        self.kernel.set_label("Kernel devices: " + pd.kernel_text(rep))

    def stop_all(self):
        for r in self.rows:
            r.stop()
        self.refresh()

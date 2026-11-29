#!/usr/bin/env python3
"""GTK4/libadwaita front-end for extract-xiso. Runs the CLI and streams its output."""
import os
import re
import shutil
import sys

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
# Prefer a local build, fall back to PATH.
LOCAL_BIN = os.path.join(HERE, "..", "build", "extract-xiso")
BINARY = LOCAL_BIN if os.access(LOCAL_BIN, os.X_OK) else shutil.which("extract-xiso")

# name, input is a folder?, output kind (None / "folder" / "file")
MODES = [
    ("Extract", False, "folder"),
    ("Create", True, "file"),
    ("List", False, None),
    ("Rewrite", False, "folder"),
]


def build_args(mode, src, dst, skip_update, no_media, delete_old):
    """Return the extract-xiso argv (without the binary) for the given choices."""
    name = MODES[mode][0]
    args = []
    if skip_update and name != "List":
        args.append("-s")
    if no_media and name in ("Create", "Rewrite"):
        args.append("-m")
    if delete_old and name == "Rewrite":
        args.append("-D")
    if name == "Extract":
        args += ["-x"] + (["-d", dst] if dst else []) + [src]
    elif name == "Create":
        args += ["-c", src] + ([dst] if dst else [])
    elif name == "List":
        args += ["-l", src]
    else:
        args += ["-r"] + (["-d", dst] if dst else []) + [src]
    return args


PROGRESS_RE = re.compile(r"\((\d+) bytes\) \[(OK|(\d+)%)\]")


def file_progress(line):
    """Parse a CLI progress line into (file size, fraction of that file done), or None."""
    m = PROGRESS_RE.search(line)
    if not m:
        return None
    return int(m[1]), 1.0 if m[2] == "OK" else int(m[3]) / 100


def folder_size(path, skip_update):
    total = 0
    for root, _dirs, files in os.walk(path):
        if skip_update and "$SystemUpdate" in root:
            continue
        total += sum(os.path.getsize(os.path.join(root, f)) for f in files)
    return total


class Window(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="extract-xiso", default_width=640, default_height=720)
        self.src = self.dst = None
        self.proc = None

        page = Adw.PreferencesPage()

        group = Adw.PreferencesGroup(title="Operation")
        self.mode_row = Adw.ComboRow(title="Mode", model=Gtk.StringList.new([m[0] for m in MODES]))
        self.mode_row.connect("notify::selected", lambda *_: self.on_mode_changed())
        group.add(self.mode_row)

        self.src_row = Adw.ActionRow(title="Input")
        self.src_row.add_suffix(self.make_button("document-open-symbolic", self.pick_src))
        group.add(self.src_row)

        self.dst_row = Adw.ActionRow(title="Output", subtitle="Default location")
        self.dst_row.add_suffix(self.make_button("edit-clear-symbolic", self.clear_dst, "Use default"))
        self.dst_row.add_suffix(self.make_button("folder-open-symbolic", self.pick_dst))
        group.add(self.dst_row)
        page.add(group)

        opts = Adw.PreferencesGroup(title="Options")
        self.skip_row = Adw.SwitchRow(title="Skip $SystemUpdate folder")
        self.media_row = Adw.SwitchRow(title="Disable .xbe media enable patching", subtitle="Not recommended")
        self.delete_row = Adw.SwitchRow(title="Delete old XISO after rewriting")
        for r in (self.skip_row, self.media_row, self.delete_row):
            opts.add(r)
        page.add(opts)

        self.run_btn = Gtk.Button(label="Run", sensitive=False)
        self.run_btn.add_css_class("suggested-action")
        self.run_btn.add_css_class("pill")
        self.run_btn.connect("clicked", lambda *_: self.run())
        self.cancel_btn = Gtk.Button(label="Cancel", visible=False)
        self.cancel_btn.add_css_class("destructive-action")
        self.cancel_btn.add_css_class("pill")
        self.cancel_btn.connect("clicked", lambda *_: self.proc and self.proc.force_exit())
        buttons = Gtk.Box(spacing=12, halign=Gtk.Align.CENTER)
        buttons.append(self.run_btn)
        buttons.append(self.cancel_btn)
        self.progress = Gtk.ProgressBar(show_text=True, visible=False)
        run_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        run_box.append(self.progress)
        run_box.append(buttons)
        run_group = Adw.PreferencesGroup()
        run_group.add(run_box)
        page.add(run_group)

        log_group = Adw.PreferencesGroup(title="Output log")
        self.log = Gtk.TextView(editable=False, monospace=True, cursor_visible=False,
                                wrap_mode=Gtk.WrapMode.WORD_CHAR,
                                top_margin=8, bottom_margin=8, left_margin=8, right_margin=8)
        scroller = Gtk.ScrolledWindow(child=self.log, min_content_height=220, vexpand=True)
        scroller.add_css_class("card")
        log_group.add(scroller)
        page.add(log_group)

        self.toasts = Adw.ToastOverlay(child=page)
        view = Adw.ToolbarView(content=self.toasts)
        view.add_top_bar(Adw.HeaderBar())
        self.set_content(view)
        self.on_mode_changed()

        if not BINARY:
            self.append("extract-xiso binary not found. Build it in ./build or install it on PATH.\n")

    def make_button(self, icon, cb, tooltip=None):
        b = Gtk.Button(icon_name=icon, valign=Gtk.Align.CENTER, tooltip_text=tooltip)
        b.add_css_class("flat")
        b.connect("clicked", lambda *_: cb())
        return b

    def mode(self):
        return MODES[self.mode_row.get_selected()]

    def on_mode_changed(self):
        name, src_folder, out_kind = self.mode()
        self.src = self.dst = None
        self.src_row.set_subtitle("Choose a folder" if src_folder else "Choose an .iso file")
        self.dst_row.set_subtitle("Default location")
        self.dst_row.set_visible(out_kind is not None)
        self.skip_row.set_visible(name != "List")
        self.media_row.set_visible(name in ("Create", "Rewrite"))
        self.delete_row.set_visible(name == "Rewrite")
        self.update_run()

    def update_run(self):
        self.run_btn.set_sensitive(bool(BINARY and self.src and not self.proc))
        self.cancel_btn.set_visible(self.proc is not None)

    def dialog(self, kind, done):
        d = Gtk.FileDialog()
        if kind == "iso":
            f = Gtk.FileFilter(name="Xbox ISO")
            f.add_pattern("*.iso")
            f.add_pattern("*.ISO")
            d.set_default_filter(f)
            start, finish = d.open, d.open_finish
        elif kind == "save":
            d.set_initial_name("output.iso")
            start, finish = d.save, d.save_finish
        else:
            start, finish = d.select_folder, d.select_folder_finish

        def cb(_d, res):
            try:
                done(finish(res).get_path())
            except GLib.Error:
                pass  # user cancelled
        start(self, None, cb)

    def pick_src(self):
        def done(path):
            self.src = path
            self.src_row.set_subtitle(path)
            self.update_run()
        self.dialog("folder" if self.mode()[1] else "iso", done)

    def pick_dst(self):
        def done(path):
            self.dst = path
            self.dst_row.set_subtitle(path)
        self.dialog("save" if self.mode()[2] == "file" else "folder", done)

    def clear_dst(self):
        self.dst = None
        self.dst_row.set_subtitle("Default location")

    def append(self, text):
        buf = self.log.get_buffer()
        buf.insert(buf.get_end_iter(), text)
        self.log.scroll_to_mark(buf.get_insert(), 0, False, 0, 0)

    def run(self):
        args = build_args(self.mode_row.get_selected(), self.src, self.dst,
                          self.skip_row.get_active(), self.media_row.get_active(),
                          self.delete_row.get_active())
        name = self.mode()[0]
        self.log.get_buffer().set_text("")
        self.append("$ extract-xiso " + " ".join(GLib.shell_quote(a) for a in args) + "\n")
        self.total = self.done_bytes = 0
        self.progress.set_fraction(0)
        self.progress.set_visible(name != "List")
        try:
            if name in ("Extract", "Rewrite"):
                # Listing first gives the total byte count to measure progress against.
                self.proc = self.spawn(["-l", self.src])
                self.proc.communicate_utf8_async(None, None, lambda p, r: self.on_listed(p, r, args))
            else:
                if name == "Create":
                    self.total = folder_size(self.src, self.skip_row.get_active())
                self.start(args)
        except GLib.Error as e:
            self.append(f"Failed to start: {e.message}\n")
        self.update_run()

    def spawn(self, args):
        # Create mode writes into the cwd by default; use the source's parent folder.
        launcher = Gio.SubprocessLauncher.new(Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_MERGE)
        launcher.set_cwd(os.path.dirname(self.src))
        return launcher.spawnv([BINARY] + args)

    def on_listed(self, proc, res, args):
        _ok, out, _err = proc.communicate_utf8_finish(res)
        if not proc.get_successful():
            self.append(out or "")
            return self.finish(proc)
        totals = re.findall(r"total (\d+) bytes", out)
        self.total = int(totals[-1]) if totals else 0
        try:
            self.start(args)
        except GLib.Error as e:
            self.append(f"Failed to start: {e.message}\n")
            self.proc = None
            self.update_run()

    def start(self, args):
        self.proc = self.spawn(args)
        stream = Gio.DataInputStream.new(self.proc.get_stdout_pipe())
        stream.set_newline_type(Gio.DataStreamNewlineType.ANY)  # the CLI updates per-file % with \r
        stream.read_line_async(GLib.PRIORITY_DEFAULT, None, self.on_line)

    def on_line(self, stream, res):
        line, _ = stream.read_line_finish_utf8(res)
        if line is None:
            return self.proc.wait_async(None, lambda p, r: (p.wait_finish(r), self.finish(p)))
        p = file_progress(line)
        current = 0
        if p and p[1] >= 1:
            self.done_bytes += p[0]
        elif p:
            current = p[0] * p[1]
        if not p or p[1] >= 1:  # keep partial-% updates out of the log
            self.append(line + "\n")
        if self.total:
            self.progress.set_fraction(min(1, (self.done_bytes + current) / self.total))
        stream.read_line_async(GLib.PRIORITY_DEFAULT, None, self.on_line)

    def finish(self, proc):
        if proc.get_if_signaled():
            title = "Cancelled"
            self.append("\nCancelled. Output may be incomplete.\n")
        elif proc.get_successful():
            title = "Done"
            self.progress.set_fraction(1)
        else:
            title = f"Failed (exit {proc.get_exit_status()})"
        self.toasts.add_toast(Adw.Toast(title=title))
        self.proc = None
        self.update_run()


def self_test():
    assert build_args(0, "/a.iso", None, True, True, True) == ["-s", "-x", "/a.iso"]
    assert build_args(0, "/a.iso", "/out", False, False, False) == ["-x", "-d", "/out", "/a.iso"]
    assert build_args(1, "/dir", "/b.iso", False, True, True) == ["-m", "-c", "/dir", "/b.iso"]
    assert build_args(2, "/a.iso", "/x", True, True, True) == ["-l", "/a.iso"]
    assert build_args(3, "/a.iso", "/o", False, False, True) == ["-D", "-r", "-d", "/o", "/a.iso"]
    assert file_progress("extracting out/a.bin (5000000 bytes) [41%]") == (5000000, 0.41)
    assert file_progress("adding /sub/big.bin (5000000 bytes) [OK]") == (5000000, 1.0)
    assert file_progress("listing game.iso:") is None
    print("ok")


if __name__ == "__main__":
    if "--self-test" in sys.argv:
        self_test()
        sys.exit(0)
    app = Adw.Application(application_id="org.xboxdev.ExtractXisoGui")
    app.connect("activate", lambda a: Window(a).present())
    sys.exit(app.run(None))

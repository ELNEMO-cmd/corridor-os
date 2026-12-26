"""One short-lived permission window on the current desktop, separate from Home.

Home is pinned to workspace ultra and has a no_focus rule. Giving approvals
their own application id keeps them visible on the desktop being controlled.
"""
import json
import shlex
import sys
import os
import subprocess


def main():
    raw = sys.stdin.buffer.readline(32769)
    if not raw.endswith(b"\n") or len(raw) > 32768:
        return
    request = json.loads(raw)
    kind, detail = request["kind"], request["detail"]
    if kind == "terminal":
        title = "Terminal komutunu çalıştır?"
        body = ("Dizin: " + detail["cwd"] + "\nSüre sınırı: " + str(detail.get("timeout", 30))
                + " sn\n\n" + shlex.join(detail["argv"]))
    elif kind == "session":
        title = "Freefall ekranı kullansın mı?"
        body = "Ekran görüntüleri seçili modele gönderilecek: " + detail["provider"]
    elif kind == "screen":
        title = "Ekran işlemini uygula?"
        body = detail.get("command", "") + "\n\n" + detail.get("reason", "")
    else:
        return
    import gi
    gi.require_version("Gtk", "4.0")
    from gi.repository import Gio, GLib, Gtk
    app = Gtk.Application(application_id="org.corridor.FreefallPermission", flags=Gio.ApplicationFlags.NON_UNIQUE)
    workspace = None
    if os.environ.get("SWAYSOCK"):
        outputs = json.loads(subprocess.check_output(["swaymsg", "-r", "-t", "get_workspaces"], timeout=3))
        workspace = next(w["name"] for w in outputs if w.get("focused"))

    def activate(app):
        app.hold()
        dialog = Gtk.AlertDialog(message=title, detail=body[:12000],
                                 buttons=["Vazgeç", "İzin ver"], cancel_button=0, default_button=0)

        def chosen(source, result):
            try:
                approved = source.choose_finish(result) == 1
            except GLib.Error:
                approved = False
            print(json.dumps(dict(approve=approved)), flush=True)
            app.quit()

        dialog.choose(None, None, chosen)
        if workspace is not None:
            attempts = [0]

            def focus_approval():
                attempts[0] += 1
                tree = json.loads(subprocess.check_output(["swaymsg", "-r", "-t", "get_tree"], timeout=3))
                def owns(node):
                    return node.get("pid") == os.getpid() or any(owns(n) for n in node.get("nodes", []) + node.get("floating_nodes", []))
                if not owns(tree):
                    return attempts[0] < 30
                target = f"[pid={os.getpid()}]"
                command = (target + " move container to workspace " + json.dumps(workspace) + "; "
                           + target + " floating enable; " + target + " focus")
                subprocess.run(["swaymsg", "-q", command], timeout=3, check=True)
                return False
            GLib.timeout_add(50, focus_approval)

    app.connect("activate", activate)
    app.run([])


if __name__ == "__main__":
    from freefall_lifecycle import bind_to_parent
    bind_to_parent()
    main()

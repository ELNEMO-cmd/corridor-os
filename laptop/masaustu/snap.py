"""Window snapping for the Corridor sway session.
usage: snap.py left|right|center|tile|float [--id CON_ID]
left/right: floating, half of the usable workspace; center: floating 70%x80%; tile: back to tiled; float: toggle."""
import json, subprocess, sys

def sway(*args):
    return subprocess.run(["swaymsg", *args], capture_output=True, text=True, timeout=5)

def js(*args):
    return json.loads(sway("-t", *args).stdout)

def find(node, pred, ws=None):
    """(container, workspace name) for the first container matching pred."""
    if node.get("type") == "workspace":
        ws = node.get("name")
    if pred(node):
        return node, ws
    for child in node.get("nodes", []) + node.get("floating_nodes", []):
        found = find(child, pred, ws)
        if found:
            return found
    return None

def main(argv):
    if not argv or argv[0] not in ("left", "right", "center", "tile", "float"):
        print(__doc__); return 2
    action = argv[0]
    dry = "--dry" in argv; nomove = "--no-move" in argv
    tree = js("get_tree")
    if "--id" in argv:
        want = int(argv[argv.index("--id") + 1]); pred = lambda n: n.get("id") == want
    else:
        pred = lambda n: n.get("focused")
    hit = find(tree, pred)
    if not hit or hit[0].get("type") not in ("con", "floating_con") or not (hit[0].get("app_id") or hit[0].get("window_properties")):
        return 1                          # nothing window-like (e.g. the Home panel layer)
    con, con_ws = hit; con_id = con["id"]
    visible = next((w for w in js("get_workspaces") if w.get("focused")), None)
    if not visible or visible["name"] != con_ws:
        print("refusing: window is not on the visible workspace"); return 1
    sel = f"[con_id={con_id}]"
    if action == "tile":
        sway(sel, "fullscreen", "disable"); sway(sel, "floating", "disable"); return 0
    if action == "float":
        sway(sel, "floating", "toggle"); return 0
    ws = next((w for w in js("get_workspaces") if w.get("focused")), None)
    if not ws:
        return 1
    r = ws["rect"]                       # usable area (bars/gaps already excluded)
    x, y, w, h = r["x"], r["y"], r["width"], r["height"]
    if action == "left":     box = (x, y, w // 2, h)
    elif action == "right":  box = (x + w // 2, y, w - w // 2, h)
    else:                    box = (x + int(w * .15), y + int(h * .1), int(w * .7), int(h * .8))
    cmd = f"{sel} fullscreen disable, floating enable, resize set width {box[2]} px height {box[3]} px"
    if not nomove:
        cmd += f", move absolute position {box[0]} px {box[1]} px"
    if dry:
        print(cmd); return 0
    r = sway(cmd)
    return 0 if r.returncode == 0 else 1

sys.exit(main(sys.argv[1:]))

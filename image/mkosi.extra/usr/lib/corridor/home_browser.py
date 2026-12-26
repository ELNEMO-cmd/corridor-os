"""Read and use the page in the focused Brave window through the accessibility tree (AT-SPI).

Runs as a short-lived helper: `home_browser.py '{"op": ...}'` prints one JSON object. It never
sees cookies, passwords or the profile; it can do what a screen reader can. Brave must have been
started with --force-renderer-accessibility.
"""
import json
import re
import subprocess
import sys
import time
import warnings

warnings.simplefilter("ignore")
CLICKABLE = {"link", "push button", "button", "toggle button", "check box", "radio button", "menu item",
             "page tab", "combo box", "list item", "option"}
FIELDS = {"entry", "text", "combo box", "spin button", "search box"}
SKIP = {"scroll bar", "separator", "image", "static"}
TOOLBAR = {"geri": ("Back", "Geri"), "ileri": ("Forward", "İleri"), "yenile": ("Reload", "Yeniden yükle", "Yenile"),
           "yer_imi": ("Bookmark this tab", "Bu sekmeyi yer işaretlerine ekle", "Edit bookmark for this tab"),
           "yeni_sekme": ("New Tab", "Yeni Sekme", "Yeni sekme")}
LIMIT = 6000          # nodes visited
SECONDS = 9


class BrowserError(Exception):
    """Fixed local messages only."""


class HumanCheck(Exception):
    """The site wants to see a person. The assistant never answers that; the user does."""


SEARCHY = re.compile(r"\b(?:search|ara|arama|find|bul)\b")
HUMAN = re.compile(r"captcha|(?:verify|confirm|prove)\w* (?:that )?you(?:'re| are) (?:a )?human|human verification|not a robot|unusual traffic|"
                   r"are you a robot|checking your browser|just a moment|robot olmad|insan oldugun|olagandisi trafik|guvenlik dogrulamasi")


def human_check(page):
    inside = [i for i in page["items"] if i["page"]]
    words = fold(" ".join([page["title"], *page["text"][:12], *(i["name"] for i in inside[:25])]))
    # Short pages only: an article about captchas is not a check.
    return len(inside) < 30 and (HUMAN.search(words) is not None
                                 or len(inside) < 12 and any(fold(i["name"]) in ("verify", "dogrula") for i in inside))


def fold(text):
    text = text.replace("İ", "i").replace("I", "ı").lower().translate(str.maketrans("çğıöşüâîû", "cgiosuaiu"))
    return " ".join(re.sub(r"[^\w%+#.@/-]+", " ", text).split())


def score(wanted, name):
    """How well an element's name answers the request; 0 = no match."""
    a, b = fold(wanted), fold(name)
    if not a or not b:
        return 0
    if a == b:
        return 100
    if b.startswith(a) and len(a) >= 3:
        return 80 - min(len(b) - len(a), 30)
    words = a.split()
    if len(a) >= 3 and re.search(r"(?<!\w)" + re.escape(a) + r"(?!\w)", b):
        return 60 - min(len(b) - len(a), 30)
    if len(words) > 1 and all(w in b.split() for w in words):
        return 40
    return 0


def pick(items, wanted, roles):
    """Best element; refuses a tie between different names instead of guessing."""
    ranked = sorted(((score(wanted, i["name"]), i) for i in items if i["role"] in roles), key=lambda x: -x[0])
    ranked = [x for x in ranked if x[0] > 0]
    if not ranked:
        return None
    best = [i for s, i in ranked if s == ranked[0][0]]
    best = [i for i in best if not i.get("offscreen")] or best
    if len({fold(i["name"]) for i in best}) > 1:
        raise BrowserError("Birden çok benzer öğe var: " + ", ".join(sorted({i["name"][:40] for i in best})[:5]))
    return best[0]


def sway(*args):
    return subprocess.run(["swaymsg", *args], capture_output=True, text=True, timeout=4).stdout


def brave_window():
    """(con_id, title) of the focused, else most recently used, Brave window on this desktop."""
    found = []

    def walk(node, rank):
        if node.get("app_id") in ("brave-browser", "brave") or (node.get("window_properties") or {}).get("class") == "Brave-browser":
            found.append((not node.get("focused"), rank, node["id"], node.get("name") or ""))
        order = {cid: i for i, cid in enumerate(node.get("focus", []))}
        for child in node.get("nodes", []) + node.get("floating_nodes", []):
            walk(child, rank + (order.get(child.get("id"), 99),))
    walk(json.loads(sway("-r", "-t", "get_tree") or "{}"), ())
    if not found:
        raise BrowserError("Açık Brave penceresi yok.")
    found.sort()
    return found[0][2], found[0][3]


def connect():
    import gi
    gi.require_version("Atspi", "2.0")
    from gi.repository import Atspi
    Atspi.init()
    Atspi.set_timeout(3000, 8000)
    return Atspi


def frame(Atspi, title, pid=None):
    desktop = Atspi.get_desktop(0)
    frames = []
    for i in range(desktop.get_child_count()):
        app = desktop.get_child_at_index(i)
        if app is None or "brave" not in (app.get_name() or "").lower():
            continue
        for k in range(app.get_child_count()):
            win = app.get_child_at_index(k)
            if win is not None and win.get_role_name() == "frame":
                frames.append(win)
    if not frames:
        raise BrowserError("Brave erişim modu kapalı. Brave'i tamamen kapatıp yeniden aç.")
    plain = title.removesuffix(" - Brave")
    for win in frames:
        if (win.get_name() or "").removesuffix(" - Brave") == plain:
            return win
    if len(frames) > 1 and any(w.get_state_set().contains(Atspi.StateType.ACTIVE) for w in frames) is False:
        raise BrowserError("Brave penceresi ayırt edilemedi. Hedef pencereye bir kez tıkla.")
    active = [w for w in frames if w.get_state_set().contains(Atspi.StateType.ACTIVE)]
    return (active or frames)[0]


BLOCKS = {"paragraph", "heading", "list", "list item", "table", "table row", "section", "article", "form", "landmark", "image",
          "block quote", "description list", "document web", "header", "footer", "embedded", "internal frame"}


def full_text(Atspi, node, limit=600, depth=0):
    """An element's words with its inline children (links, bold, dates) in place; block children stay out."""
    own = Atspi.Text.get_text(node, 0, limit) or ""
    if "\ufffc" not in own or depth > 3:
        return own.replace("\ufffc", " ")
    parts, count = [], 0
    for piece in re.split("(\ufffc)", own):
        if piece != "\ufffc":
            parts.append(piece)
            continue
        try:
            child = Atspi.Hypertext.get_link(node, count).get_object(0)
            parts.append(" " if child.get_role_name() in BLOCKS else full_text(Atspi, child, 200, depth + 1) or " ")
        except Exception:
            parts.append(" ")
        count += 1
    return "".join(parts)[:limit]


def inner_text(Atspi, node, limit=120):
    """Visible words inside an element, in reading order."""
    words, stack, seen = [], [node], 0
    while stack and seen < 40 and sum(map(len, words)) < limit:
        item = stack.pop()
        seen += 1
        own = " ".join((Atspi.Text.get_text(item, 0, 200) or "").replace("\ufffc", " ").split())
        if own:
            words.append(own)
        children = [item.get_child_at_index(i) for i in range(min(item.get_child_count(), 20))]
        stack.extend(c for c in reversed(children) if c is not None)
    return " ".join(words)[:limit]


def collect(Atspi, root, rows=400):
    """Showing elements in reading order, plus the page's title, address and visible text."""
    end, seen = time.monotonic() + SECONDS, 0
    page = dict(title="", url="", items=[], text=[], below=[])
    stack = [(root, False, None)]
    while stack and seen < (LIMIT if rows <= 400 else 4 * LIMIT) and time.monotonic() < end:
        node, inside, card = stack.pop()     # card: the link this node sits in
        seen += 1
        try:
            role = node.get_role_name()
            states = node.get_state_set()
            name = " ".join((node.get_name() or "").split())
            showing = states.contains(Atspi.StateType.SHOWING)
            # Laid out but scrolled away: readable and clickable without scrolling.
            offscreen = inside and not showing and states.contains(Atspi.StateType.VISIBLE)
            if role == "document web":
                if not showing:
                    continue
                inside, page["title"] = True, name
            if not inside and role == "entry" and fold(name) in ("address and search bar", "adres ve arama cubugu"):
                page["url"] = Atspi.Text.get_text(node, 0, 400) or ""
            if (showing or offscreen) and not name and inside and role in ("link", "button", "push button"):
                name = inner_text(Atspi, node)      # cards are often links without a name of their own
            if inside and not name and role in FIELDS and (showing or offscreen):
                name = ((node.get_attributes() or {}).get("placeholder-text") or node.get_description() or "Adsız alan").strip()
            if (showing or offscreen) and name and role not in SKIP and (role in CLICKABLE or role in FIELDS or role == "password text"):
                page["items"].append(dict(node=node, role=role, name=name[:120], page=inside, offscreen=offscreen,
                                          editable=role != "combo box" or states.contains(Atspi.StateType.EDITABLE),
                                          enabled=states.contains(Atspi.StateType.ENABLED)))
                if role == "link":
                    card = page["items"][-1]
            elif inside and (showing or offscreen) and role != "document web" and len(page["below" if offscreen else "text"]) < rows:
                # Any element's own words (tables and plain blocks too); U+FFFC stands for a child element.
                own = full_text(Atspi, node) if role not in ("static", "image", "separator") else ""
                body = re.sub(r"\s*\[\s*(?:\d+|not \d+)\s*\]", "", " ".join(own.split())) or (name if role == "heading" else "")
                if role == "heading" and card and body and body not in card["name"]:
                    card["name"] = (body + " · " + card["name"])[:120]
                    card["card"] = True
                if len(body) > 1 and re.search(r"\w", body):
                    page["below" if offscreen else "text"].append(("# " if role == "heading" else "") + body[:600])
            for i in range(min(node.get_child_count(), 400) - 1, -1, -1):
                child = node.get_child_at_index(i)
                if child is not None:
                    stack.append((child, inside, card))
        except Exception:
            continue      # a node vanished while the page was changing
    return page


def describe(page):
    lines, used, names = [], 0, set()
    # Content cards before menus, what is on the screen before what is below it.
    for item in sorted(page["items"], key=lambda i: (i["offscreen"], not i.get("card"))):
        if not item["page"] or (item["role"], item["name"]) in names:
            continue
        names.add((item["role"], item["name"]))
        kind = "alan" if item["role"] in FIELDS and item["editable"] else "bağlantı" if item["role"] == "link" else "düğme"
        line = f"- {kind}: {item['name'][:80]}"
        if used + len(line) > 1700 or len(lines) >= 50:
            lines.append("- …")
            break
        lines.append(line)
        used += len(line)
    listed = {i["name"] for i in page["items"] if i["page"]}      # menus are listed below as elements
    text = " / ".join(t for t in dict.fromkeys(page["text"]) if t not in listed)[:1500]
    below = " / ".join(t for t in dict.fromkeys(page["below"]) if len(t) > 40 or t.startswith("# "))[:max(300, 1900 - len(text))]
    if below:
        text += "\nEkranın altında kalan kısım: " + below
    return f"Başlık: {page['title'][:150]}\nAdres: {page['url'][:200]}\nMetin: {text}\nÖğeler:\n" + "\n".join(lines)


def find(page, wanted):
    """Places in the whole page that mention the words, each with the few entries that follow it."""
    rows = [r for r in dict.fromkeys(page["text"] + page["below"])]
    lower = lambda t: t.replace("İ", "i").replace("I", "ı").lower()
    for clean in (lower, fold):      # "öldü" must not find "oldu" while the exact spelling exists
        words = [re.compile(r"(?<!\w)" + re.escape(w[:max(3, len(w) - 1)])) for w in clean(wanted).split() if len(w) > 1]
        places = [i for i, row in enumerate(rows) if words and all(w.search(clean(row)) for w in words)]
        if places:
            break
    places.sort(key=lambda i: len(rows[i]) > 220)     # facts in boxes and tables before long paragraphs
    hits, used = [], set()
    for i in places:
        if i not in used and len(hits) < 7:
            span = range(i, i + (1 if len(rows[i]) > 120 else 4))
            used.update(span)
            hits.append(" / ".join(rows[k] for k in span if k < len(rows))[:600])
    return hits


def act(node):
    names = [(node.get_action_name(i) or "").lower() for i in range(node.get_n_actions())]
    index = next((i for i, n in enumerate(names) if n in ("click", "press", "jump", "activate", "open", "select")), 0)
    if not names or not node.do_action(index):
        raise BrowserError("Öğe tıklamayı kabul etmedi.")


def key(name):
    import freefall_keyboard
    freefall_keyboard.press([name])


def paste(text):
    """Replace the focused field's text; wtype handles any Unicode and leaves the clipboard alone."""
    # The first -s lets the app take the new keymap; without it the first letter is lost.
    subprocess.run(["wtype", "-s", "200", "-M", "ctrl", "a", "-m", "ctrl"], check=True, timeout=5)
    subprocess.run(["wtype", "-s", "200", "-d", "4", "--", text], check=True, timeout=20)
    time.sleep(.3)


def focused(Atspi, node):
    try:
        return node.get_state_set().contains(Atspi.StateType.FOCUSED)
    except Exception:
        return False


def content(Atspi, node):
    try:
        return " ".join((Atspi.Text.get_text(node, 0, 1000) or "").replace("\ufffc", " ").split())
    except Exception:
        return ""


def main(req):
    op = req["op"]
    cid, title = brave_window()
    Atspi = connect()
    root = frame(Atspi, title)
    page = collect(Atspi, root)
    if op in ("oku", "tikla", "yaz") and human_check(page):
        raise HumanCheck
    if op == "oku" and req.get("ara"):
        hits = find(collect(Atspi, root, rows=5000), req["ara"])
        found = "\n".join("- " + h for h in hits) if hits else "Sayfanın hiçbir yerinde geçmiyor."
        return dict(ok=True, title=page["title"], url=page["url"],
                    detail=f"Başlık: {page['title'][:150]}\nAdres: {page['url'][:200]}\n“{req['ara'][:60]}” geçen yerler:\n{found}")
    if op == "oku":
        return dict(ok=True, title=page["title"], url=page["url"], detail=describe(page))
    if op in TOOLBAR:
        item = next((i for n in TOOLBAR[op] for i in page["items"] if not i["page"] and fold(i["name"]) == fold(n)), None)
        if item is None:
            raise BrowserError("Tarayıcı düğmesi bulunamadı.")
        if op == "yer_imi" and fold(item["name"]).startswith("edit bookmark"):
            return dict(ok=True, title=page["title"], detail="Bu sayfa zaten yer imlerinde.")
        if req.get("dry"):
            return dict(ok=True, name=item["name"], role=item["role"])
        if op in ("geri", "ileri"):
            if not item["enabled"]:
                raise BrowserError("Gidilecek " + ("önceki" if op == "geri" else "sonraki") + " sayfa yok.")
            act(item["node"])
            end = time.monotonic() + 2.5
            while time.monotonic() < end and brave_window()[1] == title:
                time.sleep(.2)
            if brave_window()[1] == title:   # the button sometimes ignores the action: use the keyboard
                sway(f"[con_id={cid}] focus")
                subprocess.run(["wtype", "-s", "200", "-M", "alt", "-k", "Left" if op == "geri" else "Right", "-m", "alt"],
                               check=True, timeout=5)
        else:
            act(item["node"])
        if op == "yer_imi":
            time.sleep(.6)
            sway(f"[con_id={cid}] focus")
            key("Escape")          # the page is saved as soon as the bubble opens; just close it
    elif op in ("tikla", "yaz"):
        wanted, roles = req["oge"], CLICKABLE if op == "tikla" else FIELDS | {"password text"}
        # A combo box is either a search field or a plain drop-down list; only the first takes text.
        inside = [i for i in page["items"] if i["page"] and (op == "tikla" or i["editable"])]
        item = pick(inside, wanted, roles)
        if item is None and op == "yaz" and (opener := pick([i for i in page["items"] if i["page"] and not i["offscreen"]], wanted,
                                                          {"button", "push button"})) and SEARCHY.search(fold(opener["name"])):
            # A "search" button that opens the real box when pressed.
            act(opener["node"])
            time.sleep(.8)
            root = frame(Atspi, title)
            page = collect(Atspi, root)
            fresh = [i for i in page["items"] if i["page"] and i["role"] in roles and i["editable"]]
            item = next((i for i in fresh if focused(Atspi, i["node"])), fresh[0] if len(fresh) == 1 else None)
            inside = fresh or inside
        if item is None and op == "yaz":
            fields = [i for i in inside if i["role"] in roles]
            item = fields[0] if len(fields) == 1 else None
        if item is None:
            options = ", ".join(dict.fromkeys(i["name"][:40] for i in inside if i["role"] in roles))[:400]
            raise BrowserError(f"“{wanted[:60]}” sayfada görünmüyor. Görünenler: {options or 'yok'}")
        if item["role"] == "password text":
            raise BrowserError("Parola alanına yazmıyorum. Parolayı kendin gir.")
        uri = ""
        if item["role"] == "link":
            try:
                uri = (item["node"].get_hyperlink().get_uri(0) or "")[:2000]
            except Exception:
                pass
        found = dict(name=item["name"], role=item["role"], uri=uri, url=page["url"])
        if req.get("dry"):
            return dict(ok=True, **found)
        if req.get("expect") != found:
            raise BrowserError("Sayfa değişti; öğe artık aynı değil.")
        if op == "tikla":
            act(item["node"])
        else:
            sway(f"[con_id={cid}] focus")
            try:
                item["node"].grab_focus()
            except Exception:
                pass                  # some fields refuse it but accept the click below
            time.sleep(.15)
            if not focused(Atspi, item["node"]):
                try:
                    act(item["node"])
                except Exception:
                    pass              # the page may have swapped the field; checked below
                time.sleep(.2)
            seen = collect(Atspi, frame(Atspi, title))["items"]
            now = [i for i in seen if i["page"] and i["role"] in FIELDS | {"password text"} and focused(Atspi, i["node"])]
            if not now and item["role"] == "combo box" and any(
                    i["page"] and i["role"] in ("list item", "option", "menu item") and focused(Atspi, i["node"]) for i in seen):
                # Search pop-ups keep the keyboard in the box but report the highlighted suggestion as focused.
                # What was typed is still read back from the box before Enter.
                now = [item]
            if not now or now[0]["role"] == "password text":
                raise BrowserError("Alan odağı almadı; yazılmadı.")   # never type into an unknown place
            want = " ".join(req["yazi"].split())
            for attempt in range(2):
                paste(req["yazi"])
                # Pages may swap the field for another one on focus: read whichever field has the focus now.
                end, done = time.monotonic() + 2.5, False
                while not done and time.monotonic() < end:   # a busy page shows the text late
                    live = [i["node"] for i in collect(Atspi, frame(Atspi, title))["items"]
                            if i["page"] and i["role"] in FIELDS and focused(Atspi, i["node"])]
                    done = any(content(Atspi, n)[:900] == want[:900] for n in live + [item["node"]])
                    if not done:
                        time.sleep(.2)
                if done:
                    break
            else:
                raise BrowserError("Yazı alana doğru girmedi; gönderilmedi.")
            if req.get("enter"):
                time.sleep(.15)
                key("Return")
    else:
        raise BrowserError("Bilinmeyen tarayıcı işlemi.")
    if op == "yer_imi":
        time.sleep(.3)
        again = collect(Atspi, frame(Atspi, title))
        if not any(fold(i["name"]).startswith("edit bookmark") for i in again["items"] if not i["page"]):
            raise BrowserError("Yer imi eklendiği doğrulanamadı.")
        return dict(ok=True, title=page["title"], detail=f"Yer imlerine eklendi: {page['title'][:150]}")
    # Wait for the window title to change; a click may also change only part of the page.
    end = time.monotonic() + (4 if op in ("geri", "ileri") or req.get("enter") else 2.5)
    after = title
    while time.monotonic() < end and after == title:
        time.sleep(.25)
        try:
            after = brave_window()[1]
        except BrowserError:
            break
    if op in ("geri", "ileri") and after == title:
        raise BrowserError("Sayfa değişmedi.")
    time.sleep(.4)
    did = {"tikla": "Tıklandı: ", "yaz": "Yazıldı: "}.get(op)
    did = did + item["name"][:80] + " · " if did else ""
    return dict(ok=True, title=after, detail=did + ("Şimdiki sayfa: " if after != title else "Yapıldı; sayfa başlığı aynı: ")
                + after.removesuffix(" - Brave")[:150])


if __name__ == "__main__":
    try:
        out = main(json.loads(sys.argv[1]) if len(sys.argv) > 1 else json.load(sys.stdin))
    except HumanCheck:
        out = dict(ok=False, code="human", message="Bu site insan doğrulaması istiyor. Onu yalnız sen yapabilirsin; "
                   "sayfada tamamladıktan sonra isteğini tekrarla.")
    except BrowserError as error:
        out = dict(ok=False, message=str(error))
    except Exception as error:      # noqa: BLE001 - never print page data or a traceback
        out = dict(ok=False, message=f"Tarayıcıya ulaşılamadı ({type(error).__name__}).")
    print(json.dumps(out, ensure_ascii=False))

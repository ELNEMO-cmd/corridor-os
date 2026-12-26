import subprocess, time
import core
bad = 0
def show(): return {d.number: (d.mode, ''.join(w.title for w in d.windows)) for d in core.read_state().desktops}
def check(name, ok):
    global bad; bad += not ok; print('OK ' if ok else 'HATA', name, '' if ok else show(), flush=True)
ids = {w.title: w.id for w in core.read_state().desktops[0].windows}

def windows(n):
    return {w.title:w for d in core.read_state().desktops if d.number == n for w in d.windows}


check("ilk pencereler", set(ids) == set("ABCDE"))
for mode in ("yan", "alt", "sekme", "izgara"):
    core.set_mode(1, mode)
    wins = windows(1)
    check(mode, set(wins) == set(ids) and all(w.floating for w in wins.values())
          and len({w.rect for w in wins.values()}) == 5)
    if mode == "izgara":
        check("izgara", .9 < sum(w.rect[2]*w.rect[3] for w in wins.values()) <= 1.03)
before = windows(1)["B"]
core.move_window(ids["B"], 1, 2)
after = windows(2)["B"]
check("konum ve boyut", after.floating and before.rect == after.rect)
check("önizleme", bool(after.preview))
core.move_window(ids["C"], 1, 2)
core.set_mode(2, "alt")
check("gizli düzen", core.read_state().focused == "1" and set(windows(2)) == {"B","C"})
check("boş numara", core.free_number(core.read_state()) == 3)
core.move_window(ids["A"], 1, 3)
core.focus_window(ids["C"], 2)
wins = windows(2)
check("odak", wins["C"].focused and core.read_state().focused == "2")
check("ertelenen düzen", all(w.rect[2] > .95 for w in wins.values())
      and abs(wins["B"].rect[1]-wins["C"].rect[1]) > .45)
subprocess.run(['swaymsg', '-q', f"[con_id={ids['C']}] fullscreen enable"]); core.move_window(ids['C'], 2, 3); check('tam ekran tasinir', 'C' in show()[3][1])
for f, a in ((core.move_window, (ids['A'], 1, 2)), (core.move_window, (ids['A'], 3, 0)), (core.set_mode, (3, 'x')), (core.set_mode, (77, 'yan'))):
    try: f(*a); check('hata bekleniyordu', False)
    except core.CoreError as e: check('red: ' + str(e), True)
got = []; core.subscribe(got.append); time.sleep(.6)
subprocess.run(['swaymsg', '-q', '-t', 'send_tick', core.TOGGLE]); time.sleep(.3); check('tick ile ac', 'toggle' in got)
got.clear(); subprocess.run(['wtype', '-s', '200', '-M', 'logo', '-k', 'Tab', '-m', 'logo']); time.sleep(.5); check('Super+Tab', 'toggle' in got)
core.focus_window(ids['C'], 3); subprocess.run(['wtype', '-s', '200', '-M', 'logo', '-M', 'shift', '-k', '1', '-m', 'shift', '-m', 'logo']); time.sleep(.6); check('Super+Shift+1 tasir', 'C' in show().get(1, ('', ''))[1])
subprocess.run(['wtype', '-s', '200', '-M', 'logo', '-k', '2', '-m', 'logo']); time.sleep(.4); check('Super+2 gider', core.read_state().focused == '2')
core.close_window(ids['B'], 2); time.sleep(.4); check('kapat', 'B' not in str(show()))
print('SONUC', 'TAMAM' if not bad else f'{bad} HATA')
raise SystemExit(bool(bad))

#!/bin/bash
# NEST_SCALE=1.5 NEST_TAIL=60 dbus-run-session -- bash ../night/nest.sh OUT 100 bash test_ekran.sh   (isolated hidden desktop, a home folder of its own)
# Real clicks and keys; dragging and pasting a PDF into a page in Brave (new empty profile).
W=$(cd "$(dirname "$0")" && pwd); P0=~/.local/share/corridor-local/masaustu/ptr.py; PL=~/.local/share/corridor/freefall/home-lib; O=${O:-$(mktemp -d /tmp/corridor-dosya.XXXXXXXX)}; echo "Output: $O"
export HOME=$O/ev XDG_DATA_HOME=$O/ev/.local/share XDG_CONFIG_HOME=$O/ev/.config PYTHONDONTWRITEBYTECODE=1 GTK_A11Y=none; mkdir -p $HOME/{Downloads,Belgeler,Resimler} $XDG_DATA_HOME $XDG_CONFIG_HOME
printf '%%PDF-1.4\n%%%%EOF\n' > $HOME/Downloads/cv.pdf; echo merhaba > "$HOME/Downloads/bir not ışık.txt"; cp /usr/share/corridor/wallpapers/atlas-earthset.jpg $HOME/Downloads/ay.jpg; echo x > $HOME/Downloads/silinecek.txt
P(){ python3 -B -c "
import sys; sys.path.insert(0,'$PL'); import freefall_pointer as fp, time; from types import SimpleNamespace as N
v,b,*a=sys.argv[1:]; a=[int(x) for x in a]; f=N(label='HEADLESS-1',width=1920,height=1200)
if v=='drag': fp.time=N(monotonic=time.monotonic,sleep=lambda t: time.sleep(max(t,.09)))
fp.execute(N(verb='drag' if v=='drag' else 'click',args=dict(zip(('x1','y1','x2','y2'),a)) if v=='drag' else dict(x=a[0],y=a[1],button=b,count=2 if v=='cift' else 1)),f)" "$@"; sleep .8; }
K(){ wtype -s 200 "$@"; sleep .9; }; s(){ grim -s .6 $O/$1.png; }; d(){ echo "$1: $(cd $HOME && find Downloads Belgeler -type f | sort | tr '\n' '|')"; }
cat > $O/sayfa.html <<'H'
<title>bekliyor</title><body style="background:#223;color:#fff;font:30px sans-serif"><div id=d style="height:420px;border:4px dashed #8ff">Buraya bırak</div><input type=file id=i multiple>
<script>d.ondragover=e=>e.preventDefault();const t=(k,f)=>{const r=new FileReader();r.onload=()=>document.title=k+' '+[...f].map(x=>x.name+':'+x.size).join(',')+' '+r.result.slice(0,8);r.readAsText(f[0])};
d.ondrop=e=>{e.preventDefault();t('BIRAKILDI',e.dataTransfer.files)};document.onpaste=e=>{t('YAPISTI',e.clipboardData.files)}</script>
H
python3 -B $W/dosyalar.py $HOME/Downloads >$O/app.log 2>&1 & sleep 2.5; s 01-acilis
K -M ctrl -k 2 -m ctrl; s 02-liste; K -M ctrl -k 1 -m ctrl
brave-browser --user-data-dir=$O/brave --no-first-run --password-store=basic --ozone-platform=wayland "file://$O/sayfa.html" >/dev/null 2>&1 & sleep 6
b(){ swaymsg -rt get_tree | jq -r '[..|objects|select(.app_id?|strings|test("rave"))|.name][0]'; }
swaymsg -rt get_tree | jq -c '..|objects|select(.pid? and .type=="con")|[.app_id,.rect.x,.rect.y,.rect.width,.rect.height]'; s 03-yan-yana
X=500 Y=92 BX=1433 BY=366          # cv.pdf and the page, as they lie side by side on this screen
P drag left $X $Y $BX $BY; sleep 1; echo "surukleme: $(b)"; s 04-surukleme
P click left $X $Y; K -M ctrl -k c -m ctrl; P click left $BX $((BY+500)); K -M ctrl -k v -m ctrl; sleep 1; echo "yapistirma: $(b)"
P click left $X $Y; K -M ctrl -k v -m ctrl; sleep .5; s 05-ayni-ad; K -k Return; d "ikisini de tut"
K -M ctrl -k a -m ctrl; K -k Delete; sleep .5; d "hepsi cope"; K -M ctrl -k z -m ctrl; sleep .8; d "geri al"; s 06-geri
K -M ctrl -k f -m ctrl; K isik; s 07-ara; K -k Escape
P click right $X $Y; s 08-sag-tik; K -k Escape; P click left $X $Y; K -k space; s 09-onizle; K -k Escape
grep -vE "portal|a11y|^$|dconf" $O/app.log | head; echo DONE

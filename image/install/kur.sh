#!/bin/bash
# Corridor OS yeni imaj kurulumu. Çalışan sisteme (r2) dokunmaz; yeni imaj onun YANINA konur.
#   sudo bash kur.sh kontrol   hiçbir şey yazmadan her şeyi denetle
#   sudo bash kur.sh dene      yeni imajı yerleştir, YALNIZ bir sonraki açılışta dene
#   sudo bash kur.sh kalici    (yeni imaj açıkken) onu varsayılan yap
#   sudo bash kur.sh geri      eski imajı (r2) yeniden varsayılan yap
set -euo pipefail
D=$(cd "$(dirname "$0")" && pwd); V=2026.12.22-r3; IMG=root-$V.erofs
PART=00000005-0000-4000-8000-000000000005; NEW=000B; OLD=000A; M=/run/corridor-kur; E=$M/esp; P=$M/data
die(){ echo "DURDU: $*" >&2; exit 1; }
[ "$(id -u)" = 0 ] || die "sudo ile çalıştır"
cleanup(){ mountpoint -q $E && umount $E; mountpoint -q $P && umount $P; rmdir $E $P $M 2>/dev/null || true; }
trap cleanup EXIT
efi(){ python3 -I - "$@" <<'PY'
import array, fcntl, os, struct, sys
V='/sys/firmware/efi/efivars/'; G='-8be4df61-93ca-11d2-aa0d-00e098032b8c'
def raw(n): return open(V+n+G,'rb').read()
def put(n,data):
    p=V+n+G; old=None
    if os.path.exists(p):                      # efivarfs marks existing variables immutable
        fd=os.open(p,os.O_RDONLY); fl=array.array('i',[0]); fcntl.ioctl(fd,0x80086601,fl,True); old=fl[0]
        fl[0]=old & ~0x10; fcntl.ioctl(fd,0x40086602,fl); os.close(fd)
    with open(p,'wb') as f: f.write(struct.pack('<I',7)+data)
def order(): d=raw('BootOrder')[4:]; return [struct.unpack_from('<H',d,i)[0] for i in range(0,len(d),2)]
def path_of(n):
    d=raw(f'Boot{n:04X}')[4:]; attr,fplen=struct.unpack_from('<IH',d,0); i=6
    while d[i:i+2]!=b'\0\0': i+=2
    return attr,d[i+2:i+2+fplen]
def nodes(fp):
    j=0
    while j<len(fp):
        l=struct.unpack_from('<H',fp,j+2)[0]; yield fp[j:j+l]; j+=l
cmd=sys.argv[1]; new,old=(int(x,16) for x in sys.argv[2:4])
if cmd=='show': print('Sıra:',' '.join(f'{o:04X}' for o in order()),'| şu an:',f"{struct.unpack('<H',raw('BootCurrent')[4:])[0]:04X}")
elif cmd=='check':
    p=[n[4:].decode('utf-16le').rstrip('\0').lower() for n in nodes(path_of(old)[1]) if n[0]==4 and n[1]==4]
    assert p==['\\efi\\corridor2\\shimx64.efi'],p
    if os.path.exists(V+f'Boot{new:04X}'+G):
        q=[n[4:].decode('utf-16le').rstrip('\0').lower() for n in nodes(path_of(new)[1]) if n[0]==4 and n[1]==4]
        assert q==['\\efi\\corridor3\\shimx64.efi'],('Boot%04X başkasına ait'%new,q)
elif cmd=='try':
    attr,fp=path_of(old); out=b''; done=0
    for n in nodes(fp):
        if n[0]==4 and n[1]==4:
            s=('\\EFI\\corridor3\\shimx64.efi\0').encode('utf-16le'); n=struct.pack('<BBH',4,4,4+len(s))+s; done+=1
        out+=n
    assert done==1
    put(f'Boot{new:04X}',struct.pack('<IH',attr|1,len(out))+'Corridor r3\0'.encode('utf-16le')+out)
    put('BootNext',struct.pack('<H',new)); assert raw('BootNext')[4:]==struct.pack('<H',new)
elif cmd=='first':
    o=[new]+[x for x in order() if x!=new]; put('BootOrder',b''.join(struct.pack('<H',x) for x in o)); assert order()==o
PY
}
find_esp(){ mkdir -p $E; for p in /dev/nvme0n1p1 /dev/nvme0n1p7; do mount -o ro "$p" $E 2>/dev/null || continue; [ -f $E/EFI/corridor2/grubx64.efi ] && { ESP=$p; umount $E; return; }; umount $E; done; ESP=zorin; [ -S /run/corridor/zorin.qga ] || die "açılış bölümünde EFI/corridor2 bulunamadı"; }
check(){
    [ "$(lsblk -no PARTUUID "$(findmnt -no SOURCE /run/corridor/data)" | tr A-F a-f)" = $PART ] || die "sistem beklenen bölümden çalışmıyor"
    (cd "$D" && sha256sum -c --quiet SHA256SUMS) || die "indirilen dosyalar bozuk"
    find_esp; efi check $NEW $OLD
    if [ "$ESP" = zorin ]; then python3 -I "$D/esp.py" check || die "açılış bölümü"; free=32; else
    mount -o ro "$ESP" $E; free=$(( $(stat -f -c '%a*%S' $E) / 1048576 )); umount $E; fi
    [ $free -ge 32 ] || [ -n "${HAVE3:-}" ] || die "açılış bölümünde yer yok ($free MB)"
    [ "$(stat -f -c '%a*%S' /home/kullanici | xargs -I{} sh -c 'echo $(({}))')" -gt $((600*1048576)) ] || die "diskte yer yok"
    echo "Denetim tamam (açılış bölümü: $ESP)."; efi show $NEW $OLD
}
case "${1:-}" in
kontrol) check ;;
dene)
    grep -q "$V" /usr/lib/corridor/VERSION && die "zaten $V çalışıyor"
    check; mkdir -p $P; mount /dev/disk/by-partuuid/$PART $P
    H=$P/$(findmnt -no FSROOT -T "$D" | sed 's#^/##')${D#"$(findmnt -no TARGET -T "$D")"}
    for f in $IMG $IMG.verity; do
        if [ ! -f $P/corridor/$f ]; then ln "$H/$f" $P/corridor/$f 2>/dev/null || cp "$D/$f" $P/corridor/$f; fi
        chown root:root $P/corridor/$f; chmod 644 $P/corridor/$f
    done
    sync; (cd $P/corridor && grep "erofs" "$D/SHA256SUMS" | sha256sum -c --quiet) || die "kopya bozuk"
    umount $P
    if [ "$ESP" = zorin ]; then python3 -I "$D/esp.py" put "$D/corridor.signed.efi" || die "açılış dosyası yazılamadı"; else
    mount "$ESP" $E; mkdir -p $E/EFI/corridor3
    cp $E/EFI/corridor2/shimx64.efi $E/EFI/corridor2/mmx64.efi $E/EFI/corridor3/; cp "$D/corridor.signed.efi" $E/EFI/corridor3/grubx64.efi; sync
    cmp "$D/corridor.signed.efi" $E/EFI/corridor3/grubx64.efi 2>/dev/null || [ "$(sha256sum < "$D/corridor.signed.efi")" = "$(sha256sum < $E/EFI/corridor3/grubx64.efi)" ] || die "açılış dosyası bozuk"
    umount $E; fi
    efi try $NEW $OLD; efi show $NEW $OLD
    echo "Hazır. Bilgisayarı yeniden başlatınca bir kez $V açılır. Sorun olursa tekrar yeniden başlat: r2 gelir." ;;
kalici) grep -q "$V" /usr/lib/corridor/VERSION || die "önce $V ile açmalısın (kur.sh dene, sonra yeniden başlat)"; efi first $NEW $OLD; efi show $NEW $OLD; echo "$V artık varsayılan." ;;
geri) efi first $OLD $NEW; efi show $NEW $OLD; echo "r2 varsayılan." ;;
*) sed -n 2,7p "$0"; exit 2 ;;
esac

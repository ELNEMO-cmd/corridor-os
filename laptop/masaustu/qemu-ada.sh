#!/bin/bash
# Started by corridord instead of QEMU (see kapi_katmani.sh).
#  - a door that takes the graphics card waits until the miner has let go of it. corridord starts QEMU at once; the
#    card was still busy ("Could not open '/dev/vfio/16': Device or resource busy") and the door was shown as failed
#  - corridord gives Windows up to 24 GB, all of it filled at the start, and leaves nothing for the desktop. One program
#    opened at that moment and the kernel killed Windows ("QMP disconnected"). Keep PAY free for the desktop
#  - Windows without the graphics card would get no screen at all: add a plain one, which the viewer shows over SPICE
#  - Windows gets a second control socket, so the card can be given back after it was unplugged and plugged in again
args=("$@")
MINER='^qemu-system-x86_64 -name corridor-miner '

kart_bos() {    # every VFIO group of this door can be opened (a group can be open only once)
    local group
    for group in "${groups[@]}"; do
        ( exec 3<>"/dev/vfio/$group" ) 2>/dev/null || return 1
    done
}

groups=()
for ((i = 0; i < $#; i++)); do
    if [[ ${args[i]} == vfio-pci,* && ${args[i]} =~ host=([0-9a-f:.]+) ]]; then
        link=$(readlink "${ADA_SYS:-/sys}/bus/pci/devices/${BASH_REMATCH[1]}/iommu_group") && group=${link##*/} &&
            [[ -c /dev/vfio/$group && " ${groups[*]} " != *" $group "* ]] && groups+=("$group")
    fi
done
if ((${#groups[@]})) && ! kart_bos; then
    start=${EPOCHREALTIME/[.,]/}
    pkill -TERM -f "$MINER"
    for ((try = 0; try < 160; try++)); do    # at most 8 s; then QEMU reports the real reason itself
        kart_bos && break
        ((try == 40)) && pkill -KILL -f "$MINER"
        sleep .05
    done
    echo "qemu-ada: waited $(((${EPOCHREALTIME/[.,]/} - start) / 1000)) ms for the graphics card" >&2
fi

PAY=6144 EN_AZ=8192 EN_COK=20480    # MiB; Windows at most 20 GiB, 6 left for the desktop
mib() { case $1 in *G) echo $((${1%G} * 1024)) ;; *M) echo "${1%M}" ;; *K) echo $((${1%K} / 1024)) ;; *[!0-9]*|'') echo 0 ;; *) echo $(($1 / 1048576)) ;; esac; }
bellek() {      # smaller Windows memory when the computer has not enough left
    local i m=-1 o=-1 want free
    for ((i = 0; i < ${#args[@]}; i++)); do
        [[ ${args[i]} == -m && ${args[i+1]:-} =~ ^[0-9]+[GMK]?$ ]] && m=$((i + 1))
        [[ ${args[i]} == memory-backend-*id=mem0,* && ${args[i]} =~ ,size=([0-9]+[GMK]?) ]] && o=$i want=$(mib "${BASH_REMATCH[1]}")
    done
    ((m >= 0 && o >= 0 && want > 0)) && [[ $(mib "${args[m]}") == "$want" || ${args[m]} == "$want" ]] || return 0
    # The image has no awk: with it this was always empty, counted as 0, and Windows never got more than 8 GiB.
    while read -r i free _; do [[ $i == MemAvailable: ]] && break; done < "${ADA_MEMINFO:-/proc/meminfo}"
    [[ $free =~ ^[0-9]+$ ]] || { echo "qemu-ada: cannot read the free memory, Windows memory stays at $want MiB" >&2; return 0; }
    free=$((free / 1024))
    local fit=$(((free - PAY) / 512 * 512))
    ((fit > EN_COK)) && fit=$EN_COK
    ((fit < EN_AZ)) && fit=$EN_AZ
    ((want > fit)) || return 0
    echo "qemu-ada: Windows memory $want -> $fit MiB ($free MiB available, $PAY kept for the desktop)" >&2
    args[o]=$(sed -E "s/,size=[0-9]+[GMK]?/,size=${fit}M/" <<< "${args[o]}")
    args[m]=${fit}M
}

for ((i = 0; i < $#; i++)); do
    if [[ ${args[i]} == -name && ${args[i+1]:-} == windows ]]; then
        bellek
        [[ " $* " == *" vfio-pci,"* ]] || args+=(-device "VGA,id=ada-ekran,vgamem_mb=32,edid=on,xres=1920,yres=1200")
        args+=(-qmp "unix:/run/corridor/windows-ada.qmp,server=on,wait=off")
        break
    fi
done
exec -a qemu-system-x86_64 "${ADA_QEMU:-/usr/bin/qemu-system-x86_64}" "${args[@]}"

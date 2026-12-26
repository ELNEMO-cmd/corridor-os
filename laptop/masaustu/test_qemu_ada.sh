#!/bin/bash
# bash test_qemu_ada.sh : no root, no card, no virtual machine; QEMU is replaced by a printer of its arguments
cd "$(dirname "$0")"; T=$(mktemp -d); trap 'rm -rf "$T"' EXIT; bad=0
printf '#!/bin/bash\nprintf "%%s\\n" "$@"\n' > $T/q; chmod +x $T/q 2>/dev/null
run() { echo "MemAvailable: $(($1 * 1024)) kB" > $T/mem; shift; ADA_SYS=$T/yok ADA_MEMINFO=$T/mem ADA_QEMU=$T/q bash qemu-ada.sh "$@" 2>$T/err; }
ok() { if [[ $2 == *"$3"* ]]; then echo "ok   $1"; else echo "FAIL $1: $2"; bad=1; fi; }
W=(-name windows -m 24G -object memory-backend-ram,id=mem0,size=24G,prealloc=on -device vfio-pci,host=0000:63:00.0)
ok "low memory shrinks -m"        "$(run 24000 "${W[@]}")" $'-m\n17408M'
ok "and the backend alike"        "$(run 24000 "${W[@]}")" "size=17408M,prealloc=on"
ok "never above 20 GiB"           "$(run 31000 "${W[@]}")" "size=20480M,prealloc=on"
ok "enough memory: untouched"     "$(run 31000 -name windows -m 16G -object memory-backend-ram,id=mem0,size=16G,prealloc=on)" "size=16G,prealloc=on"
ok "never below 8 GiB"            "$(run 9000 "${W[@]}")" "size=8192M"
Z=$(run 9000 -name zorin -m 7G,slots=1,maxmem=28G -object memory-backend-memfd,id=mem0,size=7G)
ok "zorin is not touched"         "$Z" "size=7G"
[[ $Z == *windows-ada* ]] && { echo "FAIL zorin got the windows socket"; bad=1; }
ok "MiB sizes"                    "$(run 20000 -name windows -m 24576M -object memory-backend-ram,id=mem0,size=24576M)" "size=13824M"
ok "no card: plain screen"        "$(run 31000 -name windows -m 16G -object memory-backend-ram,id=mem0,size=16G)" "VGA,id=ada-ekran"
exit $bad

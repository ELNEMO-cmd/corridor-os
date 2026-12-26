#!/bin/bash
# run through night/nest.sh: exercises core.py against a real (hidden) sway
cd "$(dirname "$0")"; swaymsg -q workspace number 1
for t in A B C D E; do alacritty -T $t -o window.dynamic_title=false & sleep .5; done; sleep 1
python3 -B test_core_live.py; echo DONE

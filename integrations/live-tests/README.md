# Live acceptance tests (Zorin / Windows doors)

Harmless apps only (calculator); never mail, deletes or settings. Requires the door to be running and sudo
(qemu-guest-agent sockets are root-only). Zorin needs `python3-pyatspi` (zorin-guest/install.sh) and Windows needs the
current daemons (`sudo python3 integrations/uia/install_uiad.py`).

    integrations/live-tests/run-live.sh windows [/path/to/corridor-assistant]
    integrations/live-tests/run-live.sh zorin   [/path/to/corridor-assistant]

Prints a metrics table (actions, acknowledged, UIA-verified, mean latency, errors) and keeps JSON + screenshots in
`/tmp/live-tests/<door>-<time>/`. Exit code 0 only if every action was acknowledged and no call failed.

Other tools here: `mcp.py` (scripted MCP client, one state_id per action), `worker.py` (drives
`corridor-assistant worker` like the Home bridge with a scripted approval policy; e.g. `--deny irreversible` to prove the
send gate), `crop.py` (dependency-free PNG crop for checking results), `qga_exec.py` (run a command in the Linux guest).


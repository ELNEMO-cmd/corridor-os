"""Architecture-independent hands transport; no desktop or model imports.

Python forwards whole tools (including ekran_gorevi). The Rust screen worker
owns observations, state IDs, TTL and audit; this layer never invents screen
states or retries potentially dispatched requests. Future remote transports can
implement Backend without changing MCP or the Goose planner.
"""
from dataclasses import dataclass
from typing import Callable, Protocol


class Backend(Protocol):
    @property
    def name(self) -> str: ...

    def request(self, payload: dict) -> dict: ...


@dataclass(frozen=True)
class RelayBackend:
    path: str
    send: Callable[[str, dict], dict]
    name: str = "hands-relay"

    def request(self, payload: dict) -> dict:
        return self.send(self.path, payload)

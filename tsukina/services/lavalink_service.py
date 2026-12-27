"""Lavalink multi-node configuration, health tracking, and failover manager."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class LavalinkNodeConfig:
    identifier: str
    host: str
    port: int
    password: str
    secure: bool = False

    def __post_init__(self) -> None:
        if not self.identifier.strip():
            raise ValueError("Lavalink node identifier cannot be empty.")
        if not self.host.strip():
            raise ValueError(f"Lavalink node {self.identifier!r} host cannot be empty.")
        if self.port < 1 or self.port > 65535:
            raise ValueError(f"Lavalink node {self.identifier!r} port must be 1-65535.")
        if not self.password:
            raise ValueError(f"Lavalink node {self.identifier!r} password cannot be empty.")

    @property
    def uri(self) -> str:
        scheme = "https" if self.secure else "http"
        return f"{scheme}://{self.host}:{self.port}"

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "identifier": self.identifier,
            "uri": self.uri,
            "secure": self.secure,
        }


@dataclass(slots=True)
class NodeRuntimeState:
    config: LavalinkNodeConfig
    connected: bool = False
    players: int = 0
    cpu_load: float | None = None
    memory_used_mb: float | None = None
    uptime_ms: int | None = None
    last_error: str | None = None
    reconnect_attempts: int = 0

    def to_public_dict(self) -> dict[str, Any]:
        return {
            **self.config.to_public_dict(),
            "connected": self.connected,
            "players": self.players,
            "cpu_load": self.cpu_load,
            "memory_used_mb": self.memory_used_mb,
            "uptime_ms": self.uptime_ms,
            "last_error": self.last_error,
            "reconnect_attempts": self.reconnect_attempts,
        }


def load_lavalink_nodes_from_env(env: dict[str, str] | None = None) -> list[LavalinkNodeConfig]:
    """Load LAVALINK_NODE_<N>_* entries when LAVALINK_ENABLED=true."""
    source = env if env is not None else os.environ
    enabled = source.get("LAVALINK_ENABLED", "false").strip().lower() in {"1", "true", "yes"}
    if not enabled:
        logger.info("Lavalink disabled (LAVALINK_ENABLED is not true).")
        return []

    nodes: list[LavalinkNodeConfig] = []
    for idx in range(1, 11):
        host = source.get(f"LAVALINK_NODE_{idx}_HOST", "").strip()
        if not host:
            continue
        port_raw = source.get(f"LAVALINK_NODE_{idx}_PORT", "2333").strip()
        try:
            port = int(port_raw)
        except ValueError:
            logger.warning("Skipping Lavalink node %d: invalid LAVALINK_NODE_%d_PORT.", idx, idx)
            continue
        password = source.get(f"LAVALINK_NODE_{idx}_PASSWORD", "")
        if not password:
            logger.warning("Lavalink node %d is missing LAVALINK_NODE_%d_PASSWORD.", idx, idx)
        identifier = source.get(f"LAVALINK_NODE_{idx}_IDENTIFIER", f"node-{idx}").strip() or f"node-{idx}"
        secure = source.get(f"LAVALINK_NODE_{idx}_SECURE", "false").strip().lower() in {"1", "true", "yes"}
        nodes.append(
            LavalinkNodeConfig(
                identifier=identifier,
                host=host,
                port=port,
                password=password,
                secure=secure,
            )
        )
    if not nodes:
        logger.warning("LAVALINK_ENABLED=true but no LAVALINK_NODE_<N>_HOST entries were found.")
    else:
        logger.info(
            "Loaded %d Lavalink node(s): %s",
            len(nodes),
            ", ".join(f"{n.identifier} ({n.host}:{n.port}, secure={n.secure})" for n in nodes),
        )
    return nodes


class LavalinkNodeManager:
    """Multi-node Lavalink registry, health monitor, and failover coordinator."""

    def __init__(self) -> None:
        self._nodes: dict[str, NodeRuntimeState] = {}
        self._guild_nodes: dict[int, str] = {}

    def register_nodes(self, configs: list[LavalinkNodeConfig]) -> None:
        for cfg in configs:
            if cfg.identifier in self._nodes:
                raise ValueError(f"Duplicate Lavalink node identifier: {cfg.identifier!r}")
            self._nodes[cfg.identifier] = NodeRuntimeState(config=cfg)

    def get_best_node(self) -> NodeRuntimeState | None:
        healthy = [n for n in self._nodes.values() if n.connected]
        if not healthy:
            return None
        return min(healthy, key=lambda n: n.players)

    def assign_guild(self, guild_id: int) -> NodeRuntimeState | None:
        node = self.get_best_node()
        if node is None:
            return None
        self._guild_nodes[guild_id] = node.config.identifier
        node.players += 1
        return node

    def mark_connected(self, identifier: str) -> None:
        state = self._nodes.get(identifier)
        if state is not None:
            state.connected = True
            state.last_error = None
            state.reconnect_attempts = 0

    def mark_disconnected(self, identifier: str, error: str | None = None) -> list[int]:
        state = self._nodes.get(identifier)
        if state is not None:
            state.connected = False
            state.last_error = error
            state.reconnect_attempts += 1
            state.players = 0
        affected = [gid for gid, nid in self._guild_nodes.items() if nid == identifier]
        for gid in affected:
            del self._guild_nodes[gid]
        return affected

    def failover_guild(self, guild_id: int, failed_identifier: str) -> NodeRuntimeState | None:
        if self._guild_nodes.get(guild_id) == failed_identifier:
            del self._guild_nodes[guild_id]
        return self.assign_guild(guild_id)

    async def connect_all(self, client: Any) -> int:
        if not self._nodes:
            return 0
        try:
            import wavelink  # type: ignore[import-not-found]
        except ImportError:
            logger.error("wavelink package is not installed; Lavalink disabled.")
            for state in self._nodes.values():
                state.connected = False
                state.last_error = "wavelink package is not installed."
            return 0

        wl_nodes = [
            wavelink.Node(
                identifier=s.config.identifier,
                uri=s.config.uri,
                password=s.config.password,
            )
            for s in self._nodes.values()
        ]
        try:
            await wavelink.Pool.connect(nodes=wl_nodes, client=client)
            for ident in self._nodes:
                self.mark_connected(ident)
            return len(wl_nodes)
        except Exception as exc:
            logger.warning("Lavalink Pool.connect failed: %s", exc)
            for ident in self._nodes:
                self.mark_disconnected(ident, str(exc))
            return 0

    def diagnostics(self) -> list[dict[str, Any]]:
        return [state.to_public_dict() for state in self._nodes.values()]

"""Evidence graph primitives for linking actions and conclusions."""

from __future__ import annotations

import time
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any, Mapping


@dataclass(slots=True, frozen=True)
class EvidenceNode:
    node_id: str
    kind: str
    run_id: str
    value: Any
    created_at: float = field(default_factory=time.time)
    metadata: Mapping[str, Any] = field(default_factory=dict)


@dataclass(slots=True, frozen=True)
class EvidenceEdge:
    source: str
    target: str
    relation: str
    run_id: str


class EvidenceGraph:
    """In-memory append-only graph. Hosts may persist exported records."""

    def __init__(self) -> None:
        self.nodes: dict[str, EvidenceNode] = {}
        self.edges: list[EvidenceEdge] = []

    def add(self, kind: str, value: Any, *, run_id: str, metadata: Mapping[str, Any] | None = None) -> EvidenceNode:
        node = EvidenceNode(uuid.uuid4().hex, kind, run_id, value, metadata=dict(metadata or {}))
        self.nodes[node.node_id] = node
        return node

    def link(
        self, source: EvidenceNode | str, target: EvidenceNode | str, *, relation: str, run_id: str
    ) -> EvidenceEdge:
        source_id = source.node_id if isinstance(source, EvidenceNode) else source
        target_id = target.node_id if isinstance(target, EvidenceNode) else target
        if source_id not in self.nodes or target_id not in self.nodes:
            raise KeyError("evidence edge references an unknown node")
        edge = EvidenceEdge(source_id, target_id, relation, run_id)
        self.edges.append(edge)
        return edge

    def export(self) -> dict[str, list[dict[str, Any]]]:
        return {"nodes": [asdict(node) for node in self.nodes.values()], "edges": [asdict(edge) for edge in self.edges]}

"""Project-wide blocking dependency graph validation for lifecycle safety."""

from __future__ import annotations

from collections import deque
from typing import Iterable

from .registry import AssetRecord, AssetStatus


class DependencyGraphError(ValueError):
    """Base error for invalid or unsafe project dependency graphs."""


class MissingBlockingDependencyError(DependencyGraphError):
    """A blocking reference does not resolve to an asset in this project."""


class DependencyCycleError(DependencyGraphError):
    """A blocking dependency cycle makes lifecycle automation unsafe."""


class BlockingDependencyError(DependencyGraphError):
    """An active or trash dependent prevents a referenced asset transition."""


class DependencyGraph:
    """Immutable snapshot of one project's dependency graph.

    Informational and external references are retained on records but are not
    traversed as local blocking edges. A blocking edge is directed from the
    dependent asset to the asset it references.
    """

    def __init__(self, records: Iterable[AssetRecord]) -> None:
        if isinstance(records, (str, bytes)):
            raise ValueError("records must be an iterable of AssetRecord values")
        try:
            snapshot = tuple(records)
        except TypeError as exc:
            raise ValueError("records must be an iterable of AssetRecord values") from exc
        if any(not isinstance(record, AssetRecord) for record in snapshot):
            raise ValueError("dependency graph records must all be AssetRecord values")
        by_id: dict[str, AssetRecord] = {}
        project_ids = {record.project_id for record in snapshot}
        if len(project_ids) > 1:
            raise DependencyGraphError("dependency graph cannot mix project registrations")
        for record in snapshot:
            if record.asset_id in by_id:
                raise DependencyGraphError(f"duplicate Asset ID in dependency graph: {record.asset_id}")
            by_id[record.asset_id] = record

        edges: dict[str, set[str]] = {asset_id: set() for asset_id in by_id}
        for record in snapshot:
            for dependency in record.dependencies:
                if dependency.kind != "blocking":
                    continue
                target = by_id.get(dependency.reference_id)
                if target is None:
                    raise MissingBlockingDependencyError(
                        f"blocking dependency {dependency.reference_id!r} from {record.asset_id} "
                        "does not resolve in this project"
                    )
                if target.project_id != record.project_id:
                    raise MissingBlockingDependencyError(
                        f"blocking dependency {dependency.reference_id!r} crosses project boundary"
                    )
                edges[record.asset_id].add(dependency.reference_id)

        self._records = by_id
        self._edges = edges
        self._cyclic_component_nodes = self._find_cyclic_component_nodes(edges)

    @staticmethod
    def _find_cyclic_component_nodes(edges: dict[str, set[str]]) -> frozenset[str]:
        undirected: dict[str, set[str]] = {node: set() for node in edges}
        for source, targets in edges.items():
            for target in targets:
                undirected[source].add(target)
                undirected[target].add(source)

        cyclic: set[str] = set()
        unseen = set(edges)
        while unseen:
            start = min(unseen)
            component: set[str] = set()
            queue = deque([start])
            while queue:
                node = queue.popleft()
                if node in component:
                    continue
                component.add(node)
                queue.extend(undirected[node] - component)
            unseen -= component

            indegree = {node: 0 for node in component}
            for source in component:
                for target in edges[source]:
                    if target in component:
                        indegree[target] += 1
            ready = deque(node for node, degree in indegree.items() if degree == 0)
            visited = 0
            while ready:
                node = ready.popleft()
                visited += 1
                for target in edges[node]:
                    if target in indegree:
                        indegree[target] -= 1
                        if indegree[target] == 0:
                            ready.append(target)
            if visited != len(component):
                cyclic.update(component)
        return frozenset(cyclic)

    @property
    def asset_ids(self) -> frozenset[str]:
        return frozenset(self._records)

    def assert_transition_allowed(
        self, asset_id: str, *, expected_record: AssetRecord | None = None
    ) -> None:
        record = self._records.get(asset_id)
        if record is None:
            raise MissingBlockingDependencyError(
                f"target Asset ID {asset_id!r} is missing from the current dependency graph"
            )
        if expected_record is not None and record != expected_record:
            raise DependencyGraphError(
                f"dependency graph snapshot is stale for target Asset ID {asset_id}"
            )
        if asset_id in self._cyclic_component_nodes:
            raise DependencyCycleError(
                f"blocking dependency cycle affects Asset ID {asset_id}; lifecycle transition is blocked"
            )
        blockers = sorted(
            dependent_id
            for dependent_id, dependent in self._records.items()
            if dependent_id != asset_id
            and dependent.status in {AssetStatus.ACTIVE, AssetStatus.TRASH}
            and asset_id in self._edges[dependent_id]
        )
        if blockers:
            raise BlockingDependencyError(
                f"lifecycle transition for Asset ID {asset_id} is blocked by active/trash dependents: "
                + ", ".join(blockers)
            )

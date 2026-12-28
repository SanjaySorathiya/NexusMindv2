"""An in-memory Pinecone document index. It applies the filters the app uses. No network."""

from types import SimpleNamespace
from typing import Any

from pinecone.exceptions import NotFoundException


def _matches(document: dict[str, Any], where: dict[str, Any]) -> bool:
    for field, condition in where.items():
        for operator, expected in condition.items():
            if operator == "$eq" and document.get(field) != expected:
                return False
            if operator == "$in" and document.get(field) not in expected:
                return False
            if operator not in {"$eq", "$in"}:
                raise AssertionError(f"Unsupported operator {operator}")
    return True


class FakeDocuments:
    def __init__(self, index: "FakeIndex") -> None:
        self.index = index

    def batch_upsert(
        self, *, namespace: str, documents: list[dict[str, Any]], **_: Any
    ) -> SimpleNamespace:
        self.index.check()
        failed = documents[-self.index.reject_last :] if self.index.reject_last else []
        accepted = documents[: len(documents) - len(failed)]
        self.index.namespaces.setdefault(namespace, {}).update({d["_id"]: d for d in accepted})
        errors = [SimpleNamespace(error=RuntimeError("secret detail"))] if failed else []
        return SimpleNamespace(failed_item_count=len(failed), errors=errors)

    def delete(self, *, namespace: str, filter: dict[str, Any]) -> None:
        self.index.check()
        if namespace not in self.index.namespaces:
            raise NotFoundException()
        rows = self.index.namespaces[namespace]
        for doc_id in [i for i, d in rows.items() if _matches(d, filter)]:
            del rows[doc_id]

    def search(self, *, namespace: str, top_k: int, **request: Any) -> SimpleNamespace:
        """Every document, in saved order. The real ranking is Pinecone's job."""
        self.index.check()
        self.index.searches.append({"namespace": namespace, "top_k": top_k, **request})
        if namespace not in self.index.namespaces:
            raise NotFoundException()
        ids = list(self.index.namespaces[namespace])[:top_k]
        return SimpleNamespace(
            matches=[SimpleNamespace(id=i, score=1 / (61 + rank)) for rank, i in enumerate(ids)]
        )


class FakeIndex:
    def __init__(self) -> None:
        self.namespaces: dict[str, dict[str, dict[str, Any]]] = {}
        self.error: Exception | None = None
        self.reject_last = 0  # how many documents of each upsert the server refuses
        self.searches: list[dict[str, Any]] = []
        self.documents = FakeDocuments(self)

    def check(self) -> None:
        if self.error is not None:
            raise self.error

    def delete_namespace(self, *, name: str) -> None:
        self.check()
        if name not in self.namespaces:
            raise NotFoundException()
        del self.namespaces[name]

    def source_ids(self, namespace: str) -> set[str]:
        """The sources a search in this workspace could still return."""
        return {d["source_id"] for d in self.namespaces.get(namespace, {}).values()}

    def close(self) -> None:
        return None


class FakePinecone:
    def __init__(self) -> None:
        self.fake_index = FakeIndex()
        self.index_names: list[str] = []
        self.missing_index = False

    def index(self, name: str) -> FakeIndex:
        self.index_names.append(name)
        if self.missing_index:
            raise NotFoundException()
        return self.fake_index

    def close(self) -> None:
        return None

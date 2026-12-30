"""Investigation-local references for evidence shown to a model."""

REFERENCE_VERSION = 2


class EvidenceRefs:
    def __init__(self, prefix: str):
        self.prefix = prefix
        self.by_id: dict[str, str] = {}
        self.visible: dict[str, str] = {}

    def expose(self, evidence_id: str) -> str:
        if evidence_id not in self.by_id:
            ref = f"{self.prefix}{len(self.by_id) + 1}"
            self.by_id[evidence_id] = ref
        ref = self.by_id[evidence_id]
        self.visible[ref] = evidence_id
        return ref

    def tool_output(self, output: dict) -> dict:
        aliases = {evidence_id: self.expose(evidence_id) for evidence_id in output["evidence_ids"]}

        def display(value):
            if isinstance(value, dict):
                return {key: display(item) for key, item in value.items()}
            if isinstance(value, list):
                return [display(item) for item in value]
            if isinstance(value, str):
                head, sep, tail = value.partition(": ")
                return aliases.get(head, head) + sep + tail
            return value

        return display(output)

    def resolve(self, refs: list[str]) -> list[str]:
        for ref in refs:
            if not isinstance(ref, str) or ref not in self.visible:
                raise ValueError(f"Unknown or unavailable evidence reference {ref!r}; use a reference shown to you.")
        return [self.visible[ref] for ref in refs]

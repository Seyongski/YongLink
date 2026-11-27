"""Versioned provider catalog. Metadata only; never loads executable code from manifests."""
import json
from pathlib import Path

class ProviderRegistry:
    def __init__(self, document):
        if document.get("schema_version") != 1:
            raise ValueError("unsupported provider catalog version")
        self._entries = {}
        for entry in document["providers"]:
            self.register(entry)
        for entry in self._entries.values():
            successor = entry.get("successor")
            if successor and (successor == entry["id"] or successor not in self._entries):
                raise ValueError("invalid successor")

    @classmethod
    def load(cls, path):
        return cls(json.loads(Path(path).read_text(encoding="utf-8")))

    def register(self, entry):
        import copy
        fields = ("id","name","company","priority","lifecycle","enabled","adapter","auth_modes","quota_probe","execution_probe")
        if any(k not in entry for k in fields):
            raise ValueError("missing provider fields")
        if any(not isinstance(entry[k],str) or not entry[k].strip() for k in ("id","name","company","adapter")):
            raise ValueError("invalid provider identifier")
        if entry["id"] in self._entries:
            raise ValueError("duplicate provider ID")
        if entry["lifecycle"] not in ("active","compatibility","deprecated","retired"):
            raise ValueError("unknown lifecycle")
        if not isinstance(entry["enabled"],bool) or type(entry["priority"]) is not int:
            raise ValueError("invalid provider settings")
        if not isinstance(entry["auth_modes"],list) or not all(isinstance(a,str) and a for a in entry["auth_modes"]):
            raise ValueError("invalid authentication modes")
        if any(entry[k] not in ("pending","verified","unsupported") for k in ("quota_probe","execution_probe")):
            raise ValueError("invalid validation status")
        self._entries[entry["id"]] = copy.deepcopy(entry)

    def list(self, include_inactive=False):
        import copy
        return copy.deepcopy(sorted((e for e in self._entries.values() if include_inactive or (e["enabled"] and e["lifecycle"]!="retired")),key=lambda e:(e["priority"],e["id"])))

    def execution_ready(self, provider_id, registered_adapters, authenticated):
        entry = self._entries[provider_id]
        return bool(entry["enabled"] and entry["lifecycle"]!="retired" and entry["execution_probe"]=="verified" and entry["adapter"] in registered_adapters and authenticated)

if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    print(json.dumps(ProviderRegistry.load(root/"providers/catalog.json").list(True),ensure_ascii=False,indent=2))

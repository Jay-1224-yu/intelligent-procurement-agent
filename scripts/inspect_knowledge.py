import collections, json
from backend.infrastructure.database import Store
s = Store()
rows = s.docs("printer-demo")
c = collections.Counter()
kinds = collections.Counter()
for r in rows:
    d = s.doc("printer-demo", r)
    c[(d.get("collection"), d["kind"])] += 1
print("total docs:", len(rows))
for key, n in sorted(c.items(), key=lambda x: str(x)):
    print(key, n)

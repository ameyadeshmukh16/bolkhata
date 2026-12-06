"""Builds bench/utterances.jsonl: 50 code-switched utterances with expected shop, sku, final qty.
Template-generated (synthetic text). Real recordings and noise mixing are a separate step (see BUILD_HANDOFF)."""
import json
import random

random.seed(7)
shops = [("Sai Kirana", "R001"), ("साई किराणा", "R001"), ("sai kiraana", "R001"), ("ganesh general", "R003"),
         ("पाटील किराणा", "R004"), ("patil kirana", "R004"), ("joshi provision", "R005"), ("gaikwad super mart", "R006"),
         ("sai departmental", "R002")]
items = [("glucose biscuit", "S001"), ("biskit", "S001"), ("atta", "S003"), ("पीठ", "S003"), ("chai patti", "S004"),
         ("चहा", "S004"), ("tel", "S005"), ("तेल", "S005"), ("mith", "S006"), ("मीठ", "S006"), ("sakhar", "S007"),
         ("साखर", "S007"), ("chini", "S007")]
numw = {2: "do", 3: "teen", 4: "chaar", 5: "paanch", 6: "saha", 7: "saat", 8: "aath", 10: "das"}
tmpl = [
    "{shop} la {n} {item} pathva",
    "{shop} ke liye {n} {item} chahiye",
    "{shop}: {item} {n} box",
    "arre {shop} cha order, {item} {n}, hmm {n} box",
    "{shop} {item} {a} nahi {n}",
    "{shop} la {item} {a}... nahi nahi {n} peti",
]
rows = []
for i in range(50):
    shop, rid = random.choice(shops)
    item, sid = random.choice(items)
    n = random.choice(list(numw))
    a = random.choice([k for k in numw if k != n])
    t = random.choice(tmpl)
    text = t.format(shop=shop, item=item, n=numw[n], a=numw[a])
    rows.append({"id": i + 1, "text": text, "shop": shop, "item": item, "expected": {"retailer_id": rid, "sku_id": sid, "qty": n},
                 "has_correction": "{a}" in t})
with open("bench/utterances.jsonl", "w", encoding="utf-8") as f:
    for r in rows:
        f.write(json.dumps(r, ensure_ascii=False) + "\n")
print(len(rows), "utterances")

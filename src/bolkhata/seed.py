"""Synthetic Pune distributor data. Fictional brands. Not real customers."""
from .db import connect, init_db, jd

USERS = [("sm1", "Ravi (salesman)", "salesman"), ("sm2", "Santosh (salesman)", "salesman"),
         ("owner1", "Mr. Kulkarni (owner)", "owner")]

RETAILERS = [  # id, name, aliases, area, limit, outstanding, overdue, pay_note
    ("R001", "Sai Kirana Stores", ["sai kirana", "sai kiraana", "साई किराणा"], "Hadapsar", 50000, 41000, 0,
     "Paid 12,000 on 28 Nov; avg 9 days late: 0 overdue"),
    ("R002", "Sai Departmental", ["sai departmental", "sai dept", "साई डिपार्टमेंटल"], "Kothrud", 80000, 20000, 0,
     "Pays within 7 days, 14 months"),
    ("R003", "Shree Ganesh General Store", ["ganesh general", "ganesh store", "गणेश जनरल", "ganesh"], "Wanowrie", 30000, 29000, 1,
     "Invoice 21 days overdue"),
    ("R004", "Patil Kirana", ["patil kirana", "patil", "पाटील किराणा"], "Katraj", 40000, 10000, 0, "Pays on delivery"),
    ("R005", "Joshi Provision", ["joshi provision", "joshi", "जोशी प्रोव्हिजन"], "Sadashiv Peth", 60000, 35000, 0,
     "Pays weekly"),
    ("R006", "Gaikwad Super Mart", ["gaikwad super mart", "gaikwad", "गायकवाड"], "Pimpri", 100000, 52000, 0, "Pays fortnightly"),
]

SKUS = [  # id, name, aliases, unit, price per unit, substitute_of
    ("S001", "Tara Glucose Biscuit (carton of 24)", ["glucose biscuit", "tara biscuit", "biscuit", "बिस्कीट", "biskit"], "box", 1800, None),
    ("S002", "Tara Glucose Biscuit Family Pack (carton of 12)", ["family biscuit", "family pack biscuit"], "box", 1700, "S001"),
    ("S003", "Nirmal Atta 10kg", ["atta", "nirmal atta", "pith", "पीठ", "आटा", "gehu atta"], "bag", 420, None),
    ("S004", "Kesar Tea 250g (carton of 20)", ["kesar tea", "chaha", "chai patti", "चहा", "tea"], "box", 2400, None),
    ("S005", "Sunrise Sunflower Oil 1L (carton of 12)", ["sunrise oil", "tel", "तेल", "sunflower oil", "oil"], "box", 1560, None),
    ("S006", "Gold Coin Salt 1kg (bag of 25)", ["salt", "mith", "मीठ", "namak", "नमक"], "bag", 300, None),
    ("S007", "Sweet Crystal Sugar 5kg", ["sugar", "sakhar", "साखर", "chini", "चीनी"], "bag", 235, None),
    ("S008", "Nirmal Atta 5kg", ["atta 5kg", "small atta", "nirmal atta 5"], "bag", 215, "S003"),
]

STOCK = {"S001": 40, "S002": 25, "S003": 8, "S004": 30, "S005": 22, "S006": 60, "S007": 35, "S008": 50}


def seed(path):
    init_db(path)
    c = connect(path)
    c.execute("BEGIN")
    for t in ("users", "retailers", "skus", "stock", "workflows", "orders", "reservations", "ledger", "audit"):
        c.execute(f"DELETE FROM {t}")
    c.executemany("INSERT INTO users VALUES(?,?,?)", USERS)
    for r in RETAILERS:
        c.execute("INSERT INTO retailers VALUES(?,?,?,?,?,?,?,?)", (r[0], r[1], jd(r[2]), r[3], r[4], r[5], r[6], r[7]))
    for s in SKUS:
        c.execute("INSERT INTO skus VALUES(?,?,?,?,?,?)", (s[0], s[1], jd(s[2]), s[3], s[4], s[5]))
    for k, v in STOCK.items():
        c.execute("INSERT INTO stock(sku_id,on_hand,reserved) VALUES(?,?,0)", (k, v))
    c.execute("COMMIT")
    c.close()

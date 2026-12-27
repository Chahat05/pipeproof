import csv


def load_orders(path):
    with open(path) as f:
        return list(csv.DictReader(f))


def enrich(rows):
    out = []
    for r in rows:
        r["customer_key"] = int(r["customer_id"])  # breaks when the feed renames the column
        out.append(r)
    return out

import re

def tokens(text):
    return set(re.findall(r"[a-z0-9]+", text.lower()))

def features(row):
    target = tokens(row["item_name"])
    title = tokens(row["listing_title"])
    model_tokens = {word for word in target if any(c.isdigit() for c in word)}

    return [
        len(target & title) / max(1, len(target)),
        len(model_tokens & title) / max(1, len(model_tokens)),
        int(row["condition"].lower() == row["listing_condition"].lower()),
        int(bool(title & {"replacement", "parts", "accessory"})),
    ]
import re


ACCESSORY_OR_PART = re.compile(
    r"\b(?:replacement|compatible with|for parts|parts only|deluxe parts|"
    r"blade only|stand only|stand for|monitor stand and base|display case|box only|replica parts|bundle|"
    r"monitor stand(?= (?:[a-z]*[0-9]|used\b)|$)|"
    r"lot|hose|wand|dust cup|canister|floor nozzle|power head|motor base|"
    r"motor body|filters?)\b"
)

DCD771_MODELS = {"dcd771", "dcd771b", "dcd771c", "dcd771c2"}
DCD771_TOOL_ONLY = re.compile(
    r"\b(?:bare tool|tool only|drill only|no batter(?:y|ies)|"
    r"without (?:a )?batter(?:y|ies))\b"
)


def normalize_title(text):
    return " ".join(re.findall(r"[a-z0-9]+", text.lower()))

def deduplicate_comparables(rows):
    seen = set()
    unique = []
    for row in rows:
        seller = row.seller_username.strip().casefold()
        image = row.image_url.strip()
        if seller and image:
            key = (seller, image, normalize_title(row.title), row.price, row.condition)
            if key in seen:
                continue
            seen.add(key)
        unique.append(row)
    return unique

def matches_model_optional_title(title, *, brand, term_groups):
    title = f" {normalize_title(title)} "
    brand = normalize_title(brand)

    if not brand or f" {brand} " not in title or ACCESSORY_OR_PART.search(title):
        return False

    return bool(term_groups) and all(
        any(f" {normalize_title(term)} " in title for term in alternatives)
        for alternatives in term_groups
    )

def select_sectional_fallback(rows, *, item_name, brand, want_condition):
    name = f" {normalize_title(item_name)} "
    if " sectional " not in name and " l shaped " not in name:
        return []

    groups = (("sofa", "couch", "sectional"), ("sectional", "L-shaped"))
    return [
        row for row in rows
        if row.condition == want_condition
        and row.price.is_finite()
        and row.price > 0
        and matches_model_optional_title(row.title, brand=brand, term_groups=groups)
    ]

def has_specific_identity(item_name, model_number=""):
    return bool(normalize_title(model_number)) or (
        len(set(normalize_title(item_name).split())) >= 4
    )

def select_name_matches(rows, item_name, *, brand="", model_number=""):
    name = normalize_title(item_name)
    model_words = set(normalize_title(model_number).split())
    required_words = set(name.split()) | set(normalize_title(brand).split())
    is_dcd771 = (
        normalize_title(brand) == "dewalt"
        and normalize_title(model_number) in DCD771_MODELS
    )
    if is_dcd771:
        required_words -= DCD771_MODELS
    else:
        required_words |= model_words

    is_steelcase_leap_v2 = (
        normalize_title(brand) == "steelcase"
        and model_words == {"leap", "v2"}
    )

    is_logitech_m185 = (
        normalize_title(brand) == "logitech" and model_words == {"m185"}
    )

    if not has_specific_identity(item_name, model_number):
        return []

    kept = []
    for row in rows:
        title = normalize_title(row.title)
        if not row.price.is_finite() or row.price <= 0:
            continue
        if ACCESSORY_OR_PART.search(title):
            continue

        if is_dcd771:
            title_words = set(title.split())
            matches = (
                required_words <= title_words
                and bool(DCD771_MODELS & title_words)
                and not DCD771_TOOL_ONLY.search(title)
            )

        elif is_steelcase_leap_v2:
            title_words = set(title.split())
            matches = (
                required_words - {"office", "chair", "chairs"} <= title_words
                and bool({"chair", "chairs"} & title_words)
            )
        elif is_logitech_m185:
            first_mouse_model = re.search(r"\bm[0-9]{3}\b", title)
            matches = (
                required_words <= set(title.split())
                and first_mouse_model is not None
                and first_mouse_model.group() == "m185"
            )
        elif model_words:
            matches = required_words <= set(title.split())
        else:
            matches = f" {name} " in f" {title} "
        if matches:
            kept.append(row)

    return kept
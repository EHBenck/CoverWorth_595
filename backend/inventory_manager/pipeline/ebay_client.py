import json
from decimal import Decimal
from .schemas import Listing
from .conditions import CONDITION_MAP
import requests
import os
import time
from pathlib import Path
from dotenv import load_dotenv
from urllib.parse import quote
from functools import lru_cache

# Automatically load credentials from backend/.env
ENV_PATH = Path(__file__).resolve().parents[2] / ".env"
load_dotenv(ENV_PATH)

def parse_listings(data):
    rows = []
    summaries = data.get("itemSummaries", [])
    for s in summaries:
        price = s.get("price", {})
        if price.get("currency") != "USD":
            continue
        if "FIXED_PRICE" not in s.get("buyingOptions", []):
            continue
        rows.append(
            Listing(
                title=s["title"],
                price=Decimal(price["value"]),
                condition=CONDITION_MAP.get(s.get("conditionId")),
                listing_id=s.get("itemId", ""),
                url=s.get("itemWebUrl", ""),
                short_description=s.get("shortDescription") or "",
                seller_username=(s.get("seller") or {}).get("username") or "",
                image_url=(s.get("image") or {}).get("imageUrl") or "",
            )
        )
    return rows

def load(path):
    data = json.loads(path.read_text())
    return parse_listings(data)

# Cached eBay application token
_cached_token = None
_token_expires_at = 0


def get_ebay_access_token():
    global _cached_token, _token_expires_at

    # Reuse the token if it has not expired
    if _cached_token and time.time() < _token_expires_at:
        return _cached_token

    client_id = os.getenv("EBAY_CLIENT_ID")
    client_secret = os.getenv("EBAY_CLIENT_SECRET")

    if not client_id or not client_secret:
        raise RuntimeError("Missing eBay credentials in environment variables.")

    token_url = "https://api.ebay.com/identity/v1/oauth2/token"

    response = requests.post(
        token_url,
        auth=(client_id, client_secret),
        headers={
            "Content-Type": "application/x-www-form-urlencoded"
        },
        data={
            "grant_type": "client_credentials",
            "scope": "https://api.ebay.com/oauth/api_scope"
        },
        timeout=15,
    )

    response.raise_for_status()
    token_data = response.json()

    _cached_token = token_data["access_token"]

    # Refresh one minute before expiration
    _token_expires_at = (
        time.time() + int(token_data["expires_in"]) - 60
    )

    return _cached_token

def suggest_ebay_categories(query):
    base = "https://api.ebay.com/commerce/taxonomy/v1"
    headers = {"Authorization": f"Bearer {get_ebay_access_token()}"}
    tree = requests.get(
        f"{base}/get_default_category_tree_id",
        headers=headers,
        params={"marketplace_id": "EBAY_US"},
        timeout=15,
    )
    tree.raise_for_status()
    tree_id = tree.json()["categoryTreeId"]

    response = requests.get(
        f"{base}/category_tree/{tree_id}/get_category_suggestions",
        headers=headers,
        params={"q": query},
        timeout=30,
    )
    response.raise_for_status()

    choices = {}
    for suggestion in response.json().get("categorySuggestions", [])[:5]:
        category = suggestion["category"]
        ancestors = suggestion.get("categoryTreeNodeAncestors", [])
        parents = sorted(ancestors, key=lambda node: node["categoryTreeNodeLevel"])
        label = " › ".join(
            [node["categoryName"] for node in parents] + [category["categoryName"]]
        )
        choices[category["categoryId"]] = label
    return choices

@lru_cache(maxsize=2)
def fetch_ebay_category_catalog(*, tree_id=None):
    base = "https://api.ebay.com/commerce/taxonomy/v1"
    headers = {
        "Authorization": f"Bearer {get_ebay_access_token()}",
        "Accept-Encoding": "gzip",
    }
    if tree_id is None:
        tree = requests.get(
            f"{base}/get_default_category_tree_id",
            headers=headers,
            params={"marketplace_id": "EBAY_US"},
            timeout=15,
        )
        tree.raise_for_status()
        tree_id = tree.json()["categoryTreeId"]

    response = requests.get(
        f"{base}/category_tree/{tree_id}",
        headers=headers,
        timeout=30,
    )
    response.raise_for_status()

    choices = {}

    def add_category(node, parents):
        category = node["category"]
        path = (*parents, category["categoryName"])
        choices[category["categoryId"]] = " › ".join(path)

        for child in node.get("childCategoryTreeNodes", []):
            add_category(child, path)

    root = response.json()["rootCategoryNode"]
    for node in root.get("childCategoryTreeNodes", []):
        add_category(node, ())

    return choices

def search_ebay_category_catalog(query):
    query = query.strip().casefold()
    if len(query) < 2:
        return {}

    choices = {
        **fetch_ebay_category_catalog(),
        **fetch_ebay_category_catalog(tree_id="100"),
    }
    matches = [
        (category_id, path)
        for category_id, path in choices.items()
        if query in path.casefold()
    ]
    matches.sort(key=lambda match: (
        query not in match[1].rsplit(" › ", 1)[-1].casefold(),
        match[1].count(" › "),
        match[1].casefold(),
    ))
    return dict(matches[:25])

def get_common_ebay_categories():
    names = (
        "Business & Industrial",
        "Cameras & Photo",
        "Clothing, Shoes & Accessories",
        "Computers/Tablets & Networking",
        "Consumer Electronics",
        "Home & Garden",
        "Musical Instruments & Gear",
        "Sporting Goods",
        "Toys & Hobbies",
    )

    us_categories = fetch_ebay_category_catalog()
    ids_by_path = {path: category_id for category_id, path in us_categories.items()}
    motors_categories = fetch_ebay_category_catalog(tree_id="100")

    choices = {"6001": motors_categories["6001"]}
    for name in names:
        category_id = ids_by_path.get(name)
        if category_id is not None:
            choices[category_id] = name

    return choices

def search_ebay(query, access_token=None, used_only=False, *, include_description=False, category_id=None):
    if access_token is None:
        access_token = get_ebay_access_token()

    url = "https://api.ebay.com/buy/browse/v1/item_summary/search"
    headers = {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json",
        "X-EBAY-C-MARKETPLACE-ID": "EBAY_US"
    }
    params = {
        "q": query,
        "limit": 50,
        "filter": (
            "buyingOptions:{FIXED_PRICE},conditions:{USED}"
            if used_only
            else "buyingOptions:{FIXED_PRICE}"
        ),
    }
    if category_id is not None:
        params["category_ids"] = str(category_id)

    if include_description:
        params["fieldgroups"] = "EXTENDED"
    response = requests.get(url, headers=headers, params=params, timeout=15,)
    response.raise_for_status()
    data = response.json() 
    rows = parse_listings(data)
    return rows

def fetch_ebay_item_specifics(listing_id, access_token=None):
    if not listing_id:
        raise ValueError("An eBay listing ID is required.")

    if access_token is None:
        access_token = get_ebay_access_token()

    encoded_id = quote(listing_id, safe="")
    response = requests.get(
        f"https://api.ebay.com/buy/browse/v1/item/{encoded_id}",
        headers={
            "Authorization": f"Bearer {access_token}",
            "X-EBAY-C-MARKETPLACE-ID": "EBAY_US",
        },
        timeout=5,
    )
    response.raise_for_status()
    item = response.json()

    specifics = {}
    for aspect in item.get("localizedAspects") or []:
        name = (aspect.get("name") or "").strip().casefold()
        value = (aspect.get("value") or "").strip()
        if name and value and value.casefold() not in {"none", "does not apply", "n/a"}:
            specifics[name] = value

    battery = specifics.get("battery included", "").casefold()
    return {
        "brand": specifics.get("brand"),
        "model": specifics.get("model"),
        "mpn": specifics.get("mpn"),
        "condition": CONDITION_MAP.get(item.get("conditionId")),
        "battery_included": battery if battery in {"yes", "no"} else "unknown",
    }
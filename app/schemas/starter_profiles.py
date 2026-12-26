"""The profiles a new installation starts with.

The first four are examples to edit, based on common product data. The TikTok profile
follows the listing form of a real marketplace.
"""

from __future__ import annotations

from decimal import Decimal

from app.schemas.field_types import FieldType
from app.schemas.listing_schema import (
    Condition,
    DependentOptions,
    ListingField,
    ListingProfile,
    Rules,
)

GENERAL_ID = "general"

_TITLE = ListingField(
    id="title",
    label="Title",
    required=True,
    names=("product title", "item title", "listing title", "product name", "item name"),
    maybe_names=("name", "product", "item", "heading"),
)
_DESCRIPTION = ListingField(
    id="description",
    label="Description",
    type=FieldType.LONG_TEXT,
    names=("product description", "item description", "long description"),
    maybe_names=("details", "body", "body html", "text", "short description"),
)
_PRICE = ListingField(
    id="price",
    label="Price",
    type=FieldType.PRICE,
    required=True,
    names=("selling price", "sale price", "unit price", "retail price", "start price"),
    maybe_names=("amount", "list price", "regular price"),
)
_QUANTITY = ListingField(
    id="quantity",
    label="Quantity",
    type=FieldType.NUMBER,
    rules=Rules(minimum=Decimal(0), warn_if_zero=True),
    names=("qty", "stock", "stock quantity", "available quantity", "inventory"),
    maybe_names=("units", "count", "available", "stock level"),
)
_SKU = ListingField(
    id="sku",
    label="SKU",
    names=("product sku", "item sku", "seller sku", "custom label", "custom label sku"),
    maybe_names=(
        "item code",
        "product code",
        "article number",
        "item number",
        "part number",
        "style code",
        "code",
        "product id",
        "item id",
        "reference",
        "ref",
        "id",
    ),
    hint="Without a SKU, duplicates can only be found by title.",
)
_BRAND = ListingField(
    id="brand",
    label="Brand",
    names=("brand name", "manufacturer"),
    maybe_names=("maker", "vendor"),
)
_IMAGES = ListingField(id="images", label="Images", type=FieldType.IMAGES)
_CONDITION_NAMES = ("item condition", "product condition")
_CONDITION = ListingField(
    id="condition",
    label="Condition",
    type=FieldType.DROPDOWN,
    options=("New", "Used - Like New", "Used - Good", "Used - Acceptable"),
    names=_CONDITION_NAMES,
)
_COLOUR = ListingField(id="colour", label="Colour", names=("color", "main colour", "main color"))
_MATERIAL = ListingField(id="material", label="Material", names=("main material",))
_WEIGHT = ListingField(
    id="weight",
    label="Weight",
    type=FieldType.DECIMAL,
    rules=Rules(minimum=Decimal(0)),
    names=("item weight", "product weight", "weight kg", "weight g"),
)
_ATTRIBUTES = ListingField(
    id="extra_attributes",
    label="Extra attributes",
    type=FieldType.ATTRIBUTES,
    hint="Choose any other columns that should appear in the listing.",
)

GENERAL = ListingProfile(
    name="General",
    fields=(
        _TITLE,
        _DESCRIPTION,
        _PRICE,
        _QUANTITY,
        _SKU,
        ListingField(
            id="category",
            label="Category",
            names=("product category", "item category"),
            maybe_names=("type", "product type", "department"),
        ),
        ListingField(id="condition", label="Condition", names=_CONDITION_NAMES),
        _BRAND,
        _IMAGES,
        ListingField(
            id="product_url",
            label="Product link",
            type=FieldType.URL,
            names=("product url", "item url", "item link"),
            maybe_names=("url", "link", "website"),
        ),
        _ATTRIBUTES,
    ),
)

_WORN = ("Tops", "Trousers", "Outerwear")

CLOTHING = ListingProfile(
    name="Clothing",
    fields=(
        _TITLE,
        _DESCRIPTION,
        _PRICE,
        _QUANTITY,
        _SKU,
        _BRAND,
        ListingField(
            id="category",
            label="Category",
            type=FieldType.DROPDOWN,
            options=(*_WORN, "Shoes", "Accessories"),
            names=("product category", "item category"),
            maybe_names=("department",),
        ),
        ListingField(
            id="garment_type",
            label="Garment type",
            type=FieldType.DROPDOWN,
            options_by=DependentOptions(
                field="category",
                options={
                    "Tops": ("T-shirt", "Shirt", "Jumper", "Hoodie"),
                    "Trousers": ("Jeans", "Chinos", "Shorts"),
                    "Outerwear": ("Jacket", "Coat"),
                    "Shoes": ("Trainers", "Boots", "Sandals"),
                    "Accessories": ("Belt", "Scarf", "Hat", "Bag"),
                },
            ),
            names=("product type", "item type"),
            maybe_names=("type", "style"),
        ),
        ListingField(
            id="size",
            label="Size",
            type=FieldType.DROPDOWN,
            options=("XS", "S", "M", "L", "XL", "XXL", "One size"),
            allow_custom=True,
            required_when=Condition(field="category", values=_WORN),
            names=("clothing size",),
        ),
        ListingField(
            id="shoe_size",
            label="Shoe size",
            type=FieldType.DECIMAL,
            show_when=Condition(field="category", values=("Shoes",)),
            required_when=Condition(field="category", values=("Shoes",)),
            rules=Rules(minimum=Decimal(1), maximum=Decimal(60)),
            names=("shoe size eu", "eu size"),
        ),
        ListingField(
            id="gender",
            label="Gender",
            type=FieldType.RADIO,
            options=("Women", "Men", "Unisex", "Girls", "Boys"),
        ),
        _COLOUR,
        ListingField(id="fabric", label="Fabric"),
        ListingField(id="pattern", label="Pattern"),
        _MATERIAL,
        _CONDITION,
        _IMAGES,
    ),
)

ELECTRONICS = ListingProfile(
    name="Electronics",
    fields=(
        _TITLE,
        _DESCRIPTION,
        _PRICE,
        _QUANTITY,
        _SKU,
        _BRAND,
        ListingField(id="model", label="Model", names=("model name", "model number")),
        _COLOUR,
        ListingField(
            id="connectivity",
            label="Connectivity",
            type=FieldType.MULTI_SELECT,
            options=("Bluetooth", "Wi-Fi", "USB-C", "USB-A", "HDMI", "Ethernet", "NFC"),
            allow_custom=True,
            names=("connections", "connection type"),
        ),
        _CONDITION,
        _IMAGES,
        ListingField(
            id="manuals",
            label="Manuals",
            type=FieldType.FILES,
            rules=Rules(file_types=(".pdf",)),
            names=("manual", "user manual", "datasheet"),
        ),
        _ATTRIBUTES,
    ),
)

HOME = ListingProfile(
    name="Home products",
    fields=(
        _TITLE,
        _DESCRIPTION,
        _PRICE,
        _QUANTITY,
        _SKU,
        _BRAND,
        _MATERIAL,
        ListingField(id="dimensions", label="Dimensions", names=("size", "measurements")),
        _COLOUR,
        _WEIGHT,
        _CONDITION,
        _IMAGES,
        _ATTRIBUTES,
    ),
)

# The rules come from TikTok's guide "How to Add Products to Your Shop" (US, 13 Nov 2026).
# The two "Prop 65" questions are legal statements by the seller. They have no default.
TIKTOK = ListingProfile(
    name="TikTok Shop US",
    fields=(
        ListingField(
            id="images",
            label="Images",
            type=FieldType.IMAGES,
            required=True,
            rules=Rules(max_items=9),
            hint="JPG or PNG, at least 600 by 600 pixels. The first one is the main image.",
        ),
        ListingField(
            id="title",
            label="Product name",
            required=True,
            rules=Rules(min_length=25, max_length=200),
            names=("title", "product title", "item title", "listing title", "item name"),
            maybe_names=("name", "product", "item"),
        ),
        ListingField(
            id="category",
            label="Category",
            required=True,
            names=("tiktok category", "tik tok category", "product category"),
            maybe_names=("type", "product type"),
            hint="Every level, exactly as TikTok shows them, for example: A > B > C",
        ),
        ListingField(
            id="brand",
            label="Brand",
            required=True,
            default="No brand",
            names=("brand name", "manufacturer"),
            maybe_names=("maker", "vendor"),
            hint="A brand name needs an authorization from TikTok. Otherwise: No brand",
        ),
        ListingField(
            id="description",
            label="Description",
            type=FieldType.LONG_TEXT,
            required=True,
            names=("product description", "item description", "long description"),
            maybe_names=("details", "text"),
            hint="TikTok recommends at least 80 characters.",
        ),
        ListingField(
            id="price",
            label="Retail price",
            type=FieldType.PRICE,
            required=True,
            names=("price", "selling price", "unit price", "price usd"),
            maybe_names=("amount",),
            hint="In US dollars",
        ),
        ListingField(
            id="list_price",
            label="List price",
            type=FieldType.PRICE,
            names=("regular price", "compare at price", "msrp"),
            hint="Must be the same as the retail price, or higher",
        ),
        ListingField(
            id="quantity",
            label="Stock",
            type=FieldType.NUMBER,
            required=True,
            rules=Rules(minimum=Decimal(0), warn_if_zero=True),
            names=("quantity", "qty", "stock quantity", "inventory"),
            maybe_names=("units", "available"),
        ),
        ListingField(
            id="sku",
            label="Seller SKU",
            names=("sku", "product sku", "item sku", "custom label"),
            maybe_names=("item code", "article number", "item number"),
        ),
        ListingField(
            id="identifier",
            label="Product identifier code",
            names=("gtin", "ean", "upc", "barcode", "gtin upc", "ean upc"),
            hint="GTIN, EAN or UPC. TikTok requires it for most categories.",
        ),
        ListingField(
            id="carcinogens",
            label="CA Prop 65: Carcinogens",
            type=FieldType.RADIO,
            required=True,
            options=("Yes", "No"),
            names=("prop 65 carcinogens", "carcinogens"),
            hint="A legal statement by you, for California. The agent never answers it alone.",
        ),
        ListingField(
            id="reproductive",
            label="CA Prop 65: Repro. Chems",
            type=FieldType.RADIO,
            required=True,
            options=("Yes", "No"),
            names=("prop 65 reproductive", "prop 65 repro chems", "reproductive chemicals"),
            hint="A legal statement by you, for California. The agent never answers it alone.",
        ),
        ListingField(
            id="dangerous",
            label="Dangerous Goods or Hazardous Materials",
            type=FieldType.RADIO,
            options=("Yes", "No", "Not sure"),
            names=("dangerous goods", "hazardous materials", "hazmat"),
        ),
        ListingField(
            id="package_weight",
            label="Package weight (lb)",
            type=FieldType.DECIMAL,
            required=True,
            rules=Rules(minimum=Decimal("0.01"), maximum=Decimal(220)),
            names=("package weight", "weight lb", "weight lbs", "shipping weight lb"),
            maybe_names=("weight", "shipping weight"),
            hint="In pounds, with the packaging",
        ),
        *(
            ListingField(
                id=f"package_{side}",
                label=f"Package {side} (inch)",
                type=FieldType.DECIMAL,
                required=True,
                rules=Rules(minimum=Decimal("0.01")),
                names=(f"package {side}", f"{side} in", f"{side} inch", f"{side} inches"),
                maybe_names=(side,),
                hint="In inches, with the packaging",
            )
            for side in ("length", "width", "height")
        ),
    ),
)

# Words that mean exactly the same as an option. They are stored like the choices a user
# makes during an import, so they can be seen and removed in the profile editor.
STARTER_MATCHES: dict[str, str] = {"Brand New": "New"}  # for the Condition field

STARTERS: dict[str, ListingProfile] = {
    GENERAL_ID: GENERAL,
    "clothing": CLOTHING,
    "electronics": ELECTRONICS,
    "home": HOME,
    "tiktok": TIKTOK,
}

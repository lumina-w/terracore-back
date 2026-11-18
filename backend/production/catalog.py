"""Classification of a production batch and which origins can produce it.

A batch has a branch (`pecuaria` or `agricola`), a production type (it sets the
ID prefix) and a free-text product inside the type. A livestock batch names the
animals that produced it and a crop batch names its crop cycle; this module says
which animals or which cycles are compatible with a type and a product.
"""

import unicodedata

PECUARIA = "pecuaria"
AGRICOLA = "agricola"
BRANCHES = (PECUARIA, AGRICOLA)

# Production type -> (branch, ID prefix). `otro` belongs to both branches: the
# batch's own `branch` says which one.
TYPES = {
    "leche": (PECUARIA, "LEC"),
    "huevos": (PECUARIA, "HUE"),
    "carnes": (PECUARIA, "CAR"),
    "apicolas": (PECUARIA, "API"),
    "fibras": (PECUARIA, "FIB"),
    "cereales": (AGRICOLA, "CER"),
    "leguminosas": (AGRICOLA, "LEG"),
    "frutas": (AGRICOLA, "FRU"),
    "hortalizas": (AGRICOLA, "HOR"),
    "raices": (AGRICOLA, "RAI"),
    "cafe_cacao": (AGRICOLA, "CAF"),
    "oleaginosas": (AGRICOLA, "OLE"),
    "azucareros": (AGRICOLA, "AZU"),
    "forrajes": (AGRICOLA, "FOR"),
    "otro": (None, "OTR"),
}


def type_prefix(product_type):
    return TYPES.get(product_type, (None, "OTR"))[1]


def type_branch(product_type):
    """The branch a type belongs to, or None for `otro` (either)."""
    return TYPES.get(product_type, (None, "OTR"))[0]


def types_of_branch(branch):
    return [t for t, (b, _) in TYPES.items() if b in (branch, None)]


# Crop category -> production type it yields. A category with no match yields `otro`.
CROP_TYPE_TO_PRODUCTION = {
    "cereales": "cereales",
    "leguminosas": "leguminosas",
    "hortalizas": "hortalizas",
    "frutales": "frutas",
    "raices": "raices",
    "oleaginosas": "oleaginosas",
    "bebidas": "cafe_cacao",
    "azucareros": "azucareros",
    "forrajeros": "forrajes",
}


def crop_yields(crop_type, product_type):
    """A crop cycle can feed a batch of its own production type, or of `otro`."""
    return product_type == "otro" or CROP_TYPE_TO_PRODUCTION.get(crop_type) == product_type


def _norm(text):
    text = unicodedata.normalize("NFD", text or "")
    return "".join(c for c in text if unicodedata.category(c) != "Mn").lower().strip()


# What an animal needs to feed a livestock batch. `species` and `sex` are only
# checked when set; `purposes` lists the purposes that qualify (an animal with no
# purpose recorded is not excluded: the producer simply never marked it).
_TYPE_RULES = {
    "leche": {"sex": "hembra", "purposes": {"leche"}},
    "huevos": {
        "animal_types": {"avicola"},
        "sex": "hembra",
        "purposes": {"huevos_consumo", "huevos_fertiles"},
    },
    "carnes": {"purposes": {"carne"}},
    "fibras": {"purposes": {"fibra"}},
}

# Known products narrow the rule of their type further (animal type and species).
_PRODUCT_RULES = {
    "leche de vaca": {"animal_types": {"bovino"}},
    "leche cruda de vaca": {"animal_types": {"bovino"}},
    "leche de cabra": {"animal_types": {"caprino"}},
    "leche de oveja": {"animal_types": {"ovino"}},
    "huevo de gallina": {"species": "gallina", "purposes": {"huevos_consumo"}},
    "huevos de gallina": {"species": "gallina", "purposes": {"huevos_consumo"}},
    "huevos fertiles de gallina": {"species": "gallina", "purposes": {"huevos_fertiles"}},
    "huevo de codorniz": {"species": "codorniz"},
    "huevos de codorniz": {"species": "codorniz"},
    "huevo de pato": {"species": "pato"},
    "carne bovina": {"animal_types": {"bovino"}},
    "carne porcina": {"animal_types": {"porcino"}},
    "carne ovina": {"animal_types": {"ovino"}},
    "carne caprina": {"animal_types": {"caprino"}},
    "carne de pollo": {"animal_types": {"avicola"}},
    "lana": {"animal_types": {"ovino"}},
    "fibra caprina": {"animal_types": {"caprino"}},
}


def animal_rule(product_type, product):
    rule = dict(_TYPE_RULES.get(product_type, {}))
    rule.update(_PRODUCT_RULES.get(_norm(product), {}))
    return rule


def animal_incompatibility(animal, product_type, product):
    """Why `animal` cannot have produced this product, or None if it can."""
    rule = animal_rule(product_type, product)
    types = rule.get("animal_types")
    if types and animal.type not in types:
        return f"{animal.code} es {animal.get_type_display().lower()}"
    species = rule.get("species")
    if species and animal.species and _norm(animal.species) != species:
        return f"{animal.code} es de la especie {animal.species}"
    sex = rule.get("sex")
    if sex and animal.sex and animal.sex != sex:
        return f"{animal.code} es {animal.get_sex_display().lower()}"
    purposes = rule.get("purposes")
    if purposes and animal.purposes and not purposes & set(animal.purposes):
        return f"{animal.code} no tiene una finalidad productiva compatible"
    return None

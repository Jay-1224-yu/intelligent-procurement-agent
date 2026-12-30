"""Resolve supplier codes without conflating different legal names."""

import hashlib
import re
import unicodedata


def legal_name(value):
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", value).casefold())


def qualified_supplier_id(code, name):
    suffix = hashlib.sha256((code+"\0"+legal_name(name)).encode()).hexdigest()[:24]
    return f"{code[:70]}-{suffix}"
